# Copyright (C) 2025 Ingabe Ltd.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""Sentinel-1 RTC access via Planetary Computer STAC.

Provides analysis-ready gamma-naught backscatter (VV/VH) from the
Planetary Computer sentinel-1-rtc collection. Data is radiometrically
terrain-corrected in COG format, no calibration needed.

Used by:
    - sar_water.py (new open water between two passes)
    - sar_ndvi.py  (SAR → NDVI cloud gap filler)

"""

from __future__ import annotations

import logging
import math
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from typing import Any, Dict, List, NamedTuple, Optional, Tuple
from urllib.parse import urlparse

import httpx
import numpy as np

from src.services import planetary_store, raster_process, web_tls
from src.services.gdal_http import GDAL_HTTP_TIMEOUTS

logger = logging.getLogger(__name__)

_STAC_ENDPOINT = f"{planetary_store.API}/stac/v1"
_COLLECTION = "sentinel-1-rtc"
# Window reads of a time series run this many at a time. One read takes ~2 s, and a
# SAR-predicted NDVI read 20 to 100 of them one after another (2026-10-07: 47 s and
# 205 s of an insurance report). Each read runs in a raster worker process
# (raster_process), so as many as there are workers.
_PARALLEL_READS = raster_process.WORKERS


def _search_items(
    bbox: Tuple[float, float, float, float],
    date_range: str,
    limit: int = 50,
    *,
    none_when_away: bool = False,
) -> Any:
    """Search Planetary Computer for Sentinel-1 RTC items. When the archive does not answer: none at all, or None if asked so."""
    url = f"{_STAC_ENDPOINT}/search"
    payload = {
        "collections": [_COLLECTION],
        "bbox": list(bbox),
        "datetime": date_range,
        "limit": limit,
        "sortby": [{"field": "datetime", "direction": "asc"}],
    }
    try:
        r = httpx.post(
            url,
            json=payload,
            headers={"Accept": "application/geo+json", "User-Agent": "mundi.ai/1.0"},
            timeout=60.0,
            verify=web_tls.context(),
        )
        r.raise_for_status()
        return r.json().get("features", [])
    except Exception as e:
        logger.warning("S1 RTC STAC search failed: %s", e)
        return None if none_when_away else []


def _read_window_raw(
    href: str,
    bounds: Tuple[float, float, float, float],
    max_pixels: int,
    env: Dict[str, str],
) -> Tuple[str, Any]:
    """In a raster worker: ("window", (array, transform, crs)), ("outside", None) or ("error", message)."""
    import rasterio
    from rasterio.warp import transform_bounds
    from rasterio.windows import from_bounds, Window

    try:
        with rasterio.Env(**env), rasterio.open(href) as src:
            proj_bounds = transform_bounds("EPSG:4326", src.crs, *bounds)
            win = from_bounds(*proj_bounds, transform=src.transform)
            # Clamp to raster extent
            win = win.intersection(Window(0, 0, src.width, src.height))
            if win.width <= 0 or win.height <= 0:
                return "outside", None

            out_h = min(int(win.height), max_pixels)
            out_w = min(int(win.width), max_pixels)
            arr = src.read(1, window=win, out_shape=(out_h, out_w)).astype(np.float32)
            return "window", (arr, src.window_transform(win), src.crs)
    except Exception as e:
        return "error", str(e)


def _read_band_window(
    href: str,
    bounds: Tuple[float, float, float, float],
    max_pixels: int = 512,
) -> Optional[Tuple[np.ndarray, Any, Any]]:
    """Read a COG band window covering the given WGS84 bounds, in a raster worker process.

    Returns (array, transform, crs) or None on failure.
    """
    try:
        kind, got = raster_process.run(_read_window_raw, planetary_store.signed(href), bounds, max_pixels, GDAL_HTTP_TIMEOUTS)
    except Exception as e:  # the worker died or never answered
        kind, got = "error", f"raster worker: {e!r}"
    if kind == "error":
        logger.warning("S1 RTC COG read failed for %s: %s", href[:80], got)
        return None
    return got


class Frame(NamedTuple):
    """Squares of the ground that pictures of different days are read on, so that one place is the same square in each."""
    crs: str
    transform: Any
    height: int
    width: int

    @property
    def side_m(self) -> float:
        return float(self.transform.a)


def _read_on_frame_raw(href: str, frame: Frame, env: Dict[str, Any]) -> np.ndarray:
    """In a raster worker: the radar light of each square of `frame`, the mean of what lies in it; nan where nothing was seen."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.transform import array_bounds
    from rasterio.warp import reproject, transform_bounds
    from rasterio.windows import Window, from_bounds

    light = np.full((frame.height, frame.width), np.nan, dtype="float32")
    with rasterio.Env(**env), rasterio.open(href) as src:
        edges = transform_bounds(frame.crs, src.crs, *array_bounds(frame.height, frame.width, frame.transform))
        asked = from_bounds(*edges, transform=src.transform)
        left, top = max(0, math.floor(asked.col_off)), max(0, math.floor(asked.row_off))
        right = min(src.width, math.ceil(asked.col_off + asked.width))
        bottom = min(src.height, math.ceil(asked.row_off + asked.height))
        if left >= right or top >= bottom:
            return light  # this picture lies beside the area
        window = Window.from_slices((top, bottom), (left, right))
        # read once, then laid on the frame: many small readings over the net were slow, and one that failed lost them all
        found = src.read(1, window=window).astype("float32")
        found[~(found > 0)] = np.nan
        reproject(found, light, src_transform=src.window_transform(window), src_crs=src.crs, src_nodata=np.nan, dst_nodata=np.nan,
                  dst_transform=frame.transform, dst_crs=frame.crs, resampling=Resampling.average)
    return light


class Pass(NamedTuple):
    """One pass of a satellite over a place: its day, its orbit (the side it looks from) and its pictures of the area."""
    day: date
    orbit: str
    hrefs: Tuple[str, ...]

    def vv_db(self, frame: Frame) -> np.ndarray:
        """The vertical channel in decibel on `frame`. A place on the edge of two pictures of the pass is read from both."""
        whole: Optional[np.ndarray] = None
        for href in self.hrefs:
            part = None
            for _ in range(2):  # the archive drops a reading now and then
                try:
                    part = raster_process.run(_read_on_frame_raw, planetary_store.signed(href), frame, GDAL_HTTP_TIMEOUTS)
                    break
                except Exception as error:  # noqa: BLE001 - its part of the area then counts as not seen
                    logger.warning("S1 RTC picture could not be read: %r", error)
            if part is None:
                continue
            whole = part if whole is None else np.where(np.isfinite(whole), whole, part)
        if whole is None:
            return np.full((frame.height, frame.width), np.nan, dtype="float32")
        return 10.0 * np.log10(whole)


def passes(bbox: Tuple[float, float, float, float], first: date, last: date) -> Optional[List[Pass]]:
    """Every pass over the area from `first` to `last`; None when the archive did not answer."""
    items = _search_items(bbox, f"{first}/{last}", limit=100, none_when_away=True)
    if items is None:
        return None
    found: Dict[Tuple[date, str], List[str]] = {}
    for item in items:
        about, picture = item.get("properties", {}), item.get("assets", {}).get("vv")
        if picture and about.get("datetime"):
            orbit = f"{about.get('sat:orbit_state')} {about.get('sat:relative_orbit')}"
            found.setdefault((date.fromisoformat(about["datetime"][:10]), orbit), []).append(picture["href"])
    return [Pass(day, orbit, tuple(sorted(hrefs))) for (day, orbit), hrefs in sorted(found.items())]


class Sentinel1Service:
    """Sentinel-1 RTC gamma-naught access via Planetary Computer STAC."""

    def get_time_series(
        self,
        bbox: Tuple[float, float, float, float],
        date_range: str,
        limit: int = 20,
    ) -> Dict[str, Any]:
        """Fetch VV+VH time series statistics for bbox.

        Uses a single STAC search and reads both bands from each item
        to ensure VV/VH lists are always aligned.
        """
        items = _search_items(bbox, date_range, limit=limit)
        if not items:
            return {"status": "no_data", "dates": []}

        dates: List[str] = []
        vv_means: List[float] = []
        vv_stds: List[float] = []
        vh_means: List[float] = []
        vh_stds: List[float] = []

        usable = [item for item in items if "vv" in item.get("assets", {}) and "vh" in item.get("assets", {})]
        with ThreadPoolExecutor(max_workers=_PARALLEL_READS) as pool:
            reads = [
                (pool.submit(_read_band_window, item["assets"]["vv"]["href"], bbox),
                 pool.submit(_read_band_window, item["assets"]["vh"]["href"], bbox))
                for item in usable
            ]

        for item, (vv_read, vh_read) in zip(usable, reads):
            vv_result = vv_read.result()
            vh_result = vh_read.result()
            if vv_result is None or vh_result is None:
                continue

            vv_arr, _, _ = vv_result
            vh_arr, _, _ = vh_result

            # Replace nodata and convert to dB
            vv_arr[vv_arr <= 0] = np.nan
            vv_arr = 10.0 * np.log10(vv_arr)
            vh_arr[vh_arr <= 0] = np.nan
            vh_arr = 10.0 * np.log10(vh_arr)

            dt = item.get("properties", {}).get("datetime", "")
            dates.append(dt)
            vv_means.append(float(np.nanmean(vv_arr)))
            vv_stds.append(float(np.nanstd(vv_arr)))
            vh_means.append(float(np.nanmean(vh_arr)))
            vh_stds.append(float(np.nanstd(vh_arr)))

        if not dates:
            return {"status": "no_data", "dates": []}

        return {
            "status": "success",
            "dates": dates,
            "vv_means": vv_means,
            "vv_stds": vv_stds,
            "vh_means": vh_means,
            "vh_stds": vh_stds,
            "scene_count": len(dates),
        }


_singleton: Optional[Sentinel1Service] = None


def get_sentinel1_service() -> Sentinel1Service:
    """Return the shared Sentinel1Service instance."""
    global _singleton
    if _singleton is None:
        _singleton = Sentinel1Service()
    return _singleton

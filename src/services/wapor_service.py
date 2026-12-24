# Copyright (C) 2025 Ingabe Ltd.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.

"""FAO WaPOR v3 evapotranspiration and water productivity service.

Queries Cloud-Optimized GeoTIFFs from FAO WaPOR v3 stored on Google Cloud Storage.
Data: 100m resolution, dekadal (10-day) updates for Africa.

Layers:
- L2-AETI-D: Actual evapotranspiration + interception (mm/day), dekadal, 100m
- L2-NPP-D: Net primary productivity (gC/m²/day), dekadal, 100m
- L2-T-D: Transpiration (mm/day), dekadal, 100m
- L2-RSM-D: Relative soil moisture (%), dekadal, 100m
"""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any

import httpx
import numpy as np
import rasterio
from cachetools import LRUCache, TTLCache

from src.services import disk_memo, raster_process
from src.services.gdal_http import GDAL_HTTP_TIMEOUTS

logger = logging.getLogger(__name__)

GCS_BASE = "https://storage.googleapis.com/fao-gismgr-wapor-3-data/DATA/WAPOR-3/MAPSET"
CATALOG_BASE = "https://data.apps.fao.org/gismgr/api/v2/catalog/workspaces/WAPOR-3/mapsets"

# Layer definitions: code -> (scale, offset, unit, description)
LAYERS = {
    "L2-AETI-D": (0.1, 0.0, "mm/day", "Actual evapotranspiration + interception"),
    "L2-NPP-D": (0.001, 0.0, "gC/m²/day", "Net primary productivity"),
    "L2-T-D": (0.1, 0.0, "mm/day", "Transpiration"),
    "L2-RSM-D": (0.001, 0.0, "%", "Relative soil moisture"),
}

NODATA = -9999


def _date_to_dekad(d: date) -> str:
    """Convert a date to WaPOR dekad string: YYYY-MM-D1/D2/D3."""
    if d.day <= 10:
        return f"{d.year}-{d.month:02d}-D1"
    elif d.day <= 20:
        return f"{d.year}-{d.month:02d}-D2"
    else:
        return f"{d.year}-{d.month:02d}-D3"


def _dekad_dates(date_from: date, date_to: date) -> list[str]:
    """Generate list of dekad codes between two dates."""
    dekads = []
    current = date_from
    seen = set()
    while current <= date_to:
        dk = _date_to_dekad(current)
        if dk not in seen:
            dekads.append(dk)
            seen.add(dk)
        current += timedelta(days=10)
    # Make sure the last dekad is included
    dk = _date_to_dekad(date_to)
    if dk not in seen:
        dekads.append(dk)
    return dekads


def dekad_of(day: date) -> str:
    """The ten-day period `day` falls in, in FAO's code (YYYY-MM-D1, D2 or D3)."""
    return _date_to_dekad(day)


def dekad_days(dekad: str) -> tuple[date, date]:
    """The first and last day of a ten-day period; the third one runs to the month's end."""
    year, month, part = int(dekad[:4]), int(dekad[5:7]), int(dekad[-1])
    if part < 3:
        return date(year, month, 10 * part - 9), date(year, month, 10 * part)
    next_month = date(year + (month == 12), month % 12 + 1, 1)
    return date(year, month, 21), next_month - timedelta(days=1)


def dekad_before(dekad: str) -> str:
    """The ten-day period just before `dekad`."""
    return _date_to_dekad(dekad_days(dekad)[0] - timedelta(days=1))


def raster_url(layer_code: str, dekad: str) -> str:
    """Build GCS URL for a WaPOR raster."""
    return f"{GCS_BASE}/{layer_code}/WAPOR-3.{layer_code}.{dekad}.tif"


# Without the first two, GDAL lists the bucket directory (thousands of files)
# on every open: ~11 s per point read instead of ~6 s (measured 2026-10-04).
GDAL_COG_ENV = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
    **GDAL_HTTP_TIMEOUTS,
}


# Published dekads do not change, so a point read is kept for good: in memory and
# on disk (disk_memo), so a restart does not lose it (a report asks for the same
# cell and dekads again, and every read takes ~6-10 s). A dekad not published
# yet (404) is asked for again after a while; other failures are not kept.
_points: LRUCache = LRUCache(maxsize=8192)  # (url, lat, lon) -> raw value, None for NODATA
_unpublished: TTLCache = TTLCache(maxsize=1024, ttl=3 * 3600)  # url -> True
# A first estimate (see SETTLED_AFTER_DAYS) is kept for a day only, in memory only: FAO replaces it.
_first_estimates: TTLCache = TTLCache(maxsize=8192, ttl=24 * 3600)  # (url, lat, lon) -> raw value, None for NODATA
_cache_lock = threading.Lock()
_MEMO = "wapor_point"  # disk_memo namespace
# Reads stay 6 at a time rather than all 12 dekads at once; each runs in a raster worker process
# (raster_process: rasterio holds the GIL during part of a remote read).
_READ_WORKERS = 6


def _read_point_raw(url: str, lat: float, lon: float, env: dict[str, str]) -> tuple[str, int | str]:
    """In a raster worker: ("value", the stored pixel value) or ("error", what went wrong)."""
    try:
        with rasterio.Env(**env), rasterio.open(url) as ds:
            row, col = ds.index(lon, lat)
            data = ds.read(1, window=rasterio.windows.Window(col, row, 1, 1))
            return "value", int(data[0, 0])
    except Exception as e:
        return "error", str(e)


def _read_point(url: str, lat: float, lon: float, scale: float, offset: float) -> float | None:
    """Read a single pixel value from a COG at given coordinates."""
    key = (url, lat, lon)
    memo_key = f"{url}|{lat!r}|{lon!r}"
    with _cache_lock:
        if url in _unpublished:
            return None
        known, raw = _remembered(key)
    if not known:
        known, raw = disk_memo.get(_MEMO, memo_key)
        if known:
            with _cache_lock:
                _points[key] = raw
    if not known:
        try:
            kind, got = raster_process.run(_read_point_raw, url, lat, lon, GDAL_COG_ENV)
        except Exception as e:  # the worker died or never answered
            kind, got = "error", f"raster worker: {e!r}"
        if kind == "error":
            logger.warning("WaPOR read failed for %s: %s", url, got)
            if "HTTP response code: 404" in str(got):
                with _cache_lock:
                    _unpublished[url] = True
            return None
        raw = None if got == NODATA else got
        _remember(key, raw)
    return None if raw is None else raw * scale + offset


# FAO puts a first version of each file up 2-6 days after its ten days end and replaces it 66-70 days later
# (2026 bucket listing, read 2026-11-23); the first versions step about three times more from one period to
# the next. A reading is kept on disk for good only once its period ended this long ago; before that it is
# kept in memory, so a restart reads the file again and picks up FAO's replacement.
SETTLED_AFTER_DAYS = 80
_SERIES_THREADS = 8


def _settled(url: str, today: date) -> bool:
    """Whether the ten-day file at `url` is old enough to be FAO's replaced, final version."""
    return (today - dekad_days(url.rsplit(".", 2)[-2])[1]).days >= SETTLED_AFTER_DAYS


def _remembered(key: tuple[str, float, float]) -> tuple[bool, int | None]:
    """(True, raw value) when this reading is in memory; call with _cache_lock held."""
    for kept in (_points, _first_estimates):
        if key in kept:
            return True, kept[key]
    return False, None


def _remember(key: tuple[str, float, float], raw: int | None) -> None:
    """Keep a reading: for good (memory and disk) once its file is settled, for a day in memory before that."""
    settled = _settled(key[0], date.today())
    with _cache_lock:
        (_points if settled else _first_estimates)[key] = raw
    if settled:
        disk_memo.put(_MEMO, f"{key[0]}|{key[1]!r}|{key[2]!r}", raw)


def _read_points_raw(urls: list[str], lat: float, lon: float, env: dict[str, str]) -> list[tuple[str, int | str]]:
    """In a raster worker: _read_point_raw for several files side by side (threads wait on the network)."""
    with ThreadPoolExecutor(max_workers=min(len(urls), _SERIES_THREADS)) as pool:
        return list(pool.map(lambda url: _read_point_raw(url, lat, lon, env), urls))


def point_series(layer_code: str, dekads: list[str], lat: float, lon: float) -> dict[str, float | None]:
    """The layer's value at one place for each ten-day period, in the layer's own unit (LAYERS); None where
    the file is not published, holds no value there, or could not be read.

    Readings already kept are not read again; the others are read together in one raster worker, so a year
    of periods costs about as long as its slowest few files instead of one file after another.
    """
    scale, offset, _, _ = LAYERS[layer_code]
    raw: dict[str, int | None] = {}
    to_read: list[tuple[str, str]] = []
    for dk in dekads:
        url = raster_url(layer_code, dk)
        key = (url, lat, lon)
        with _cache_lock:
            if url in _unpublished:
                raw[dk] = None
                continue
            known, value = _remembered(key)
        if not known:
            known, value = disk_memo.get(_MEMO, f"{url}|{lat!r}|{lon!r}")
        if known:
            raw[dk] = value
        else:
            to_read.append((dk, url))
    if to_read:
        try:
            answers = raster_process.run(_read_points_raw, [url for _, url in to_read], lat, lon, GDAL_COG_ENV)
        except Exception as e:  # the worker died or never answered
            answers = [("error", f"raster worker: {e!r}")] * len(to_read)
        for (dk, url), (kind, got) in zip(to_read, answers):
            if kind == "error":
                logger.warning("WaPOR read failed for %s: %s", url, got)
                if "HTTP response code: 404" in str(got):
                    with _cache_lock:
                        _unpublished[url] = True
                raw[dk] = None
                continue
            value = None if got == NODATA else int(got)
            _remember((url, lat, lon), value)
            raw[dk] = value
    return {dk: (None if (value := raw[dk]) is None else value * scale + offset) for dk in dekads}


_DEKADS_AT_ONCE = 12  # about four months: more would keep the asker waiting


def _at_most(dekads: list[str]) -> tuple[list[str], dict[str, str]]:
    """The newest dekads of a range, and what to say when it held more: an answer about a year from four months of it, with
    nothing said, was given to Sage until 2026-12-24."""
    if len(dekads) <= _DEKADS_AT_ONCE:
        return dekads, {}
    kept = dekads[-_DEKADS_AT_ONCE:]
    return kept, {"not_read": f"Only the newest {_DEKADS_AT_ONCE} ten-day periods of this range were read, from {dekad_days(kept[0])[0].isoformat()}. "
                              "Say so, or ask again with an earlier end date for the time before."}


def query_et(
    lat: float,
    lon: float,
    date_from: date | None = None,
    date_to: date | None = None,
    include_components: bool = False,
) -> dict[str, Any]:
    """Query evapotranspiration time series for a point.

    Args:
        lat: Latitude (WGS84).
        lon: Longitude (WGS84).
        date_from: Start date (default: 3 dekads ago).
        date_to: End date (default: latest available).
        include_components: If True, also fetch transpiration and NPP.

    Returns:
        Dict with status, time series, and metadata.
    """
    if date_to is None:
        date_to = date.today() - timedelta(days=5)  # latest likely available
    if date_from is None:
        date_from = date_to - timedelta(days=30)  # ~3 dekads

    dekads = _dekad_dates(date_from, date_to)
    if not dekads:
        return {"status": "error", "error": "No dekads in date range"}

    dekads, cut = _at_most(dekads)

    # Layers to query
    layers_to_query = ["L2-AETI-D"]
    if include_components:
        layers_to_query.extend(["L2-T-D", "L2-NPP-D"])

    # Build all (layer, dekad) pairs for parallel fetch
    tasks = []
    for layer_code in layers_to_query:
        scale, offset, unit, desc = LAYERS[layer_code]
        for dk in dekads:
            url = raster_url(layer_code, dk)
            tasks.append((layer_code, dk, url, scale, offset, unit))

    # Parallel COG reads (each is a single HTTP range request, fast)
    results: dict[str, dict[str, float | None]] = {lc: {} for lc in layers_to_query}
    with ThreadPoolExecutor(max_workers=_READ_WORKERS) as executor:
        futures = {}
        for layer_code, dk, url, scale, offset, unit in tasks:
            f = executor.submit(_read_point, url, lat, lon, scale, offset)
            futures[f] = (layer_code, dk)
        for f in futures:
            layer_code, dk = futures[f]
            results[layer_code][dk] = f.result()

    # Build time series
    time_series = []
    for dk in dekads:
        entry: dict[str, Any] = {"dekad": dk}
        et_val = results["L2-AETI-D"].get(dk)
        if et_val is not None:
            entry["et_mm_per_day"] = round(et_val, 2)
        else:
            entry["et_mm_per_day"] = None
        if include_components:
            t_val = results.get("L2-T-D", {}).get(dk)
            entry["transpiration_mm_per_day"] = round(t_val, 2) if t_val is not None else None
            npp_val = results.get("L2-NPP-D", {}).get(dk)
            entry["npp_gC_per_m2_per_day"] = round(npp_val, 4) if npp_val is not None else None
        time_series.append(entry)

    # Summary stats for ET
    et_values = [e["et_mm_per_day"] for e in time_series if e["et_mm_per_day"] is not None]
    summary = {}
    if et_values:
        arr = np.array(et_values)
        summary = {
            "mean_et_mm_per_day": round(float(arr.mean()), 2),
            "min_et_mm_per_day": round(float(arr.min()), 2),
            "max_et_mm_per_day": round(float(arr.max()), 2),
            "total_dekads": len(et_values),
        }

    return {
        "status": "success",
        "coordinates": {"lat": lat, "lon": lon},
        "date_range": f"{date_from.isoformat()} to {date_to.isoformat()}",
        **cut,
        "resolution": "100m (dekadal, 10-day intervals)",
        "source": "FAO WaPOR v3 (100m dekadal)",
        "time_series": time_series,
        "summary": summary,
    }


def query_soil_moisture(
    lat: float,
    lon: float,
    date_from: date | None = None,
    date_to: date | None = None,
) -> dict[str, Any]:
    """Query WaPOR relative soil moisture for a point.

    Args:
        lat: Latitude.
        lon: Longitude.
        date_from: Start date.
        date_to: End date.

    Returns:
        Dict with soil moisture time series.
    """
    if date_to is None:
        date_to = date.today() - timedelta(days=5)
    if date_from is None:
        date_from = date_to - timedelta(days=30)

    dekads = _dekad_dates(date_from, date_to)
    dekads, cut = _at_most(dekads)

    scale, offset, unit, desc = LAYERS["L2-RSM-D"]

    with ThreadPoolExecutor(max_workers=_READ_WORKERS) as executor:
        futures = {}
        for dk in dekads:
            url = raster_url("L2-RSM-D", dk)
            f = executor.submit(_read_point, url, lat, lon, scale, offset)
            futures[f] = dk

        rsm_data = {}
        for f in futures:
            rsm_data[futures[f]] = f.result()

    time_series = []
    for dk in dekads:
        val = rsm_data.get(dk)
        time_series.append({
            "dekad": dk,
            "relative_soil_moisture_pct": round(val * 100, 1) if val is not None else None,
        })

    values = [e["relative_soil_moisture_pct"] for e in time_series if e["relative_soil_moisture_pct"] is not None]
    summary = {}
    if values:
        arr = np.array(values)
        summary = {
            "mean_rsm_pct": round(float(arr.mean()), 1),
            "min_rsm_pct": round(float(arr.min()), 1),
            "max_rsm_pct": round(float(arr.max()), 1),
        }

    return {
        "status": "success",
        "coordinates": {"lat": lat, "lon": lon},
        "date_range": f"{date_from.isoformat()} to {date_to.isoformat()}",
        **cut,
        "resolution": "100m (dekadal)",
        "source": "FAO WaPOR v3 (100m dekadal)",
        "time_series": time_series,
        "summary": summary,
    }


def get_latest_available_dekad() -> str | None:
    """Check the WaPOR catalog for the most recent AETI dekad."""
    try:
        resp = httpx.get(
            f"{CATALOG_BASE}/L2-AETI-D/stats",
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        last = data.get("response", {}).get("rasters", {}).get("lastIngested", {})
        code = last.get("code", "")
        # Extract dekad from code like "WAPOR-3.L2-AETI-D.2026-03-D3"
        parts = code.split(".")
        if len(parts) >= 3:
            return parts[2]
        return None
    except Exception as e:
        logger.warning("Failed to check WaPOR latest dekad: %s", e)
        return None

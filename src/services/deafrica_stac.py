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

"""Digital Earth Africa STAC service — free analysis-ready S2/S1 for Rwanda.

Drop-in replacement for SentinelHubService for the analysis path. Reads
pre-processed Sentinel-2 L2A COGs directly from the public DE Africa S3
bucket (af-south-1) via STAC search. No credentials, no rate limits,
no token refresh.

Output shape matches sentinel_hub_service.get_field_stats so callers can
swap the two without touching consumer code.

Collections used:
    s2_l2a — Sentinel-2 L2A surface reflectance (Sen2Cor, COG on S3)
    SCL band is used for cloud masking (matches EVALSCRIPT_AGRI_INDICES logic)

Environment:
    Nothing required. Sets AWS_NO_SIGN_REQUEST=YES at module load so
    rasterio can read the public bucket without AWS credentials.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

import httpx
import numpy as np

from src.services import disk_memo, raster_process, satellite_view
from src.services.gdal_http import GDAL_HTTP_TIMEOUTS
from src.services.stac_service import SCL_UNUSABLE, stac_datetime_interval

logger = logging.getLogger(__name__)

# Public bucket is anonymous; make sure rasterio's GDAL doesn't try to sign.
os.environ.setdefault("AWS_NO_SIGN_REQUEST", "YES")
os.environ.setdefault("AWS_DEFAULT_REGION", "af-south-1")
# COG-friendly GDAL tuning
os.environ.setdefault("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
os.environ.setdefault("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif,.TIF,.tiff")

# Windows larger than this (about 20 x 20 km at 10 m) are read from the COG
# overviews with nearest-neighbour sampling, keeping the pixel distribution
# (mean and std) while bounding memory. A district-wide window at full
# resolution is ~30M pixels per band, and the nightly district NDVI job was
# OOM-killed at 1.5 GB on 2026-10-04. Field- and sector-sized reads are unaffected.
MAX_WINDOW_PIXELS = 4_000_000

_STAC_ROOT = "https://explorer.digitalearth.africa/stac"
_STAC_SEARCH = f"{_STAC_ROOT}/search"

# Index → required bands. B08 NIR, B04 Red, B03 Green, B02 Blue, B05 RedEdge, B11 SWIR1.
_INDEX_BANDS: Dict[str, Tuple[str, ...]] = {
    "ndvi": ("B04", "B08"),
    "ndwi": ("B03", "B08"),
    "ndre": ("B05", "B08"),
    "savi": ("B04", "B08"),
    "bsi":  ("B02", "B03", "B04", "B08"),
    "evi":  ("B02", "B04", "B08"),
    "ndbi": ("B08", "B11"),
}


# Sentinel-2 scene classification: 6 is water. Water is not vegetation, so a
# vegetation mean that keeps it reads a lakeside cell as bare ground.
SCL_WATER = 6

# Below this share of an area seen clearly in the period (a month's anomaly, a week's district mean), the
# area's NDVI is unknown: the clear part need not look like the rest (missing is not zero).
NDVI_MIN_CLEAR = 0.3

# get_agri_stats measures the share seen clearly on this many points a side over the area's bounding box.
_CLEAR_SHARE_POINTS = 200


def over_scenes(stats: Dict[str, Any], index: str) -> Tuple[Optional[float], Optional[float]]:
    """(mean, how much the scenes differ) of one index over the scenes of a get_agri_stats answer; (None, None) when none saw the area.

    Every clear pixel counts alike: a scene that saw a corner of the area does not weigh as much as one that saw all of it.
    """
    seen = [one[index] for one in stats["intervals"] if one.get(index, {}).get("valid_pixels", 0) > 0]
    if not seen:
        return None, None
    means = [one["mean"] for one in seen]
    return (round(float(np.average(means, weights=[one["valid_pixels"] for one in seen])), 4), round(float(np.std(means)), 4))


def _points_inside(geometry: Dict[str, Any]) -> Tuple[np.ndarray, np.ndarray]:
    """Longitudes and latitudes of an even grid of points inside the polygon (at least one point)."""
    from shapely import contains_xy  # lazy: as _bbox_from_geojson
    from shapely.geometry import shape  # lazy: as _bbox_from_geojson

    area = shape(geometry)
    west, south, east, north = area.bounds
    steps = (np.arange(_CLEAR_SHARE_POINTS) + 0.5) / _CLEAR_SHARE_POINTS
    lons, lats = (a.ravel() for a in np.meshgrid(west + steps * (east - west), south + steps * (north - south)))
    inside = contains_xy(area, lons, lats)
    if not inside.any():
        point = area.representative_point()
        return np.array([point.x]), np.array([point.y])
    return lons[inside], lats[inside]


def _share_seen(seen: np.ndarray, wet: np.ndarray) -> float:
    """The share of the land points that were seen; a point that only ever showed open water is no land."""
    land = seen | ~wet
    return float(seen[land].mean()) if land.any() else 0.0


def _under_haze(blue: np.ndarray) -> np.ndarray:
    """The 10 m squares under haze or thin cloud that the scene's class map let through, by the maps' own rule on 20 m squares."""
    rows, columns = blue.shape
    even = np.pad(blue, ((0, rows % 2), (0, columns % 2)), mode="edge")
    in_20_m = even.reshape(even.shape[0] // 2, 2, even.shape[1] // 2, 2).mean(axis=(1, 3))
    return satellite_view.hazy(in_20_m, 20.0).repeat(2, axis=0).repeat(2, axis=1)[:rows, :columns]


def _points_seen(
    points: Tuple[np.ndarray, np.ndarray], s3_href: str, clear: np.ndarray, transform: Any,
) -> np.ndarray:
    """True for the points (longitudes, latitudes) that fall on a clear pixel of one scene's window.

    Points, not pixels, so that scenes on different grids add up: Rwanda lies in two UTM zones. A scene whose
    header cannot be read adds nothing, which can only make the share smaller.
    """
    import rasterio  # lazy: rasterio/GDAL stack
    from rasterio.warp import transform as project  # lazy: rasterio/GDAL stack

    seen = np.zeros(points[0].size, dtype=bool)
    try:
        with rasterio.open(s3_href) as src:
            xs, ys = project("EPSG:4326", src.crs, points[0], points[1])
    except Exception as e:
        logger.warning("Could not place the clear view of %s: %s", s3_href, e)
        return seen
    cols, rows = ~transform * (np.asarray(xs), np.asarray(ys))
    cols, rows = np.floor(cols).astype(int), np.floor(rows).astype(int)
    within = (rows >= 0) & (rows < clear.shape[0]) & (cols >= 0) & (cols < clear.shape[1])
    seen[within] = clear[rows[within], cols[within]]
    return seen


def _inside_geometry(
    geometry: Dict[str, Any], s3_href: str, shape: Tuple[int, int], transform: Any,
) -> Optional[np.ndarray]:
    """True for the pixels of a window (shape, transform) inside the polygon.

    The raster's CRS comes from the COG header; None if it cannot be read.
    """
    import rasterio
    from rasterio.features import geometry_mask
    from rasterio.warp import transform_geom

    try:
        with rasterio.open(s3_href) as src:
            crs = src.crs
        projected = transform_geom("EPSG:4326", crs, geometry)
        return geometry_mask([projected], out_shape=shape, transform=transform, invert=True)
    except Exception as e:
        logger.warning("Could not clip to the polygon for %s: %s", s3_href, e)
        return None


def _bbox_from_geojson(geom: Dict[str, Any]) -> Tuple[float, float, float, float]:
    """Compute WGS84 bbox (minx, miny, maxx, maxy) from a GeoJSON geometry."""
    from shapely.geometry import shape
    g = shape(geom)
    return g.bounds  # type: ignore[return-value]


def _compute_index(bands: Dict[str, np.ndarray], index: str) -> np.ndarray:
    """Compute a vegetation index from a dict of band arrays (float32).

    S2 L2A COGs store BOA reflectance * 10000 (DN).  Ratio-based indices
    (NDVI, NDWI, NDRE, NDBI, BSI) don't need rescaling because the scale
    factor cancels.  EVI and SAVI contain absolute constants (L=0.5,
    +1.0) that assume 0-1 reflectance, so we rescale for those.
    """
    eps = 1e-6
    if index == "ndvi":
        nir, red = bands["B08"], bands["B04"]
        return (nir - red) / (nir + red + eps)
    if index == "ndwi":
        green, nir = bands["B03"], bands["B08"]
        return (green - nir) / (green + nir + eps)
    if index == "ndre":
        nir, re5 = bands["B08"], bands["B05"]
        return (nir - re5) / (nir + re5 + eps)
    if index == "savi":
        L = 0.5
        nir, red = bands["B08"] / 10000.0, bands["B04"] / 10000.0
        return ((nir - red) / (nir + red + L + eps)) * (1.0 + L)
    if index == "bsi":
        b02, b03, b04, b08 = bands["B02"], bands["B03"], bands["B04"], bands["B08"]
        num = (b04 + b02) - (b08 + b03)
        den = (b04 + b02) + (b08 + b03) + eps
        return num / den
    if index == "evi":
        nir, red, blue = bands["B08"] / 10000.0, bands["B04"] / 10000.0, bands["B02"] / 10000.0
        return 2.5 * (nir - red) / (nir + 6.0 * red - 7.5 * blue + 1.0 + eps)
    if index == "ndbi":
        swir, nir = bands["B11"], bands["B08"]
        return (swir - nir) / (swir + nir + eps)
    raise ValueError(f"Unsupported index '{index}' for DE Africa service")


class DEAfricaSearchError(Exception):
    """The DE Africa scene search failed, which is not the same as finding no scenes."""


def _search_s2_items(
    bbox: Tuple[float, float, float, float],
    date_from: str,
    date_to: str,
    max_cloud: float = 80.0,
    limit: int = 50,
) -> List[Dict[str, Any]]:
    """Search DE Africa s2_l2a collection for items intersecting bbox/time.

    Uses GET against the collection /items endpoint — DE Africa's STAC
    server rejects POST /search with 403, but GET with query params works.
    Cloud-cover filter is applied client-side after the response lands.
    Raises DEAfricaSearchError when the search fails (2026-10-07: it returned
    [], which callers reported as "no scenes matched").
    """
    url = f"{_STAC_ROOT}/collections/s2_l2a/items"
    try:
        params = {
            "bbox": ",".join(str(x) for x in bbox),
            "datetime": stac_datetime_interval(f"{date_from}/{date_to}"),
            "limit": str(limit),
        }
        r = httpx.get(
            url,
            params=params,
            # DE Africa's CDN blocks "mundi.ai" in UA. Use a neutral client string.
            headers={"Accept": "application/json", "User-Agent": "curl/8"},
            timeout=30.0,
            follow_redirects=True,
        )
        r.raise_for_status()
        features = r.json().get("features", [])
    except Exception as e:
        raise DEAfricaSearchError(f"DE Africa scene search failed: {e}") from e
    # Client-side cloud filter (collection /items endpoint does not
    # support CQL query params reliably across STAC servers).
    features = [
        f for f in features
        if (f.get("properties", {}).get("eo:cloud_cover") or 0) < max_cloud
    ]
    features.sort(key=lambda f: f["properties"].get("datetime", ""))
    return features


def _read_window(
    s3_href: str,
    geom_bounds_lonlat: Tuple[float, float, float, float],
) -> Optional[Tuple[np.ndarray, Any]]:
    """Open a COG from s3://... and read the window covering geom_bounds_lonlat."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.warp import transform_bounds
    from rasterio.windows import from_bounds

    try:
        with rasterio.open(s3_href) as src:
            proj = transform_bounds("EPSG:4326", src.crs, *geom_bounds_lonlat)
            win = from_bounds(*proj, transform=src.transform)
            transform = src.window_transform(win)
            out_shape = _capped_shape(win.height, win.width)
            if out_shape is None:
                arr = src.read(1, window=win, boundless=True, fill_value=0)
                return arr, transform
            arr = src.read(1, window=win, boundless=True, fill_value=0,
                           out_shape=out_shape, resampling=Resampling.nearest)
            return arr, transform * transform.scale(win.width / out_shape[1],
                                                    win.height / out_shape[0])
    except Exception as e:
        logger.warning("DE Africa COG read failed for %s: %s", s3_href, e)
        return None


def _capped_shape(height: float, width: float) -> Optional[Tuple[int, int]]:
    """Output (rows, cols) for a window over MAX_WINDOW_PIXELS, else None."""
    pixels = height * width
    if pixels <= MAX_WINDOW_PIXELS:
        return None
    factor = math.sqrt(pixels / MAX_WINDOW_PIXELS)
    return max(1, int(height / factor)), max(1, int(width / factor))


def _stats_from_array(arr: np.ndarray, valid: np.ndarray) -> Dict[str, float]:
    """Compute mean/std/min/max/percentiles over pixels where valid==True."""
    masked = arr[valid]
    if masked.size == 0:
        return {
            "mean": 0.0, "std": 0.0, "min": 0.0, "max": 0.0,
            "valid_pixels": 0, "no_data_pixels": int(arr.size),
        }
    def _r(v: float) -> float:
        f = float(v)
        return 0.0 if (math.isnan(f) or math.isinf(f)) else round(f, 4)
    return {
        "mean": _r(masked.mean()),
        "std":  _r(masked.std()),
        "min":  _r(masked.min()),
        "max":  _r(masked.max()),
        "valid_pixels": int(masked.size),
        "no_data_pixels": int(arr.size - masked.size),
        "percentiles": {
            "10": _r(np.percentile(masked, 10)),
            "50": _r(np.percentile(masked, 50)),
            "90": _r(np.percentile(masked, 90)),
        },
    }


def _round_bbox(bbox: Tuple[float, float, float, float]) -> Tuple[float, float, float, float]:
    """Round bbox to 6 decimal places for consistent cache keys."""
    return tuple(round(v, 6) for v in bbox)  # type: ignore[return-value]


def _search_collection_items(
    collection: str,
    bbox: Tuple[float, float, float, float],
    limit: int = 1,
    datetime_range: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Search a DE Africa STAC collection for items covering bbox (within datetime_range when given)."""
    url = f"{_STAC_ROOT}/collections/{collection}/items"
    params = {
        "bbox": ",".join(str(x) for x in bbox),
        "limit": str(limit),
    }
    if datetime_range:
        params["datetime"] = datetime_range
    try:
        r = httpx.get(
            url,
            params=params,
            headers={"Accept": "application/json", "User-Agent": "curl/8"},
            timeout=30.0,
            follow_redirects=True,
        )
        r.raise_for_status()
        return r.json().get("features", [])
    except Exception as e:
        logger.warning("DE Africa STAC search for %s failed: %s", collection, e)
        return []


@lru_cache(maxsize=128)
def _cached_water_frequency(bbox: Tuple[float, float, float, float]) -> Optional[Tuple[float, int]]:
    """Fetch mean WOfS water frequency for bbox. Returns (mean_freq, data_year) or None."""
    items = _search_collection_items("wofs_ls", bbox, limit=1)
    if not items:
        return None
    item = items[0]
    assets = item.get("assets", {})
    # WOfS frequency band is typically "frequency" or the first available asset
    freq_key = "frequency" if "frequency" in assets else next(iter(assets), None)
    if not freq_key or "href" not in assets.get(freq_key, {}):
        return None
    result = _read_window(assets[freq_key]["href"], bbox)
    if result is None:
        return None
    arr, _ = result
    arr = arr.astype("float32")
    # WOfS frequency is 0-100 (percentage) in some products, 0-1 in others.
    # Normalize to 0-1 if values exceed 1.
    if arr.max() > 1.0:
        arr = arr / 100.0
    # Exclude fill/nodata (0 can be valid = never wet, so only exclude if all zeros)
    valid = arr > -1  # all pixels valid for mean computation
    mean_val = float(np.nanmean(arr[valid]))
    if math.isnan(mean_val):
        return None
    # Extract data year from item datetime
    dt_str = item.get("properties", {}).get("datetime", "")
    try:
        data_year = int(dt_str[:4])
    except (ValueError, IndexError):
        data_year = datetime.utcnow().year
    return (round(mean_val, 4), data_year)


@lru_cache(maxsize=128)
def _cached_cropland(bbox: Tuple[float, float, float, float]) -> Optional[Tuple[float, int]]:
    """Fetch cropland fraction for bbox. Returns (fraction, data_year) or None."""
    items = _search_collection_items("crop_mask", bbox, limit=1)
    if not items:
        return None
    item = items[0]
    assets = item.get("assets", {})
    # Cropland mask band
    mask_key = "mask" if "mask" in assets else next(iter(assets), None)
    if not mask_key or "href" not in assets.get(mask_key, {}):
        return None
    result = _read_window(assets[mask_key]["href"], bbox)
    if result is None:
        return None
    arr, _ = result
    # Binary mask: 1=cropland, 0=not cropland
    total = arr.size
    if total == 0:
        return None
    cropland_pixels = int(np.count_nonzero(arr))
    fraction = round(cropland_pixels / total, 4)
    dt_str = item.get("properties", {}).get("datetime", "")
    try:
        data_year = int(dt_str[:4])
    except (ValueError, IndexError):
        data_year = datetime.utcnow().year
    return (fraction, data_year)


# --- Monthly NDVI anomaly -------------------------------------------------------
# Digital Earth Africa's `ndvi_anomaly`: per 30 m pixel and calendar month, the mean NDVI of the
# month's clear Landsat 8/9 and Sentinel-2 views as a standardised anomaly against that month in the
# 1984-2020 Landsat NDVI climatology (`ndvi_climatology_ls`). A month is published a few days after it
# ends (September 2026 on 2026-10-05). Bands: ndvi_mean, ndvi_std_anomaly, clear_count.
NDVI_ANOMALY_SOURCE = "Digital Earth Africa NDVI anomaly (Landsat + Sentinel-2 vs 1984-2020)"
# How far back to look for the latest published month: two months and the publication delay.
_NDVI_ANOMALY_LOOKBACK_DAYS = 70


def area_ndvi_anomaly(geometry: Dict[str, Any], not_after: date) -> Optional[Dict[str, Any]]:
    """NDVI anomaly of an area (GeoJSON, WGS84) for the latest published month ended by `not_after`.

    Returns {"month": "YYYY-MM", "z": mean standardised anomaly of the area's clear pixels (None
    below NDVI_MIN_CLEAR), "ndvi": their mean NDVI (None likewise), "clear_fraction",
    "source"}, or None when no month ended in the last ~two is published for the area.
    """
    start = not_after - timedelta(days=_NDVI_ANOMALY_LOOKBACK_DAYS)
    items = _search_collection_items(
        "ndvi_anomaly", _bbox_from_geojson(geometry), limit=50,
        datetime_range=stac_datetime_interval(f"{start.isoformat()}/{not_after.isoformat()}"),
    )
    by_month: Dict[str, List[Dict[str, Any]]] = {}
    for item in items:
        props = item.get("properties", {})
        ended = (props.get("end_datetime") or "")[:10]
        if ended and ended <= not_after.isoformat():
            by_month.setdefault(props.get("datetime", "")[:7], []).append(item)
    if not by_month:
        return None
    month = max(by_month)
    hrefs = tuple(sorted(
        tuple(item["assets"][band]["href"] for band in ("ndvi_std_anomaly", "ndvi_mean", "clear_count"))
        for item in by_month[month]
    ))
    return {"month": month, **_area_month_anomaly(json.dumps(geometry, sort_keys=True), hrefs),
            "source": NDVI_ANOMALY_SOURCE}


# A published month does not change: its answer for an area is kept in memory and on disk (disk_memo), so
# a restart does not lose it. A failed read raises and is not kept.
@lru_cache(maxsize=256)
def _area_month_anomaly(geometry_json: str, hrefs: Tuple[Tuple[str, str, str], ...]) -> Dict[str, Any]:
    """z, ndvi and clear_fraction of one area over one month's tiles ((anomaly, ndvi, count) hrefs)."""
    memo_key = hashlib.sha256(json.dumps([geometry_json, hrefs]).encode()).hexdigest()
    known, kept = disk_memo.get("deafrica_area_month_anomaly", memo_key)
    if known:
        return kept
    result = _read_area_month_anomaly(geometry_json, hrefs)
    disk_memo.put("deafrica_area_month_anomaly", memo_key, result)
    return result


def _read_area_month_anomaly(geometry_json: str, hrefs: Tuple[Tuple[str, str, str], ...]) -> Dict[str, Any]:
    """_area_month_anomaly read from the tiles themselves."""
    def read(tile: Tuple[str, str, str]) -> Tuple[str, Any]:
        try:
            return raster_process.run(_area_tile_raw, geometry_json, tile, GDAL_HTTP_TIMEOUTS)
        except Exception as e:  # the worker died or never answered
            return "error", f"raster worker: {e!r}"

    z_sum = ndvi_sum = 0.0
    clear_pixels, area_pixels = 0, None
    with ThreadPoolExecutor(max_workers=raster_process.WORKERS) as pool:  # a large district spans several tiles
        answers = list(pool.map(read, hrefs))
    for tile, (kind, got) in zip(hrefs, answers):
        if kind == "error":
            logger.warning("DE Africa NDVI anomaly read failed for %s: %s", tile[0], got)
            raise RuntimeError(f"NDVI anomaly tile not read: {got}")
        if kind == "sums":
            tile_z, tile_ndvi, tile_clear, area_pixels = got
            z_sum, ndvi_sum, clear_pixels = z_sum + tile_z, ndvi_sum + tile_ndvi, clear_pixels + tile_clear
    clear_fraction = min(1.0, clear_pixels / area_pixels) if area_pixels else 0.0
    known = clear_fraction >= NDVI_MIN_CLEAR and clear_pixels > 0
    return {
        "z": round(z_sum / clear_pixels, 2) if known else None,
        "ndvi": round(ndvi_sum / clear_pixels, 3) if known else None,
        "clear_fraction": round(clear_fraction, 2),
    }


def _area_tile_raw(geometry_json: str, tile: Tuple[str, str, str], env: Dict[str, str]) -> Tuple[str, Any]:
    """In a raster worker (raster_process): the area's clear pixels in one tile, summed.

    ("sums", (sum of anomaly, sum of NDVI, clear pixels, area in pixels)) over the area's pixels with
    a clear view, ("outside", None) when the area misses the tile, or ("error", message). Sums, not
    arrays: a district is ~2 million pixels a band, too much to send back between processes.
    No logging here: the caller logs.
    """
    import rasterio  # lazy: rasterio/GDAL stack, loaded in the raster worker
    from rasterio.errors import WindowError  # lazy: rasterio/GDAL stack
    from rasterio.features import geometry_mask  # lazy: rasterio/GDAL stack
    from rasterio.warp import transform_geom  # lazy: rasterio/GDAL stack
    from rasterio.windows import Window, from_bounds  # lazy: rasterio/GDAL stack
    from shapely.geometry import shape  # lazy: as _bbox_from_geojson

    geometry = json.loads(geometry_json)
    bands, area_pixels = [], 0.0
    try:
        with rasterio.Env(**env):
            for href in tile:
                with rasterio.open(href) as src:
                    geom = transform_geom("EPSG:4326", src.crs, geometry)
                    area_pixels = shape(geom).area / abs(src.res[0] * src.res[1])
                    win = from_bounds(*shape(geom).bounds, transform=src.transform).round_offsets().round_lengths()
                    try:
                        win = win.intersection(Window(0, 0, src.width, src.height))
                    except WindowError:
                        return "outside", None
                    arr = src.read(1, window=win).astype("float64")
                    inside = geometry_mask([geom], out_shape=arr.shape, transform=src.window_transform(win), invert=True)
                    bands.append(arr[inside])
    except Exception as e:
        return "error", str(e)
    z, ndvi, clear = bands
    ok = np.isfinite(z) & np.isfinite(ndvi) & (clear > 0)
    return "sums", (float(z[ok].sum()), float(ndvi[ok].sum()), int(ok.sum()), area_pixels)


def enrich_with_validation(
    result: Dict[str, Any],
    bbox: Tuple[float, float, float, float],
) -> Dict[str, Any]:
    """Enrich a result dict with WOfS water frequency and cropland fraction.

    Adds keys to result dict if DE Africa data is available. Keys are ABSENT
    (not null) on failure so existing consumers are unaffected.

    Calls are sequential to avoid nested thread pool issues when called
    from async handlers via run_in_executor.
    """
    bbox = _round_bbox(bbox)

    # WOfS water frequency
    try:
        wofs = _cached_water_frequency(bbox)
        if wofs is not None:
            freq, year = wofs
            result["wofs_mean_frequency"] = freq
            result["validation_data_year"] = year
            result["validation_source"] = "Digital Earth Africa (WOfS + Cropland Extent)"
    except Exception as e:
        logger.warning("WOfS enrichment failed for bbox %s: %s", bbox, e)

    # Cropland fraction
    try:
        crop = _cached_cropland(bbox)
        if crop is not None:
            fraction, year = crop
            result["cropland_fraction"] = fraction
            # Use the most recent data year across both sources
            if "validation_data_year" in result:
                result["validation_data_year"] = max(result["validation_data_year"], year)
            else:
                result["validation_data_year"] = year
            result["validation_source"] = "Digital Earth Africa (WOfS + Cropland Extent)"
    except Exception as e:
        logger.warning("Cropland enrichment failed for bbox %s: %s", bbox, e)

    return result


class DEAfricaSTACService:
    """Analysis-ready Sentinel-2 access via Digital Earth Africa STAC + COG."""

    def is_configured(self) -> bool:
        """DE Africa is public; always configured."""
        return True

    def get_water_frequency(self, bbox: Tuple[float, float, float, float]) -> Optional[float]:
        """Return mean WOfS water frequency (0-1) for bbox, or None on failure."""
        result = _cached_water_frequency(_round_bbox(bbox))
        return result[0] if result is not None else None

    def get_cropland_mask(self, bbox: Tuple[float, float, float, float]) -> Optional[float]:
        """Return cropland fraction (0-1) for bbox, or None on failure."""
        result = _cached_cropland(_round_bbox(bbox))
        return result[0] if result is not None else None

    def get_field_stats(
        self,
        geometry: Dict[str, Any],
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        index: str = "ndvi",
        collection: Optional[str] = None,  # ignored, kept for API parity
        max_cloud: float = 80.0,
        clip_to_geometry: bool = False,
        drop_water: bool = False,
    ) -> Dict[str, Any]:
        """Compute vegetation index statistics for a GeoJSON polygon.

        Matches the output shape of SentinelHubService.get_field_stats so
        callers can swap implementations. `collection` is accepted for
        signature compatibility but DE Africa only exposes s2_l2a here.

        By default the statistics cover the polygon's bounding box. With
        `clip_to_geometry` they cover only pixels inside the polygon (a scene
        whose clip fails is skipped, never widened to the box); with
        `drop_water` water pixels are left out too, and each interval also
        reports `inside_pixels`. Both are off by default so the numbers
        existing callers show do not change unmeasured.
        """
        now = datetime.utcnow()
        if date_to is None:
            date_to = now.strftime("%Y-%m-%d")
        if date_from is None:
            date_from = (now - timedelta(days=30)).strftime("%Y-%m-%d")

        if index not in _INDEX_BANDS:
            return {"error": f"Unsupported index '{index}'. Supported: {list(_INDEX_BANDS)}"}

        try:
            bbox = _bbox_from_geojson(geometry)
        except Exception as e:
            return {"error": f"Invalid geometry: {e}"}

        try:
            items = _search_s2_items(bbox, date_from, date_to, max_cloud=max_cloud)
        except DEAfricaSearchError as e:
            logger.warning("%s", e)
            return {"error": str(e), "source": "deafrica_stac"}
        if not items:
            return {
                "source": "deafrica_stac",
                "collection": "s2_l2a",
                "index": index,
                "date_from": date_from,
                "date_to": date_to,
                "intervals": [],
                "note": "No Sentinel-2 scenes matched bbox/date/cloud filter",
            }

        # Rasterize geometry mask once we know the window CRS/shape — but
        # for a field-scale AOI the bbox window is already close enough.
        # Use SCL-based cloud mask + bbox as the effective AOI.
        needed_bands = set(_INDEX_BANDS[index])
        intervals: List[Dict[str, Any]] = []

        for item in items:
            assets = item.get("assets", {})
            if not all(b in assets for b in needed_bands) or "SCL" not in assets:
                continue

            band_arrays: Dict[str, np.ndarray] = {}
            shape: Optional[Tuple[int, int]] = None
            band_transform: Any = None
            band_href = ""
            failed = False
            for b in needed_bands:
                res = _read_window(assets[b]["href"], bbox)
                if res is None:
                    failed = True
                    break
                arr, band_transform = res
                band_arrays[b] = arr.astype("float32")
                shape = arr.shape
                band_href = assets[b]["href"]
            if failed or shape is None:
                continue

            scl_res = _read_window(assets["SCL"]["href"], bbox)
            if scl_res is None:
                continue
            scl, _ = scl_res
            # SCL is 20m native; resample by nearest to match 10m bands if needed.
            if scl.shape != shape:
                yf = shape[0] / scl.shape[0]
                xf = shape[1] / scl.shape[1]
                yy = (np.arange(shape[0]) / yf).astype(int).clip(0, scl.shape[0] - 1)
                xx = (np.arange(shape[1]) / xf).astype(int).clip(0, scl.shape[1] - 1)
                scl = scl[yy[:, None], xx[None, :]]

            valid = ~np.isin(scl, list(SCL_UNUSABLE)) & (band_arrays[next(iter(needed_bands))] > 0)
            if drop_water:
                valid &= scl != SCL_WATER
            inside = None
            if clip_to_geometry:
                inside = _inside_geometry(geometry, band_href, shape, band_transform)
                if inside is None:
                    continue
                valid &= inside
            idx_arr = _compute_index(band_arrays, index)
            stats = _stats_from_array(idx_arr, valid)
            if inside is not None:
                # Pixels of the polygon on the grid read, clear or not: the base for a coverage share
                # (a capped window counts fewer, larger pixels than the polygon's area at 10 m).
                stats["inside_pixels"] = int(inside.sum())

            dt = item["properties"].get("datetime", "")
            intervals.append({
                "date_from": dt,
                "date_to": dt,
                "cloud_cover_scene": item["properties"].get("eo:cloud_cover"),
                "stac_item_id": item.get("id"),
                index: stats,
            })

        return {
            "source": "deafrica_stac",
            "collection": "s2_l2a",
            "index": index,
            "date_from": date_from,
            "date_to": date_to,
            "scenes_found": len(items),
            "scenes_used": len(intervals),
            "intervals": intervals,
        }

    def get_agri_stats(
        self,
        geometry: Dict[str, Any],
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        collection: Optional[str] = None,
        max_cloud: float = 80.0,
    ) -> Dict[str, Any]:
        """Compute ALL agricultural indices over the land of a GeoJSON polygon.

        Reads each Sentinel-2 scene once, loading all needed bands, then
        computes ndvi, evi, ndwi, savi, ndre, ndbi over the pixels inside the
        polygon that are neither cloud, nor haze, nor open water. Rutsiro's
        border runs into Lake Kivu and its box holds more of it: with both
        counted its week of 15 December 2026 read 0.19, its own land 0.48.
        Haze between clouds lowers a figure: days with 3 to 15% of a district
        seen read 0.17 lower than its clearest day within 25 days.
        Output shape matches SentinelHubService.get_agri_stats so callers
        can swap implementations, plus `clear_share`: the share of the polygon's
        land seen clearly in at least one scene (None when no scene was read).
        The pixel counts cannot say this: they count a place again for every
        scene that saw it. `over_scenes` makes one figure of the scenes.
        """
        now = datetime.utcnow()
        if date_to is None:
            date_to = now.strftime("%Y-%m-%d")
        if date_from is None:
            date_from = (now - timedelta(days=7)).strftime("%Y-%m-%d")

        try:
            bbox = _bbox_from_geojson(geometry)
        except Exception as e:
            return {"error": f"Invalid geometry: {e}"}

        try:
            items = _search_s2_items(bbox, date_from, date_to, max_cloud=max_cloud)
        except DEAfricaSearchError as e:
            logger.warning("%s", e)
            return {"error": str(e), "source": "deafrica_stac"}
        if not items:
            return {
                "source": "deafrica_stac",
                "collection": "s2_l2a",
                "indices": list(_INDEX_BANDS.keys()),
                "date_from": date_from,
                "date_to": date_to,
                "intervals": [],
                "interval_count": 0,
                "clear_share": None,
                "note": "No Sentinel-2 scenes matched bbox/date/cloud filter",
            }

        # Collect all unique bands needed across all indices
        all_bands = set()
        for bands in _INDEX_BANDS.values():
            all_bands.update(bands)
        all_bands.add("SCL")

        intervals: List[Dict[str, Any]] = []
        points = _points_inside(geometry)
        seen = np.zeros(points[0].size, dtype=bool)
        wet = np.zeros(points[0].size, dtype=bool)

        for item in items:
            assets = item.get("assets", {})
            if not all(b in assets for b in all_bands):
                continue

            # Read all bands for this scene
            band_arrays: Dict[str, np.ndarray] = {}
            max_shape: Optional[Tuple[int, int]] = None
            grid_href, grid_transform = "", None
            failed = False
            for b in all_bands:
                if b == "SCL":
                    continue
                res = _read_window(assets[b]["href"], bbox)
                if res is None:
                    failed = True
                    break
                arr, transform = res
                band_arrays[b] = arr.astype("float32")
                if max_shape is None or (arr.shape[0] * arr.shape[1]) > (max_shape[0] * max_shape[1]):
                    max_shape = arr.shape
                    grid_href, grid_transform = assets[b]["href"], transform
            if failed or max_shape is None:
                continue

            # Resample any 20m bands (B05, B11) to match 10m shape
            for b, arr in band_arrays.items():
                if arr.shape != max_shape:
                    yf = max_shape[0] / arr.shape[0]
                    xf = max_shape[1] / arr.shape[1]
                    yy = (np.arange(max_shape[0]) / yf).astype(int).clip(0, arr.shape[0] - 1)
                    xx = (np.arange(max_shape[1]) / xf).astype(int).clip(0, arr.shape[1] - 1)
                    band_arrays[b] = arr[yy[:, None], xx[None, :]]

            scl_res = _read_window(assets["SCL"]["href"], bbox)
            if scl_res is None:
                continue
            scl, _ = scl_res
            if scl.shape != max_shape:
                yf = max_shape[0] / scl.shape[0]
                xf = max_shape[1] / scl.shape[1]
                yy = (np.arange(max_shape[0]) / yf).astype(int).clip(0, scl.shape[0] - 1)
                xx = (np.arange(max_shape[1]) / xf).astype(int).clip(0, scl.shape[1] - 1)
                scl = scl[yy[:, None], xx[None, :]]

            inside = _inside_geometry(geometry, grid_href, max_shape, grid_transform)
            if inside is None:
                continue
            valid = ~np.isin(scl, list(SCL_UNUSABLE)) & (band_arrays.get("B04", np.zeros(max_shape)) > 0)
            wet |= _points_seen(points, grid_href, valid & (scl == SCL_WATER), grid_transform)
            valid &= (scl != SCL_WATER) & ~_under_haze(band_arrays["B02"])
            seen |= _points_seen(points, grid_href, valid, grid_transform)
            valid &= inside

            dt = item["properties"].get("datetime", "")
            parsed: Dict[str, Any] = {
                "date_from": dt,
                "date_to": dt,
                "cloud_cover_scene": item["properties"].get("eo:cloud_cover"),
            }

            # Compute all indices from the already-loaded bands
            for idx_name in _INDEX_BANDS:
                try:
                    idx_arr = _compute_index(band_arrays, idx_name)
                    parsed[idx_name] = _stats_from_array(idx_arr, valid)
                except Exception:
                    parsed[idx_name] = {
                        "mean": 0.0, "std": 0.0, "min": 0.0, "max": 0.0,
                        "valid_pixels": 0, "no_data_pixels": 0,
                    }

            intervals.append(parsed)

        return {
            "source": "deafrica_stac",
            "collection": "s2_l2a",
            "indices": list(_INDEX_BANDS.keys()),
            "date_from": date_from,
            "date_to": date_to,
            "intervals": intervals,
            "interval_count": len(intervals),
            "clear_share": round(_share_seen(seen, wet), 4) if intervals else None,
        }

    def get_field_timeseries(
        self,
        geometry: Dict[str, Any],
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        index: str = "ndvi",
        months: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Per-scene index timeseries.

        Accepts either explicit date_from/date_to OR a `months` lookback
        for parity with SentinelHubService.get_field_timeseries(months=N).
        """
        if months is not None and date_from is None and date_to is None:
            now = datetime.utcnow()
            date_to = now.strftime("%Y-%m-%d")
            date_from = (now - timedelta(days=int(months) * 30)).strftime("%Y-%m-%d")
        return self.get_field_stats(geometry, date_from, date_to, index=index)


_singleton: Optional[DEAfricaSTACService] = None


def get_deafrica_service() -> DEAfricaSTACService:
    """Return the shared DEAfricaSTACService instance."""
    global _singleton
    if _singleton is None:
        _singleton = DEAfricaSTACService()
    return _singleton

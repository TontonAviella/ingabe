"""How steep the land under a drone photo is, from the Copernicus heights of the whole world (GLO-30: one height every 30 m).

The heights are of the surface as radar saw it: tree tops and roofs are in them, and a terrace narrower than 30 m is not.
So a slope here is the hillside's, not one step of it. The files are public (AWS open data, no key) and do not change, so a
photo's slope is read once. The Copernicus DEM is (c) DLR e.V. 2010-2014 and (c) Airbus Defence and Space GmbH 2014-2018,
provided under COPERNICUS by the European Union and ESA; all rights reserved.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any, Optional, Sequence

import numpy as np
import rasterio
from rasterio.windows import Window
from shapely.geometry import shape
from shapely.validation import make_valid

from src.services import kept_files, raster_process, satellite_view
from src.services.gdal_http import GDAL_HTTP_TIMEOUTS

logger = logging.getLogger(__name__)

KIND = "land_slope"
KEEP_DAYS = 400
SQUARE_M = 30
BUCKET = "copernicus-dem-30m"
_ENV: dict[str, Any] = {"AWS_NO_SIGN_REQUEST": "YES", "AWS_REGION": "eu-central-1", "AWS_S3_ENDPOINT": "s3.eu-central-1.amazonaws.com",
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR", **GDAL_HTTP_TIMEOUTS}


@dataclass(frozen=True)
class Slope:
    grid: satellite_view.Grid  # in degrees
    percent: np.ndarray  # metres up for every 100 m along


def tiles(bbox: Sequence[float]) -> list[str]:
    """The world's heights lie in files of one degree, named by their south-west corner."""
    west, south, east, north = bbox
    names = []
    for lat in range(math.floor(south), math.floor(north) + 1):
        for lon in range(math.floor(west), math.floor(east) + 1):
            name = (f"Copernicus_DSM_COG_10_{'S' if lat < 0 else 'N'}{abs(lat):02d}_00_"
                    f"{'W' if lon < 0 else 'E'}{abs(lon):03d}_00_DEM")
            names.append(f"s3://{BUCKET}/{name}/{name}.tif")
    return names


def steepness(heights: np.ndarray, step_x_m: float, step_y_m: float) -> np.ndarray:
    """Percent slope of each square, from its neighbours on both sides."""
    down, along = np.gradient(heights.astype(np.float64), step_y_m, step_x_m)
    return (np.hypot(down, along) * 100).astype(np.float32)


def _heights(names: Sequence[str], bbox: Sequence[float], env: dict[str, Any]) -> tuple[str, Any]:
    """In a raster worker: ("heights", (squares, transform)) over bbox, or ("error", why). The squares are the files' own:
    joined on any other grid (rasterio's merge starts at the box's corner) each height moves by up to half a square, 15 m."""
    west, south, east, north = bbox
    try:
        with rasterio.Env(**env):
            with rasterio.open(names[0]) as file:
                first = file.transform
            col, row = math.floor((west - first.c) / first.a), math.floor((north - first.f) / first.e)
            shape_of = (math.ceil((south - first.f) / first.e) - row, math.ceil((east - first.c) / first.a) - col)
            heights = np.full(shape_of, np.nan, dtype=np.float32)
            for name in names:
                with rasterio.open(name) as file:
                    # where this file's corner lies in what is being filled
                    left, top = round((file.transform.c - first.c) / first.a) - col, round((file.transform.f - first.f) / first.e) - row
                    x0, y0 = max(0, left), max(0, top)
                    x1, y1 = min(shape_of[1], left + file.width), min(shape_of[0], top + file.height)
                    if x0 < x1 and y0 < y1:
                        heights[y0:y1, x0:x1] = file.read(1, window=Window.from_slices((y0 - top, y1 - top), (x0 - left, x1 - left)))
        return "heights", (heights, (first.a, first.b, first.c + col * first.a, first.d, first.e, first.f + row * first.e))
    except Exception as why:  # noqa: BLE001 - a worker returns what happened; the caller logs it
        return "error", f"{type(why).__name__}: {why}"


def height(lat: float, lon: float) -> Optional[float]:
    """Metres above the sea at a place, or None when the heights cannot be read just now."""
    here = (lon, lat, lon + 1e-9, lat + 1e-9)
    how, got = raster_process.run(_heights, tiles(here), here, _ENV)
    if how == "error":
        logger.warning("land slope: the height of a place could not be read: %s", got)
        return None
    metres = float(got[0][0, 0])
    return metres if math.isfinite(metres) else None


def ready(bbox: Sequence[float]) -> Optional[Slope]:
    """The slope already kept for this box, or None. Reads nothing from outside."""
    kept = kept_files.read(KIND, satellite_view.box_name(bbox))
    if kept is None:
        return None
    facts, arrays = kept
    percent = arrays["percent"]
    return Slope(satellite_view.Grid("EPSG:4326", tuple(facts["transform"]), tuple(percent.shape)), percent)  # type: ignore[arg-type]


def view(bbox: Sequence[float]) -> Optional[Slope]:
    """The slope under bbox (west, south, east, north), or None when the heights cannot be read just now. Read once, then kept."""
    kept = ready(bbox)
    if kept is not None or satellite_view.too_wide(bbox):
        return kept
    slope = read(bbox)
    if slope is not None:
        kept_files.keep(KIND, satellite_view.box_name(bbox), {"transform": list(slope.grid.transform)}, KEEP_DAYS, percent=slope.percent)
    return slope


def read(bbox: Sequence[float]) -> Optional[Slope]:
    """The slope under bbox from the world's files, kept nowhere; None when they cannot be read just now."""
    west, south, east, north = bbox
    edge = 3 / 3600  # three squares more on each side: a square's slope is read from its neighbours
    wider = (west - edge, south - edge, east + edge, north + edge)
    how, got = raster_process.run(_heights, tiles(wider), wider, _ENV)
    if how == "error":
        logger.warning("land slope: the heights could not be read: %s", got)
        return None
    heights, transform = got
    metres = 111_320.0
    percent = steepness(heights, abs(transform[0]) * metres * math.cos(math.radians((south + north) / 2)), abs(transform[4]) * 110_574.0)
    return Slope(satellite_view.Grid("EPSG:4326", transform, tuple(percent.shape)), percent)  # type: ignore[arg-type]


def of_outline(slope: Slope, outline: dict[str, Any]) -> Optional[float]:
    """A field's slope in percent: every square it touches, counted by the part of the field in it."""
    part = satellite_view.field_shares(make_valid(shape(outline)), slope.grid)  # a line that crosses itself still has land
    known = np.isfinite(slope.percent) & (part > 0)
    return float((slope.percent[known] * part[known]).sum() / part[known].sum()) if known.any() else None

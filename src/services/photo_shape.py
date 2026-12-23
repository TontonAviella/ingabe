"""The ground a drone photo really shows: its own ragged edge, not the box around it. What the satellites say of the land is
drawn inside it (Roger, 2026-12-23: collected and in order; hexagons lay over ground the photo does not show)."""

from __future__ import annotations

import logging
from typing import Any, Optional

import numpy as np
import rasterio
import rasterio.features
import shapely
from rasterio.warp import transform_geom

from src.services import kept_files, raster_process
from src.services.gdal_http import GDAL_HTTP_TIMEOUTS

logger = logging.getLogger(__name__)

KIND = "photo_shape"
KEEP_DAYS = 400  # a photo's edge does not change; its stored file has a new name when it does
LONGEST_PX = 600  # read this small: an edge right to the metre or two is enough to cut a hexagon of 19 m
_ENV: dict[str, Any] = {"GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR", **GDAL_HTTP_TIMEOUTS}
SMALLEST_PART = 0.002  # of the photo: a speck of picture apart from the rest is left out


def _edge(url: str) -> tuple[str, Any]:
    """In a raster worker: ("shape", the ground with picture on it, in longitude and latitude, as WKB) or ("error", why)."""
    try:
        with rasterio.Env(**_ENV), rasterio.open(url) as src:
            scale = max(1.0, max(src.width, src.height) / LONGEST_PX)
            shape = (max(1, round(src.height / scale)), max(1, round(src.width / scale)))
            shown = (src.dataset_mask(out_shape=shape) > 0).astype(np.uint8)
            step = src.transform * rasterio.Affine.scale(src.width / shape[1], src.height / shape[0])
            parts = [shapely.geometry.shape(geometry) for geometry, _ in
                     rasterio.features.shapes(shown, mask=shown.astype(bool), transform=step)]
            total = sum(part.area for part in parts)
            ground = shapely.union_all([part for part in parts if part.area >= SMALLEST_PART * total])
            ground = shapely.make_valid(ground.simplify(abs(step.a)))
            return "shape", shapely.to_wkb(shapely.geometry.shape(transform_geom(src.crs, "EPSG:4326", ground.__geo_interface__)))
    except Exception as why:  # noqa: BLE001 - a worker returns what happened; the caller logs it
        return "error", f"{type(why).__name__}: {why}"


def kept(photo_key: str) -> Optional[Any]:
    """The photo's own shape if it was read before; None otherwise. Reads no photo."""
    there = kept_files.read(KIND, photo_key)
    return shapely.from_wkb(there[1]["wkb"].tobytes()) if there else None


def of_photo(photo_key: str, url: str) -> Optional[Any]:
    """The photo's own shape, read once and kept; None when it cannot be read (the box around it is then used)."""
    there = kept(photo_key)
    if there is not None:
        return there
    try:
        how, got = raster_process.run(_edge, url)
    except Exception:  # noqa: BLE001 - the picture is still drawn, in the photo's box
        logger.exception("photo shape: the edge of a photo could not be read")
        return None
    if how == "error":
        logger.warning("photo shape: the edge of a photo could not be read: %s", got)
        return None
    kept_files.keep(KIND, photo_key, {}, KEEP_DAYS, wkb=np.frombuffer(got, dtype=np.uint8))
    return shapely.from_wkb(got)

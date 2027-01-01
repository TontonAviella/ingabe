# Copyright (C) 2025 Ingabe Ltd.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

"""New open water between two radar passes of Sentinel-1.

Smooth open water throws the radar away from the satellite, so it is darker than any land: below WATER_DB in the vertical channel.
Water is new where a place is that dark now and was clearly brighter before. Radar shadow behind a hill, a road and a dry bare field
are as dark on both days and are no flood. Until 2027-01-01 the limit was made up from each picture (about -10 dB, the darkest part of
any hill), and six of six dry hill squares in July were told as flooded, 37 to 128 ha each.

Both passes come from the same orbit, so the satellite looks at each slope from the same side, and both are read on one frame of
ground squares. What radar cannot see: water under a standing crop, papyrus or trees.
"""

from __future__ import annotations

import logging
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
from rasterio.enums import Resampling
from rasterio.transform import Affine

from src.services import land_slope
from src.services.deafrica_stac import enrich_with_validation
from src.services.sentinel1_service import Frame, Pass, passes

logger = logging.getLogger(__name__)

WATER_DB = -15.0  # open water lies at about -18 to -25 dB, land in Rwanda at about -5 to -13
DARKER_DB = 3.0  # half the radar light, or less, comes back: more than a field changes by being ploughed or wet
FLAT_PERCENT = 10.0  # water lies flat: a dark hillside is dry grass or the shadow behind a ridge
SMALLEST_HA = 0.5
SQUARE_M = 20.0  # four of the radar's own squares together: one alone flickers by more than a field differs from the next
WIDEST_KM2 = 1_000  # most districts fit; the pictures of a wider place take minutes to read
MOST_SQUARES = 1_000  # a side; over 20 km the squares grow
DAYS_AROUND = 12  # a satellite comes back to one orbit after 12 days
NOT_SEEN = "Water under a standing crop, papyrus or trees is not seen by radar."

Box = Tuple[float, float, float, float]


def frame_of(bbox: Box) -> Frame:
    """The ground squares both passes are read on: north up, in metres, in the UTM zone the area lies in."""
    from rasterio.transform import from_origin
    from rasterio.warp import transform_bounds

    lon, lat = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    crs = f"EPSG:{(32700 if lat < 0 else 32600) + int((lon + 180) // 6) + 1}"
    west, south, east, north = transform_bounds("EPSG:4326", crs, *bbox)
    side = max(SQUARE_M, max(east - west, north - south) / MOST_SQUARES)
    return Frame(crs, from_origin(west, north, side, side), max(1, math.ceil((north - south) / side)),
                 max(1, math.ceil((east - west) / side)))


def _pair(before: Iterable[Pass], after: Iterable[Pass], day_before: date, day_after: date) -> Optional[Tuple[Pass, Pass]]:
    """The two passes of one orbit closest to the days asked about, the first really before the second. One that flew before the day
    after the flood may have seen no flood yet, and one after the day before it may have seen it already: only for want of another."""
    pairs = [(b, a) for b in before for a in after if b.orbit == a.orbit and b.day < a.day]
    return min(pairs, key=lambda two: (two[1].day < day_after, two[0].day > day_before,
                                       abs((two[0].day - day_before).days) + abs((two[1].day - day_after).days)), default=None)


def _warned(pair: Tuple[Pass, Pass], day_before: date, day_after: date) -> Dict[str, str]:
    """What these two passes may not show, when they are not of the days asked about."""
    told = []
    if pair[0].day > day_before:
        told.append(f"The first pass is of {pair[0].day.isoformat()}, after the day asked about: water that stood there by then does not count as new.")
    if pair[1].day < day_after:
        told.append(f"No pass of {day_after.isoformat()} or later is there yet: what came after {pair[1].day.isoformat()} is not seen.")
    return {"warning": " ".join([*told, "Say so."])} if told else {}


def _without_small(mask: np.ndarray, smallest: int) -> np.ndarray:
    from scipy.ndimage import label

    numbered, found = label(mask, output=np.int32)  # type: ignore[misc]
    if not found:
        return mask
    large = np.bincount(numbered.ravel()) >= smallest
    large[0] = False
    return large[numbered]  # type: ignore[index]


def _flat(bbox: Box, frame: Frame) -> Optional[np.ndarray]:
    """Where the ground is flat enough for water to stay, on `frame`; None when the heights cannot be read."""
    from rasterio.warp import reproject

    slope = land_slope.read(bbox)
    if slope is None:
        return None
    percent = np.full((frame.height, frame.width), np.nan, dtype="float32")
    reproject(slope.percent, percent, src_transform=Affine(*slope.grid.transform[:6]), src_crs=slope.grid.crs, src_nodata=np.nan,
              dst_nodata=np.nan, dst_transform=frame.transform, dst_crs=frame.crs, resampling=Resampling.bilinear)
    return percent <= FLAT_PERCENT


def new_water(before_db: np.ndarray, after_db: np.ndarray, flat: np.ndarray, square_ha: float) -> Tuple[np.ndarray, np.ndarray]:
    """(water on the first day, new water on the second), both without spots under SMALLEST_HA. Not a number: not seen."""
    smallest = max(2, math.ceil(SMALLEST_HA / square_ha))
    with np.errstate(invalid="ignore"):
        was = (before_db < WATER_DB) & flat
        new = (after_db < WATER_DB) & flat & ~was & (before_db - after_db >= DARKER_DB)
    return _without_small(was, smallest), _without_small(new, smallest)


def _shapes(mask: np.ndarray, frame: Frame, most: int = 500) -> List[Dict[str, Any]]:
    """The largest spots as GeoJSON features in longitude and latitude."""
    import rasterio.features
    from rasterio.warp import transform_geom
    from shapely.geometry import mapping, shape

    spots = sorted((shape(geometry) for geometry, _ in rasterio.features.shapes(mask.astype(np.uint8), mask=mask, transform=frame.transform)),
                   key=lambda spot: -spot.area)
    return [{"type": "Feature", "properties": {"class": "new_water", "area_ha": round(spot.area / 10_000, 2)},
             "geometry": transform_geom(frame.crs, "EPSG:4326", mapping(spot.simplify(frame.side_m / 2)))} for spot in spots[:most]]


def detect_flood(bbox: Box, date_before: str, date_after: str) -> Dict[str, Any]:
    """Where open water stands near `date_after` that was not there near `date_before` (YYYY-MM-DD)."""
    day_before, day_after = (datetime.strptime(day, "%Y-%m-%d").date() for day in (date_before, date_after))
    if day_before >= day_after:
        return {"status": "error", "error": "The day before the flood has to be earlier than the day after it."}
    west, south, east, north = bbox
    if (east - west) * 111.3 * math.cos(math.radians(south)) * (north - south) * 110.6 > WIDEST_KM2:
        return {"status": "error", "error": f"This area is wider than {WIDEST_KM2:,} km2. Ask about one sector, or a part of a district."}
    frame, around = frame_of(bbox), timedelta(days=DAYS_AROUND)
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda day: passes(bbox, day - around, day + around), (day_before, day_after))
    if first is None or second is None:
        return {"status": "error", "error": "The radar archive did not answer. Nothing can be said about a flood now."}
    pair = _pair(first, second, day_before, day_after)
    if pair is None:
        return {"status": "no_data", "error": f"There are no two radar passes of one orbit within {DAYS_AROUND} days of both days."}
    with ThreadPoolExecutor(3) as pool:
        heights, pictures = pool.submit(_flat, bbox, frame), [pool.submit(one.vv_db, frame) for one in pair]
        flat, (before_db, after_db) = heights.result(), (one.result() for one in pictures)
    if flat is None:
        return {"status": "error", "error": "The heights of the ground could not be read, so a dark hillside and water look the same now."}
    seen = np.isfinite(before_db) & np.isfinite(after_db)
    if seen.mean() < 0.5:
        return {"status": "no_data", "error": "The two radar passes show less than half of this area."}
    square_ha = frame.side_m ** 2 / 10_000
    was, new = new_water(before_db, after_db, flat, square_ha)
    features = _shapes(new, frame)
    return enrich_with_validation({
        "status": "success",
        "before_date": pair[0].day.isoformat(),
        "after_date": pair[1].day.isoformat(),
        **_warned(pair, day_before, day_after),
        "new_flood_ha": round(float(new.sum()) * square_ha, 1),
        "flood_fraction": round(float(new.sum() / seen.sum()), 4),
        "open_water_before_ha": round(float((was & seen).sum()) * square_ha, 1),
        "seen_ha": round(float(seen.sum()) * square_ha),
        "how": (f"Open water is darker than {WATER_DB:.0f} dB on the second day and at least {DARKER_DB:.0f} dB darker than on the first, "
                f"on ground flatter than {FLAT_PERCENT:.0f}%; spots under {SMALLEST_HA} ha are left out. {NOT_SEEN}"),
        "geojson": {"type": "FeatureCollection", "features": features},
        "source": "Sentinel-1 RTC (Planetary Computer)",
    }, bbox)

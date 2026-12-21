"""The area of a shape on the ground, and a shape in metres. One home for it: plots, cards and tapped field outlines all
quote hectares."""

from __future__ import annotations

import math
from typing import Any

from pyproj import Geod
from shapely.ops import transform

_GEOD = Geod(ellps="WGS84")


def area_ha(geom_wgs84: Any) -> float:
    """Hectares inside a shape given in longitude and latitude, measured on the ellipsoid (not in map units, which
    stretch away from the equator)."""
    return abs(_GEOD.geometry_area_perimeter(geom_wgs84)[0]) / 10_000


def in_metres(geom_wgs84: Any, lat: float) -> Any:
    """A shape given in longitude and latitude, in metres near this latitude: for distances, margins and cuts over a
    farm. The areas people are told come from area_ha."""
    east = 111_320 * math.cos(math.radians(lat))
    return transform(lambda x, y, *_: (x * east, y * 110_540), geom_wgs84)


def in_degrees(geom_metres: Any, lat: float) -> Any:
    """What in_metres made, back in longitude and latitude."""
    east = 111_320 * math.cos(math.radians(lat))
    return transform(lambda x, y, *_: (x / east, y / 110_540), geom_metres)

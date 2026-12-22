"""The area of a shape on the ground, a shape in metres, and what other shapes leave of one. One home for it: plots, cards
and tapped field outlines all quote hectares."""

from __future__ import annotations

import math
from typing import Any, Sequence

from pyproj import Geod
from shapely.ops import transform, unary_union

_GEOD = Geod(ellps="WGS84")
SLIVER_M = 1.0  # a strip narrower than twice this along a line a person drew is two lines that do not meet, not land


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


def beside(outline: Any, others: Sequence[Any]) -> list[Any]:
    """What `others` leave of an outline, as its pieces, the largest first, without strips under 2 m wide (SLIVER_M). All in
    metres. Its corners stay as sharp as they were: round ones gave a plot of 53 corners 156, each a dot to drag."""
    rest = outline.difference(unary_union(others))
    rest = rest.buffer(-SLIVER_M, join_style="mitre").buffer(SLIVER_M, join_style="mitre").intersection(rest)
    return sorted((g for g in getattr(rest, "geoms", [rest]) if g.geom_type == "Polygon"), key=lambda g: g.area, reverse=True)

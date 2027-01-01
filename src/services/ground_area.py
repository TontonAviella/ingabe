"""The area of a shape on the ground, a shape in metres, and what other shapes leave of one. One home for it: plots, cards
and tapped field outlines all quote hectares."""

from __future__ import annotations

import math
from typing import Any, Iterator, Sequence

from pyproj import Geod
from shapely.geometry import MultiPolygon
from shapely.ops import transform, unary_union
from shapely.validation import make_valid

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
    """Land in_metres made, back in longitude and latitude. Two corners a hair apart can change places on the way."""
    east = 111_320 * math.cos(math.radians(lat))
    return _land(transform(lambda x, y, *_: (x / east, y / 110_540), geom_metres))


def _polygons(land: Any) -> Iterator[Any]:
    """A repaired shape can hold its polygons one level down, in a multipolygon beside a line."""
    if land.geom_type == "Polygon":
        yield land
    for part in getattr(land, "geoms", ()):
        yield from _polygons(part)


def pieces(land: Any) -> list[Any]:
    """The polygons a piece of land is made of, the largest first: the first is the one whose line a person moves."""
    return sorted((g for g in _polygons(land) if not g.is_empty), key=lambda g: g.area, reverse=True)


def together(parts: Sequence[Any]) -> Any:
    """Pieces as one outline again, in the order given."""
    return parts[0] if len(parts) == 1 else MultiPolygon(parts)


def _land(shape: Any) -> Any:
    """Only the land of a cut's result, as a whole shape again. Where two lines touch, a cut also leaves points and lines, and
    widening can leave a line that crosses itself: the next cut fails on either."""
    return together(pieces(shape if shape.is_valid else make_valid(shape)))


def _wide(land: Any, half: float) -> Any:
    """The land without what is narrower than twice `half`. Its corners stay as sharp as they were: round ones gave a plot
    of 53 corners 156, each a dot to drag."""
    wide = _land(land.buffer(-half, join_style="mitre").buffer(half, join_style="mitre"))
    return _land(wide.intersection(land))


def beside(outline: Any, others: Sequence[Any]) -> list[Any]:
    """What `others` leave of an outline, as its pieces, the largest first; all in metres. Land they made narrower than 2 m
    (SLIVER_M) is left out. What was that narrow before, a terrace or a path, is land and stays."""
    outline = _land(outline)
    rest = _land(outline.difference(unary_union([_land(other) for other in others])))
    made_narrow = _land(_wide(outline, SLIVER_M).difference(_wide(rest, SLIVER_M)))
    # cutting twice along one line leaves hairs and corners in the middle of an edge: under 1 cm and 1 mm, nobody drew them
    return pieces(_land(_wide(_land(rest.difference(made_narrow)), 0.005).simplify(0.001)))

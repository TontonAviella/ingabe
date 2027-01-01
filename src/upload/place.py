"""Does an uploaded file lie where it says? A file that does not name its map system, or has latitude and longitude the wrong
way round, became a map at an impossible place or in Algeria, without a word (2027-01-01: 7 of 24 kinds of files)."""

from __future__ import annotations

import math
from typing import Any, Optional, Sequence

from fastapi import HTTPException, status

from src.services.et_normals import RWANDA_BOUNDS

NO_MAP_SYSTEM = ("This file does not say in which map system its coordinates are. Export it again in longitude and latitude "
                 "(WGS 84), or together with its map system, and add it again.")
WRONG_WAY_ROUND = ("In this file latitude and longitude have changed places: read as it is, it lies far outside Rwanda, and the "
                   "other way round in Rwanda. Swap them and add it again.")
NOT_A_PICTURE = "This file could not be read as a picture. Export it again as a GeoTIFF and add it again."
CUT_OFF = "This picture is not complete: its last part is missing. Copy or export it again and add the whole file."


def refuse(why: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=why)


def _in_rwanda(west: float, south: float, east: float, north: float) -> bool:
    w, s, e, n = RWANDA_BOUNDS
    return w <= west and e >= east and s <= south and n >= north


# A map of the whole earth may reach past its edge by half a cell: its first cell then has its middle on the edge.
OVER_THE_EDGE = 1.0


def must_lie_on_earth(bounds: Optional[Sequence[Any]]) -> Optional[list[float]]:
    """Refuses a file whose edges, as longitude and latitude, are no place on earth or a swapped one in Rwanda. Returns its edges
    without what reaches past the earth's (the page cannot show a latitude above 90)."""
    if not bounds:
        return None  # an empty file, refused for that
    edges = [float(value) for value in bounds]
    west, south, east, north = edges
    if not all(map(math.isfinite, edges)) or max(abs(west), abs(east)) > 180 + OVER_THE_EDGE or max(abs(south), abs(north)) > 90 + OVER_THE_EDGE:
        raise refuse(NO_MAP_SYSTEM)
    if _in_rwanda(south, west, north, east):
        raise refuse(WRONG_WAY_ROUND)
    return [max(-180.0, min(180.0, west)), max(-90.0, min(90.0, south)), max(-180.0, min(180.0, east)), max(-90.0, min(90.0, north))]

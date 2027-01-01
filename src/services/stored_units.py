"""The numbers in a public map file are packed: soil nitrogen of 1.4 g/kg is stored as 89, water use of 4.5 mm as 45. A colour scale is in
real units, so the numbers are unpacked before they are coloured. Until 2027-01-01 they were not: every soil map came out in one colour."""

from __future__ import annotations

import re
from typing import Any, Optional

from src.services.isdasoil_service import SOIL_PROPERTIES

_SOIL_FILE = re.compile(r"/soil_data/([a-z0-9_]+)/\1\.tif(?:\?|$)")


def soil_property(url: str) -> Optional[str]:
    """Which property of iSDAsoil a file holds; None for any other file."""
    found = _SOIL_FILE.search(url)
    return found[1] if found and found[1] in SOIL_PROPERTIES else None


def real(url: str, stored: Any, scale: float, offset: float) -> Any:
    """`stored` in real units: iSDAsoil says how in its catalogue, any other file in its own header (`scale`, `offset`)."""
    soil = soil_property(url)
    return SOIL_PROPERTIES[soil]["transform"](stored) if soil else stored * scale + offset

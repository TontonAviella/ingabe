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
"""NDVI classes: one scale for map colours, legends and Sage's wording.

Sage's NDVI tool notes and the dashboard map used different cut-offs, so a
district Sage called "cropland" could be coloured "sparse". Both now read
this scale. Labels say in words anyone can read what the index usually means
at district or field scale ("Cropland or moderate vegetation" until 2026-12-22);
they are not crop identification.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional


# A step of NDVI up to this is "about the same". Two satellites that look at one place lie about 0.05 apart.
STEADY = 0.05
# One clear day against another: only from here is a farm or a field said to have changed. Between clear days 2 to 5 days apart, when
# the land had no time to change, 1 in 5 farms and 1 in 4 parcels differ by STEADY or more, and 1 in 20 by this (660 pairs at 71
# random places, 2026; the day with more thin haze reads less green in 94% of them).
CHANGED = 0.10
MAY_BE_HAZE = "Thin haze alone can make a step of up to 0.10."
HAZE_ALONE = "a step that thin haze alone can make"  # the same inside a sentence


def step(change: float, alike: float = STEADY, sure: float = CHANGED) -> tuple[int, bool]:
    """(1 for more, -1 for less, 0 for about the same; whether that is sure) of a step between two readings of the same land: about the
    same up to `alike`, a change from `sure`, and in between perhaps one. The one rule for the key, the list, Sage's sentences and the
    cards, by the step as it is written: one step had two words, a district's 0.07 "greener" in an answer and "about the same" in the key
    (2027-01-02)."""
    size = round(abs(change), 2)
    return (0, True) if size <= alike else (1 if change > 0 else -1, size >= sure)


@dataclass(frozen=True)
class NdviClass:
    key: str
    label: str
    min_ndvi: float  # inclusive lower bound
    color: str


NDVI_CLASSES: tuple[NdviClass, ...] = (
    NdviClass("bare", "Bare soil or cloud", -1.0, "#e8dfc8"),
    NdviClass("sparse", "Thin plants", 0.1, "#c5c78c"),
    NdviClass("moderate", "Green plants", 0.3, "#8ca86a"),
    NdviClass("dense", "Thick plants", 0.6, "#2c6540"),
)


# Finer steps inside the classes, for a picture that must show where inside a field the plants are weaker. One calm
# scale from sand to deep green, each step darker than the one before (Roger, 2026-12-23: red to green was too bright,
# and red read as damage where the soil was only bare). Light to dark is also what a colour-blind reader can follow.
NDVI_SHADES: tuple[tuple[float, str], ...] = (
    (-1.0, "#e8dfc8"), (0.1, "#d9d0a6"), (0.2, "#c5c78c"), (0.3, "#a9b979"), (0.4, "#8ca86a"), (0.5, "#6c955b"),
    (0.6, "#4a7f4d"), (0.7, "#2c6540"),
)


def ndvi_class(value: Optional[float]) -> Optional[NdviClass]:
    """The class for an NDVI value, or None when there is no value. It goes by the value as it is written, with two digits: 0.598 is
    written 0.60 and was "green plants" in the sentence beside a key that said "Thick plants" (2027-01-02)."""
    if value is None:
        return None
    found = NDVI_CLASSES[0]
    for cls in NDVI_CLASSES:
        if round(float(value), 2) >= cls.min_ndvi:
            found = cls
    return found


def ground_label(cls: NdviClass) -> str:
    """The class's label where cloud has already been left out (a square's own clear look): "Bare soil", not
    "Bare soil or cloud"."""
    return "Bare soil" if cls.key == "bare" else cls.label


def shade_legend(title: str) -> dict[str, Any]:
    """The legend of NDVI_SHADES, cloud left out: each step by its numbers, with the class's words where a class
    begins."""
    items = []
    said = ""
    for i, (low, colour) in enumerate(NDVI_SHADES):
        if i == 0:
            label = f"Below {NDVI_SHADES[1][0]:g}"
        elif i == len(NDVI_SHADES) - 1:
            label = f"{low:g} and above"
        else:
            label = f"{low:g}-{NDVI_SHADES[i + 1][0]:g}"
        cls = ndvi_class(low)
        if cls is not None and cls.key != said:
            said = cls.key
            label += f": {ground_label(cls).lower()}"
        items.append({"label": label, "color": colour})
    return {"title": title, "items": items}


def shade_colour(column: str = "ndvi") -> list[Any]:
    """The map's fill colour of a figure, by NDVI_SHADES: one figure has one colour on every map."""
    colour: list[Any] = ["step", ["coalesce", ["get", column], -1], NDVI_SHADES[0][1]]
    for low, shade in NDVI_SHADES[1:]:
        colour += [low, shade]
    return colour


def _range(i: int) -> str:
    cls = NDVI_CLASSES[i]
    if i == 0:
        return f"below {NDVI_CLASSES[1].min_ndvi:g}"
    if i == len(NDVI_CLASSES) - 1:
        return f"{cls.min_ndvi:g} and above"
    return f"{cls.min_ndvi:g}-{NDVI_CLASSES[i + 1].min_ndvi:g}"


def legend() -> dict[str, Any]:
    return {
        "title": "Greenness (NDVI)",
        "items": [{"key": c.key, "label": c.label, "range": _range(i), "color": c.color}
                  for i, c in enumerate(NDVI_CLASSES)],
    }


def scale_text() -> str:
    """The scale as one sentence, for tool results Sage reads."""
    parts = [f"{_range(i)} = {c.label.lower()}" for i, c in reversed(list(enumerate(NDVI_CLASSES)))]
    return "NDVI values: " + ", ".join(parts) + "."


# How one figure is made of a place, the same for a field, a cell and a district, on the map, in the weekly tables and in Sage's tools.
OF_A_PLACE = "The figure of a place is its middle value: half of its clear land is greener, half less green. Never call it an average."

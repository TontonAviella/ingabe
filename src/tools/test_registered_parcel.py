"""Sage's tool for one registered parcel: what it opens on the map, what it says, and a parcel's land from the satellites."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import date
from typing import Any

import numpy as np
import pytest
import shapely.geometry
from pyproj import Transformer

from src.services import admin_boundaries, land_maps, place_land, registered_parcels as rp, satellite_view as sv
from src.tools import place_view, registered_parcel as tool
from src.tools.pyd import IngabeToolCallMetaArgs

META = IngabeToolCallMetaArgs(user_uuid="user-1", conversation_id=1, map_id="M1", project_id="P1", session=None)
NUMBER = "3/01/01/01/7"
SAID = {"upi": NUMBER, "number": "7", "village": "Murambi", "cell": "Kivumu", "sector": "Ruganda", "district": "Karongi",
        "use": "Agriculture zone", "farm": True, "area_m2": 2725.0, "size": "0.27 ha (2,725 m²)", "at": [29.5, -2.1]}
WIDE, NARROW = shapely.geometry.box(29.5, -2.1, 29.5006, -2.0994), shapely.geometry.box(29.5, -2.1, 29.50003, -2.0994)  # 67 and 3 m wide


@pytest.fixture
def register(monkeypatch):
    """What the land register's map answers, and what the page was told."""
    state: dict[str, Any] = {"outline": WIDE, "told": []}

    async def find(upi, today):
        if isinstance(state["outline"], Exception):
            raise state["outline"]
        return state["outline"] and rp.Parcels(date(2026, 12, 28), [
            {"type": "Feature", "geometry": shapely.geometry.mapping(state["outline"]), "properties": {**SAID, "upi": upi}}])

    @asynccontextmanager
    async def action(conversation_id, description, bounds=None, show_parcel=None):
        state["told"].append((description, bounds, show_parcel))
        yield None

    monkeypatch.setenv("REGISTERED_PARCELS", "1")
    monkeypatch.setattr(rp, "find", find)
    monkeypatch.setattr(tool, "kue_ephemeral_action", action)
    monkeypatch.setattr(place_land, "open_water", lambda outline, grid: np.zeros(grid.shape, dtype=bool))
    return state


def show(number: str) -> dict[str, Any]:
    return asyncio.run(tool.show_registered_parcel(tool.ShowRegisteredParcelArgs(number=number), META))


def test_it_opens_the_parcel_and_says_its_size_and_where_it_lies(register):
    result = show("parcel 3/1/1/1/7")
    assert register["told"] == [("Showing parcel 3/01/01/01/7", [29.5, -2.1, 29.5006, -2.0994], NUMBER)]
    said = tool.reply(result)
    assert said.startswith("**Parcel 3/01/01/01/7 is 0.27 ha (2,725 m²) in the land register.**")
    assert "Murambi village, Kivumu cell, Ruganda sector, Karongi district" in said and "Agriculture zone" in said
    assert said.endswith("Source: National Land Authority's parcel map, read 28 Dec 2026.")
    assert result["not_in_the_public_map"] == "who owns or rents it"


@pytest.mark.parametrize("there, number, says", [
    (None, NUMBER, "The land register's map has no parcel 3/01/01/01/7."),
    (rp.NotRead("away"), NUMBER, "I could not look up parcel 3/01/01/01/7. The land register's map is not answering just now."),
    (WIDE, "Kivumu", "A parcel number looks like"),
])
def test_what_cannot_be_opened_is_said_in_a_plain_line_and_nothing_is_shown(register, there, number, says):
    register["outline"] = there
    assert tool.reply(show(number)).startswith(says) and register["told"] == []


def test_a_parcel_is_a_place_below_the_village(register):
    code = admin_boundaries.unit_code("parcel", NUMBER, {})
    unit = asyncio.run(admin_boundaries.resolve_admin_geometry(**(admin_boundaries.unit_names(code) or {})))
    place = place_land.of_unit(unit)
    assert (code, place.full_name, place.in_words) == (
        "parcel:3/01/01/01/7", "Parcel 3/01/01/01/7 in Murambi, Kivumu, Ruganda, Karongi", "Parcel 3/01/01/01/7")
    # only squares that lie wholly on it: at its edge a square holds the neighbours' plants too
    ground = shapely.geometry.box(*place.outline.bounds)
    rows, cols = np.nonzero(place.counts["plants"].by)
    assert land_maps.counted(place, "plants") == (
        f"The figure is of the {len(rows)} squares of 10 m that lie wholly inside it: those on its edge hold its neighbours' plants too.")
    a, _, c, _, e, f = place.grid.transform
    back = Transformer.from_crs(place.grid.crs, "EPSG:4326", always_xy=True).transform
    corners = [back(c + (col + i) * a, f + (row + j) * e) for row, col in zip(rows, cols) for i in (0, 1) for j in (0, 1)]
    assert len(rows) >= sv.FIELD_SQUARES and all(ground.buffer(1e-8).contains(shapely.geometry.Point(*corner)) for corner in corners)


def test_a_parcel_too_narrow_for_the_satellite_has_no_figure_and_says_why(register):
    register["outline"] = NARROW
    unit = asyncio.run(admin_boundaries.resolve_admin_geometry(parcel=NUMBER))
    with pytest.raises(sv.NoPicture, match=r"Parcel 3/01/01/01/7 is too narrow for the satellite"):
        place_land.of_unit(unit)
    # asked for its plants, Sage opens the parcel all the same
    asked = place_view.ShowPlantsOfAPlaceArgs(name=NUMBER, level="parcel", district=None, sector=None, cell=None, show="plants",
                                              months_back=None, day=None)
    result = asyncio.run(place_view.show_plants_of_a_place(asked, META))
    assert result["status"] == "error" and "too narrow for the satellite" in result["error"]
    assert [parcel for _, _, parcel in register["told"]] == [NUMBER]


def test_a_parcel_that_is_mostly_water_has_no_figure(register, monkeypatch):
    def water(outline, grid):
        wet = np.ones(grid.shape, dtype=bool)
        wet[0, 0] = False  # the square at its corner, part of it the neighbours'
        return wet

    monkeypatch.setattr(place_land, "open_water", water)
    unit = asyncio.run(admin_boundaries.resolve_admin_geometry(parcel=NUMBER))
    with pytest.raises(sv.NoPicture, match=r"lies on the water: too little of it is land for a figure"):
        place_land.of_unit(unit)


def test_a_register_that_is_away_is_not_a_place_that_is_gone(register):
    register["outline"] = rp.NotRead("away")
    assert asyncio.run(admin_boundaries.resolve_admin_geometry(parcel=NUMBER))["away"] is True
    register["outline"] = None
    assert "away" not in asyncio.run(admin_boundaries.resolve_admin_geometry(parcel=NUMBER))

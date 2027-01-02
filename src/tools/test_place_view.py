"""Sage's tool for the plants of a village, cell, sector or district: which place is meant, what goes on the map, and the words."""

from __future__ import annotations

import asyncio
import threading
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date
from typing import Any

import numpy as np
import pytest
from dateutil.relativedelta import relativedelta
import shapely

from src.services import land_days, land_maps, place_land as pl, satellite_layers, satellite_view as sv
from src.tools import place_view as tool
from src.tools.pyd import IngabeToolCallMetaArgs, tool_from
from src.tools.satellite_view import reply

META = IngabeToolCallMetaArgs(user_uuid="user-1", conversation_id=1, map_id="M1", project_id="P1", session=None)
CELL = {"district": "Karongi", "sector": "Ruganda"}
FOUND = {"status": "success", "admin_level": "cell", "admin_name": "Kivumu", "within": CELL, "feature_count": 1}
OUTLINE = shapely.geometry.mapping(shapely.box(29.52, -2.03, 29.54, -2.01))
TODAY = date(2026, 12, 24)
READ = {date(2026, 12, 22): 0.62, date(2026, 11, 29): 0.52, date(2025, 12, 24): 0.55}


@pytest.fixture(autouse=True)
def dry_land(monkeypatch):
    monkeypatch.setattr(pl, "open_water", lambda outline, grid: np.zeros(grid.shape, dtype=bool))


@pytest.fixture
def world(monkeypatch):
    """The names the country has, what the satellite saw of the place, and what the map was told."""
    state: dict[str, Any] = {"found": dict(FOUND), "asked": [], "told": [], "rest": [], "put": None, "read": dict(READ), "drawn": True}

    @asynccontextmanager
    async def read_connection():
        yield None

    async def resolve(conn, args):
        state["args"] = args
        return state["found"]

    async def geometry(conn=None, **names):
        state["names"] = names
        return {**state["found"], "geometry": OUTLINE}

    def for_question(place, today, asked=(), measure="plants"):
        if isinstance(state["read"], Exception):
            raise state["read"]
        state["asked"].append(list(asked))
        there = tuple(state["read"])
        return pl.Seen(place, pl.Days((), (), np.zeros((0, 1), dtype=np.uint8), ()), there, {measure: picture(place, None, there[0], measure)} if there else {}, False)

    def picture(place, days, day, measure="plants"):
        return pl.Picture((day,), False, np.where(place.land, state["read"][day], np.nan).astype(np.float32), 1.0)

    async def put(keys, land, **where):
        state["put"], state["put_keys"] = where, keys
        return [satellite_layers.OnMap("Lnew", "Plants (NDVI) - Kivumu cell", satellite_layers.PLANTS_KIND, False, None)] if state["drawn"] else []

    @asynccontextmanager
    async def action(conversation_id, description, layer_id=None, update_style_json=False, bounds=None, show_land_map=None):
        state["told"].append((description, layer_id, show_land_map))
        yield None

    class Today(date):
        @classmethod
        def today(cls):
            return TODAY

    monkeypatch.setattr(tool, "date", Today)
    monkeypatch.setattr(tool, "_late", {})
    monkeypatch.setattr(land_days, "_read", type(land_days._read)(maxsize=8, ttl=60))
    monkeypatch.setattr(tool, "get_async_read_connection", read_connection)
    monkeypatch.setattr(tool.admin_boundaries, "resolve_admin_boundary", resolve)
    monkeypatch.setattr(tool.admin_boundaries, "resolve_admin_geometry", geometry)
    monkeypatch.setattr(pl, "for_question", for_question)
    monkeypatch.setattr(pl, "picture", picture)
    monkeypatch.setattr(pl, "start_reading_others", lambda seen, today: state["rest"].append(f"the other maps of {seen.place.name}") or True)
    monkeypatch.setattr(pl, "start_reading_months", lambda place, today: state["rest"].append(f"the months of {place.name}") or True)
    monkeypatch.setattr(land_maps, "put", put)
    monkeypatch.setattr(tool, "kue_ephemeral_action", action)
    return state


async def _ask(**asked: Any) -> dict[str, Any]:
    plain = {"name": "Kivumu", "level": "cell", "district": None, "sector": None, "cell": None, "show": "plants", "months_back": None, "day": None}
    return await tool.show_plants_of_a_place(tool.ShowPlantsOfAPlaceArgs(**{**plain, **asked}), META)


def test_sage_can_be_given_this_tool():
    made = tool_from(tool.show_plants_of_a_place, tool.ShowPlantsOfAPlaceArgs)
    assert made["function"]["name"] == tool.TOOL_NAME


@pytest.mark.anyio
async def test_a_cell_is_read_on_its_newest_clear_day_and_put_on_the_map(world):
    result = await _ask()
    assert world["names"] == {"district": "Karongi", "sector": "Ruganda", "cell": "Kivumu"}
    assert world["put"]["photo_layer_id"] == "cell:Karongi:Ruganda:Kivumu" and world["put"]["photo_name"] == "Kivumu cell in Ruganda, Karongi"
    assert world["told"] == [("Showing Kivumu cell", "Lnew", {"photo": "cell:Karongi:Ruganda:Kivumu", "kind": "satellite_plants"})]
    assert world["rest"] == ["the other maps of Kivumu cell", "the months of Kivumu cell"]  # behind the answer
    said = reply(result)
    assert said.startswith("**Kivumu cell in Ruganda, Karongi reads 0.62 in greenness (NDVI) at a typical place on 22 December")
    assert "Sources: Sentinel-2, 10 m squares" in said and "Growth, leaf water, soil moisture and slope are one tap away." in said


@pytest.mark.anyio
async def test_the_map_the_question_asks_for_is_the_one_that_shows(world):
    """One map at a time: the others are one tap away, and are read behind the answer."""
    world["read"] = {day: value / 2 for day, value in READ.items()}
    result = await _ask(show="leaf_water")
    assert world["put_keys"] == ["leaf_water"] and len(world["rest"]) == 2
    assert (result["showing"], result["one_tap_away"], result["sources"]) == (
        "Leaf water", ["Plants", "Growth", "Soil moisture", "Slope"], ["Leaf water: Sentinel-2, 20 m squares."])
    said = reply(result)
    assert said.startswith("**The leaf water index (NDMI) of Kivumu cell in Ruganda, Karongi reads 0.31 at a typical place on 22 December: much water")
    assert "Plants, growth, soil moisture and slope are one tap away." in said
    then = await _ask(show="leaf_water", months_back=[1])
    assert then["compared"][0]["key"] == "leaf_water" and "read 0.26 on 29 Nov and reads 0.31 on 22 Dec" in then["compared"][0]["sentences"][0]


@pytest.mark.anyio
async def test_a_map_the_place_cannot_have_is_not_offered(world, monkeypatch):
    """Under a narrow parcel Sage said that its leaf water was one tap away, and the tap answered that there can be none (2027-01-02)."""
    of_unit = pl.of_unit
    monkeypatch.setattr(pl, "of_unit", lambda unit: replace(of_unit(unit), cannot={"leaf_water": pl.NO_LEAF_WATER}))
    result = await _ask()
    assert result["one_tap_away"] == ["Growth", "Soil moisture", "Slope"] and "Growth, soil moisture and slope are one tap away." in reply(result)


@pytest.mark.anyio
async def test_the_soil_of_a_place_is_told_with_its_ten_days_and_what_its_scale_means(world, monkeypatch):
    def soil(place, today, day=None):
        return pl.Picture((date(2026, 11, 11) if day else date(2026, 12, 11),), False, np.where(place.land, 70.0 if day else 88.0, np.nan).astype(np.float32), 1.0, day is None)

    monkeypatch.setattr(pl, "soil", soil)
    monkeypatch.setattr(pl, "for_question", lambda place, today, asked=(), measure="plants": pl.Seen(
        place, pl.NO_DAYS, (), {measure: soil(place, today)}, False))
    said = reply(await _ask(show="soil_moisture"))
    assert said.startswith("**The soil of Kivumu cell in Ruganda, Karongi reads 88% at a typical place for 11-20 Dec") and "wet soil" in said
    assert "At 0% plants wilt" in said and "first estimate" in said and "Sources: FAO WaPOR, 100 m squares" in said
    result = await _ask(show="soil_moisture", months_back=[1])
    assert "drier" not in result["compared"][0]["sentences"][0] and "70%" in result["compared"][0]["sentences"][0]
    assert world["told"][-1][2]["day"] == "2026-11-11"  # a month before the newest ten days


@pytest.mark.anyio
async def test_an_earlier_time_is_told_beside_the_newest_with_both_dates(world):
    result = await _ask(months_back=[1, 12])
    # the weeks so long before today are read at once with the newest; what is told is counted from the newest picture
    assert world["asked"] == [[TODAY - relativedelta(months=1), TODAY - relativedelta(months=12)], [date(2026, 11, 22), date(2025, 12, 22)]]
    sentences = result["compared"][0]["sentences"]
    assert sentences == ["Kivumu cell in Ruganda, Karongi read 0.52 on 29 Nov and reads 0.62 on 22 Dec: greener.",
                         "Kivumu cell in Ruganda, Karongi read 0.55 on 24 Dec 2025 and reads 0.62 on 22 Dec: perhaps greener."]
    assert world["told"][0][2] == {"photo": "cell:Karongi:Ruganda:Kivumu", "kind": "satellite_plants", "day": "2026-11-29"}
    said = reply(result)
    assert said.startswith("**Kivumu cell in Ruganda, Karongi read 0.52 on 29 Nov") and "All its land is counted, forest and towns too." in said


@pytest.mark.anyio
async def test_last_month_is_not_the_month_before_it_when_clouds_hid_the_place_since(world):
    """Seen live on 24 December 2026: a sector last seen on 29 November showed 23 October for "last month"."""
    world["read"] = {date(2026, 11, 29): 0.63, date(2026, 10, 23): 0.50}
    result = await _ask(months_back=[1])
    assert "day" not in world["told"][0][2] and result["map_shows"] == "29 Nov"
    said = reply(result)
    assert said.startswith("**Kivumu cell in Ruganda, Karongi read 0.50 on 23 Oct and reads 0.63 on 29 Nov: greener.**")
    assert "The newest reading, 29 Nov, is itself from last month." in said and "The map shows plants, 29 Nov:" in said


@pytest.mark.anyio
async def test_a_day_that_is_the_newest_itself_is_told_with_its_figure(world):
    said = reply(await _ask(day=date(2026, 12, 20)))
    assert said.startswith("**Kivumu cell in Ruganda, Karongi reads 0.62 on 22 Dec.**") and "The reading nearest to 20 Dec is the newest one." in said


@pytest.mark.anyio
@pytest.mark.parametrize("found, says", [
    ({"status": "ambiguous", "admin_level": "sector", "admin_name": "Remera", "match_count": 4, "candidates": []}, "ambiguous"),
    ({"status": "not_found", "error": "There is no Rwanda cell named 'Kivum'. Did you mean Kivumu?"}, "not_found"),
    ({**FOUND, "admin_level": "province", "admin_name": "East", "within": {}}, "error"),
    ({**FOUND, "feature_count": 9}, "error")])
async def test_a_place_that_is_not_one_place_is_never_guessed(world, found, says):
    world["found"] = found
    assert (await _ask())["status"] == says
    assert world["asked"] == [] and world["put"] is None


@pytest.mark.anyio
async def test_no_clear_picture_and_a_reading_that_failed_are_said_and_nothing_goes_on_the_map(world):
    world["read"] = {}
    assert "has not seen enough of Kivumu cell without clouds" in (await _ask())["error"]
    world["read"] = sv.NoPicture("The satellite archive could not be searched just now.")
    assert (await _ask())["error"] == "The satellite archive could not be searched just now."
    world["read"] = RuntimeError("a path and a secret")
    failed = (await _ask())["error"]
    assert "could not be made just now" in failed and "secret" not in failed
    assert world["put"] is None and world["told"] == []


@pytest.mark.anyio
async def test_the_words_hold_when_the_map_could_not_be_drawn(world):
    world["drawn"] = False
    result = await _ask()
    assert "I could not draw the plants map just now; the numbers above still hold." in reply(result)


def test_a_place_is_known_by_all_its_names():
    code = tool.admin_boundaries.unit_code("cell", "Kivumu", CELL)
    assert code == "cell:Karongi:Ruganda:Kivumu"
    assert tool.admin_boundaries.unit_names(code) == {"district": "Karongi", "sector": "Ruganda", "cell": "Kivumu"}
    for other in ("LTESTAAAAAAA", "", "cell:Karongi:Kivumu", "cell:Karongi::Kivumu", "province:East"):
        assert tool.admin_boundaries.unit_names(other) is None


def test_a_layer_keeps_the_day_it_was_drawn_on_as_its_newest(monkeypatch, tmp_path):
    """Somebody else asks about the same cell a week later: the first person's map still shows the day before, and says so."""
    monkeypatch.setattr(pl.kept_files, "ROOT", tmp_path)
    place = pl.place("Kivumu cell", shapely.geometry.shape(OUTLINE))
    monkeypatch.setattr(pl, "kept_days", lambda _: pl.Days(((date(2025, 11, 1), date(2026, 12, 29)),), (), np.zeros((0, 1), dtype=np.uint8), ()))
    monkeypatch.setattr(pl, "offered", lambda *_: [date(2026, 12, 29), *READ])
    monkeypatch.setattr(pl, "_picture", lambda place, days, when, measure, read_it, drawn=(): pl.Picture(tuple(drawn), False, np.where(
        place.land, 0.62, np.nan).astype(np.float32), 1.0))
    today = date(2026, 12, 30)
    land = land_maps.of_place(pl.ready(place, today, "plants", [date(2026, 12, 22)]), today)
    listed = land_days.listed(land, "plants")
    assert listed["newest"] == "22 Dec" and [one["day"] for one in listed["days"]] == ["2026-11-29", "2025-12-24"]
    assert "reading" not in listed  # the last days are never settled: they do not make it unread
    part = replace(land, place=replace(land.place, whole=False))  # type: ignore[type-var]
    assert land_days.listed(part, "plants")["reading"] is True


@pytest.mark.anyio
async def test_a_slow_place_is_said_after_a_while_and_whoever_asks_next_finds_the_same_reading(world, monkeypatch):
    go, begun = threading.Event(), []
    read = pl.for_question

    def slow(*asked, **more):
        begun.append(1)
        go.wait(10)
        return read(*asked, **more)

    monkeypatch.setattr(pl, "for_question", slow)
    monkeypatch.setattr(tool, "WAIT_S", 0.1)
    first = await _ask()
    assert first["status"] == "reading" and "still reading the satellite's pictures of Kivumu cell" in reply(first)
    assert world["put"] is None and world["told"] == []
    go.set()
    monkeypatch.setattr(tool, "WAIT_S", 10)
    assert (await _ask())["status"] == "success" and len(begun) == 1


@pytest.mark.anyio
async def test_a_slow_reading_that_fails_in_the_end_is_said_once_and_then_tried_again(world, monkeypatch):
    """Else "ask again in a minute" would be said for ever about a place that cannot be read."""
    go = threading.Event()

    def fails(*_, **__):
        go.wait(10)
        raise sv.NoPicture("The satellite archive could not be searched just now.")

    read = pl.for_question
    monkeypatch.setattr(pl, "for_question", fails)
    monkeypatch.setattr(tool, "WAIT_S", 0.1)
    assert (await _ask())["status"] == "reading"
    go.set()
    for _ in range(100):
        if tool._late:
            break
        await asyncio.sleep(0.05)
    monkeypatch.setattr(pl, "for_question", read)
    monkeypatch.setattr(tool, "WAIT_S", 10)
    assert (await _ask())["error"] == "The satellite archive could not be searched just now."
    assert (await _ask())["status"] == "success"

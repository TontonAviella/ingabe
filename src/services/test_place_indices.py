"""The six indices of places: the right days, the right place, off the loop, and what is missing said (needs PostGIS)."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.services import legacy_tool_shim as shim
from src.services import place_indices, satellite_live
from src.services.deafrica_stac import AGRI_INDICES
from src.structures import get_async_db_connection

TAG = "".join(chr(ord("a") + int(digit, 16)) for digit in uuid.uuid4().hex[:8])
EAST, WEST, SAME, TWICE, LONE = (f"{word}{TAG}" for word in ("East", "West", "Same", "Twice", "Lone"))
TODAY = date.today()


def _square(west: float) -> str:
    return f"ST_Multi(ST_GeomFromText('POLYGON(({west} -2,{west + 0.01} -2,{west + 0.01} -1.99,{west} -1.99,{west} -2))', 4326))"


@asynccontextmanager
async def the_country():
    """Two districts; in each a cell SAME; in EAST two cells TWICE and one LONE. Undone afterwards."""
    async with get_async_db_connection() as conn:
        transaction = conn.transaction()
        await transaction.start()
        try:
            cells = ((SAME, "a", EAST, 30.0), (TWICE, "a", EAST, 30.1), (TWICE, "b", EAST, 30.2), (LONE, "a", EAST, 30.3), (SAME, "a", WEST, 31.0))
            for name, sector, district, west in cells:
                await conn.execute(f"INSERT INTO rwanda_cell_boundaries (cell_name, sector_name, district_name, geom) VALUES ($1, $2, $3, {_square(west)})",
                                   name, sector, district)
            yield conn
        finally:
            await transaction.rollback()


@pytest.fixture
def read(monkeypatch):
    """The archive: what was asked of it, and its answer by the western edge of the place."""
    asked = SimpleNamespace(of=[], clear=0.9, slow=0.0, value=lambda west: round(west - 30, 2) + 0.2)

    def stats(*, geometry, date_from, date_to):
        time.sleep(asked.slow)
        west = min(x for x, _ in geometry["coordinates"][0][0])
        asked.of.append((round(west, 2), date_from, date_to))
        middle = dict.fromkeys(AGRI_INDICES, asked.value(west))
        return {"backend": "deafrica", "clear_share": asked.clear, "middle": middle,
                "intervals": [{index: {"middle": value, "valid_pixels": 100} for index, value in middle.items()}]}
    monkeypatch.setattr(satellite_live.satellite_analytics, "get_agri_stats", stats)
    return asked


async def _keep(conn, name, district, week, ndvi, days_ago=0):
    await conn.execute("INSERT INTO agri_indices_cache (admin_level, admin_name, parent_name, week_start, ndvi_mean, valid_pixels, computed_at) "
                       "VALUES ('cell', $1, $2, $3, $4, 10, now() - make_interval(days => $5))", name, district, week, ndvi, days_ago)


def _told(found):
    return {(row["name"], row["district"], row["key"]): row["ndvi_mean"] for row in found.rows}


@pytest.mark.anyio
async def test_two_places_of_one_name_have_their_own_figures(read):
    """Until 2027-01-01 what was kept of one was told of the other."""
    async with the_country() as country:
        await _keep(country, SAME, EAST, TODAY - timedelta(days=7), 0.61)
        found = await place_indices.of_places(country, "cell", SAME, None, None, None)
        assert {district: value for (_, district, _), value in _told(found).items()} == {EAST: 0.61, WEST: pytest.approx(1.2)}
        assert found.kept == 1 and [west for west, *_ in read.of] == [31.0]


@pytest.mark.anyio
async def test_two_cells_of_one_name_in_one_district_are_read_each_and_kept_for_neither(read):
    async with the_country() as country:
        await _keep(country, TWICE, EAST, TODAY - timedelta(days=7), 0.9)
        found = await place_indices.of_places(country, "cell", TWICE, EAST, None, None)
        assert sorted(_told(found).values()) == [pytest.approx(0.3), pytest.approx(0.4)]
        assert await country.fetchval("SELECT count(*) FROM agri_indices_cache WHERE admin_name = $1", TWICE) == 1


@pytest.mark.anyio
async def test_a_past_week_is_answered_by_that_week_and_never_kept_as_this_one(read):
    """Asked about October, the answer was this week's; and October's reading was then told as this week's for seven days."""
    async with the_country() as country:
        await _keep(country, LONE, EAST, TODAY - timedelta(days=7), 0.8)
        past = TODAY - timedelta(days=80)
        found = await place_indices.of_places(country, "cell", LONE, None, past, past + timedelta(days=7))
        assert [(row["ndvi_mean"], row["date_from"]) for row in found.rows] == [(pytest.approx(0.5), past.isoformat())]
        now = await place_indices.of_places(country, "cell", LONE, None, None, None)
        assert [(row["ndvi_mean"], row["source"]) for row in now.rows] == [(0.8, "kept")] and len(read.of) == 1
        await _keep(country, LONE, EAST, past, 0.55, days_ago=73)  # the nightly job's week of then
        found = await place_indices.of_places(country, "cell", LONE, None, past, past + timedelta(days=7))
        assert [(row["ndvi_mean"], row["source"]) for row in found.rows] == [(0.55, "kept")]


@pytest.mark.anyio
@pytest.mark.parametrize("clear_share, kept", [(0.29, None), (0.3, 0.5)])
async def test_this_week_is_kept_for_the_next_question_by_the_nightly_rule(read, clear_share, kept):
    """A sliver of a place does not describe it: kept as not known, and looked at again at the next pass."""
    async with the_country() as country:
        read.clear = clear_share
        first = await place_indices.of_places(country, "cell", LONE, None, None, None)
        again = await place_indices.of_places(country, "cell", LONE, None, None, None)
        for found in (first, again):
            assert [row["ndvi_mean"] for row in found.rows] == [kept if kept is None else pytest.approx(kept)]
        assert len(read.of) == 1 and again.kept == 1
        if kept is None:
            await country.execute("UPDATE agri_indices_cache SET computed_at = now() - interval '37 hours' WHERE admin_name = $1", LONE)
            await place_indices.of_places(country, "cell", LONE, None, None, None)
            assert len(read.of) == 2


@pytest.mark.anyio
async def test_others_are_answered_meanwhile_and_what_was_not_read_is_said(read, monkeypatch):
    async with the_country() as country:
        read.slow = 0.5
        monkeypatch.setattr(place_indices, "DEADLINE_S", 0.2)
        ticks = 0

        async def other_requests():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.02)
                ticks += 1
        others = asyncio.create_task(other_requests())
        found = await place_indices.of_places(country, "cell", TAG, EAST, None, None)
        others.cancel()
        assert ticks >= 5 and not found.rows
        assert f"{LONE} ({EAST})" in found.note() and "unknown, not zero" in found.note()
        monkeypatch.setattr(place_indices, "MOST_READ", 1)
        monkeypatch.setattr(place_indices, "DEADLINE_S", 5)
        found = await place_indices.of_places(country, "cell", TAG, EAST, None, None)
        assert len(found.rows) == 1 and len(found.not_read) == 3 and found.places == 4


@pytest.mark.anyio
async def test_the_layer_holds_the_places_asked_and_none_of_their_namesakes(read, monkeypatch):
    """It was joined by name alone: one cell asked for, every cell of that name in the country drawn."""
    async with the_country() as country:
        @asynccontextmanager
        async def shown(*_, bounds, **__):
            moved.append(bounds)
            yield
        from src.routes import message_routes, websocket

        moved: list = []
        monkeypatch.setattr(message_routes, "_ensure_rwanda_postgis_connection", AsyncMock(return_value="C1"))
        monkeypatch.setattr(websocket, "kue_ephemeral_action", shown)
        monkeypatch.setattr(shim.map_versions, "add_layers", AsyncMock())
        written = []

        class Conn:
            fetch, fetchrow, fetchval = country.fetch, country.fetchrow, country.fetchval

            async def execute(self, sql, *args):
                if "agri_indices_cache" in sql:
                    return await country.execute(sql, *args)
                written.append((sql, args))
        ctx = SimpleNamespace(conn=Conn(), arguments={"admin_level": "cell", "name": SAME, "district": WEST}, project_id="P1", user_id="u", map_id="M1", conversation_id=1)
        told = await shim._handle_get_agri_indices(ctx)
        assert [(row["name"], row["district"], row["ndvi"]) for row in told["agri_indices"]] == [(SAME, WEST, pytest.approx(1.2))]
        (_, layer), (_, style), *_ = written
        places = await country.fetch(f"SELECT name, ndvi, ST_XMin(geom) AS west FROM ({layer[5]}) AS drawn")
        assert [(p["name"], p["ndvi"], p["west"]) for p in places] == [(SAME, pytest.approx(1.2), 31.0)]
        assert moved == [[31.0, -2.0, pytest.approx(31.01), pytest.approx(-1.99)]] and layer[8] == moved[0]
        colour = json.loads(style[2])[0]["paint"]["fill-color"]
        stops = colour[3::2]
        assert colour[0] == "step" and stops == sorted(set(stops))  # one place made a scale from a value to itself, which a map refuses


@pytest.mark.anyio
async def test_an_unknown_place_or_a_wrong_day_is_said_in_words(read):
    async with the_country() as country:
        def ctx(**arguments):
            return SimpleNamespace(conn=country, arguments=arguments)
        assert "fits that name" in (await shim._handle_get_agri_indices(ctx(admin_level="cell", name=f"Nowhere{TAG}")))["message"]
        assert "comes after" in (await shim._handle_get_agri_indices(ctx(admin_level="cell", date_from="2026-12-10", date_to="2026-12-01")))["error"]
        assert (await shim._handle_get_agri_indices(ctx(admin_level="village")))["status"] == "error" and not read.of


def test_a_place_too_cloudy_to_tell_is_not_drawn_as_bare_ground():
    row = {"key": "1", **{f"{index}_mean": None for index in AGRI_INDICES}, "ndvi_mean": 0.5}
    assert "('1',0.5::float8,NULL::float8" in place_indices.drawing("cell", [row])

"""resolve_admin_boundary: asked for one unit, deliver that unit or nothing.

A name shared by several units, a parent that does not exist, or a unit that is not where the
parents say must not draw anything; exactly one match draws exactly one polygon. Each test seeds
a few boundary rows inside a transaction that is rolled back, with names namespaced by RUN_TAG so
parallel workers never collide.
"""

import itertools
import uuid
from contextlib import asynccontextmanager

import pytest

from src.dependencies.sage_routing import build_admin_boundary_tool_args
from src.services.admin_boundaries import one_place, place_asked_for, places_named, resolve_admin_boundary

RUN_TAG = "".join(chr(ord("a") + int(digit, 16)) for digit in uuid.uuid4().hex[:8])  # letters: no place has a digit in its name
DA, DB = f"Da{RUN_TAG}", f"Db{RUN_TAG}"
SHARED, ONLY = f"Shared{RUN_TAG}", f"Only{RUN_TAG}"
CSAME, CONE = f"Csame{RUN_TAG}", f"Cone{RUN_TAG}"
VSAME, VONE = f"Vsame{RUN_TAG}", f"Vone{RUN_TAG}"


def _square(i: int) -> str:
    x = 30 + i * 0.02
    return f"ST_GeomFromText('POLYGON(({x} -2,{x + 0.01} -2,{x + 0.01} -1.99,{x} -1.99,{x} -2))', 4326)"


@asynccontextmanager
async def seeded():
    """District DA has sectors SHARED and ONLY; district DB has another SHARED.
    Cell CSAME is in ONLY/DA and in SHARED/DA; cell CONE is in SHARED/DB.
    Village VSAME is in CSAME/ONLY/DA and in CONE/SHARED/DB; VONE is in CSAME/SHARED/DA."""
    from src.structures import get_async_db_connection

    async with get_async_db_connection() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            if await conn.fetchval("SELECT to_regclass('rwanda_province_boundaries') IS NULL"):  # the app makes it with the first map
                await conn.execute("CREATE VIEW rwanda_province_boundaries AS "
                                   "SELECT NULL::text AS province, geom FROM rwanda_district_boundaries WHERE false")
            for i, d in enumerate((DA, DB)):
                await conn.execute(f"INSERT INTO rwanda_district_boundaries (district, geom) VALUES ($1, {_square(i)})", d)
            for i, (s, d) in enumerate(((SHARED, DA), (ONLY, DA), (SHARED, DB))):
                await conn.execute(
                    f"INSERT INTO rwanda_sector_boundaries (sector_name, district_name, geom) VALUES ($1, $2, {_square(i)})",
                    s, d,
                )
            for i, (c, s, d) in enumerate(((CSAME, ONLY, DA), (CSAME, SHARED, DA), (CONE, SHARED, DB))):
                await conn.execute(
                    "INSERT INTO rwanda_cell_boundaries (cell_name, sector_name, district_name, geom) "
                    f"VALUES ($1, $2, $3, {_square(i)})", c, s, d,
                )
            for i, (v, c, s, d) in enumerate(
                ((VSAME, CSAME, ONLY, DA), (VSAME, CONE, SHARED, DB), (VONE, CSAME, SHARED, DA))
            ):
                await conn.execute(
                    "INSERT INTO rwanda_village_boundaries (village_name, cell_name, sector_name, district_name, geom) "
                    f"VALUES ($1, $2, $3, $4, {_square(i)})", v, c, s, d,
                )
            yield conn
        finally:
            await tr.rollback()


async def _drawn(conn, result) -> list:
    """The rows the map layer would draw: its stored query, run as the layer runs it."""
    return await conn.fetch(result["query"])


@pytest.mark.asyncio
async def test_one_district_draws_one_polygon() -> None:
    async with seeded() as conn:
        result = await resolve_admin_boundary(conn, {"admin_level": "district", "name": DA.lower()})
        rows = await _drawn(conn, result)
    assert result["status"] == "success" and result["feature_count"] == 1
    assert [r["district"] for r in rows] == [DA]


@pytest.mark.asyncio
async def test_a_shared_sector_name_draws_nothing_and_says_where_each_is() -> None:
    async with seeded() as conn:
        result = await resolve_admin_boundary(conn, {"admin_level": "sector", "name": SHARED})
    assert result["status"] == "ambiguous"
    assert "query" not in result, "nothing is drawn"
    assert result["match_count"] == 2
    assert sorted(c["district"] for c in result["candidates"]) == [DA, DB]


@pytest.mark.asyncio
async def test_the_sector_with_its_district_draws_only_that_sector() -> None:
    async with seeded() as conn:
        result = await resolve_admin_boundary(conn, {"admin_level": "sector", "name": SHARED, "district": DB})
        rows = await _drawn(conn, result)
    assert result["status"] == "success"
    assert result["within"] == {"district": DB}
    assert [(r["sector_name"], r["district_name"]) for r in rows] == [(SHARED, DB)]


@pytest.mark.asyncio
async def test_a_cell_name_twice_in_one_district_needs_its_sector() -> None:
    async with seeded() as conn:
        two = await resolve_admin_boundary(conn, {"admin_level": "cell", "name": CSAME, "district": DA})
        one = await resolve_admin_boundary(conn, {"admin_level": "cell", "name": CSAME, "district": DA, "sector": ONLY})
        rows = await _drawn(conn, one)
    assert two["status"] == "ambiguous" and "query" not in two
    assert two["given"] == {"district": DA}
    assert sorted(c["sector"] for c in two["candidates"]) == sorted([ONLY, SHARED])
    assert one["status"] == "success"
    assert [(r["cell_name"], r["sector_name"]) for r in rows] == [(CSAME, ONLY)]


@pytest.mark.asyncio
async def test_a_village_with_its_cell_sector_and_district_draws_one_village() -> None:
    async with seeded() as conn:
        result = await resolve_admin_boundary(
            conn,
            {"admin_level": "village", "name": VSAME, "cell": CONE, "sector": SHARED, "district": DB},
        )
        rows = await _drawn(conn, result)
    assert result["status"] == "success" and result["feature_count"] == 1
    assert result["within"] == {"cell": CONE, "sector": SHARED, "district": DB}
    assert [(r["village_name"], r["district_name"]) for r in rows] == [(VSAME, DB)]


@pytest.mark.asyncio
async def test_a_unique_village_needs_no_parents() -> None:
    async with seeded() as conn:
        result = await resolve_admin_boundary(conn, {"admin_level": "village", "name": VONE})
        rows = await _drawn(conn, result)
    assert result["status"] == "success"
    assert result["within"] == {"cell": CSAME, "sector": SHARED, "district": DA}
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_a_unit_named_in_a_sector_is_looked_for_below_sectors() -> None:
    """"CONE in SHARED sector": the unit is a cell or village, never a sector called CONE."""
    async with seeded() as conn:
        result = await resolve_admin_boundary(conn, {"admin_level": "auto", "name": CONE, "sector": SHARED})
    assert result["status"] == "success" and result["admin_level"] == "cell"


@pytest.mark.asyncio
async def test_a_misspelt_parent_draws_nothing_and_suggests_the_real_name() -> None:
    async with seeded() as conn:
        result = await resolve_admin_boundary(
            conn, {"admin_level": "sector", "name": SHARED, "district": DA + "x"}
        )
    assert result["status"] == "not_found" and "query" not in result
    assert f"no district named {DA + 'x'!r}" in result["error"]
    assert f"Did you mean {DA}" in result["error"]


@pytest.mark.asyncio
async def test_a_unit_not_in_the_named_parent_says_where_it_is() -> None:
    async with seeded() as conn:
        result = await resolve_admin_boundary(conn, {"admin_level": "sector", "name": ONLY, "district": DB})
    assert result["status"] == "not_found" and "query" not in result
    assert f"no sector named {ONLY!r} in {DB} district" in result["error"]
    assert f"{ONLY} sector ({DA} district)" in result["error"]


@pytest.mark.asyncio
async def test_an_unknown_name_draws_nothing() -> None:
    async with seeded() as conn:
        result = await resolve_admin_boundary(conn, {"admin_level": "village", "name": f"Nowhere{RUN_TAG}"})
    assert result["status"] == "not_found" and "query" not in result
    assert "There is no Rwanda village named" in result["error"]


@pytest.mark.asyncio
async def test_the_cells_of_a_shared_sector_name_ask_which_sector() -> None:
    async with seeded() as conn:
        which = await resolve_admin_boundary(conn, {"admin_level": "cell", "name": "*", "sector": SHARED})
        da = await resolve_admin_boundary(conn, {"admin_level": "cell", "name": "*", "sector": SHARED, "district": DA})
        rows = await _drawn(conn, da)
    assert which["status"] == "ambiguous" and "query" not in which
    assert which["units_of"] == "cell" and which["admin_level"] == "sector"
    assert sorted(c["district"] for c in which["candidates"]) == [DA, DB]
    assert da["status"] == "success" and da["feature_count"] == 1
    assert [(r["cell_name"], r["district_name"]) for r in rows] == [(CSAME, DA)]


# place_asked_for: a request in a person's own words, read against the register. 2026-12-27: "Show me Gahondo from Nyanza on
# map" was answered "There is no Rwanda province, district, sector, cell or village named 'Gahondo from Nyanza on map'".

async def _asked(conn, text: str):
    args = build_admin_boundary_tool_args(text)
    assert args is not None, f"the quick reader does not take {text!r}"
    return await place_asked_for(conn, text, args)


@pytest.mark.asyncio
@pytest.mark.parametrize("text, level, within", [
    (f"Show me {CONE} from {DB} on map", "cell", {"sector": SHARED, "district": DB}),
    (f"please show me {CONE.lower()} in {SHARED} on my map", "cell", {"sector": SHARED, "district": DB}),
    (f"show me {VSAME} from {ONLY}", "village", {"cell": CSAME, "sector": ONLY, "district": DA}),
    (f"show me the village of {VONE} from {DA}", "village", {"cell": CSAME, "sector": SHARED, "district": DA}),
    (f"Show me {ONLY} from Rwanda", "sector", {"district": DA}),
    # Said after "on map", where it was cut off with the map: the wrong place of that name would have been drawn.
    (f"Show me {CONE} on map from {SHARED}", "cell", {"sector": SHARED, "district": DB}),
    (f"show me {CONE.lower()}'s location", "cell", {"sector": SHARED, "district": DB}),
], ids=itertools.count())
async def test_a_place_is_found_in_a_persons_own_words(text, level, within) -> None:
    async with seeded() as conn:
        found = await _asked(conn, text)
    assert found is not None and found["status"] == "success", found
    assert found["admin_level"] == level and found["within"] == within and found["feature_count"] == 1


@pytest.mark.asyncio
async def test_a_name_that_is_several_places_is_asked_about() -> None:
    async with seeded() as conn:
        found = await _asked(conn, f"Show me {CSAME} from {DA} on map")
    assert found["status"] == "ambiguous" and "query" not in found
    assert sorted(c["sector"] for c in found["candidates"]) == sorted([ONLY, SHARED])


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "show me my farm", "show me everything", "show me the best place for maize", f"show me something in {DA}",
    f"show me {CONE} and {ONLY}", f"show me the farm of {ONLY}", "show me site", f"show me {CONE} to {ONLY}",
    # The whole of a place is not the answer to a question about a part of it.
    f"show me my village in {DA}", f"where is my place in {DA}", f"show me the area in {ONLY}",
], ids=itertools.count())
async def test_words_that_are_no_place_are_left_to_sage(text) -> None:
    async with seeded() as conn:
        assert await _asked(conn, text) is None


@pytest.mark.asyncio
async def test_only_a_name_like_a_real_one_is_told_there_is_no_such_place() -> None:
    async with seeded() as conn:
        found = await _asked(conn, f"show me {ONLY}x")
    assert found["status"] == "not_found" and f"Did you mean {ONLY}" in found["error"]


@pytest.mark.asyncio
async def test_sage_is_told_what_a_named_place_is() -> None:
    async with seeded() as conn:
        assert await places_named(conn, f"Because {CONE} is something in {DB}") == (
            [f"{CONE}, {DB} = {CONE} cell, {SHARED} sector, {DB} district"], [CONE.lower(), DB.lower()])
        [what], names = await places_named(conn, f"how is the soil in {SHARED}")
        assert what.startswith(f"{SHARED} = 2 sectors are called") and DA in what and DB in what and names == [SHARED.lower()]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "That's not true",
    "is this site sure to be safe?",  # names of the register that are everyday words need a capital or a level
    f"how can I save {VONE.lower()}",  # so do villages: hundreds are called after everyday words of Kinyarwanda
    f'About Field 1 on the drone photo "{SHARED} field map"', f"count the plants on {ONLY}_Orthophoto", f"open my {ONLY} field map",
    f"take me to {ONLY} park", f"the {ONLY} tower", f"{VONE} is a word that begins a sentence",
], ids=itertools.count())
async def test_words_that_name_no_place_are_not_told_as_one(text) -> None:
    async with seeded() as conn:
        assert await places_named(conn, text) == ([], [])


# resolve_admin_geometry: the geometry Sage's reports read rain and greenness over. Roger, 2026-10-26: a
# report for Kanyangese cell (Gatsibo) looked the cell up by name alone, and Rwamagana has a Kanyangese too.

@pytest.fixture
def _empty_geometry_cache(monkeypatch):
    from collections import OrderedDict

    from src.services import admin_boundaries

    monkeypatch.setattr(admin_boundaries, "_cache", OrderedDict())


def _west(geometry: dict) -> float:
    return min(x for ring in geometry["coordinates"] for x, _ in ring)


@pytest.mark.asyncio
async def test_a_shared_cell_name_alone_gives_no_geometry(_empty_geometry_cache) -> None:
    from src.services.admin_boundaries import resolve_admin_geometry

    async with seeded() as conn:
        result = await resolve_admin_geometry(cell=CSAME, conn=conn)
    assert result["status"] == "ambiguous" and "geometry" not in result
    assert sorted(c["sector"] for c in result["candidates"]) == sorted([ONLY, SHARED])


@pytest.mark.asyncio
async def test_a_cell_with_its_sector_and_district_is_that_cell_and_the_cache_keeps_them_apart(
    _empty_geometry_cache,
) -> None:
    from src.services.admin_boundaries import resolve_admin_geometry

    async with seeded() as conn:
        in_only = await resolve_admin_geometry(district=DA, sector=ONLY, cell=CSAME, conn=conn)
        in_shared = await resolve_admin_geometry(district=DA, sector=SHARED, cell=CSAME, conn=conn)
        again = await resolve_admin_geometry(district=DA, sector=ONLY, cell=CSAME, conn=conn)
    assert in_only["status"] == in_shared["status"] == again["status"] == "success"
    assert _west(in_only["geometry"]) == pytest.approx(30.0)  # the CSAME of ONLY sector (square 0)
    assert _west(in_shared["geometry"]) == pytest.approx(30.02)  # the CSAME of SHARED sector (square 1)
    assert again["geometry"] == in_only["geometry"]


@pytest.mark.asyncio
async def test_a_place_not_where_the_parents_say_is_not_found(_empty_geometry_cache) -> None:
    from src.services.admin_boundaries import resolve_admin_geometry

    async with seeded() as conn:
        result = await resolve_admin_geometry(district=DB, cell=CSAME, conn=conn)
    assert result["status"] == "not_found" and "geometry" not in result


@pytest.mark.anyio
async def test_one_place_is_one_or_says_what_to_ask():
    async with seeded() as conn:
        found = await one_place(conn, {"admin_level": "auto", "name": ONLY.upper()})
        assert (found["level"], found["name"], found["within"]) == ("sector", ONLY, {"district": DA}) and found["said"] == f"{ONLY} sector, {DA} district"
        lat, lon = found["centre"]
        assert lat == pytest.approx(-1.995) and lon == pytest.approx(30.025) and found["bounds"] == pytest.approx([30.02, -2, 30.03, -1.99])
        assert found["outline"]["type"] in ("Polygon", "MultiPolygon")  # an island makes it several
        assert (await one_place(conn, {"admin_level": "cell", "name": CSAME, "sector": ONLY}))["within"]["sector"] == ONLY
        with pytest.raises(ValueError, match=f"2 sectors are called {SHARED}: .*Ask which one"):
            await one_place(conn, {"admin_level": "auto", "name": SHARED})
        with pytest.raises(ValueError, match="There is no Rwanda"):
            await one_place(conn, {"admin_level": "auto", "name": f"Nowhere{RUN_TAG}"})

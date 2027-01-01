"""The comparison of areas: the areas of one place, each with its own greenness, though names repeat (needs PostGIS)."""

import uuid

import pytest

from src.services import insurance_engine
from src.structures import get_async_db_connection

TAG = "".join(chr(ord("a") + int(digit, 16)) for digit in uuid.uuid4().hex[:8])
EAST, WEST, SAME, CELL = f"East{TAG}", f"West{TAG}", f"Same{TAG}", f"Hill{TAG}"


@pytest.fixture
def no_signals(monkeypatch):
    async def signals(*args, **kwargs):
        return {"rainfall_mm": None}

    async def normals(*args, **kwargs):
        return {}

    monkeypatch.setattr(insurance_engine, "_fetch_area_signals", signals)
    monkeypatch.setattr(insurance_engine.et_normals, "normals_by_cell", normals)


@pytest.mark.anyio
async def test_cells_of_another_sector_of_that_name_are_never_compared(no_signals):
    """Two districts have a sector SAME, and both of those a cell CELL: until 2027-01-01 they were told as one list, with one greenness."""
    async with get_async_db_connection() as conn:
        transaction = conn.transaction()
        await transaction.start()
        try:
            for n, (district, green) in enumerate(((EAST, 0.7), (WEST, 0.3))):
                square = f"ST_GeomFromText('POLYGON(({30 + n} -2,{30.01 + n} -2,{30.01 + n} -1.99,{30 + n} -1.99,{30 + n} -2))', 4326)"
                await conn.execute(f"INSERT INTO rwanda_district_boundaries (district, geom) VALUES ($1, {square})", district)
                await conn.execute(f"INSERT INTO rwanda_sector_boundaries (sector_name, district_name, geom) VALUES ($1, $2, {square})", SAME, district)
                for name, more in ((CELL, 0), (f"Lone{TAG}", 0.1)):
                    cell_id = await conn.fetchval("INSERT INTO rwanda_cell_boundaries (cell_name, sector_name, district_name, geom) "
                                                  f"VALUES ($1, $2, $3, {square}) RETURNING cell_id", name, SAME, district)
                    await conn.execute("INSERT INTO ndvi_cell_cache (cell_id, cell_name, district_name, week_start, mean_ndvi) "
                                       "VALUES ($1, $2, $3, CURRENT_DATE - 7, $4)", cell_id, name, district, green + more)

            async def compared(**where):
                told = await insurance_engine._compare_areas(conn, season="A", **where)
                return told if told["status"] != "ok" else {area["name"]: area.get("ndvi") for area in told["areas"]}

            assert await compared(district=EAST, sector=SAME, compare_level="cell") == {CELL: 0.7, f"Lone{TAG}": 0.8}
            assert await compared(district=WEST, compare_level="cell") == {CELL: 0.3, f"Lone{TAG}": 0.4}
            assert await compared(district=WEST, compare_level="sector") == {SAME: 0.35}
            shared = await compared(sector=SAME, compare_level="cell")
            assert shared["status"] == "not_found" and f"2 sectors are called {SAME}" in shared["error"]
            assert "needs the district" in (await compared(sector=SAME, compare_level="sector"))["error"]
            assert "requires a parent area" in (await compared(compare_level="cell"))["error"]
        finally:
            await transaction.rollback()


@pytest.mark.anyio
async def test_one_slow_area_does_not_lose_the_comparison_and_what_is_missing_is_said(monkeypatch):
    """The reads had no limit of their own: after two minutes Sage was stopped with nothing. And a day with every source away was told as a comparison."""
    import asyncio
    from datetime import date

    class Areas:
        async def fetch(self, *_):
            return [{"name": name, "district_name": name, "lat": -2.0, "lon": 29.0 + n, "ndvi": None} for n, name in enumerate(("Quick", "Slow", "Broken"))]

    async def signals(lat, lon, *args, **kwargs):
        if lon == 30.0:
            await asyncio.sleep(5)
        if lon == 31.0:
            raise OSError("away")
        return {"rainfall_mm": 300.0, "missing": [insurance_engine._SOIL_READ]}

    async def normals(*args, **kwargs):
        return {}
    monkeypatch.setattr(insurance_engine, "_fetch_area_signals", signals)
    monkeypatch.setattr(insurance_engine.et_normals, "normals_by_cell", normals)
    monkeypatch.setattr(insurance_engine, "_FETCH_DEADLINE_S", 0.2)
    told = await insurance_engine._compare_areas(Areas(), season="A", compare_level="district", ref_date=date(2026, 12, 20))
    assert [area["name"] for area in told["areas"]] == ["Quick"] and told["area_count"] == 1
    assert told["areas_not_read"] == ["Broken", "Slow"] and told["sources_that_gave_nothing"] == [insurance_engine._SOIL_READ]


@pytest.mark.anyio
async def test_an_area_names_the_sources_that_gave_nothing(monkeypatch):
    from datetime import date, timedelta

    start = date(2026, 9, 15)

    async def rain(*_):
        return {(start + timedelta(days=n)).isoformat(): 2.0 for n in range(40)}, set()

    def away(*_, **__):
        raise OSError("away")
    monkeypatch.setattr(insurance_engine, "_fetch_season_chirps", rain)
    monkeypatch.setattr(insurance_engine.wapor_service, "query_et", lambda *_: {"status": "success", "time_series": [{"dekad": "2026-10-D1", "et_mm_per_day": None}]})
    monkeypatch.setattr(insurance_engine.wapor_service, "query_soil_moisture", away)
    monkeypatch.setattr("src.services.forecast_fusion._fetch_observed", away)
    told = await insurance_engine._fetch_area_signals(-2.0, 29.5, start, start + timedelta(days=40), "A", "Karongi")
    assert told["missing"] == [insurance_engine._ET_READ, insurance_engine._SOIL_READ, insurance_engine._TEMPERATURE_READ]
    assert told["rainfall_mm"] > 0

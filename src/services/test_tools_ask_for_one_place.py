"""The tools that take a place by its name act on that place only: an unknown or shared name gets words to ask with, never a guess."""

from types import SimpleNamespace

import pytest

from src.services import admin_boundaries, forecast_service, industry, legacy_tool_shim as shim

MUSANZE = {"said": "Musanze district", "level": "district", "name": "Musanze", "within": {}, "bounds": [29.4, -1.7, 29.8, -1.4],
           "outline": {"type": "Polygon", "coordinates": []}, "centre": (-1.5, 29.6)}


@pytest.fixture
def places(monkeypatch):
    asked: list[dict] = []

    async def one_place(conn, args):
        asked.append(args)
        if args["name"] == "Musanze":
            return MUSANZE
        raise ValueError("4 sectors are called Murambi: one; two. Ask which one is meant." if args["name"] == "Murambi" else "There is no such place.")

    monkeypatch.setattr(admin_boundaries, "one_place", one_place)
    return asked


@pytest.mark.anyio
async def test_a_forecast_is_for_the_place_asked_or_for_none(monkeypatch, places):
    """Until 2027-01-01 an unknown name, and no name at all, got Kigali's forecast without a word."""
    got = []
    monkeypatch.setattr(forecast_service, "get_farm_forecast", lambda lat, lon, forecast_days: got.append((lat, lon)) or {"daily": [forecast_days]})
    monkeypatch.setattr(industry, "request_is_agriculture", lambda: True)

    async def told(**args):
        return await shim._handle_get_forecast(SimpleNamespace(arguments=args, conn=None))  # type: ignore[arg-type]

    assert (await told(district="Musanze"))["forecast_for"] == "the middle of Musanze district"
    assert (await told(latitude=-2.0, longitude=29.4, district="Atlantis"))["status"] == "success"
    assert got == [(-1.5, 29.6), (-2.0, 29.4)]
    assert "Ask which one" in (await told(district="Murambi"))["error"]
    assert (await told(district="Atlantis"))["status"] == "not_found"
    assert "For which place" in (await told())["error"]
    assert len(got) == 2


@pytest.mark.anyio
@pytest.mark.parametrize("tool, args", [(shim._handle_query_worldcover_stats, {"query_type": "largest_cropland"}), (shim._handle_add_land_cover_layer, {})])
async def test_land_cover_is_never_that_of_the_first_place_of_a_name(monkeypatch, places, tool, args):
    told = await tool(SimpleNamespace(arguments={**args, "sector": "Murambi", "district": "Karongi"}, conn=None, user_id="u", map_id="M", conversation_id=1))
    assert told["status"] == "not_found" and "Ask which one" in told["error"]
    assert places == [{"admin_level": "sector", "name": "Murambi", "district": "Karongi"}]

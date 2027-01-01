"""What a map picture's address answers when its source does not: never a server error, and a stand-in is not kept."""

import asyncio
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import HTTPException

from src import worldcover
from src.routes import basemap_routes, worldcover_router


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_hills_whose_source_takes_too_long_are_unavailable_and_no_error_of_ours(monkeypatch):
    """The time limit of the request is no error of aiohttp's own: it went through as a server error, and woke the alarm."""
    class Session:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def get(self, _url):
            raise asyncio.TimeoutError

    monkeypatch.setattr(basemap_routes.aiohttp, "ClientSession", Session)
    with pytest.raises(HTTPException) as refused:
        await basemap_routes.fetch_terrain_tile(10, 600, 515)
    assert refused.value.status_code == 502


@pytest.mark.anyio
async def test_land_cover_that_could_not_be_drawn_is_asked_for_again(monkeypatch):
    async def nothing_kept(*_, **__):
        return None

    def broken(*_, **__):
        raise OSError("the store is away")

    monkeypatch.setattr(worldcover_router.tile_cache, "get", nothing_kept)
    monkeypatch.setattr(worldcover_router, "render_tile", broken)
    route = next(r for r in worldcover_router.worldcover_router.routes if "{z}" in r.path)
    answer = await route.endpoint(z=10, x=600, y=515, mode="all", year=2024, district=None, sector=None, cell=None, village=None, bbox=None)
    assert answer.status_code == 200 and answer.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("name", ["Nyarugenge", "Rugando & Kibaya", "A #2", "Saint-Éloi"])
def test_a_place_keeps_its_name_in_the_address_of_its_pictures(name):
    asked = parse_qs(urlsplit(worldcover.tile_url({"clip_district": "Huye", "clip_sector": name, "clip_bbox": [29.0, -2.0, 30.0, -1.0]})).query)
    assert asked["sector"] == [name] and asked["district"] == ["Huye"] and asked["bbox"] == ["29.0,-2.0,30.0,-1.0"]

import pytest
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient

from src.wsgi import CacheControlMiddleware, _background_workers_enabled


def test_background_workers_flag_is_explicit(monkeypatch):
    monkeypatch.setenv("MUNDI_BACKGROUND_WORKERS_ENABLED", "0")
    assert _background_workers_enabled() is False
    monkeypatch.setenv("MUNDI_BACKGROUND_WORKERS_ENABLED", "true")
    assert _background_workers_enabled() is True


@pytest.mark.anyio
async def test_nonexistent_endpoint(auth_client):
    response = await auth_client.get("/api/foo/bar")
    assert response.status_code == 404


# Who may keep a tile: only the viewer's browser for tiles that need sign-in (a CDN such as Cloudflare would hand
# them to the next request for the same address, signed in or not); a CDN too for tiles of public data.
def _kept(path: str, route_says: str | None = None, status: int = 200) -> str | None:
    """The Cache-Control a reply leaves with when its route answered `path` saying `route_says` (None: nothing)."""
    app = FastAPI()
    app.add_middleware(CacheControlMiddleware)

    @app.get("/{anything:path}")
    async def answer(anything: str) -> Response:
        headers = {"Cache-Control": route_says} if route_says else {}
        return Response(content=b"tile", media_type="image/png", headers=headers, status_code=status)

    return TestClient(app).get(path).headers.get("cache-control")


# Tiles that need the viewer's sign-in (get_layer, get_map); `.webp` is the map's raster tile once WebP tiles land.
_SIGNED_IN_TILES = [
    "/api/layer/LtileCache01/18/152960/132492.png",
    "/api/layer/LtileCache01/18/152960/132492.webp",
    "/api/layer/LtileCache01/12/2390/2070.mvt",
    "/api/layer/LtileCache01.pmtiles",
    "/api/maps/MtileCache01/render.png",
]
_PUBLIC_TILES = [
    "/api/worldcover/12/2390/2070.png",
    "/api/cog-tiles/12/2390/2070.png",
    "/api/basemaps/render.png",
    "/api/projects/PtileCache01/social.webp",
]


@pytest.mark.parametrize("path", _SIGNED_IN_TILES)
def test_a_tile_that_needs_sign_in_is_kept_only_by_the_viewer_s_browser(path):
    assert _kept(path) == "private, max-age=300"
    # A route still claiming public does not make it shareable.
    assert _kept(path, "public, max-age=3600") == "private, max-age=300"


@pytest.mark.parametrize("path", _PUBLIC_TILES)
def test_a_tile_of_public_data_may_still_be_kept_by_the_cdn(path):
    assert _kept(path) == "public, max-age=300, s-maxage=3600"


def test_a_tile_address_not_known_to_be_public_is_private():
    assert _kept("/api/projects/PtileCache01/maps/social.webp") == "private, max-age=300"
    assert _kept("/api/some-new-route/12/2390/2070.png") == "private, max-age=300"


@pytest.mark.parametrize("route_says", ["no-cache", "no-store", "private, max-age=60"])
def test_a_tile_reply_its_route_restricted_stays_as_the_route_said(route_says):
    # e.g. the stand-in a tile route serves while the real tile cannot be made, sent with no-cache
    assert _kept("/api/layer/LtileCache01/18/152960/132492.webp", route_says) == route_says
    assert _kept("/api/worldcover/12/2390/2070.png", route_says) == route_says
    # e.g. a COG tile drawn from one of our own layers, sent private at an address that is otherwise public
    assert _kept("/api/cog-tiles/12/2390/2070.png", route_says) == route_says


def test_terrain_tiles_stay_immutable_and_a_failed_tile_reply_is_left_alone():
    assert _kept("/api/basemaps/terrain/12/2390/2070.png") == "public, max-age=31536000, immutable"
    assert _kept("/api/layer/LtileCache01/18/152960/132492.png", status=404) is None

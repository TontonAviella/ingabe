import pytest
from botocore.exceptions import ClientError
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient

from src.routes import project_routes
from src.structures import get_async_db_connection
from src.tile_cache import _get_async_redis, layer_version, tile_cache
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


def test_terrain_tiles_stay_immutable():
    assert _kept("/api/basemaps/terrain/12/2390/2070.png") == "public, max-age=31536000, immutable"


# An error reply is kept by no one. Sent with no Cache-Control, Cloudflare keeps a 404 or 410 at an address that looks
# like a file (.png, .js) for 3 minutes: the "not found" that get_layer answers someone who may not see a layer would
# reach the layer's owner in place of its tile.
@pytest.mark.parametrize("status", [404, 410, 423, 500])
@pytest.mark.parametrize(
    "path", ["/api/layer/LtileCache01/18/152960/132492.png", "/api/basemaps/render.png", "/api/maps/MtileCache01", "/assets/index-0a1b2c3d.js"]
)
def test_an_error_reply_is_kept_by_no_one(path, status):
    assert _kept(path, status=status) == "no-store"


def test_an_error_reply_its_route_gave_a_cache_control_stays_as_the_route_said():
    assert _kept("/api/layer/LtileCache01/18/152960/132492.png", "no-cache", status=404) == "no-cache"


# Through the whole app: the real routes, this middleware and whatever wraps them.


@pytest.mark.anyio
async def test_a_layer_s_real_tile_and_its_unchanged_reply_leave_the_app_private(auth_client, test_map_with_vector_layers):
    layer_id = test_map_with_vector_layers["beaches_layer_id"]
    z, x, y = 18, 132469, 97945  # a tile no other test asks for, kept here so it is served without PostGIS
    async with get_async_db_connection() as conn:  # kept under the layer's version: the only one the route reads
        row = await conn.fetchrow("SELECT last_edited FROM map_layers WHERE layer_id = $1", layer_id)
    assert row is not None
    version = layer_version(row["last_edited"])
    await tile_cache.put(layer_id, z, x, y, b"\x1a\x00", fmt="mvt", version=version)
    try:
        tile = await auth_client.get(f"/api/layer/{layer_id}/{z}/{x}/{y}.mvt")
        assert tile.status_code == 200, tile.text
        assert tile.headers["cache-control"] == "private, max-age=300"
        assert "etag" in tile.headers
        unchanged = await auth_client.get(
            f"/api/layer/{layer_id}/{z}/{x}/{y}.mvt", headers={"If-None-Match": tile.headers["etag"]}
        )
        assert unchanged.status_code == 304
        assert unchanged.headers["cache-control"] == "private, max-age=300"
    finally:
        redis = _get_async_redis()  # None only when there is no Redis, and then nothing was kept
        if redis is not None:
            await redis.delete(tile_cache._key(layer_id, z, x, y, fmt="mvt", version=version))


class _NoKeptPreview:
    """Object storage with no link-preview picture kept yet."""

    async def get_object(self, **kwargs):
        raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "none kept"}}, "GetObject")


@pytest.mark.anyio
async def test_the_stand_in_for_a_link_preview_that_cannot_be_drawn_is_kept_by_no_one(
    auth_client, test_map_with_vector_layers, monkeypatch
):
    # A project's link preview is public data, which a CDN may keep for an hour: a stand-in must not outlast the failure.
    async def no_kept_preview():
        return _NoKeptPreview()

    async def cannot_draw(*args, **kwargs):
        raise RuntimeError("renderer down")

    monkeypatch.setattr(project_routes, "get_async_s3_client", no_kept_preview)
    monkeypatch.setattr(project_routes, "render_map_internal", cannot_draw)

    reply = await auth_client.get(f"/api/projects/{test_map_with_vector_layers['project_id']}/social.webp")

    assert reply.status_code == 200
    assert reply.headers["content-type"] == "image/webp"
    assert reply.headers["cache-control"] == "no-cache"

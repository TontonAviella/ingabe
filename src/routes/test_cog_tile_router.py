import json
from contextlib import asynccontextmanager

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from src.routes import cog_tile_router as router


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_local_layer_id_accepts_only_safe_layer_refs():
    assert router._local_layer_id("mundi-layer:L9r2NA2L7sye") == "L9r2NA2L7sye"
    assert router._local_layer_id("/api/layer/L9r2NA2L7sye.cog.tif") == "L9r2NA2L7sye"
    assert router._local_layer_id("http://172.19.0.4:9000/test-bucket/cog.tif") is None
    assert router._local_layer_id("mundi-layer:http://172.19.0.4") is None


@pytest.mark.anyio
async def test_untrusted_remote_cog_url_is_blocked_before_rendering():
    with pytest.raises(HTTPException) as exc:
        await router._resolve_cog_asset(
            "https://attacker.example/test-bucket/cog.tif",
            request=object(),
        )
    assert exc.value.status_code == 400
    assert "Remote COG host is not trusted" in str(exc.value.detail)


@pytest.mark.anyio
async def test_known_remote_cog_url_resolves_without_authentication():
    asset_url = (
        "https://sentinel-cogs.s3.us-west-2.amazonaws.com/"
        "sentinel-s2-l2a-cogs/35/M/RT/scene/TCI.tif"
    )

    assert await router._resolve_cog_asset(asset_url, request=object()) == (
        asset_url,
        asset_url,
    )


@pytest.mark.anyio
async def test_mundi_layer_ref_resolves_server_side_without_private_url_validation(
    monkeypatch,
):
    calls = {"validated": False}

    class FakeSession:
        def get_user_id(self):
            return "user-1"

    async def fake_verify_session_required(_request):
        return FakeSession()

    class FakeConn:
        async def fetchrow(self, _query, _layer_id):
            return {
                "layer_id": "L9r2NA2L7sye",
                "owner_uuid": "user-1",
                "metadata": json.dumps({"cog_key": "cog/layer/L9r2NA2L7sye.cog.tif"}),
                "s3_key": "uploads/L9r2NA2L7sye.tif",
            }

    @asynccontextmanager
    async def fake_async_read_conn(*_args, **_kwargs):
        yield FakeConn()

    class FakeS3:
        async def generate_presigned_url(self, *_args, **_kwargs):
            return "http://minio:9000/test-bucket/cog/layer/L9r2NA2L7sye.cog.tif?sig=1"

    async def fake_get_async_s3_client(*_args, **_kwargs):
        return FakeS3()

    async def fake_s3_op(awaitable, *_args, **_kwargs):
        return await awaitable

    def fail_validate_remote_cog_url(*_args, **_kwargs):
        calls["validated"] = True
        raise AssertionError(
            "local layer references must not use remote URL validation"
        )

    monkeypatch.setattr(router, "verify_session_required", fake_verify_session_required)
    monkeypatch.setattr(router, "async_read_conn", fake_async_read_conn)
    monkeypatch.setattr(router, "get_async_s3_client", fake_get_async_s3_client)
    monkeypatch.setattr(router, "get_bucket_name", lambda: "test-bucket")
    monkeypatch.setattr(router, "s3_op", fake_s3_op)
    monkeypatch.setattr(router, "validate_remote_cog_url", fail_validate_remote_cog_url)
    router._LOCAL_COG_URL_CACHE.clear()

    resolved_url, cache_identity = await router._resolve_cog_asset(
        "mundi-layer:L9r2NA2L7sye",
        request=object(),
    )

    assert calls["validated"] is False
    assert resolved_url.startswith("http://minio:9000/")
    assert cache_identity == "mundi-layer:L9r2NA2L7sye:cog/layer/L9r2NA2L7sye.cog.tif"


# Who may keep a COG tile: one drawn from any of our own layers needs the viewer's sign-in (_resolve_cog_asset), so only
# the viewer's browser may keep it; a CDN such as Cloudflare would hand it to the next request for the same address.
_OUTSIDE = "https://sentinel-cogs.s3.us-west-2.amazonaws.com/sentinel-s2-l2a-cogs/35/M/RT/scene/TCI.tif"
_OUTSIDE_NIR = "https://sentinel-cogs.s3.us-west-2.amazonaws.com/sentinel-s2-l2a-cogs/35/M/RT/scene/B08.tif"


class _KeptTiles:
    """tile_cache stand-in that already has every tile, so the route answers without drawing one."""

    async def get(self, *args, **kwargs) -> bytes:
        return b"\x89PNG kept"


async def _cog_reply(monkeypatch, url: str, *, tiles: object = None, **bands: str):
    async def resolve(asset_url, request):
        return asset_url, asset_url  # sign-in, the database and storage: _resolve_cog_asset's tests above

    monkeypatch.setattr(router, "_resolve_cog_asset", resolve)
    monkeypatch.setattr(router, "tile_cache", tiles or _KeptTiles())
    band_urls = {"nir_url": "", "green_url": "", "swir_url": ""} | bands
    return await router.get_cog_tile(
        12, 2390, 2070, Request({"type": "http", "headers": []}), url=url, expression="visual",
        colormap="", rescale="", band_index=1, **band_urls,
    )


@pytest.mark.anyio
@pytest.mark.parametrize("own_layer", ["mundi-layer:LcogTile0001", "/api/layer/LcogTile0001.cog.tif"])
async def test_a_tile_drawn_from_one_of_our_layers_is_kept_only_by_the_viewer_s_browser(monkeypatch, own_layer):
    reply = await _cog_reply(monkeypatch, own_layer)
    assert reply.headers["cache-control"] == "private, max-age=300"


@pytest.mark.anyio
@pytest.mark.parametrize("band", ["nir_url", "green_url", "swir_url"])
async def test_one_of_our_layers_as_any_band_makes_the_tile_private(monkeypatch, band):
    reply = await _cog_reply(monkeypatch, _OUTSIDE, **{band: "mundi-layer:LcogTile0001"})
    assert reply.headers["cache-control"] == "private, max-age=300"


@pytest.mark.anyio
async def test_a_tile_of_outside_public_pictures_leaves_who_may_keep_it_to_the_middleware(monkeypatch):
    reply = await _cog_reply(monkeypatch, _OUTSIDE, nir_url=_OUTSIDE_NIR)
    # CacheControlMiddleware (src/wsgi.py) then lets the CDN keep it: test_a_tile_of_public_data_may_still_be_kept...
    assert "cache-control" not in reply.headers


class _NoTiles:
    """tile_cache stand-in with no tile kept; a stand-in tile must never be kept either."""

    async def get(self, *args, **kwargs) -> None:
        return None

    async def put(self, *args, **kwargs) -> None:
        raise AssertionError("a stand-in tile must not be kept")


class _UnreadablePicture:
    def __init__(self, *args, **kwargs) -> None:
        raise RuntimeError("the picture cannot be read")


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("url", "kept_as"),
    [
        ("mundi-layer:LcogTile0001", "private, no-store"),  # a signed-in tile's stand-in stays the viewer's alone
        (_OUTSIDE, "no-cache"),
    ],
)
async def test_the_stand_in_for_a_tile_that_cannot_be_drawn_is_kept_by_no_one(monkeypatch, url, kept_as):
    monkeypatch.setattr(router, "_rio_tiler_loaded", True)  # nothing is read: the picture cannot be opened
    monkeypatch.setattr(router, "_Reader", _UnreadablePicture)
    monkeypatch.setattr(router, "_TileOutsideBounds", LookupError)  # anything but the error the picture raises
    reply = await _cog_reply(monkeypatch, url, tiles=_NoTiles())
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == kept_as

"""A stored raster layer's map tiles: as drawn (PNG) and as the map loads them (WebP), each kept in its own cache."""

import asyncio
import io
from datetime import datetime, timezone
from types import SimpleNamespace

from PIL import Image

from src.database.models import LAYER_TYPE_RASTER
from src.routes import layer_router
from src.services import raster_display
from src.tile_cache import RASTER_FMT, WEBP_FMT, TileCache

Z, X, Y = 20, 610282, 530740


def _layer(**metadata):
    return SimpleNamespace(
        type=LAYER_TYPE_RASTER,
        layer_id="LtileFormat1",
        last_edited=datetime(2026, 12, 19, tzinfo=timezone.utc),
        metadata_dict={"cog_key": "cogs/LtileFormat1.tif", "band_count": 4, "alpha_band": 4, **metadata},
        s3_key="uploads/LtileFormat1.tif",
        bounds=[29.5237, -2.2152, 29.5258, -2.2131],
    )


def _drawn_png() -> bytes:
    out = io.BytesIO()
    Image.new("RGBA", (256, 256), (60, 140, 50, 255)).save(out, format="PNG")
    return out.getvalue()


class FakeTileCache:
    """The tile cache's get and put, keyed as the real one keys them (TileCache._key), in memory."""

    def __init__(self):
        self.kept: dict[str, bytes] = {}

    async def get(self, layer_id, z, x, y, fmt=RASTER_FMT):
        return self.kept.get(TileCache._key(layer_id, z, x, y, fmt))

    async def put(self, layer_id, z, x, y, png_bytes, ttl=None, fmt=RASTER_FMT):
        self.kept[TileCache._key(layer_id, z, x, y, fmt)] = png_bytes


def _engine(monkeypatch):
    """The tile engine, drawing every tile it is asked for; returns the list of tiles it drew."""
    drawn = []

    async def draw(*, layer_id, asset_url, optimized, metadata, z, x, y):
        drawn.append((z, x, y))
        return _drawn_png()

    monkeypatch.setattr(layer_router, "_get_raster_engine_asset_url", lambda key: f"/vsis3/mundi/{key}")
    monkeypatch.setattr(layer_router, "_try_raster_engine_tile", draw)
    monkeypatch.delenv("RASTER_SOURCE_MINZOOM", raising=False)
    return drawn


def _ask(route, layer, z=Z, headers=None):
    """The tile over the same ground at zoom `z`."""
    return asyncio.run(route(z, X >> (Z - z), Y >> (Z - z), SimpleNamespace(headers=headers or {}), layer=layer))


def test_the_map_gets_webp_kept_apart_from_the_png(monkeypatch):
    cache = FakeTileCache()
    monkeypatch.setattr(layer_router, "tile_cache", cache)
    drawn = _engine(monkeypatch)

    reply = _ask(layer_router.get_raster_xyz_tile_webp, _layer())

    assert reply.media_type == "image/webp"
    picture = Image.open(io.BytesIO(reply.body))
    assert (picture.format, picture.size) == ("WEBP", (256, 256))
    assert reply.headers["X-Raster-Source"] == "optimized_cog"
    assert cache.kept == {f"{WEBP_FMT}:LtileFormat1:{Z}:{X}:{Y}": reply.body}

    again = _ask(layer_router.get_raster_xyz_tile_webp, _layer())
    assert again.body == reply.body
    assert drawn == [(Z, X, Y)], "the second view comes from the cache, not drawn again"


def test_the_png_tile_is_still_served_as_drawn(monkeypatch):
    cache = FakeTileCache()
    monkeypatch.setattr(layer_router, "tile_cache", cache)
    _engine(monkeypatch)

    reply = _ask(layer_router.get_raster_xyz_tile, _layer())

    assert (reply.media_type, reply.body) == ("image/png", _drawn_png())
    assert cache.kept == {f"{RASTER_FMT}:LtileFormat1:{Z}:{X}:{Y}": _drawn_png()}


def test_a_tile_zoomed_out_past_the_layer_s_first_zoom_is_an_empty_webp(monkeypatch):
    cache = FakeTileCache()
    monkeypatch.setattr(layer_router, "tile_cache", cache)
    drawn = _engine(monkeypatch)

    reply = _ask(layer_router.get_raster_xyz_tile_webp, _layer(raster_minzoom=16), z=10)

    assert reply.media_type == "image/webp"
    assert reply.headers["X-Raster-MinZoom"] == "16"
    assert Image.open(io.BytesIO(reply.body)).convert("RGBA").getextrema()[3] == (0, 0), "all transparent"
    assert drawn == []


def test_a_tile_the_browser_has_is_not_sent_again(monkeypatch):
    monkeypatch.setattr(layer_router, "tile_cache", FakeTileCache())
    drawn = _engine(monkeypatch)
    layer = _layer()
    etag = f'"LtileFormat1-{int(layer.last_edited.timestamp())}"'

    reply = _ask(layer_router.get_raster_xyz_tile_webp, layer, headers={"if-none-match": etag})

    assert reply.status_code == 304
    assert drawn == []


def test_the_tile_url_the_map_asks_for_is_a_route_the_app_serves():
    routes = {route.path for route in layer_router.layer_router.routes}
    assert raster_display.tile_url("{layer_id}").removeprefix("/api") in routes

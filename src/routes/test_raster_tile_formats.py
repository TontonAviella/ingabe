"""A stored raster layer's map tiles: as drawn (PNG) and as the map loads them (WebP), each kept in its own cache."""

import asyncio
import io
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase
from types import SimpleNamespace

from fastapi.routing import APIRoute
from PIL import Image

from src.database.models import LAYER_TYPE_RASTER
from src.routes import layer_router
from src.services import raster_display
from src.tile_cache import LAYER_FMTS, RASTER_FMT, WEBP_FMT, TileCache, layer_version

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
    """The tile cache's get, put and invalidate_layer, in memory, keyed as the real one keys them (TileCache._key and
    _pattern, with whatever names the key the route passes)."""

    def __init__(self):
        self.kept: dict[str, bytes] = {}

    async def get(self, layer_id, z, x, y, fmt=RASTER_FMT, **name):
        return self.kept.get(TileCache._key(layer_id, z, x, y, fmt, **name))

    async def put(self, layer_id, z, x, y, png_bytes, ttl=None, fmt=RASTER_FMT, **name):
        self.kept[TileCache._key(layer_id, z, x, y, fmt, **name)] = png_bytes

    async def invalidate_layer(self, layer_id):
        patterns = [TileCache._pattern(layer_id, fmt) for fmt in LAYER_FMTS]
        for key in [key for key in self.kept if any(fnmatchcase(key, pattern) for pattern in patterns)]:
            del self.kept[key]


def _kept_as(fmt, z=Z, x=X, y=Y):
    """The name tile z/x/y of `_layer()` is kept under in `fmt`."""
    layer = _layer()
    return TileCache._key(layer.layer_id, z, x, y, fmt, version=layer_version(layer.last_edited))


def _flat_png(colour) -> bytes:
    out = io.BytesIO()
    Image.new("RGBA", (256, 256), (*colour, 255)).save(out, format="PNG")
    return out.getvalue()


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


def _ask(route, layer, z=Z, headers=None, xy=None, v=None):
    """The tile over the same ground at zoom `z`, or tile `xy` of zoom `z`; `v`: the version its address names."""
    x, y = xy or (X >> (Z - z), Y >> (Z - z))
    asked = SimpleNamespace(headers=headers or {}, query_params={} if v is None else {"v": v})
    return asyncio.run(route(z, x, y, asked, layer=layer))


def test_the_map_gets_webp_kept_apart_from_the_png(monkeypatch):
    cache = FakeTileCache()
    monkeypatch.setattr(layer_router, "tile_cache", cache)
    drawn = _engine(monkeypatch)

    reply = _ask(layer_router.get_raster_xyz_tile_webp, _layer())

    assert reply.media_type == "image/webp"
    picture = Image.open(io.BytesIO(reply.body))
    assert (picture.format, picture.size) == ("WEBP", (256, 256))
    assert reply.headers["X-Raster-Source"] == "optimized_cog"
    assert cache.kept == {_kept_as(WEBP_FMT): reply.body}

    again = _ask(layer_router.get_raster_xyz_tile_webp, _layer())
    assert again.body == reply.body
    assert drawn == [(Z, X, Y)], "the second view comes from the cache, not drawn again"


def test_the_png_tile_is_still_served_as_drawn(monkeypatch):
    cache = FakeTileCache()
    monkeypatch.setattr(layer_router, "tile_cache", cache)
    _engine(monkeypatch)

    reply = _ask(layer_router.get_raster_xyz_tile, _layer())

    assert (reply.media_type, reply.body) == ("image/png", _drawn_png())
    assert cache.kept == {_kept_as(RASTER_FMT): _drawn_png()}


def test_a_tile_kept_as_drawn_is_made_webp_not_drawn_again(monkeypatch):
    """The PNG route still serves tiles as drawn: one already kept for this version of the layer is made into the
    map's WebP, not drawn again."""
    cache = FakeTileCache()
    cache.kept[_kept_as(RASTER_FMT)] = _drawn_png()
    monkeypatch.setattr(layer_router, "tile_cache", cache)
    drawn = _engine(monkeypatch)

    reply = _ask(layer_router.get_raster_xyz_tile_webp, _layer())

    assert (reply.media_type, Image.open(io.BytesIO(reply.body)).format) == ("image/webp", "WEBP")
    assert drawn == []
    assert cache.kept[_kept_as(WEBP_FMT)] == reply.body


def test_a_colour_layer_s_tile_kept_as_drawn_is_drawn_again_not_reused(monkeypatch, tmp_path):
    """Until 2026-12-19 the prewarm kept the tile engine's grey drawing of a colour layer's centre tiles: a colour
    layer never reuses a kept PNG, rio-tiler draws the tile with the colour ramp."""
    cache = FakeTileCache()
    cache.kept[_kept_as(RASTER_FMT)] = _drawn_png()
    monkeypatch.setattr(layer_router, "tile_cache", cache)
    monkeypatch.setattr(layer_router, "_get_raster_engine_asset_url", lambda key: None)
    monkeypatch.setattr(layer_router, "_get_raster_engine_url", lambda: None)
    read = []

    async def optimised_photo(key):
        read.append(key)
        return str(tmp_path / "gone.tif")

    monkeypatch.setattr(layer_router, "_get_presigned_url", optimised_photo)
    monkeypatch.delenv("RASTER_SOURCE_MINZOOM", raising=False)

    _ask(layer_router.get_raster_xyz_tile_webp, _layer(band_count=1, raster_value_stats_b1={"min": 0.0, "max": 1.0}))

    assert read == ["cogs/LtileFormat1.tif"], "drawn from the optimised photo, not made from the kept PNG"
    assert _kept_as(WEBP_FMT) not in cache.kept


def test_a_tile_that_fails_to_draw_is_an_empty_webp_that_is_not_kept(monkeypatch, tmp_path):
    """No tile from the engine and the optimised photo cannot be read: the map gets an empty tile now, and nothing is
    kept, so the next view tries again."""
    cache = FakeTileCache()
    monkeypatch.setattr(layer_router, "tile_cache", cache)
    monkeypatch.setattr(layer_router, "_get_raster_engine_asset_url", lambda key: None)
    monkeypatch.setattr(layer_router, "_get_raster_engine_url", lambda: None)

    async def gone(key):
        return str(tmp_path / "gone.tif")

    monkeypatch.setattr(layer_router, "_get_presigned_url", gone)
    monkeypatch.delenv("RASTER_SOURCE_MINZOOM", raising=False)

    layer = _layer()
    reply = _ask(layer_router.get_raster_xyz_tile_webp, layer, v=layer_version(layer.last_edited))

    assert reply.media_type == "image/webp"
    assert Image.open(io.BytesIO(reply.body)).convert("RGBA").getchannel("A").getextrema() == (0, 0), "all transparent"
    assert cache.kept == {}
    # nor by the browser, or a moment's failure would be a hole in the map for a week
    assert "etag" not in reply.headers and reply.headers["cache-control"] == "no-cache"


def test_a_drawn_tile_that_is_not_a_picture_is_served_as_drawn_and_not_kept(monkeypatch):
    """The tile engine answered with bytes that are not a picture: the map gets them as drawn, as it did before WebP,
    not a server error, and nothing is kept, so the next view asks the engine again. The reply has no ETag, so a
    browser fetches it again instead of keeping it through "not modified" answers."""
    cache = FakeTileCache()
    monkeypatch.setattr(layer_router, "tile_cache", cache)
    _engine(monkeypatch)
    cut_short = b"\x89PNG\r\n\x1a\n cut short"

    async def draw_broken(**_):
        return cut_short

    monkeypatch.setattr(layer_router, "_try_raster_engine_tile", draw_broken)

    reply = _ask(layer_router.get_raster_xyz_tile_webp, _layer())

    assert (reply.status_code, reply.media_type, reply.body) == (200, "image/png", cut_short)
    assert "etag" not in reply.headers and reply.headers["cache-control"] == "no-cache"
    assert cache.kept == {}


def test_a_tile_zoomed_out_past_the_layer_s_first_zoom_is_an_empty_webp(monkeypatch):
    cache = FakeTileCache()
    monkeypatch.setattr(layer_router, "tile_cache", cache)
    drawn = _engine(monkeypatch)

    reply = _ask(layer_router.get_raster_xyz_tile_webp, _layer(raster_minzoom=16), z=10)

    assert reply.media_type == "image/webp"
    assert reply.headers["X-Raster-MinZoom"] == "16"
    assert Image.open(io.BytesIO(reply.body)).convert("RGBA").getchannel("A").getextrema() == (0, 0), "all transparent"
    assert drawn == []


def test_a_tile_the_browser_has_is_not_sent_again(monkeypatch):
    monkeypatch.setattr(layer_router, "tile_cache", FakeTileCache())
    drawn = _engine(monkeypatch)
    layer = _layer()
    etag = f'"LtileFormat1-{layer_version(layer.last_edited)}"'

    reply = _ask(layer_router.get_raster_xyz_tile_webp, layer, headers={"if-none-match": etag})

    assert reply.status_code == 304
    assert drawn == []


WEEK = "private, max-age=604800, immutable"


def test_a_tile_whose_address_names_its_version_is_kept_by_the_browser_for_a_week(monkeypatch):
    """Drawn, from the tile cache, or unchanged. An address without a version, or with an old one, may show another
    picture tomorrow: how long it is kept is left to the middleware (5 minutes)."""
    monkeypatch.setattr(layer_router, "tile_cache", FakeTileCache())
    _engine(monkeypatch)
    layer = _layer()
    now = layer_version(layer.last_edited)

    def kept(**asked):
        reply = _ask(layer_router.get_raster_xyz_tile_webp, layer, **asked)
        return reply.status_code, reply.headers.get("cache-control")

    assert kept(v=now) == (200, WEEK)
    assert kept(v=now) == (200, WEEK), "from the tile cache"
    assert kept(v=now, headers={"if-none-match": f'"LtileFormat1-{now}"'}) == (304, WEEK)
    assert kept() == kept(v=str(int(now) - 1)) == (200, None)


def test_the_tile_url_the_map_asks_for_is_a_route_the_app_serves():
    routes = {route.path for route in layer_router.layer_router.routes if isinstance(route, APIRoute)}
    assert raster_display.tile_url("{layer_id}").removeprefix("/api") in routes


def test_a_tile_rio_tiler_colours_is_served_as_webp_too(monkeypatch, tmp_path):
    """The tile engine draws no colour ramps: rio-tiler draws an NDVI layer's tiles, and the map gets them as WebP."""
    import numpy as np
    import rasterio
    from rasterio.transform import from_bounds

    west, south, east, north = 3386000.0, -189300.0, 3386400.0, -189100.0  # a field near Cyampirita, Web Mercator
    ndvi = np.tile(np.linspace(0, 1, 400, dtype=np.float32), (1, 200, 1))  # 0 in the west to 1 in the east
    path = str(tmp_path / "ndvi.tif")
    with rasterio.open(path, "w", driver="GTiff", width=400, height=200, count=1, dtype="float32",
                       crs="EPSG:3857", transform=from_bounds(west, south, east, north, 400, 200)) as dst:
        dst.write(ndvi)
    half = 20037508.342789244  # half the Web Mercator world, in metres
    z = 18
    x = int(((west + east) / 2 + half) / (2 * half) * 2**z)
    y = int((half - (south + north) / 2) / (2 * half) * 2**z)

    cache = FakeTileCache()
    monkeypatch.setattr(layer_router, "tile_cache", cache)
    monkeypatch.setattr(layer_router, "_get_raster_engine_asset_url", lambda key: None)
    monkeypatch.setattr(layer_router, "_get_raster_engine_url", lambda: None)

    async def local_file(key):
        return path

    monkeypatch.setattr(layer_router, "_get_presigned_url", local_file)
    monkeypatch.delenv("RASTER_SOURCE_MINZOOM", raising=False)
    layer = _layer(band_count=1, raster_value_stats_b1={"min": 0.0, "max": 1.0})

    reply = _ask(layer_router.get_raster_xyz_tile_webp, layer, z=z, xy=(x, y))

    assert reply.media_type == "image/webp"
    shown = Image.open(io.BytesIO(reply.body)).convert("RGBA")
    assert shown.getchannel("A").getextrema() == (255, 255), "the field covers the whole tile"
    left, right = np.asarray(shown)[128, 0], np.asarray(shown)[128, 255]
    assert not np.array_equal(left, right) and len(set(left[:3].tolist())) > 1, "a colour ramp, not grey"
    assert cache.kept == {_kept_as(WEBP_FMT, z, x, y): reply.body}

    monkeypatch.setattr(layer_router, "tile_cache", FakeTileCache())
    as_drawn = _ask(layer_router.get_raster_xyz_tile, layer, z=z, xy=(x, y))
    assert np.array_equal(np.asarray(shown), np.asarray(Image.open(io.BytesIO(as_drawn.body)).convert("RGBA"))), (
        "every colour exactly as drawn: the legend reads them"
    )


def _prewarm(monkeypatch, engine_reply=None, **metadata):
    """The tiles drawn ahead at the centre of a photo whose optimised copy is ready: (what was kept, the tiles the
    engine was asked for). The engine answers each with `engine_reply`, or with a drawn tile."""
    import httpx

    from src.routes import postgres_routes

    cache = FakeTileCache()
    monkeypatch.setattr(postgres_routes, "tile_cache", cache)
    monkeypatch.setenv("RASTER_TILE_ENGINE_URL", "http://rasterd:8080")
    monkeypatch.setenv("RASTER_COG_PREWARM_TILES", "1")
    monkeypatch.setenv("S3_BUCKET", "photos")
    monkeypatch.delenv("RASTER_SOURCE_MINZOOM", raising=False)
    asked = []

    class Engine:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def get(self, url, params=None):
            asked.append(tuple(int(part) for part in url.removesuffix(".png").split("/")[-3:]))
            return SimpleNamespace(status_code=200, content=engine_reply or _drawn_png())

    monkeypatch.setattr(httpx, "AsyncClient", Engine)
    layer = _layer(cog_srs="EPSG:3857", raster_prewarm_zoom=18, **metadata)
    asyncio.run(postgres_routes._prewarm_raster_tiles_after_cog(
        layer.layer_id, layer.metadata_dict["cog_key"], layer.metadata_dict, layer.bounds, layer.last_edited,
    ))
    return cache.kept, asked


def test_the_tiles_drawn_ahead_for_a_new_photo_are_kept_as_the_map_loads_them(monkeypatch):
    kept, asked = _prewarm(monkeypatch)

    assert len(asked) == 5
    assert set(kept) == {_kept_as(WEBP_FMT, z, x, y) for z, x, y in asked}
    assert {Image.open(io.BytesIO(tile)).format for tile in kept.values()} == {"WEBP"}


def test_no_tile_of_a_colour_layer_is_drawn_ahead_by_the_engine(monkeypatch):
    """The tile engine draws no colour ramps: asked, it would draw an NDVI layer's centre grey, kept for days."""
    kept, asked = _prewarm(monkeypatch, band_count=1, raster_value_stats_b1={"min": 0.0, "max": 1.0})

    assert (kept, asked) == ({}, [])


def test_an_engine_reply_that_is_not_a_picture_is_not_kept_and_does_not_fail_the_photo(monkeypatch):
    """Drawing ahead is only a head start: a reply that is not a picture keeps nothing and raises nothing into the
    step that made the optimised photo; the map draws those tiles when they are first viewed."""
    kept, asked = _prewarm(monkeypatch, engine_reply=b"\x89PNG\r\n\x1a\n cut short")

    assert asked and kept == {}


def test_the_tiles_drawn_ahead_are_the_ones_the_first_view_reads(monkeypatch):
    """Drawn ahead under the version the photo's ready step wrote, named as the route names them: the first view of
    one is served from the cache, not drawn again."""
    kept, asked = _prewarm(monkeypatch)
    cache = FakeTileCache()
    cache.kept.update(kept)
    monkeypatch.setattr(layer_router, "tile_cache", cache)
    drawn = _engine(monkeypatch)
    z, x, y = asked[0]

    reply = _ask(layer_router.get_raster_xyz_tile_webp, _layer(cog_srs="EPSG:3857"), z=z, xy=(x, y))

    assert (reply.body, drawn) == (kept[_kept_as(WEBP_FMT, z, x, y)], [])


async def _view(route, layer, headers=None):
    """The route's reply to a map asking for tile Z/X/Y of `layer`."""
    return await route(Z, X, Y, SimpleNamespace(headers=headers or {}, query_params={}), layer=layer)


def test_a_tile_drawn_from_the_layer_before_it_changed_is_not_served_after_the_change(monkeypatch):
    """A view that began before the layer changed (here a new optimised photo) is still drawing the tile from the old
    photo when the change clears the layer's kept tiles, and keeps its tile after that. The next view, of the
    changed layer, gets the tile drawn from the new photo."""
    cache = FakeTileCache()
    monkeypatch.setattr(layer_router, "tile_cache", cache)
    _engine(monkeypatch)
    before = _layer()
    after = _layer(cog_key="cogs/LtileFormat1-new.tif")
    after.last_edited = before.last_edited + timedelta(minutes=1)
    old_photo, new_photo = _flat_png((190, 40, 40)), _flat_png((40, 150, 60))

    async def views():
        drawing, changed = asyncio.Event(), asyncio.Event()

        async def draw(*, asset_url, **_):
            if asset_url.endswith("/cogs/LtileFormat1.tif"):
                drawing.set()
                await changed.wait()
                return old_photo
            return new_photo

        monkeypatch.setattr(layer_router, "_try_raster_engine_tile", draw)
        first = asyncio.create_task(_view(layer_router.get_raster_xyz_tile, before))
        await drawing.wait()
        await cache.invalidate_layer(before.layer_id)  # the change clears the layer's kept tiles...
        changed.set()  # ...while the first view is still drawing from the old photo
        assert (await first).body == old_photo
        return await _view(layer_router.get_raster_xyz_tile, after)

    assert asyncio.run(views()).body == new_photo


def test_tiles_kept_before_they_carried_the_layer_s_version_are_drawn_again(monkeypatch):
    """Tiles kept before tiles carried the layer's version are under names without it (webp:L:z:x:y). Nothing says
    which version of the layer they were drawn from, so they are not read: each is drawn again on its first view and
    kept under the version; the old names expire on their own."""
    cache = FakeTileCache()
    for fmt in (RASTER_FMT, WEBP_FMT):
        cache.kept[f"{fmt}:LtileFormat1:{Z}:{X}:{Y}"] = _flat_png((190, 40, 40))
    monkeypatch.setattr(layer_router, "tile_cache", cache)
    drawn = _engine(monkeypatch)

    reply = _ask(layer_router.get_raster_xyz_tile_webp, _layer())

    assert drawn == [(Z, X, Y)], "drawn again, not served from a name kept before"
    assert cache.kept[_kept_as(WEBP_FMT)] == reply.body


def test_a_browser_with_a_tile_from_before_a_change_in_the_same_second_gets_the_new_one(monkeypatch):
    """The check tag carries the layer's version to the microsecond: a browser whose tile was drawn before a change
    made in the same second asks with the old tag and is sent the tile again, not told it has it."""
    monkeypatch.setattr(layer_router, "tile_cache", FakeTileCache())
    _engine(monkeypatch)
    before, after = _layer(), _layer()
    before.last_edited = datetime(2026, 12, 19, 7, 0, 0, 100_000, tzinfo=timezone.utc)
    after.last_edited = before.last_edited + timedelta(milliseconds=300)

    old_tag = _ask(layer_router.get_raster_xyz_tile_webp, before).headers["etag"]
    reply = _ask(layer_router.get_raster_xyz_tile_webp, after, headers={"if-none-match": old_tag})

    assert reply.status_code == 200

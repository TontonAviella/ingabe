"""Tests for ESRI 10m Annual Land Use Land Cover integration.

Three tiers:
  1. Unit tests — pure logic (tile URLs, LUT correctness)
  2. Integration tests — endpoint + DB + map_service style pipeline
  3. Remote tests — actual S3 COG reads via render_tile (marked @pytest.mark.remote)
"""

import io
import json
import os
from datetime import date

import httpx
import numpy as np
import pytest
import rasterio
from rasterio._err import CPLE_BaseError
from rasterio.enums import Resampling

from src import worldcover
from src.services import kept_files
from src.worldcover import (
    WORLDCOVER_CLASSES,
    LUT_ALL,
    LUT_CROPLAND,
    get_lut,
    get_tile_urls,
    get_rwanda_tile_urls,
    render_tile,
)


# ── Kigali tile coordinates (pre-computed) ──
# lat=-1.94, lon=29.87 → z=10: x=596, y=517  |  z=8: x=149, y=129
KIGALI_Z, KIGALI_X, KIGALI_Y = 10, 596, 517


# ===========================================================================
# 1. Unit tests — tile URL resolution
# ===========================================================================

class TestGetTileUrls:
    def test_rwanda_zones(self):
        urls = get_tile_urls(["35M", "36M"], 2024)
        assert len(urls) == 2
        assert any("35M" in u for u in urls)
        assert any("36M" in u for u in urls)

    def test_single_zone(self):
        urls = get_tile_urls(["35M"], 2024)
        assert len(urls) == 1
        assert "35M" in urls[0]

    def test_url_format(self):
        urls = get_tile_urls(["35M", "36M"], 2024)
        for url in urls:
            assert url.startswith("https://io-10m-annual-lulc.s3.us-west-2.amazonaws.com/")
            assert url.endswith(".tif")

    def test_rwanda_convenience(self):
        urls = get_rwanda_tile_urls(2024)
        assert len(urls) == 2
        assert urls == get_tile_urls(["35M", "36M"], 2024)

    def test_custom_year(self):
        urls = get_tile_urls(["35M"], year=2023)
        assert "2023" in urls[0]


# ===========================================================================
# Which year's map is used
# ===========================================================================

@pytest.fixture
def bucket(monkeypatch):
    """The publisher's files: name -> the day it was last changed; None: the server fails."""
    files, asked = {}, []

    def head(url, timeout, verify):
        asked.append(name := url.rsplit("/", 1)[1])
        if files.get("down"):
            raise httpx.ConnectTimeout("no answer")
        changed = files.get(name)
        headers = {"last-modified": changed} if changed else {}
        return httpx.Response(200 if changed else 403, headers=headers, request=httpx.Request("HEAD", url))

    class Today(date):
        @classmethod
        def today(cls):
            return files.get("today", date(2027, 2, 1))

    monkeypatch.setattr(worldcover, "_found", None)
    monkeypatch.setattr(worldcover, "date", Today)
    monkeypatch.setattr(worldcover.httpx, "head", head)
    return files, asked


DECEMBER = "Thu, 17 Dec 2026 01:49:31 GMT"


def test_the_newest_year_is_taken_without_anybody_changing_the_code(bucket):
    files, asked = bucket
    files.update({"35M_2025.tif": DECEMBER, "36M_2025.tif": DECEMBER})
    assert worldcover.newest_year() == 2025
    first = len(asked)
    assert worldcover.newest_year() == 2025 and len(asked) == first  # looked up once a day


def test_a_year_with_one_zone_missing_is_not_taken(bucket):
    """Half of Rwanda would be of one year and half of another, or empty."""
    bucket[0]["35M_2025.tif"] = DECEMBER
    assert worldcover.newest_year() == worldcover.KNOWN_YEAR


@pytest.mark.parametrize("today, year", [(date(2026, 12, 24), 2024), (date(2027, 1, 15), 2024), (date(2027, 1, 16), 2025)])
def test_files_that_have_just_come_are_left_to_settle(bucket, today, year):
    """On 24 December 2026 the files of 2025 were a week old, and the publisher's page still ended at 2024."""
    bucket[0].update({"35M_2025.tif": DECEMBER, "36M_2025.tif": DECEMBER, "today": today})
    assert worldcover.newest_year() == year


def test_a_look_up_that_fails_keeps_the_year_before_it_and_is_tried_again_soon(bucket, monkeypatch):
    files, _ = bucket
    files["down"] = True
    clock = [1000.0]
    monkeypatch.setattr(worldcover.time, "monotonic", lambda: clock[0])
    assert worldcover.newest_year() == worldcover.KNOWN_YEAR
    files.update({"down": False, "35M_2025.tif": DECEMBER, "36M_2025.tif": DECEMBER})
    clock[0] += worldcover._RETRY_S + 1
    assert worldcover.newest_year() == 2025
    files["down"] = True
    clock[0] += worldcover._CHECK_S + 1
    assert worldcover.newest_year() == 2025


@pytest.fixture
def far_map(tmp_path, monkeypatch):
    """The archive's two files on this disk, 12 km across, with smaller pictures of their own; Rwanda is a part of each."""
    monkeypatch.setattr(kept_files, "ROOT", tmp_path / "kept")
    monkeypatch.setattr(worldcover, "_RWANDA_BOUNDS", (29.55, -2.07, 29.58, -2.04))
    monkeypatch.setattr(worldcover, "_OWN_STEP", 64)
    far = [str(tmp_path / f"{zone}.tif") for zone in ("35M", "36M")]
    for file, crs, west in zip(far, ("EPSG:32735", "EPSG:32736"), (780_000, 112_000)):
        classes = np.random.default_rng(3).choice(np.array([1, 2, 5, 7, 11], dtype=np.uint8), (1200, 1200))
        with rasterio.open(file, "w", driver="GTiff", width=1200, height=1200, count=1, dtype="uint8", crs=crs, nodata=0, tiled=True,
                           transform=rasterio.Affine(10, 0, west, 0, -10, 9_776_000)) as out:
            out.write(classes, 1)
            out.build_overviews([2, 4], Resampling.mode)
    monkeypatch.setattr(worldcover, "get_tile_urls", lambda zones, year: far)
    return far


def test_our_own_copy_of_the_land_map_gives_what_the_archive_gives(far_map, monkeypatch):
    assert worldcover.get_rwanda_tile_urls(2024) == far_map  # until it is here
    assert worldcover.keep(2024) == ["35M", "36M"] and worldcover.keep(2024) == []  # once
    own = worldcover.get_rwanda_tile_urls(2024)
    assert all("land-map" in path for path in own)
    for ours, theirs in zip(own, far_map):
        assert os.path.getsize(ours) < os.path.getsize(theirs)
        for level in ({}, {"overview_level": 0}, {"overview_level": 1}):  # as seen from near, and its smaller pictures
            with rasterio.open(ours, **level) as a, rasterio.open(theirs, **level) as b:
                mine, whole = a.read(1), b.read(1)
                assert a.profile["transform"] == b.profile["transform"] and mine.shape == whole.shape
                assert np.array_equal(mine[mine > 0], whole[mine > 0]) and 0.05 < (mine > 0).mean() < 0.9
    # the squares of a map and the counts of a district are read over a grid laid on the whole file
    inside = (29.555, -2.065, 29.575, -2.045)
    here = [vrt.read(1, window=vrt.window(*inside)) for vrt, _ in worldcover.open_rwanda_datasets_warped(2024)]
    monkeypatch.setattr(worldcover, "get_rwanda_tile_urls", lambda year: far_map)
    there = [vrt.read(1, window=vrt.window(*inside)) for vrt, _ in worldcover.open_rwanda_datasets_warped(2024)]
    assert all(np.array_equal(a, b) and (a > 0).any() for a, b in zip(here, there))


def test_a_copy_that_broke_off_is_never_read(far_map, monkeypatch):
    os.truncate(far_map[1], 200_000)
    with pytest.raises(CPLE_BaseError):
        worldcover.keep(2024)
    urls = worldcover.get_rwanda_tile_urls(2024)
    assert "land-map" in urls[0] and urls[1] == far_map[1]


def test_copying_the_land_map_keeps_little_in_memory(far_map, monkeypatch):
    """GDAL takes 5% of the machine's memory when nobody says how much: 1.2 GB on the server, in a container of 2."""
    import rasterio.shutil
    from rasterio._env import get_gdal_config

    real, seen = rasterio.shutil.copy, []
    monkeypatch.setattr(rasterio.shutil, "copy", lambda *a, **k: (seen.append(get_gdal_config("GDAL_CACHEMAX")), real(*a, **k))[1])
    worldcover.keep(2024)
    assert seen and all(int(some) in (128, 128 * 2**20) for some in seen)


def test_a_copy_a_full_disk_emptied_is_not_kept(far_map, monkeypatch):
    """It opens well and holds nothing, and a land map with nothing in it has no lakes."""
    import rasterio.shutil

    def copy(src, path, **options):
        with rasterio.open(path, "w", driver="GTiff", width=src.width, height=src.height, count=1, dtype="uint8", crs=src.crs, transform=src.transform,
                           nodata=0, sparse_ok=True, tiled=True) as out:
            out.build_overviews([2, 4], Resampling.nearest)

    monkeypatch.setattr(rasterio.shutil, "copy", copy)
    with pytest.raises(OSError, match="disk full"):
        worldcover.keep(2024)
    assert worldcover.get_rwanda_tile_urls(2024) == far_map


def test_a_layers_tiles_are_of_the_year_it_was_made_with():
    """A layer named 2024 must not turn into the map of 2025 under its reader's eyes."""
    made = {"worldcover": True, "worldcover_mode": "cropland", "worldcover_year": 2025, "clip_district": "Huye", "clip_sector": "Tumba"}
    assert worldcover.tile_url(made) == "/api/worldcover/{z}/{x}/{y}.png?mode=cropland&year=2025&district=Huye&sector=Tumba"
    assert worldcover.tile_url({"worldcover": True, "clip_bbox": [29.1, -2.2, 29.3, -2.0]}) == (
        "/api/worldcover/{z}/{x}/{y}.png?mode=all&bbox=29.1,-2.2,29.3,-2.0")


@pytest.mark.anyio
@pytest.mark.parametrize("asked, name", [({"bbox": [29.1, -2.2, 29.3, -2.0]}, "ESRI Land Cover 2025 (Clipped)"),
                                         ({"mode": "cropland"}, "ESRI Land Cover 2025 — Cropland")])
async def test_a_new_layer_is_of_the_newest_year_and_says_so(monkeypatch, asked, name):
    from contextlib import asynccontextmanager

    from src.routes import websocket
    from src.services import map_versions
    from src.services.legacy_tool_shim import LEGACY_HANDLERS, LegacyToolContext

    written = []

    class Conn:
        async def execute(self, sql, *values):
            written.append((" ".join(sql.split()), values))

    @asynccontextmanager
    async def action(*args, **kwargs):
        yield None

    async def add_layers(conn, map_id, layer_ids):
        return layer_ids

    monkeypatch.setattr(websocket, "kue_ephemeral_action", action)
    monkeypatch.setattr(map_versions, "add_layers", add_layers)
    monkeypatch.setattr(worldcover, "newest_year", lambda: 2025)
    result = await LEGACY_HANDLERS["add_land_cover_layer"](LegacyToolContext(
        user_id="u", partner_id="p", conversation_id=1, map_id="M", project_id="P", conn=Conn(), arguments=asked))
    assert result["status"] == "success" and result["layer_name"] == name
    assert result["source"] == "ESRI 10 m annual land use/land cover 2025" and result["care"] == worldcover.CARE
    layer = next(values for sql, values in written if sql.startswith("INSERT INTO map_layers"))
    assert layer[2] == name and json.loads(layer[3])["worldcover_year"] == 2025


@pytest.mark.anyio
async def test_the_tile_route_draws_and_keeps_each_year_apart(monkeypatch):
    from fastapi import HTTPException

    from src.routes import worldcover_router as route

    kept, drawn = {}, []

    class Cache:
        async def get(self, key, *where, version):
            return kept.get((key, where))

        async def put(self, key, z, x, y, data, version):
            kept[(key, (z, x, y))] = data

    monkeypatch.setattr(route, "tile_cache", Cache())
    monkeypatch.setattr(route, "render_tile", lambda *where, year, **_: drawn.append(year) or f"map of {year}".encode())
    nothing = {"mode": "all", "district": None, "sector": None, "cell": None, "village": None, "bbox": None}
    for year in (2024, 2025, 2024):
        answer = await route.get_worldcover_tile(10, 596, 517, **nothing, year=year)
        assert answer.body == f"map of {year}".encode()
    assert drawn == [2024, 2025]
    with pytest.raises(HTTPException) as no:
        await route.get_worldcover_tile(10, 596, 517, **nothing, year=date.today().year)
    assert no.value.status_code == 400


# ===========================================================================
# 2. Unit tests — colormap LUTs
# ===========================================================================

class TestColormaps:
    def test_worldcover_classes_count(self):
        assert len(WORLDCOVER_CLASSES) == 9

    def test_cropland_value(self):
        assert 5 in WORLDCOVER_CLASSES
        assert WORLDCOVER_CLASSES[5] == "Crops"

    def test_lut_shape(self):
        assert LUT_ALL.shape == (256, 4)
        assert LUT_CROPLAND.shape == (256, 4)

    def test_lut_dtype(self):
        assert LUT_ALL.dtype == np.uint8
        assert LUT_CROPLAND.dtype == np.uint8

    def test_lut_all_has_colors_for_classes(self):
        for val in WORLDCOVER_CLASSES:
            rgba = LUT_ALL[val]
            assert rgba[3] > 0, f"Class {val} ({WORLDCOVER_CLASSES[val]}) has zero alpha"

    def test_lut_all_nodata_transparent(self):
        assert LUT_ALL[0][3] == 0

    def test_lut_cropland_highlights_5(self):
        rgba = LUT_CROPLAND[5]
        assert rgba[3] == 255
        assert rgba[1] > rgba[0]  # green > red

    def test_lut_cropland_mutes_others(self):
        for val in WORLDCOVER_CLASSES:
            if val == 5:
                continue
            rgba = LUT_CROPLAND[val]
            assert rgba[3] < 255, f"Class {val} should be semi-transparent in cropland mode"

    def test_get_lut_all(self):
        assert np.array_equal(get_lut("all"), LUT_ALL)

    def test_get_lut_cropland(self):
        assert np.array_equal(get_lut("cropland"), LUT_CROPLAND)

    def test_get_lut_default(self):
        assert np.array_equal(get_lut("unknown"), LUT_ALL)


# ===========================================================================
# 3. Router — input validation (no network needed)
# ===========================================================================

@pytest.mark.anyio
async def test_worldcover_tile_invalid_coords(client):
    response = await client.get("/api/worldcover/-1/0/0.png")
    assert response.status_code == 400

    response = await client.get("/api/worldcover/20/0/0.png")
    assert response.status_code == 400


@pytest.mark.anyio
async def test_worldcover_tile_invalid_mode(client):
    response = await client.get("/api/worldcover/5/0/0.png?mode=invalid")
    assert response.status_code == 422


# ===========================================================================
# 4. Remote tests — real S3 COG data flow (render_tile → rio-tiler → PNG)
# ===========================================================================

@pytest.mark.remote
class TestRenderTileRealData:
    """Tests that actually read ESRI LULC COGs from S3.

    These require network access to io-10m-annual-lulc.s3.us-west-2.amazonaws.com.
    Run with: pytest -xvs -m remote src/test_worldcover.py
    """

    def test_render_tile_kigali_all_mode(self):
        """render_tile with Kigali coords returns a real PNG with visible pixels."""
        png_bytes = render_tile(KIGALI_X, KIGALI_Y, KIGALI_Z, mode="all", year=2024)

        assert png_bytes is not None, "render_tile returned None — tile wrongly classified as outside extent"
        assert len(png_bytes) > 1000, (
            f"PNG is only {len(png_bytes)} bytes — likely a transparent/empty tile, not real data"
        )

        # Decode the PNG and verify it has non-transparent pixels
        from PIL import Image
        img = Image.open(io.BytesIO(png_bytes))
        assert img.size == (256, 256), f"Expected 256x256, got {img.size}"
        assert img.mode == "RGBA"

        pixels = np.array(img)
        alpha = pixels[:, :, 3]
        non_transparent_count = int(np.sum(alpha > 0))
        assert non_transparent_count > 1000, (
            f"Only {non_transparent_count} non-transparent pixels — expected significant land cover data for Kigali"
        )

        # Verify we see multiple land cover classes (Kigali has built-up + cropland + vegetation)
        opaque_mask = alpha > 0
        unique_colors = set()
        for r, g, b, a in pixels[opaque_mask]:
            unique_colors.add((int(r), int(g), int(b)))
        assert len(unique_colors) >= 2, (
            f"Only {len(unique_colors)} unique colour(s) — expected multiple land cover classes near Kigali"
        )

    def test_render_tile_kigali_cropland_mode(self):
        """Cropland mode returns PNG with green highlights and muted background."""
        png_bytes = render_tile(KIGALI_X, KIGALI_Y, KIGALI_Z, mode="cropland", year=2024)

        assert png_bytes is not None
        assert len(png_bytes) > 500

        from PIL import Image
        img = Image.open(io.BytesIO(png_bytes))
        pixels = np.array(img)
        alpha = pixels[:, :, 3]

        # Should have some visible pixels
        assert int(np.sum(alpha > 0)) > 500

        # Verify we see the cropland highlight green (34, 197, 94) or the muted gray (120, 120, 120)
        has_highlight = False
        has_muted = False
        for r, g, b, a in pixels[alpha > 0]:
            if int(g) > 150 and int(r) < 100:  # greenish = cropland highlight
                has_highlight = True
            if int(a) < 200 and int(r) == int(g) == int(b):  # gray + semi-transparent = muted
                has_muted = True
        assert has_highlight or has_muted, (
            "Expected cropland highlight (green) or muted (gray) pixels — saw neither"
        )

    def test_render_tile_outside_rwanda_returns_none(self):
        """Tile far from Rwanda should return None (TileOutsideBounds)."""
        # North pole area at z=10
        result = render_tile(512, 100, 10, mode="all", year=2024)
        assert result is None, "Expected None for tile outside Rwanda/WorldCover extent"


# ===========================================================================
# 5. Endpoint integration — real data through the HTTP layer
# ===========================================================================

@pytest.mark.remote
@pytest.mark.anyio
async def test_worldcover_endpoint_kigali_real_png(client):
    """GET /api/worldcover/10/596/517.png returns a real colormapped PNG."""
    response = await client.get(
        f"/api/worldcover/{KIGALI_Z}/{KIGALI_X}/{KIGALI_Y}.png?mode=all"
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.headers.get("access-control-allow-origin") == "*"
    assert "max-age" in response.headers.get("cache-control", "")

    png_bytes = response.content
    assert len(png_bytes) > 1000, (
        f"Endpoint returned only {len(png_bytes)} bytes — not real WorldCover data"
    )

    # Decode and verify actual pixel content
    from PIL import Image
    img = Image.open(io.BytesIO(png_bytes))
    assert img.size == (256, 256)

    pixels = np.array(img)
    non_transparent = int(np.sum(pixels[:, :, 3] > 0))
    assert non_transparent > 1000, f"Only {non_transparent} visible pixels from endpoint"


@pytest.mark.remote
@pytest.mark.anyio
async def test_worldcover_endpoint_cropland_mode(client):
    """Cropland mode via endpoint returns different data than 'all' mode."""
    resp_all = await client.get(
        f"/api/worldcover/{KIGALI_Z}/{KIGALI_X}/{KIGALI_Y}.png?mode=all"
    )
    resp_crop = await client.get(
        f"/api/worldcover/{KIGALI_Z}/{KIGALI_X}/{KIGALI_Y}.png?mode=cropland"
    )

    assert resp_all.status_code == 200
    assert resp_crop.status_code == 200

    # The two modes should produce different PNGs
    assert resp_all.content != resp_crop.content, (
        "all and cropland modes returned identical bytes — colormap switching may be broken"
    )


# ===========================================================================
# 6. Map service integration — worldcover layer → style.json tile source
# ===========================================================================

@pytest.mark.anyio
async def test_worldcover_layer_appears_in_map_style(auth_client):
    """Create a map, insert a worldcover raster layer, verify style.json has the tile source."""
    from src.utils import generate_id
    from src.structures import async_conn

    # 1. Create a fresh map
    map_response = await auth_client.post(
        "/api/maps/create", json={"title": "WorldCover Style Test"}
    )
    assert map_response.status_code == 200
    map_id = map_response.json()["id"]

    layer_id = generate_id(prefix="L")
    style_id = generate_id(prefix="S")
    meta = json.dumps({"worldcover": True, "worldcover_mode": "cropland"})

    # 2. Insert a worldcover raster layer directly (same as the tool handler does)
    async with async_conn("test_worldcover_style") as conn:
        # Get owner from the map
        row = await conn.fetchrow(
            "SELECT owner_uuid FROM user_mundiai_maps WHERE id = $1", map_id
        )
        owner_uuid = row["owner_uuid"]

        await conn.execute(
            """
            INSERT INTO map_layers
            (layer_id, owner_uuid, name, type, metadata, bounds, source_map_id,
             created_on, last_edited)
            VALUES ($1, $2, 'ESA WorldCover — Cropland', 'raster',
                    $3, $4, $5,
                    CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """,
            layer_id, owner_uuid, meta,
            [28.86, -2.84, 30.90, -1.05], map_id,
        )

        await conn.execute(
            """
            INSERT INTO layer_styles (style_id, layer_id, style_json, created_by, created_on)
            VALUES ($1, $2, '[]', $3, CURRENT_TIMESTAMP)
            """,
            style_id, layer_id, owner_uuid,
        )

        await conn.execute(
            """
            INSERT INTO map_layer_styles (map_id, layer_id, style_id)
            VALUES ($1, $2, $3)
            """,
            map_id, layer_id, style_id,
        )

        await conn.execute(
            """
            UPDATE user_mundiai_maps
            SET layers = CASE
                WHEN layers IS NULL THEN ARRAY[$1]
                ELSE array_append(layers, $1)
            END
            WHERE id = $2
            """,
            layer_id, map_id,
        )

    # 3. Fetch style.json — this exercises the real map_service.py code path
    style_response = await auth_client.get(f"/api/maps/{map_id}/style.json")
    assert style_response.status_code == 200
    style_json = style_response.json()

    # 4. Verify the worldcover tile source exists in the style
    sources = style_json.get("sources", {})
    worldcover_source = None
    for source_name, source_details in sources.items():
        if source_details.get("type") == "raster" and "tiles" in source_details:
            tiles = source_details["tiles"]
            if any("worldcover" in t and "mode=cropland" in t for t in tiles):
                worldcover_source = source_details
                break

    assert worldcover_source is not None, (
        f"WorldCover tile source not found in style.json sources. "
        f"Sources: {json.dumps(sources, indent=2)}"
    )

    # Verify tile URL structure
    tile_url = worldcover_source["tiles"][0]
    assert "/api/worldcover/{z}/{x}/{y}.png" in tile_url
    assert "mode=cropland" in tile_url
    assert worldcover_source["tileSize"] == 256
    assert worldcover_source.get("maxzoom") == 14

    # 5. Verify the raster layer entry exists in the style layers
    layers = style_json.get("layers", [])
    raster_layer = next(
        (l for l in layers if l.get("id") == f"raster-layer-{layer_id}"),
        None,
    )
    assert raster_layer is not None, (
        f"Raster layer 'raster-layer-{layer_id}' not found in style.json layers"
    )
    assert raster_layer["type"] == "raster"
    # Should have opacity paint property
    assert raster_layer.get("paint", {}).get("raster-opacity") == 0.85


# ===========================================================================
# 7. Tool definition check
# ===========================================================================

def test_add_land_cover_tool_in_tools_json():
    with open("src/geoprocessing/tools.json") as f:
        tools = json.load(f)

    tool = next((t for t in tools if t["function"]["name"] == "add_land_cover_layer"), None)
    assert tool is not None, "add_land_cover_layer tool not found in tools.json"

    params = tool["function"]["parameters"]
    assert "mode" in params["properties"]
    assert params["properties"]["mode"]["enum"] == ["all", "cropland"]

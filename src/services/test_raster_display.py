import io

import numpy as np
import pytest
import rasterio
from PIL import Image, ImageDraw, ImageFilter
from rasterio.transform import from_bounds
from rio_tiler.io import Reader

from src.services import raster_display

# A small field near Cyampirita, in Web Mercator like the stored COGs.
MERCATOR_BOUNDS = (3386000.0, -189300.0, 3386400.0, -189100.0)


def _write_tif(path, bands: np.ndarray) -> str:
    count, height, width = bands.shape
    with rasterio.open(
        path, "w", driver="GTiff", width=width, height=height, count=count,
        dtype=bands.dtype, crs="EPSG:3857",
        transform=from_bounds(*MERCATOR_BOUNDS, width, height),
    ) as dst:
        dst.write(bands)
    return str(path)


@pytest.mark.parametrize(
    "metadata, expected",
    [
        ({"band_count": 4}, (1, 2, 3)),
        ({"band_count": 3}, None),
        ({"band_count": 1}, None),
        ({}, None),
        (None, None),
    ],
)
def test_display_indexes(metadata, expected):
    assert raster_display.display_indexes(metadata) == expected


def test_four_band_ortho_renders_as_rgba_png(tmp_path):
    rgba = np.zeros((4, 64, 128), dtype=np.uint8)
    rgba[0], rgba[1], rgba[2], rgba[3] = 30, 160, 40, 255
    metadata = {"band_count": 4}
    with Reader(_write_tif(tmp_path / "ortho.tif", rgba)) as src:
        img = src.preview(indexes=raster_display.display_indexes(metadata))
    png = Image.open(io.BytesIO(raster_display.render_png(img, metadata)))
    assert png.mode == "RGBA"
    assert png.getpixel((10, 10)) == (30, 160, 40, 255)


def test_single_band_with_stats_is_coloured(tmp_path):
    band = np.linspace(0, 1, 64 * 128, dtype=np.float32).reshape(1, 64, 128)
    metadata = {"band_count": 1, "raster_value_stats_b1": {"min": 0.0, "max": 1.0}}
    with Reader(_write_tif(tmp_path / "ndvi.tif", band)) as src:
        img = src.preview(indexes=raster_display.display_indexes(metadata))
    png = Image.open(io.BytesIO(raster_display.render_png(img, metadata))).convert("RGB")
    low, high = png.getpixel((0, 0)), png.getpixel((127, 63))
    assert low != high
    assert len(set(low)) > 1, "a coloured ramp, not greyscale"


@pytest.mark.parametrize("metadata, optimized, bands", [
    ({"band_count": 4, "alpha_band": 4}, True, "1,2,3,4"),  # or the gaps of a drone map are drawn black
    ({"band_count": 4, "alpha_band": 4}, False, "1,2,3"),  # the engine warps a raw upload as three bands only
    ({"band_count": 4}, True, "1,2,3"),  # the fourth band may be near infrared
    ({"band_count": 5, "alpha_band": 5}, True, "1,2,3"),
    ({"band_count": 2}, True, "1,2"),
    ({"band_count": 1}, True, "1"),
    ({}, True, "1,2,3"),
    (None, True, "1,2,3"),
])
def test_the_tile_engine_is_asked_for_the_transparency_only_where_it_is(metadata, optimized, bands):
    assert raster_display.engine_bands(metadata, optimized=optimized) == bands


def _drawn_tile() -> bytes:
    """A 256-pixel tile as the engine draws a drone map: leaves and stones on soil, a little soft, and no picture in
    one corner."""
    rng = np.random.default_rng(7)
    field = Image.new("RGB", (256, 256), (150, 112, 72))
    draw = ImageDraw.Draw(field)
    for _ in range(900):
        x, y = (int(v) for v in rng.integers(0, 256, 2))
        dx, dy = (int(v) for v in rng.integers(-9, 10, 2))
        leaf = rng.random() < 0.7
        colour = (int(rng.integers(30, 90)), int(rng.integers(90, 170)), int(rng.integers(20, 70))) if leaf else \
            tuple(int(c) for c in rng.integers(120, 200, 3))
        draw.line([(x, y), (x + dx, y + dy)], fill=colour, width=int(rng.integers(1, 3)))
    rgba = np.dstack([np.asarray(field.filter(ImageFilter.GaussianBlur(1.0))), np.full((256, 256), 255, np.uint8)])
    rgba[:64, :64, 3] = 0  # outside the photo
    out = io.BytesIO()
    Image.fromarray(rgba, "RGBA").save(out, format="PNG")
    return out.getvalue()


def test_a_map_tile_as_webp_is_the_same_picture_and_smaller():
    png = _drawn_tile()
    webp = raster_display.tile_webp(png)

    served = Image.open(io.BytesIO(webp))
    assert (served.format, served.size) == ("WEBP", (256, 256))
    drawn = np.asarray(Image.open(io.BytesIO(png)).convert("RGBA")).astype(float)
    shown = np.asarray(served.convert("RGBA")).astype(float)
    assert (shown[..., 3] == drawn[..., 3]).all(), "transparency is kept exactly"
    opaque = drawn[..., 3] == 255
    mse = ((shown[..., :3] - drawn[..., :3]) ** 2)[opaque].mean()
    # This tile measured 36.9 dB at quality 90, 34.5 at Pillow's default (80) and 31.8 at 50 (Pillow 12.2,
    # 2026-12-19); real drone tiles measured 33 to 42 dB at 90.
    assert 10 * np.log10(255**2 / mse) > 35
    assert len(webp) < len(png) / 3


def test_a_16_bit_grey_tile_is_shown_by_its_top_eight_bits_not_cut_off():
    grey = np.linspace(0, 65535, 256 * 256).reshape(256, 256).astype(np.uint16)
    out = io.BytesIO()
    Image.fromarray(grey).save(out, format="PNG")

    shown = np.asarray(Image.open(io.BytesIO(raster_display.tile_webp(out.getvalue()))).convert("L")).astype(float)
    assert np.abs(shown - (grey >> 8)).mean() < 2  # as a browser shows that PNG; cut off at 255 it would be ~127


def test_an_rgb_tile_whose_nodata_colour_is_transparent_stays_transparent():
    """The tile engine draws a raw upload with GDAL, whose PNG marks a 3-band tile's nodata colour transparent (tRNS);
    a browser shows those pixels as transparent, and so must the WebP, not as a black frame."""
    rgb = np.zeros((256, 256, 3), np.uint8)
    rgb[64:192, 64:192] = (90, 140, 60)
    out = io.BytesIO()
    Image.fromarray(rgb, "RGB").save(out, format="PNG", transparency=(0, 0, 0))
    drawn = np.asarray(Image.open(io.BytesIO(out.getvalue())).convert("RGBA"))

    shown = np.asarray(Image.open(io.BytesIO(raster_display.tile_webp(out.getvalue()))).convert("RGBA"))
    assert (drawn[..., 3] == 0).sum() == 256 * 256 - 128 * 128
    assert (shown[..., 3] == drawn[..., 3]).all(), "the nodata frame is transparent, as the browser shows the PNG"


def test_the_map_asks_for_webp_tiles():
    assert raster_display.tile_url("LuTBWThM93g5") == "/api/layer/LuTBWThM93g5/{z}/{x}/{y}.webp"

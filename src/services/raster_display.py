"""How a stored raster layer is drawn as a picture: which bands are shown, how one band is coloured, and the
picture format its map tiles are served in.

One home for every place that draws a raster layer, so a drone orthophoto looks the same on the map
tiles (`tile_url`) as in a rendered picture of the map.
"""

from __future__ import annotations

import asyncio
import io
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, NamedTuple, Optional

from PIL import Image

from src.services import raster_process
from src.services.gdal_http import GDAL_HTTP_TIMEOUTS
from src.tile_cache import RASTER_FMT, WEBP_FMT

logger = logging.getLogger(__name__)

# Single-band rasters with value statistics are stretched over their min..max and coloured with this.
SINGLE_BAND_COLORMAP = "spectral_r"


class TileFormat(NamedTuple):
    """A picture format the map tiles of a stored raster layer are served in.

    The tile engine (rasterd) and rio-tiler draw every tile as a PNG; `encode(png, exact)` makes the served picture
    from that PNG, with every colour as drawn when `exact` (None: the PNG is served as drawn)."""

    suffix: str  # of the tile's URL: /api/layer/{id}/{z}/{x}/{y}.<suffix>
    media_type: str
    cache_fmt: str  # prefix of the tile's key in the Redis tile cache (src/tile_cache.py)
    encode: Optional[Callable[[bytes, bool], bytes]] = None

    async def from_drawn(self, png: bytes, metadata: Optional[dict]) -> bytes:
        """The drawn tile `png` of the layer with `metadata`, in this format; a colour-ramped layer's colours exactly
        as drawn. Encoding runs on the tile encoders' own threads."""
        if self.encode is None:
            return png
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_TILE_ENCODERS, self.encode, png, colour_ramped(metadata))


# The tile encoders' own threads, not asyncio's shared default pool, which Sage's tools and raster work fill: the
# map's tiles never wait behind them. A 256-pixel tile takes about 20 ms of one core (Pillow lets go of the GIL).
TILE_ENCODE_THREADS = 4
_TILE_ENCODERS = ThreadPoolExecutor(max_workers=TILE_ENCODE_THREADS, thread_name_prefix="tile-encode")

# Quality of the map's lossy WebP tiles, chosen 2026-12-19 on drone tiles of Murambi (0.3 cm a pixel) and Cyampirita
# (3 cm) against the PNG drawn for them: at 90 a tile is 5 to 11 times smaller and, looked at 8 times enlarged,
# keeps the grass and soil texture that 85 smooths.
TILE_WEBP_QUALITY = 90


def tile_webp(png: bytes, exact: bool = False) -> bytes:
    """The drawn tile `png` as the WebP the map loads.

    Lossy at TILE_WEBP_QUALITY: it looks the same and is 5 to 11 times smaller. `exact`, for a colour-ramped layer
    whose colours the legend reads: lossless, every colour as drawn (lossy moved up to 69 of the ramp's 255 steps at
    sharp field edges) and still smaller than the PNG (2.7 times on a test NDVI tile, 2026-12-19).

    Transparency is kept exactly (WebP keeps alpha without loss), including the colour an RGB tile marks transparent
    (tRNS), which Pillow would otherwise drop. A 16-bit grey tile is shown by its top 8 bits, as a browser shows that
    PNG, not cut off at 255.
    """
    img = Image.open(io.BytesIO(png))
    if img.mode == "I" or img.mode.startswith("I;16"):
        img = img.convert("I").point(lambda v: v * (1 / 256)).convert("L")
    if img.mode == "RGB" and img.has_transparency_data:
        img = img.convert("RGBA")
    out = io.BytesIO()
    if exact:
        img.save(out, format="WEBP", lossless=True)
    else:
        img.save(out, format="WEBP", quality=TILE_WEBP_QUALITY, method=4)
    return out.getvalue()


PNG_TILE = TileFormat("png", "image/png", RASTER_FMT)
WEBP_TILE = TileFormat("webp", "image/webp", WEBP_FMT, tile_webp)

# The format the map style asks for (`tile_url`) and the tile prewarm after an upload fills. WebP since
# 2026-12-19: a screen of drone tiles was 5 to 7 MB as PNG and the wait for it was the download.
MAP_TILE = WEBP_TILE


def tile_url(layer_id: str) -> str:
    """The map's tile URL template of a stored raster layer; MapLibre fills in z, x and y."""
    return f"/api/layer/{layer_id}/{{z}}/{{x}}/{{y}}.{MAP_TILE.suffix}"


def display_indexes(metadata: Optional[dict]) -> Optional[tuple[int, ...]]:
    """The bands to read for display, or None for all of them.

    The PNG driver caps at 4 bands (RGBA). rio-tiler appends an implicit mask, so a 4-band drone
    ortho becomes 5 bands at encode and CPLE_NotSupportedError fires. Any raster with more than 3
    bands is read as its first 3; the mask becomes the alpha channel.
    """
    band_count = (metadata or {}).get("band_count")
    if isinstance(band_count, int) and band_count > 3:
        return (1, 2, 3)
    return None


def engine_bands(metadata: Optional[dict], *, optimized: bool) -> str:
    """The bands to ask the tile engine (rasterd) for. Unlike rio-tiler it applies no mask of its own: without the
    alpha band, places with no picture are drawn black. It takes that band from the optimised file only; a raw
    upload is warped first, as red, green and blue."""
    metadata = metadata or {}
    try:
        band_count = int(metadata["band_count"])
    except (KeyError, TypeError, ValueError):
        band_count = 3
    if band_count <= 1:
        return "1"
    if band_count == 2:
        return "1,2"
    return "1,2,3,4" if optimized and metadata.get("alpha_band") == 4 else "1,2,3"


def colour_ramped(metadata: Optional[dict]) -> bool:
    """Whether the layer is drawn with the colour ramp (SINGLE_BAND_COLORMAP): a single band with stored value
    statistics, such as NDVI or plant heights, whose colours the legend reads. The tile engine draws no colour
    ramps, so rio-tiler draws these tiles."""
    return "raster_value_stats_b1" in (metadata or {})


def render_png(img: Any, metadata: Optional[dict]) -> bytes:
    """Encode a rio-tiler ImageData read with `display_indexes` as the PNG the map shows."""
    metadata = metadata or {}
    if colour_ramped(metadata):
        from rio_tiler.colormap import cmap  # lazy: rio-tiler loads GDAL; app startup stays light

        min_val = metadata["raster_value_stats_b1"]["min"]
        max_val = metadata["raster_value_stats_b1"]["max"]
        img.rescale(in_range=((min_val, max_val),), out_range=((0, 255),))
        return img.render(img_format="PNG", colormap=cmap.get(SINGLE_BAND_COLORMAP))
    return img.render(img_format="PNG")


def _preview_png_raw(
    cog_url: str,
    metadata: Optional[dict],
    bounds: tuple[float, float, float, float],
    max_size: int,
    env: dict[str, str],
) -> tuple[str, Any]:
    """In a raster worker: ("png", bytes) of `bounds` in Web Mercator, ("outside", None) or ("error", message)."""
    import rasterio
    from rio_tiler.errors import TileOutsideBounds
    from rio_tiler.io import Reader

    try:
        with rasterio.Env(**env), Reader(cog_url) as src:
            img = src.part(
                bounds,
                bounds_crs="EPSG:4326",
                dst_crs="EPSG:3857",
                max_size=max_size,
                indexes=display_indexes(metadata),
            )
            return "png", render_png(img, metadata)
    except TileOutsideBounds:
        return "outside", None
    except Exception as e:
        return "error", f"{type(e).__name__}: {e}"


async def preview_png(
    cog_url: str,
    metadata: Optional[dict],
    bounds: tuple[float, float, float, float],
    max_size: int,
) -> Optional[bytes]:
    """The raster inside WGS84 `bounds` as a Web Mercator PNG at most `max_size` pixels a side, as the map shows it.

    None when the raster could not be read (logged with the reason) or does not cover `bounds`.
    """
    try:
        kind, got = await asyncio.to_thread(
            raster_process.run, _preview_png_raw, cog_url, metadata, bounds, max_size, GDAL_HTTP_TIMEOUTS,
        )
    except Exception as e:  # the worker died or never answered
        kind, got = "error", f"raster worker: {e!r}"
    if kind == "error":
        logger.warning("Raster preview read failed for %s: %s", cog_url.split("?")[0], got)
        return None
    return got

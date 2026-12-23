"""How an optimised map (a cloud-optimised GeoTIFF, "COG") is packed. Every packing here gives back the same picture.

A new map is packed quickly, because someone waits for it: each pixel is stored as its difference from its neighbour
(PREDICTOR). A piece of a real drone map took 70% of the space it took without, in the same time. A stored colour map can
be packed again into lossless WebP, which took 40% but seven times as long: at night, when nobody waits (map_repacking.py).
Under fully see-through pixels WebP may keep another colour; the see-through layer itself stays the same, and that is what
every reader of a map goes by.
"""

from __future__ import annotations

from typing import Any

_COG = {"BIGTIFF": "YES", "BLOCKSIZE": "512", "OVERVIEWS": "AUTO", "OVERVIEW_RESAMPLING": "NEAREST", "NUM_THREADS": "4"}
# BIGTIFF: drone maps with their smaller sizes routinely pass the 4 GB a classic TIFF can hold.
_SMALLEST = {**_COG, "COMPRESS": "WEBP", "QUALITY": "100", "OVERVIEW_QUALITY": "100"}  # 100: without loss

# What gdalwarp and gdal_translate are told for a new map.
NEW_MAP = ["-of", "COG", *(word for name, value in {**_COG, "COMPRESS": "DEFLATE", "PREDICTOR": "YES"}.items()
                           for word in ("-co", f"{name}={value}"))]


def can_be_smaller(path: str) -> bool:
    """Whether this map is a colour picture not yet packed as WebP (which holds 3 or 4 bands of 8 bits), and whole: a
    map packed with loss keeps its packing."""
    import rasterio

    with rasterio.open(path) as ds:
        return (ds.count in (3, 4) and set(ds.dtypes) == {"uint8"}
                and ds.compression is not None and ds.compression.name in ("deflate", "lzw", "zstd"))


def pack_smallest(source: str, target: str) -> None:
    """Write `source` again as lossless WebP. Raises when that fails or the picture is not the same."""
    import rasterio
    import rasterio.shutil

    # GDAL keeps 5% of the machine's memory by itself: packing took 4.7 GB on the live server, more than a night job may.
    with rasterio.Env(GDAL_CACHEMAX=128):  # MB
        rasterio.shutil.copy(source, target, driver="COG", **_SMALLEST)
        if not same_picture(source, target):
            raise RuntimeError("the packed map is not the same picture")


def same_picture(one: str, other: str) -> bool:
    """Whether two maps lie on the same ground and show the same in every pixel, at full size and at every smaller size."""
    import rasterio

    with rasterio.open(one) as a, rasterio.open(other) as b:
        if (a.shape, a.count, a.dtypes, a.crs, a.nodata) != (b.shape, b.count, b.dtypes, b.crs, b.nodata):
            return False
        if not a.transform.almost_equals(b.transform, precision=1e-9) or a.overviews(1) != b.overviews(1):
            return False
        levels = len(a.overviews(1))
    return all(_same_level(one, other, level) for level in (None, *range(levels)))


def _at(path: str, level: int | None) -> Any:
    """The map at full size (None) or at one of its smaller sizes."""
    import rasterio

    return rasterio.open(path) if level is None else rasterio.open(path, overview_level=level)


def _same_level(one: str, other: str, level: int | None) -> bool:
    with _at(one, level) as a, _at(other, level) as b:
        for y in range(0, a.height, 4096):
            for x in range(0, a.width, 4096):
                window = ((y, min(y + 4096, a.height)), (x, min(x + 4096, a.width)))
                p, q = a.read(window=window), b.read(window=window)
                differs = (p != q).any(axis=0)
                if a.count == 4:  # see-through in both: nobody sees the colour below
                    differs &= ~((p[3] == 0) & (q[3] == 0))
                if differs.any():
                    return False
    return True

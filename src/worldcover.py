import logging
import threading
import time
from datetime import date
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote
from xml.sax.saxutils import escape

import httpx
import numpy as np
from shapely.geometry import box

from src.services import kept_files, web_tls

logger = logging.getLogger(__name__)

# ESRI / Impact Observatory 10m Annual Land Use Land Cover (9-class)
# COG tiles on public AWS S3 — Sentinel-2 MGRS grid, UTM projection
_LULC_BASE = "https://io-10m-annual-lulc.s3.us-west-2.amazonaws.com"

# Rwanda spans MGRS zones 35M and 36M
_RWANDA_MGRS_ZONES = ["35M", "36M"]

# A map of each year is published some months after it; the app takes the newest by itself (newest_year).
KNOWN_YEAR = 2024  # there for certain: what is used when nothing newer is found, or cannot be looked for
YEAR_OF_OLD_LAYERS = 2024  # land cover layers made before they kept their year (24 December 2026) are of this one
SETTLED_DAYS = 30  # the files of 2025 were a week old and not announced yet on 24 December 2026: a file this old is no longer changed
_CHECK_S, _RETRY_S = 24 * 3600, 15 * 60  # how long an answer holds; how soon a check that failed is tried again

# Measured in Rwanda, square by square, on 24 December 2026: 18.3% of the land had another class in 2024 than in 2023, and 18.3%
# another in 2025 than in 2024, mostly crops for rangeland or the other way round. Ruhango's cropland went from 34% to 24% to 15%.
CARE = ("The map is an estimate made from satellite pictures. From one year's map to the next nearly one square in five changes class, "
        "mostly between crops and rangeland, so a difference between two years does not show that the land itself changed.")

_COPY_CACHE_MB = 128  # left to itself GDAL keeps 5% of the machine's memory: 1.2 GB, in a container of 2 (found 2026-12-24)
_OWN_STEP = 512  # squares: whole ones of the archive's smallest picture, so that each picture is cut where its squares end

_found: Optional[Tuple[int, float]] = None  # (the newest year, until when that holds)
_finding = threading.Lock()


def source(year: int) -> str:
    return f"ESRI 10 m annual land use/land cover {year}"


def newest_year() -> int:
    """The newest year whose map is there for all of Rwanda and has settled. Looked up once a day at most: up to a few seconds, so
    never on the event loop. When the look-up fails, the year known before it."""
    global _found
    with _finding:
        if _found and time.monotonic() < _found[1]:
            return _found[0]
        today = date.today()
        try:
            year = next((year for year in range(today.year - 1, KNOWN_YEAR, -1) if _is_settled(year, today)), KNOWN_YEAR)
            _found = (year, time.monotonic() + _CHECK_S)
        except (httpx.HTTPError, KeyError, ValueError):
            logger.warning("land cover: the newest year could not be looked up; the one before is used", exc_info=True)
            _found = (_found[0] if _found else KNOWN_YEAR, time.monotonic() + _RETRY_S)
        return _found[0]


def _is_settled(year: int, today: date) -> bool:
    """Whether the files of every zone are there and were last changed SETTLED_DAYS ago or longer."""
    for url in get_tile_urls(_RWANDA_MGRS_ZONES, year):
        answer = httpx.head(url, timeout=5.0, verify=web_tls.context())
        if answer.status_code in (403, 404):  # the bucket says "forbidden" of a file it does not have
            return False
        answer.raise_for_status()
        if (today - parsedate_to_datetime(answer.headers["last-modified"]).date()).days < SETTLED_DAYS:
            return False
    return True


def tile_url(metadata: Dict[str, Any]) -> str:
    """Where the tiles of a land cover layer are asked for: of the year, the classes and the area it was made with."""
    url = f"/api/worldcover/{{z}}/{{x}}/{{y}}.png?mode={metadata.get('worldcover_mode', 'all')}"
    if metadata.get("worldcover_year"):
        url += f"&year={metadata['worldcover_year']}"
    url += "".join(f"&{level}={quote(str(metadata[f'clip_{level}']))}" for level in ("district", "sector", "cell") if metadata.get(f"clip_{level}"))
    return url + (f"&bbox={','.join(str(v) for v in metadata['clip_bbox'][:4])}" if metadata.get("clip_bbox") else "")

# ---------------------------------------------------------------------------
# Land cover classes  (pixel value -> label)
# ESRI 9-class v3 model
# ---------------------------------------------------------------------------
WORLDCOVER_CLASSES = {
    1: "Water",
    2: "Trees",
    4: "Flooded Vegetation",
    5: "Crops",
    7: "Built Area",
    8: "Bare Ground",
    9: "Snow/Ice",
    10: "Clouds",
    11: "Rangeland",
}

# Cropland class value — ESRI uses 5 (ESA WorldCover used 40)
CROPLAND_CLASS = 5
WATER_CLASS = 1

# Alias for convenience
CLASS_NAMES = WORLDCOVER_CLASSES

# ---------------------------------------------------------------------------
# Colormaps — numpy uint8 RGBA lookup tables  (256 entries, indexed by pixel)
# ---------------------------------------------------------------------------
_LULC_COLORS = {
    1: (0, 100, 200, 255),       # Water — blue
    2: (0, 100, 0, 255),         # Trees — dark green
    4: (0, 150, 160, 255),       # Flooded Vegetation — teal
    5: (240, 150, 255, 255),     # Crops — pink
    7: (250, 0, 0, 255),         # Built Area — red
    8: (180, 180, 180, 255),     # Bare Ground — gray
    9: (240, 240, 240, 255),     # Snow/Ice — white
    10: (200, 200, 200, 128),    # Clouds — semi-transparent gray
    11: (255, 187, 34, 255),     # Rangeland — orange
}

_CROPLAND_HIGHLIGHT = (34, 197, 94, 255)   # Tailwind green-500
_CROPLAND_MUTED = (120, 120, 120, 80)      # semi-transparent gray


def _build_lut(mode: str) -> np.ndarray:
    """Build a 256x4 uint8 RGBA lookup table for the given mode."""
    lut = np.zeros((256, 4), dtype=np.uint8)  # default: transparent black

    if mode == "cropland":
        for val in _LULC_COLORS:
            if val == CROPLAND_CLASS:
                lut[val] = _CROPLAND_HIGHLIGHT
            else:
                lut[val] = _CROPLAND_MUTED
    else:  # "all"
        for val, rgba in _LULC_COLORS.items():
            lut[val] = rgba

    return lut


# Pre-built lookup tables — avoid re-creating per tile
LUT_ALL = _build_lut("all")
LUT_CROPLAND = _build_lut("cropland")


def get_lut(mode: str) -> np.ndarray:
    if mode == "cropland":
        return LUT_CROPLAND
    return LUT_ALL


# ---------------------------------------------------------------------------
# Tile URL resolution — ESRI MGRS-based COG tiles
# ---------------------------------------------------------------------------

def get_tile_urls(zones: List[str], year: int) -> List[str]:
    """Return ESRI LULC COG URLs for the given MGRS zones and year."""
    return [f"{_LULC_BASE}/{zone}_{year}.tif" for zone in zones]


def get_rwanda_tile_urls(year: int) -> List[str]:
    """Where Rwanda's two files of the land map are read (MGRS zones 35M and 36M): our own copy, or the archive."""
    return [str(own) if (own := _own_file(zone, year)).exists() else url
            for zone, url in zip(_RWANDA_MGRS_ZONES, get_tile_urls(_RWANDA_MGRS_ZONES, year))]


def _own_file(zone: str, year: int) -> Path:
    return kept_files.ROOT / "land-map" / f"{zone}_{year}.tif"


def keep(year: int) -> List[str]:
    """Keep Rwanda's part of a year's land map on our own disk, some 40 MB, and return the zones that were fetched. The archive is
    in America: a square of the map took 4 to 6 s from there and 0.1 s from here (2026-12-24). A year never changes once it has
    settled, so it is fetched once.

    The copy is as large as the archive's file, empty outside Rwanda, and holds the archive's own smaller pictures: a reader lays a
    grid over the whole file, and over a smaller one that grid lay a part of a square aside, so that other squares were picked."""
    import rasterio
    from rasterio.shutil import copy
    from rasterio.warp import transform_bounds

    made = []
    for zone, url in zip(_RWANDA_MGRS_ZONES, get_tile_urls(_RWANDA_MGRS_ZONES, year)):
        own = _own_file(zone, year)
        if own.exists():
            continue
        own.parent.mkdir(parents=True, exist_ok=True)
        part = own.with_suffix(".part")
        href = f"/vsicurl/{url}" if url.startswith("http") else url  # by its bare address a VRT's source is fetched whole
        # a slow line may take its time; one that has stopped is given up (GDAL_HTTP_TIMEOUTS would cut both off)
        env: Dict[str, Any] = {"GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR", "GDAL_HTTP_MAX_RETRY": 4, "GDAL_HTTP_RETRY_DELAY": 2,
                               "GDAL_HTTP_CONNECTTIMEOUT": 20, "GDAL_HTTP_LOW_SPEED_LIMIT": 1000, "GDAL_HTTP_LOW_SPEED_TIME": 30,
                               "GDAL_CACHEMAX": _COPY_CACHE_MB}
        with rasterio.Env(**env):
            with rasterio.open(href) as src:
                west, south, east, north = transform_bounds("EPSG:4326", src.crs, *_RWANDA_BOUNDS)
                c0, c1 = ((int((x - src.transform.c) / src.transform.a) // _OWN_STEP + more) * _OWN_STEP for x, more in ((west, 0), (east, 1)))
                r0, r1 = ((int((src.transform.f - y) / src.transform.a) // _OWN_STEP + more) * _OWN_STEP for y, more in ((north, 0), (south, 1)))
                c0, r0, c1, r1 = max(c0, 0), max(r0, 0), min(c1, src.width), min(r1, src.height)
                place = f'xOff="{c0}" yOff="{r0}" xSize="{c1 - c0}" ySize="{r1 - r0}"'
                only_rwanda = (
                    f'<VRTDataset rasterXSize="{src.width}" rasterYSize="{src.height}"><SRS>{escape(src.crs.to_wkt())}</SRS>'
                    f'<GeoTransform>{", ".join(repr(number) for number in src.transform.to_gdal())}</GeoTransform>'
                    f'<VRTRasterBand dataType="Byte" band="1"><NoDataValue>0</NoDataValue><SimpleSource><SourceFilename>{escape(href)}'
                    f'</SourceFilename><SourceBand>1</SourceBand><SrcRect {place}/><DstRect {place}/></SimpleSource></VRTRasterBand></VRTDataset>')
            with rasterio.open(only_rwanda) as cut:
                copy(cut, str(part), driver="COG", compress="DEFLATE", overview_resampling="nearest", sparse_ok="YES", num_threads="2")
            if not _same(href, str(part), (c0, r0, c1, r1)):
                part.unlink()
                raise OSError(f"the copy of the land map {zone} {year} is not what the archive has; is the disk full?")
        part.replace(own)
        made.append(zone)
    return made


def _same(theirs: str, ours: str, part: Tuple[int, int, int, int]) -> bool:
    """Whether two files of the land map hold the same squares in this part (first column and row, last column and row), in each of
    their pictures. Read from the archive a second time: a copy cut off by a full disk opens well and is empty, and an empty land
    map has no lakes."""
    import rasterio

    with rasterio.open(theirs) as src:
        smaller = [1, *src.overviews(1)]
    for level, by in enumerate(smaller):
        options: Dict[str, Any] = {"overview_level": level - 1} if level else {}
        c0, r0, c1, r1 = (at // by for at in part)
        with rasterio.open(theirs, **options) as a, rasterio.open(ours, **options) as b:
            for top in range(r0, r1, 4 * _OWN_STEP):
                window = ((top, min(top + 4 * _OWN_STEP, r1)), (c0, c1))
                if a.shape != b.shape or not np.array_equal(a.read(1, window=window), b.read(1, window=window)):
                    return False
    return True


def open_rwanda_datasets_warped(year: int):
    """Open Rwanda LULC COGs of one year as WarpedVRT datasets in EPSG:4326.

    The ESRI tiles are in UTM projection (EPSG:32735/32736).
    WarpedVRT reprojects them lazily to EPSG:4326 so that
    rasterio.merge(bounds=...) works with lon/lat bounding boxes.

    Returns a list of (WarpedVRT, raw_dataset) tuples.
    Caller must close both when done.
    """
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.vrt import WarpedVRT

    pairs = []
    for url in get_rwanda_tile_urls(year):
        ds = rasterio.open(url)
        vrt = WarpedVRT(
            ds,
            crs="EPSG:4326",
            resampling=Resampling.nearest,
        )
        pairs.append((vrt, ds))
    return pairs


_EDGE = 0.001  # degrees read around a place, so that its border is not clipped


def square_ha(transform: Any, rows: int) -> float:
    """Hectares of one square of a part read in longitude and latitude, in the part's middle. Told as 0.01 until 2027-01-01: 0.34% too little."""
    from src.services.ground_area import area_ha  # lazy: pyproj and shapely, which drawing tiles does not need

    west, north = transform * (0, rows / 2)
    east, south = transform * (1, rows / 2 + 1)
    return area_ha(box(west, south, east, north))


def read_part(datasets: Sequence[Any], bounds: Sequence[float]) -> Tuple[np.ndarray, Any]:
    """The classes over a place's bounds (west, south, east, north), and where they lie."""
    from rasterio.merge import merge

    west, south, east, north = bounds
    data, transform = merge(datasets, bounds=(west - _EDGE, south - _EDGE, east + _EDGE, north + _EDGE))
    return data[0], transform


def _read(outline: Dict[str, Any], bounds: Sequence[float], year: int) -> Tuple[np.ndarray, np.ndarray, Any]:
    """(classes, which of them lie inside the outline, where they lie)."""
    from rasterio.features import geometry_mask

    pairs = open_rwanda_datasets_warped(year)
    try:
        data, transform = read_part([vrt for vrt, _ in pairs], bounds)
    finally:
        for vrt, raw in pairs:
            vrt.close()
            raw.close()
    return data, geometry_mask([outline], out_shape=data.shape, transform=transform, invert=True), transform


def classes_in(outline: Dict[str, Any], bounds: Sequence[float], year: int) -> List[Dict[str, Any]]:
    """Each class inside an outline with its hectares, the largest first. Blocking: the files are far away."""
    data, inside, transform = _read(outline, bounds, year)
    one = square_ha(transform, data.shape[0])
    found = [(int(cls), int(count)) for cls, count in zip(*np.unique(data[inside], return_counts=True)) if cls]  # 0: no data
    return [{"class_id": cls, "class_name": CLASS_NAMES.get(cls, f"class_{cls}"), "area_hectares": round(count * one, 2), "pixel_count": count}
            for cls, count in sorted(found, key=lambda pair: pair[1], reverse=True)]


def largest_cropland(outline: Dict[str, Any], bounds: Sequence[float], year: int, most: int) -> Dict[str, Any]:
    """The largest pieces of cropland inside an outline that hang together, and all of it. Blocking."""
    from scipy.ndimage import center_of_mass, label

    data, inside, transform = _read(outline, bounds, year)
    one = square_ha(transform, data.shape[0])
    crops = (data == CROPLAND_CLASS) & inside
    pieces, count = label(crops)
    sizes = np.bincount(pieces.ravel())[1:]
    largest = [int(n) + 1 for n in np.argsort(-sizes, kind="stable")[:most]]
    regions = []
    for rank, (number, (row, col)) in enumerate(zip(largest, center_of_mass(crops, pieces, largest) if largest else []), 1):
        lon, lat = transform * (col + 0.5, row + 0.5)
        regions.append({"rank": rank, "area_hectares": round(float(sizes[number - 1]) * one, 2), "centroid_lon": round(lon, 6), "centroid_lat": round(lat, 6)})
    squares = int(crops.sum())
    return {"total_cropland_pixels": squares, "total_cropland_hectares": round(squares * one, 2), "num_regions": int(count), "count": len(regions), "data": regions}


# ---------------------------------------------------------------------------
# Tile rendering — rasterio WarpedVRT reprojects UTM COG, applies colormap
# ---------------------------------------------------------------------------

def _tile_bounds_4326(x: int, y: int, z: int) -> Tuple[float, float, float, float]:
    """Return (west, south, east, north) in EPSG:4326 for an XYZ tile."""
    import math
    n = 1 << z
    lon_min = x / n * 360.0 - 180.0
    lon_max = (x + 1) / n * 360.0 - 180.0
    lat_max = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    lat_min = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n))))
    return (lon_min, lat_min, lon_max, lat_max)


# Rwanda geographic extent (approximate, with buffer)
_RWANDA_BOUNDS = (28.5, -3.0, 31.2, -0.9)


def render_tile(
    x: int,
    y: int,
    z: int,
    mode: str = "all",
    clip_geometry: Optional[dict] = None,
    *,
    year: int,
) -> Optional[bytes]:
    """
    Render a single LULC XYZ tile as a colormapped RGBA PNG.

    Uses rasterio WarpedVRT to lazily reproject the UTM COGs to EPSG:4326,
    then reads the tile window via rasterio.merge and applies the discrete
    land-cover colormap.

    Args:
        clip_geometry: Optional GeoJSON geometry (in EPSG:4326) to clip the
            tile to.  Pixels outside this geometry are set to transparent.
            Used to restrict the layer to a specific district/sector/cell.

    Returns PNG bytes, or None if the tile is outside extent.
    """
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.merge import merge
    from rasterio.vrt import WarpedVRT
    from rasterio.transform import from_bounds
    from PIL import Image
    import io

    TILE_SIZE = 256

    # Compute tile bounds in EPSG:4326
    west, south, east, north = _tile_bounds_4326(x, y, z)

    # Quick check: does this tile intersect Rwanda at all?
    rw, rs, re, rn = _RWANDA_BOUNDS
    if east < rw or west > re or north < rs or south > rn:
        return None

    tile_urls = get_rwanda_tile_urls(year)
    lut = get_lut(mode)

    # Open COGs via WarpedVRT (UTM → EPSG:4326, nearest-neighbour for
    # categorical data) and merge into the tile window.
    datasets = []
    raw_datasets = []
    try:
        for url in tile_urls:
            ds = rasterio.open(url)
            vrt = WarpedVRT(
                ds,
                crs="EPSG:4326",
                resampling=Resampling.nearest,
            )
            datasets.append(vrt)
            raw_datasets.append(ds)

        # merge reads only the pixels inside `bounds` from all datasets
        mosaic, mosaic_transform = merge(
            datasets,
            bounds=(west, south, east, north),
            res=(
                (east - west) / TILE_SIZE,
                (north - south) / TILE_SIZE,
            ),
            resampling=Resampling.nearest,
            nodata=0,
        )
    except Exception:
        logger.exception("WorldCover merge failed for z=%d x=%d y=%d", z, x, y)
        return None
    finally:
        for vrt in datasets:
            vrt.close()
        for ds in raw_datasets:
            ds.close()

    # mosaic shape: (1, h, w)
    data = mosaic[0]  # (h, w) uint8

    # If tile is entirely nodata, return None
    if not data.any():
        return None

    # Apply discrete colormap via lookup table
    rgba = lut[data]  # (h, w, 4)

    # Nodata pixels (value 0) are already transparent in the LUT

    # -- Admin boundary clipping --
    if clip_geometry is not None:
        try:
            from rasterio.features import geometry_mask

            h, w = rgba.shape[:2]
            transform = from_bounds(west, south, east, north, w, h)

            geom_mask = geometry_mask(
                [clip_geometry],
                out_shape=(h, w),
                transform=transform,
                invert=False,  # True = outside = masked
            )
            rgba[geom_mask, 3] = 0

        except Exception as e:
            logger.warning("Clip geometry masking failed: %s", e)

    # Encode to PNG
    buf = io.BytesIO()
    Image.fromarray(rgba, "RGBA").save(buf, format="PNG", optimize=True)
    return buf.getvalue()

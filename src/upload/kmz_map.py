"""A map saved as picture tiles in a KMZ, turned into one GeoTIFF.

Agisoft Metashape (and other photogrammetry programs) can save a joined drone map as a KMZ: thousands of small
JPG/PNG tiles at several levels of detail, each placed by a KML GroundOverlay. It holds no points, lines or areas,
so the vector path finds nothing in it, and one field has more tiles than `extract_zip` allows.

`map_tiles` says which tiles make up the map; `write_geotiff` copies the pixels of the most detailed level, tile by
tile and unchanged, into one GeoTIFF. Tiles are read straight from the archive, so nothing is unpacked to disk.
"""

from __future__ import annotations

import io
import logging
import posixpath
import threading
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Iterator, Optional
from urllib.parse import unquote

import numpy as np
import rasterio
from PIL import Image
from rasterio.transform import from_origin
from rasterio.windows import Window

logger = logging.getLogger(__name__)

MAX_TILES = 200_000  # every level together; a 3 mm map of 3 hectares has 14,000
MAX_PIXELS = 20_000_000_000  # of the most detailed level (80 GB before compression)
MAX_SIDE = 1_000_000  # pixels from west to east, or north to south
MAX_KML_BYTES = 256 * 1024 ** 2  # all KML files together, read in pieces
MAX_PICTURE_PIXELS = 64_000_000  # one picture
_SPARE_BYTES = 1024 ** 2  # what a picture file may hold besides its pixels
_READ_AHEAD_BYTES = 256 * 1024 ** 2  # decoded pictures waiting to be written
_PIECE = 1024 ** 2
_PICTURES = (".png", ".jpg", ".jpeg")
_GEOMETRIES = {"Point", "LineString", "LinearRing", "Polygon", "MultiGeometry", "Track", "MultiTrack", "Model"}
_READERS = 6

NOT_READABLE = "This KMZ map can't be read: {reason}. Export the map as a GeoTIFF and upload that."


class UnreadableMap(ValueError):
    """The KMZ is a picture map, but not one that can be turned into a GeoTIFF. The message is for the person."""

    def __init__(self, reason: str):
        super().__init__(NOT_READABLE.format(reason=reason))


@dataclass(frozen=True)
class Tile:
    """One picture in the archive and the place it covers, in degrees (WGS84)."""

    name: str
    west: float
    south: float
    east: float
    north: float
    rotated: bool = False


def map_tiles(kmz_path: str) -> list[Tile]:
    """The placed pictures of a KMZ that is a picture map. Empty when it is not one: it holds no placed picture, or
    it also holds points, lines or areas, or its KML cannot be read (then the vector path takes it, as before).
    Raises zipfile.BadZipFile for a file that is not a ZIP, and UnreadableMap for a picture map past the limits."""
    tiles: dict[Tile, None] = {}
    with zipfile.ZipFile(kmz_path) as archive:
        entries = {m.filename for m in archive.infolist() if not m.is_dir()}
        if not any(name.lower().endswith(_PICTURES) for name in entries):
            return []
        budget = MAX_KML_BYTES
        for name in sorted(n for n in entries if n.lower().endswith(".kml")):
            kml = _MapKml(posixpath.dirname(name))
            parser = ET.XMLParser(target=kml)
            try:
                with archive.open(name) as source:
                    while budget > 0 and len(kml.tiles) <= MAX_TILES and (piece := source.read(_PIECE)):
                        budget -= len(piece)
                        parser.feed(piece)
                    if budget > 0 and len(kml.tiles) <= MAX_TILES:
                        parser.close()
            except (_NotAMap, ET.ParseError, ValueError, LookupError, RuntimeError, zlib.error, EOFError):
                return []  # RuntimeError: a password, or a compression this Python cannot undo
            tiles.update((tile, None) for tile in kml.tiles if tile.name in entries)
            if budget <= 0 or len(kml.tiles) > MAX_TILES or len(tiles) > MAX_TILES:
                if tiles:
                    raise UnreadableMap("it has too many pictures")
                return []
    return list(tiles)


def write_geotiff(kmz_path: str, tiles: list[Tile], target: str) -> None:
    """Write the most detailed level of `tiles` to `target` as one GeoTIFF (red, green, blue, alpha; WGS84). Places
    with no tile stay transparent. Raises UnreadableMap when the tiles do not make one regular grid, and OSError when
    the file could not be written whole."""
    local = threading.local()
    archives: list[zipfile.ZipFile] = []

    def read(tile: Tile, size: Optional[tuple[int, int]] = None) -> np.ndarray:
        if not hasattr(local, "archive"):  # one open archive per thread: reading from a shared one waits in line
            local.archive = zipfile.ZipFile(kmz_path)
            archives.append(local.archive)
        return _pixels(local.archive, tile, size)

    try:
        grid = _grid(tiles, read)
        size = (grid.tile_width, grid.tile_height)
        columns, rows = zip(*grid.cells)
        # One block per tile where the format allows it (sides a multiple of 16), so each is written once.
        block_width, block_height = (512, 512) if any(side % 16 for side in size) else size
        profile = dict(
            driver="GTiff", crs="EPSG:4326", count=4, dtype="uint8", photometric="RGB", alpha="yes",
            width=(max(columns) + 1) * grid.tile_width, height=(max(rows) + 1) * grid.tile_height,
            transform=from_origin(grid.west, grid.north, grid.width / grid.tile_width, grid.height / grid.tile_height),
            interleave="pixel", tiled=True, blockxsize=block_width, blockysize=block_height,
            compress="deflate", predictor=2, num_threads="all_cpus", bigtiff="yes", sparse_ok=True,
        )
        blocks: set[tuple[int, int]] = set()
        ahead = max(1, min(4 * _READERS, _READ_AHEAD_BYTES // (4 * grid.tile_width * grid.tile_height)))
        pool = ThreadPoolExecutor(min(_READERS, ahead))
        try:
            with rasterio.open(target, "w", **profile) as out:
                cells = sorted(grid.cells.items(), key=_by_row)
                for (column, row), pixels in _in_order(pool, lambda tile: read(tile, size), cells, ahead):
                    x, y = column * grid.tile_width, row * grid.tile_height
                    visible = _visible_blocks(pixels[3], x, y, block_width, block_height)
                    if visible:
                        out.write(pixels, window=Window(x, y, grid.tile_width, grid.tile_height))
                        blocks.update(visible)
        finally:
            pool.shutdown(cancel_futures=True)  # after a failure the rest is not read
        _check_whole(target, blocks)
    finally:
        for archive in archives:
            archive.close()


class _NotAMap(Exception):
    """The KML holds something a picture map does not."""


class _MapKml:
    """Reads the GroundOverlays of one KML while it is parsed, keeping nothing else in memory. Stops at the first
    point, line or area, and at a document type declaration: a few entities declared there can expand to gigabytes,
    and no map export needs one."""

    _SIDES = ("west", "south", "east", "north")

    def __init__(self, folder: str):
        self.tiles: list[Tile] = []
        self._folder = folder
        self._overlay: Optional[dict[tuple[str, str], str]] = None
        self._parent = self._element = ""
        self._text: list[str] = []

    def doctype(self, name, pubid, system) -> None:
        raise _NotAMap("document type")

    def start(self, tag: str, attributes: dict[str, str]) -> None:
        tag = tag.rsplit("}", 1)[-1]  # whatever KML version's namespace the file uses
        if tag in _GEOMETRIES:
            raise _NotAMap(tag)
        if tag == "GroundOverlay":
            self._overlay = {}
        if tag in ("Icon", "LatLonBox"):
            self._parent = tag
        self._element, self._text = tag, []

    def data(self, text: str) -> None:
        if self._overlay is not None:
            self._text.append(text)

    def end(self, tag: str) -> None:
        tag = tag.rsplit("}", 1)[-1]
        if self._overlay is None:
            return
        if tag == "GroundOverlay":
            tile, self._overlay = self._tile(self._overlay), None
            if tile is not None:
                self.tiles.append(tile)
        elif tag == self._parent:
            self._parent = ""
        elif tag == self._element and self._parent:
            self._overlay[(self._parent, tag)] = "".join(self._text).strip()

    def close(self) -> None:
        return None

    def _tile(self, overlay: dict[tuple[str, str], str]) -> Optional[Tile]:
        href = overlay.get(("Icon", "href"))
        try:
            west, south, east, north = (float(overlay[("LatLonBox", side)]) for side in self._SIDES)
            rotated = abs(float(overlay.get(("LatLonBox", "rotation")) or 0)) > 1e-9
        except (KeyError, ValueError):
            return None  # not placed
        if not href or not (-180 <= west <= 180 and -180 <= east <= 180 and -90 <= south <= 90 and -90 <= north <= 90):
            return None  # no picture, or not a place on Earth (also "nan")
        return Tile(posixpath.normpath(posixpath.join(self._folder, unquote(href))), west, south, east, north, rotated)


@dataclass(frozen=True)
class _Grid:
    """The most detailed level: which tile sits in which (column, row), counted from the north-west corner."""

    cells: dict[tuple[int, int], Tile]
    west: float
    north: float
    width: float  # of one tile, in degrees
    height: float
    tile_width: int  # in pixels
    tile_height: int


def _grid(tiles: list[Tile], read: Callable[[Tile], np.ndarray]) -> _Grid:
    if any(tile.rotated for tile in tiles):
        raise UnreadableMap("its pictures are turned")
    if any(tile.east <= tile.west or tile.north <= tile.south for tile in tiles):
        raise UnreadableMap("a picture has no size on the map")
    narrowest = min(tile.east - tile.west for tile in tiles)
    level = [tile for tile in tiles if tile.east - tile.west < 1.5 * narrowest]
    _, tile_height, tile_width = read(level[0]).shape
    west, north = min(tile.west for tile in level), max(tile.north for tile in level)
    # The mean of all tiles: one tile's rounded coordinates would drift over a hundred columns.
    width = sum(tile.east - tile.west for tile in level) / len(level)
    height = sum(tile.north - tile.south for tile in level) / len(level)
    cells: dict[tuple[int, int], Tile] = {}
    for tile in level:
        column, row = round((tile.west - west) / width), round((north - tile.north) / height)
        left, top = west + column * width, north - row * height
        off_x = max(abs(tile.west - left), abs(tile.east - left - width)) / width * tile_width
        off_y = max(abs(tile.north - top), abs(tile.south - top + height)) / height * tile_height
        if max(off_x, off_y) > 0.5 or (column, row) in cells:
            raise UnreadableMap("its pictures do not line up in one grid")
        cells[(column, row)] = tile
    columns, rows = zip(*cells)
    across, down = (max(columns) + 1) * tile_width, (max(rows) + 1) * tile_height
    if max(across, down) > MAX_SIDE or across * down > MAX_PIXELS:
        raise UnreadableMap("it is too large")
    grid = _Grid(cells, west, north, width, height, tile_width, tile_height)
    # The wider pictures are left out as overviews of these. One with none of these under it is no overview.
    if not all(_covers_a_cell(grid, tile) for tile in tiles if tile.east - tile.west >= 1.5 * narrowest):
        raise UnreadableMap("it holds more than one map, or pictures of different widths")
    return grid


def _covers_a_cell(grid: _Grid, overview: Tile) -> bool:
    """True when the middle of a cell that has a tile lies under the overview."""
    first_column = round((overview.west - grid.west) / grid.width)
    last_column = round((overview.east - grid.west) / grid.width) - 1
    first_row = round((grid.north - overview.north) / grid.height)
    last_row = round((grid.north - overview.south) / grid.height) - 1
    if (last_column - first_column + 1) * (last_row - first_row + 1) > len(grid.cells):
        return any(first_column <= column <= last_column and first_row <= row <= last_row
                   for column, row in grid.cells)
    return any((column, row) in grid.cells
               for row in range(first_row, last_row + 1) for column in range(first_column, last_column + 1))


def _pixels(archive: zipfile.ZipFile, tile: Tile, size: Optional[tuple[int, int]] = None) -> np.ndarray:
    """The tile's red, green, blue and alpha, as (4, height, width). With `size` (width, height), only a picture of
    that size is accepted, before it is decoded."""
    try:
        limit = 4 * (size[0] * size[1] if size else MAX_PICTURE_PIXELS) + _SPARE_BYTES
        with archive.open(tile.name) as source:
            data = source.read(limit + 1)
        if len(data) > limit:
            raise UnreadableMap("one of its pictures is too large")
        with Image.open(io.BytesIO(data)) as picture:
            if size is not None and picture.size != size:
                raise UnreadableMap("its pictures have different sizes")
            if picture.width * picture.height > MAX_PICTURE_PIXELS:
                raise UnreadableMap("one of its pictures is too large")
            if picture.mode.startswith(("I", "F")):
                raise UnreadableMap("its pictures are measurements, not colours")
            return np.moveaxis(np.asarray(picture.convert("RGBA")), 2, 0)
    except UnreadableMap:
        raise
    except Image.DecompressionBombError as e:
        raise UnreadableMap("one of its pictures is too large") from e
    except Exception as e:  # noqa: BLE001 - a damaged picture raises many kinds (zlib, Pillow's SyntaxError, ...)
        logger.warning("map tile %s cannot be read: %s", tile.name, e)
        raise UnreadableMap("one of its pictures is damaged") from e


def _in_order(pool: ThreadPoolExecutor, read: Callable[[Tile], np.ndarray], cells: list, ahead: int,
              ) -> Iterator[tuple[tuple[int, int], np.ndarray]]:
    """Read ahead on several threads, hand over in order, and hold at most `ahead` tiles in memory."""
    waiting: deque = deque()
    for cell, tile in cells:
        if len(waiting) >= ahead:
            done, future = waiting.popleft()
            yield done, future.result()
        waiting.append((cell, pool.submit(read, tile)))
    while waiting:
        done, future = waiting.popleft()
        yield done, future.result()


def _by_row(item: tuple[tuple[int, int], Tile]) -> tuple[int, int]:
    (column, row), _ = item
    return row, column


def _visible_blocks(alpha: np.ndarray, x: int, y: int, block_width: int, block_height: int) -> list[tuple[int, int]]:
    """The GeoTIFF blocks in which a tile with its corner at pixel (x, y) shows anything."""
    height, width = alpha.shape
    return [(column, row)
            for row in range(y // block_height, (y + height - 1) // block_height + 1)
            for column in range(x // block_width, (x + width - 1) // block_width + 1)
            if alpha[max(0, row * block_height - y):(row + 1) * block_height - y,
                     max(0, column * block_width - x):(column + 1) * block_width - x].any()]


def _check_whole(target: str, blocks: set[tuple[int, int]]) -> None:
    """Raise OSError unless every block written is in the file. GDAL's compression threads drop write errors (a full
    disk), and the map would be kept with holes in it while the KMZ is deleted."""
    with open(target, "rb") as file:
        file_size = file.seek(0, io.SEEK_END)
    with rasterio.open(target) as written:
        for x, y in blocks:
            offset = written.get_tag_item(f"BLOCK_OFFSET_{x}_{y}", "TIFF", bidx=1)
            length = written.get_tag_item(f"BLOCK_SIZE_{x}_{y}", "TIFF", bidx=1)
            if not offset or not length or int(offset) + int(length) > file_size:
                raise OSError(f"the map was not written whole (block {x}, {y} is missing)")

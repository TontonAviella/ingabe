"""Plants and soil from the satellite, over one drone photo.

Roger, 2026-11-22/23: when someone asks about their crops on any drone photo, Ingabe gives satellite NDVI
that covers the whole photo, and soil moisture with it as a second layer of its own, and says what the two
show together. This replaces the colour-only hexagon view for farm photos.

What was measured before this was written (the Cyampirita photo, 124 ha, 2026-11-23; memory note
project_satellite_ndvi_soil_check_2026_11_23):

- Sentinel-2 passes every 2 to 5 days, but clouds hide most passes in the rains: 30 of 102 passes in a year
  were clear, and the wait between clear ones was 42 days at worst. Taking, for each 10 m square, its newest
  clear look covered the whole photo on all 34 days checked, with the middle square 10 days old or less on 24.
- The scene's own cloud map misses haze. A pass it called fully clear (23 Oct) read NDVI 0.25 with half the
  usual spread and a blue band 2.5 times the usual over two thirds of the photo. HAZE_BLUE over HAZE_ACROSS_M
  squares flagged under 0.1% of the squares on the 22 sharpest passes of the year, and 38% and 49% on the two
  passes seen hazy by eye. One place, judged by eye: a first rule, not a tested one.
- A square seen a month before its neighbour is not the same crop moment: NDVI went 0.31 to 0.55 between
  8 Oct and 19 Nov on the same squares. So every square carries the day it was seen, and one moment is drawn
  in colour: the day most of the photo was seen, with looks within two weeks of it. A hexagon whose look is two
  weeks or more from it, older or newer, is drawn in grey: in the legend's colours a month-old look reads as a
  sick crop beside a fresh one (seen on the Cyampirita photo: the third last seen 23 Oct drew orange), and a
  newer look beside an older main one reads as a healthier patch for the same reason.
- FAO WaPOR soil moisture (L2-RSM-D, 100 m, every 10 days) has a value on every square of Rwanda. It follows
  the wet and dry seasons (12 of 12 places) but not whether rain was above or below usual (rank correlation
  0.14 against CHIRPS, bar 0.40), and FAO replaces each file about 67 days later with a steadier one. So it
  is shown as the season's level with its dates, marked a first estimate while it is one, and never as a
  precise weekly reading.

- The band files' numbers are reflectance x 10,000 as they stand. Each pass's own record says both that its
  offset is already taken off (`earthsearch:boa_offset_applied`) and, band by band, that one of -0.1 is still
  to be applied; the first is true. Over open water of Lake Kivu near-infrared read 44 to 209 (2026-11-23);
  with the offset still in the file it could not read under 1,000. Applying it again would pull every NDVI.
- At 11 other farming places (2026-11-23, boxes of 108 ha in both of Rwanda's satellite zones) the kept NDVI
  equalled a separate read of the same files on every square, and every square had a clear look. At 5 of them
  the main look was the older one, with a newer look on 6% to 40% of the box. Since the same evening that
  newer look is in grey too (Roger: decide how to draw it). The day most of the photo was seen stays the one in
  colour and is not swapped for the newest: the coloured part is then never less than the largest day's share
  (45% to 97% at the 11 places), and no share of the photo decides, by a point or two, which day is the picture.
  The cost: where clouds let the newest pass see only a part (5% to 40% of the box at 7 of the 11 places), that
  fresher part is the grey one; its hexagons
  still say their NDVI and day, and the sentences say how much of the photo it is.

Nothing here is drawn or worded for a screen: `view` returns measured values, `plants_hexagons` and
`soil_hexagons` the hexagons to draw, `words` the plain facts cards and Sage both read, and `of_fields` what
is said of one field's outline. `ready` gives the kept view to a surface that must never wait on a satellite.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import warnings
import zipfile
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Mapping, NamedTuple, Optional, Sequence, TypeVar

import h3
import h3.api.basic_int as h3_numbers  # hexagons as numbers: thousands of squares are placed and sorted without strings
import numpy as np
import rasterio
import rasterio.transform
import shapely
from cachetools import TTLCache
from pyproj import Transformer
from rasterio.enums import Resampling
from rasterio.errors import WindowError
from rasterio.warp import transform_bounds
from rasterio.windows import Window, from_bounds
from rasterio.windows import bounds as window_bounds
from rasterio.windows import transform as window_transform
from scipy.ndimage import correlate1d
from shapely.geometry import Polygon, box, mapping, shape
from shapely.ops import transform as shapely_transform
from shapely.validation import make_valid

from src.services import ndvi_classes, raster_process, wapor_service, withdrawn_pictures
from src.services.gdal_http import GDAL_HTTP_TIMEOUTS
from src.services.stac_service import SCL_UNUSABLE, STACService

logger = logging.getLogger(__name__)
T = TypeVar("T")

SQUARE_M = 10  # Sentinel-2's red and near-infrared pixels
# How far back passes are searched, in days, each step only when squares are still without a sharp look.
LOOKBACKS = (45, 100, 180)
HAZE_BLUE = 900.0  # blue reflectance x 10,000; sharp passes read 330-750 across the photo, hazy ground 1,080+
HAZE_ACROSS_M = 70  # haze is wide, a bright roof or bare plot is not
OLDER_AFTER_DAYS = 14  # a square seen this long before or after the photo's main look is another moment: drawn in grey
EARLIER_GAP_DAYS = 14  # a change is measured against a look at least this much older
EARLIER_SHARE = 0.5  # of the main look's squares that the earlier look must cover before change is stated
EARLIER_PASSES = 6  # older passes read at most, after the photo is covered, to find that earlier look
MAX_SQUARES = 20_000  # squares the drawing starts from; a larger photo's squares are first joined into wider ones
# The picture is drawn as hexagons (H3), like the app's other findings, in sizes that take over from one another
# as the map is zoomed in: a wide hexagon says "somewhere in here", a small one says where.
HEX_OVER_SQUARE = 1.5  # the smallest hexagon holds this many measured squares: none is drawn finer than the data
HEX_FEWEST = 7  # a wider size is added while the photo still holds this many of its hexagons
HEX_SIZES = 3  # sizes drawn at most
HEX_MEASURED = 0.5  # of a hexagon's ground that must be measured for it to be drawn
READING_NEEDS = 0.15  # of a hexagon left inside the photo's frame before its reading is written on it
MAX_AREA_KM2 = 100.0  # a wider box is not one farm's photo, and each pass would be a large read
PASSES_AT_ONCE = raster_process.WORKERS
THREADS_IN_WORKER = 6  # files read side by side inside one raster worker
SKIP_BELOW_CLEAR = 0.01  # a pass with less clear ground than this is not read further

SOIL_LAYER = "L2-RSM-D"
SOIL_SQUARE_M = 100
SOIL_TRIES = 8  # ten-day periods looked back for the newest published file
SOIL_YEAR_STEPS = 36  # ten-day periods in the year the newest reading is placed in
# Soil moisture is drawn in equal steps of FAO's own scale, from sand to slate: at 0% the soil is so dry that plants wilt (wilting
# point), at 100% it holds all the water it can (field capacity): the WaPOR team's own definition of relative soil moisture
# (https://bitbucket.org/cioapps/wapor-et-look/wiki/WaPOR_data_components_and_methodology/RSM). "Dry" and "wet" go by that scale;
# nothing was tested against the ground here. Not the blues of leaf water: two maps of one farm must not look like one.
SOIL_BANDS: tuple[tuple[float, str], ...] = (
    (0.0, "#dcc7a0"), (20.0, "#bfa37a"), (40.0, "#94785a"), (60.0, "#66594e"), (80.0, "#3f4c58"),
)

READ_ENV = {
    "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES",
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif,.tiff",
    "GDAL_HTTP_MAX_RETRY": "3",
    "GDAL_HTTP_RETRY_DELAY": "1",
    "AWS_NO_SIGN_REQUEST": "YES",
    **GDAL_HTTP_TIMEOUTS,
}


@dataclass(frozen=True)
class Look:
    """One pass over the photo, on the photo's grid of 10 m squares."""

    day: date
    ndvi: np.ndarray  # nan where the pass holds no value
    clear: np.ndarray  # the scene's class map calls it ground, and the bands hold a value
    sharp: np.ndarray  # clear, and not hazy


@dataclass(frozen=True)
class Grid:
    crs: str
    transform: tuple[float, float, float, float, float, float]  # affine a, b, c, d, e, f of the top-left square
    shape: tuple[int, int]


@dataclass(frozen=True)
class Change:
    now: date
    before: date
    median: float
    squares: int


@dataclass(frozen=True)
class Plants:
    grid: Grid
    ndvi: np.ndarray  # each square's newest clear look; nan where no pass saw it
    seen: np.ndarray  # the day of that look as a date ordinal; 0 where no pass saw it
    hazy: np.ndarray  # squares whose only clear looks were hazy: they may read low
    change: Optional[Change]
    passes_read: int
    newest_pass: Optional[date] = None  # the newest pass looked at when this was made, clear or not (looked_until)
    tile: Optional[str] = None  # the satellite's tile these squares are of; the photo keeps it from night to night (passes_of)
    moved: Optional[np.ndarray] = None  # how far each square of `change` moved; nan elsewhere
    land: Optional[np.ndarray] = None  # the share of each square that is ground the photo shows (on_land); None: all of it

    def share(self, squares: np.ndarray) -> float:
        """The share of the photo's land that lies in these squares."""
        return float(squares.mean()) if self.land is None else float(self.land[squares].sum() / self.land.sum())

    @property
    def covered(self) -> float:
        return self.share(self.seen > 0)

    @property
    def days(self) -> list[date]:
        """Every day it shows or compares with."""
        shown = [date.fromordinal(int(day)) for day in np.unique(self.seen[self.seen > 0])]
        return shown + ([self.change.before] if self.change else [])

    @property
    def main_day(self) -> date:
        """The day most of the land was seen."""
        days = np.unique(self.seen[self.seen > 0])
        return date.fromordinal(int(max(days, key=lambda day: self.share(self.seen == day))))  # a tie goes to the older day


@dataclass(frozen=True)
class Soil:
    period: str  # the ten-day period, FAO's code, e.g. "2026-11-D1"
    percent: np.ndarray  # relative soil moisture, 0-100; nan where the file holds none
    west: float
    north: float
    step: float  # degrees a square
    first_estimate: bool
    centre: Optional[float]  # the reading at the photo's centre
    year_low: Optional[float]  # that centre's lowest and highest reading over the year before
    year_high: Optional[float]
    land: Optional[np.ndarray] = None  # as Plants.land


@dataclass(frozen=True)
class View:
    bbox: tuple[float, float, float, float]
    today: date
    plants: Optional[Plants]
    plants_missing: Optional[str]  # why there is no plants picture, in plain words
    soil: Optional[Soil]
    soil_missing: Optional[str]


def soil_grid(soil: Soil) -> Grid:
    return Grid("EPSG:4326", (soil.step, 0.0, soil.west, 0.0, -soil.step, soil.north), (soil.percent.shape[0], soil.percent.shape[1]))


def middle_of(values: np.ndarray, land: Optional[np.ndarray] = None) -> float:
    """The middle of the values, each counted by the land it is for: half of the land reads less, half reads more."""
    known = np.isfinite(values) if land is None else np.isfinite(values) & (land > 0)
    if land is None:
        return float(np.median(values[known]))
    order = np.argsort(values[known], kind="stable")
    sorted_values, below = values[known][order], np.cumsum(land[known][order], dtype=np.float64)
    half = below[-1] / 2
    at = int(np.searchsorted(below, half * (1 - 1e-9)))
    if at + 1 < sorted_values.size and abs(below[at] - half) <= half * 1e-9:  # as much on both sides: between the two
        return float((sorted_values[at] + sorted_values[at + 1]) / 2)
    return float(sorted_values[at])


def on_land(seen: View, ground: Any) -> View:
    """The view with what it says of "this photo" counted over the ground the photo shows, each square by its share of it. The
    box around a photo holds other people's land too: 39% of it at the farm where this was found (2026-12-23), whose NDVI was
    said as 0.64 and is 0.63. ground: the photo's shape in longitude and latitude (photo_shape); None leaves the box.

    The squares themselves stay as they are: a hexagon or a field at the photo's edge needs those beside it."""
    if ground is None:
        return seen
    plants, soil = seen.plants, seen.soil
    if plants is not None:
        to_grid = Transformer.from_crs("EPSG:4326", plants.grid.crs, always_xy=True).transform
        land = field_shares(shapely_transform(to_grid, ground), plants.grid)
        change = plants.change
        if change is not None and plants.moved is not None:
            measured = np.isfinite(plants.moved) & (land > 0)
            fresh = (plants.seen == change.now.toordinal()) & ~plants.hazy
            whole = measured.any() and land[measured].sum() >= EARLIER_SHARE * land[fresh].sum()
            change = replace(change, median=middle_of(plants.moved, land), squares=int(measured.sum())) if whole else None
        # clouds may have hidden all of the photo's own ground from every pass that saw the rest of its box
        plants = replace(plants, land=land, change=change) if (land[plants.seen > 0] > 0).any() else plants
    if soil is not None:
        land = field_shares(ground, soil_grid(soil))
        soil = replace(soil, land=land) if (land[np.isfinite(soil.percent)] > 0).any() else soil
    return replace(seen, plants=plants, soil=soil)


# --- Plants: the newest clear look at each square ----------------------------------------------------------


def hazy(blue: np.ndarray, square_m: float = SQUARE_M) -> np.ndarray:
    """Squares under haze or thin cloud the scene's class map let through (module docstring)."""
    block = max(3, int(HAZE_ACROSS_M // square_m) | 1)  # an odd number of squares, or there is no middle one
    # The middle one of the squares around is above the limit exactly when more than half of them are. Counting them is the same
    # answer as sorting them (scipy's median_filter, until 2026-12-24), in a tenth of the time and less memory.
    around, count = np.ones(block), np.uint8 if block <= 15 else np.uint16
    above = (blue > HAZE_BLUE).view(np.uint8)
    for axis in (0, 1):
        above = correlate1d(above, around, axis=axis, output=count, mode="nearest")
    return np.asarray(above > block * block // 2)


def ndvi_of(red: np.ndarray, nir: np.ndarray) -> np.ndarray:
    red, nir = red.astype(np.float32), nir.astype(np.float32)
    total = red + nir
    return np.where(total > 0, (nir - red) / np.where(total > 0, total, 1.0), np.nan).astype(np.float32)


def look_from_bands(day: date, red: np.ndarray, nir: np.ndarray, blue: np.ndarray, usable: np.ndarray) -> Look:
    ndvi = ndvi_of(red, nir)
    clear = usable & np.isfinite(ndvi)
    return Look(day, ndvi, clear, clear & ~hazy(blue))


def newest_clear(looks: Sequence[Look]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(ndvi, seen, hazy): for each square its newest sharp look, or its newest hazy one when it has no sharp one."""
    ordered = sorted(looks, key=lambda look: look.day, reverse=True)
    shape = ordered[0].ndvi.shape
    ndvi = np.full(shape, np.nan, dtype=np.float32)
    seen = np.zeros(shape, dtype=np.int32)
    from_haze = np.zeros(shape, dtype=bool)
    for use_hazy in (False, True):
        for look in ordered:
            take = (look.clear if use_hazy else look.sharp) & (seen == 0)
            ndvi[take] = look.ndvi[take]
            seen[take] = look.day.toordinal()
            if use_hazy:
                from_haze |= take
    return ndvi, seen, from_haze


def _all_sharp(looks: Sequence[Look]) -> bool:
    return bool(looks) and bool(np.logical_or.reduce([look.sharp for look in looks]).all())


def _main_ordinal(seen: np.ndarray) -> int:
    days, counts = np.unique(seen[seen > 0], return_counts=True)
    return int(days[int(np.argmax(counts))])


def change_since(looks: Sequence[Look], ndvi: np.ndarray, seen: np.ndarray, from_haze: np.ndarray
                 ) -> tuple[Optional[Change], Optional[np.ndarray]]:
    """How far NDVI moved on the main look's squares since their newest sharp look EARLIER_GAP_DAYS or more
    before it, in all and square by square; (None, None) when no such look covers EARLIER_SHARE of them."""
    if not (seen > 0).any():
        return None, None
    main = _main_ordinal(seen)
    earlier = [look for look in looks if look.day.toordinal() <= main - EARLIER_GAP_DAYS]
    if not earlier:
        return None, None
    before, before_seen, before_haze = newest_clear(earlier)
    fresh = (seen == main) & ~from_haze
    both = fresh & (before_seen > 0) & ~before_haze
    if not fresh.any() or both.sum() < EARLIER_SHARE * fresh.sum():
        return None, None
    moved = np.where(both, ndvi - before, np.nan).astype(np.float32)
    return Change(now=date.fromordinal(main), before=date.fromordinal(_main_ordinal(before_seen[both])),
                  median=middle_of(moved), squares=int(both.sum())), moved


def _enough(looks: Sequence[Look]) -> bool:
    """Every square has a sharp look, and the main look has an earlier one to be compared with."""
    if not _all_sharp(looks):
        return False
    ndvi, seen, from_haze = newest_clear(looks)
    return change_since(looks, ndvi, seen, from_haze)[0] is not None


def in_threads(jobs: Sequence[Any], env: dict[str, str], at_once: int = THREADS_IN_WORKER) -> list[Any]:
    """Each job() in its own thread under the GDAL settings (they are per thread). Used inside a raster worker,
    where waiting on the network in threads holds up nobody else."""
    def run(job: Any) -> Any:
        with rasterio.Env(**env):
            return job()

    if not jobs:
        return []
    with ThreadPoolExecutor(max_workers=min(len(jobs), at_once)) as pool:
        return list(pool.map(run, jobs))


def _class_map(scl: str, bbox: Sequence[float]) -> tuple[str, Any]:
    """One pass's class map over bbox on the pass's 10 m grid: ("classes", (grid, usable squares)),
    ("edge", None) when the scene does not hold the whole box, ("error", message). The 10 m grid is worked out
    from the class map's own 20 m grid (same corner, half the step), so no band file is opened yet."""
    try:
        with rasterio.open(scl) as src:
            fine = src.transform * rasterio.Affine.scale(SQUARE_M / src.res[0])
            whole = from_bounds(*transform_bounds("EPSG:4326", src.crs, *bbox), transform=fine)
            whole = whole.round_offsets().round_lengths()
            if whole.width < 1 or whole.height < 1:
                return "edge", None
            ground = window_bounds(whole, fine)
            coarse = from_bounds(*ground, transform=src.transform)
            try:
                inside = coarse.intersection(Window(0, 0, src.width, src.height))
            except WindowError:
                return "edge", None
            if abs(inside.width - coarse.width) > 1e-6 or abs(inside.height - coarse.height) > 1e-6:
                return "edge", None
            shape = (int(whole.height), int(whole.width))
            classes = src.read(1, window=coarse, out_shape=shape, resampling=Resampling.nearest)
            grid = (str(src.crs), tuple(window_transform(whole, fine))[:6], shape)
        return "classes", (grid, ~np.isin(classes, list(SCL_UNUSABLE)))
    except Exception as why:  # noqa: BLE001 - a worker returns what happened; the caller logs it
        return "error", f"{type(why).__name__}: {why}"


def _class_maps(scls: Sequence[str], bbox: Sequence[float], env: dict[str, str]) -> list[tuple[str, Any]]:
    """In a raster worker: _class_map for several passes at once."""
    return in_threads([lambda scl=scl: _class_map(scl, bbox) for scl in scls], env)


def read_band(href: str, grid: tuple[Any, Any, Any]) -> np.ndarray:
    crs, transform, shape = grid
    ground = rasterio.transform.array_bounds(shape[0], shape[1], rasterio.Affine(*transform))
    with rasterio.open(href) as src:
        if str(src.crs) != crs:
            raise ValueError(f"band on another grid: {src.crs}")
        return src.read(1, window=from_bounds(*ground, transform=src.transform), out_shape=shape)


def _bands(red: str, nir: str, blue: str, grid: tuple[Any, Any, Any], env: dict[str, str]) -> tuple[str, Any]:
    """In a raster worker: ("bands", (red, nir, blue)) on the grid, read side by side, or ("error", message)."""
    try:
        return "bands", tuple(in_threads([lambda href=href: read_band(href, grid) for href in (red, nir, blue)], env))
    except Exception as why:  # noqa: BLE001 - a worker returns what happened; the caller logs it
        return "error", f"{type(why).__name__}: {why}"


def _href(assets: dict[str, Any], names: Sequence[str]) -> Optional[str]:
    for name in names:
        if name in assets:
            return assets[name].get("href")
    return None


def _tile_of(item: dict[str, Any]) -> str:
    parts = str(item.get("id") or "").split("_")
    return parts[1] if len(parts) > 1 else ""


def scenes_of(items: Sequence[dict[str, Any]]) -> list[tuple[date, str, dict[str, str]]]:
    """Every scene with the files a look needs, as (day, tile, band addresses); one sent twice counts once."""
    found: dict[tuple[date, str], dict[str, str]] = {}
    for item in items:
        assets = item.get("assets") or {}
        hrefs = {"red": _href(assets, ("red", "B04")), "nir": _href(assets, ("nir", "B08")),
                 "blue": _href(assets, ("blue", "B02")), "scl": _href(assets, ("scl", "SCL"))}
        stamp = str(item.get("datetime") or "")[:10]
        if not stamp or not all(hrefs.values()):
            continue
        # the two bands the water in the leaves is read from; not every archive has them under these names
        hrefs.update({name: href for name, asked in (("nir08", ("nir08", "B8A")), ("swir16", ("swir16", "B11")))
                      if (href := _href(assets, asked))})
        found.setdefault((date.fromisoformat(stamp), _tile_of(item)), hrefs)  # type: ignore[arg-type]
    return [(day, tile, hrefs) for (day, tile), hrefs in found.items()]


def zone_of(lon: float) -> str:
    """The number of the zone a place lies in, as a satellite's tile begins with it."""
    return str(int((lon + 180) // 6) + 1)


def passes_of(items: Sequence[dict[str, Any]], skip_tiles: frozenset[str], keep: Optional[str] = None, zone: Optional[str] = None
              ) -> list[tuple[date, str, dict[str, str]]]:
    """(day, tile, band addresses) newest first, one a day, all from one tile: `keep` when it has a pass here, else one of the land's own
    `zone`, whose squares were not moved, and of those the last by name, as place_land takes them: a parcel reads the same on its
    farm's card and on its own map. One with fewer than half the passes of another is not taken.

    A photo near the seam of two satellite grids gets every pass twice, once on each grid (Cyampirita does);
    one grid is kept so squares line up from pass to pass. Two tiles can also lie on the same grid with values about
    0.01 apart (Huye, 2026-12-23), so a photo keeps its tile: chosen anew from one night's passes it could change with no
    pass of the land's own, and its figures with it.
    """
    by_tile: dict[str, dict[date, dict[str, str]]] = {}
    for day, tile, hrefs in scenes_of(items):
        if tile not in skip_tiles:
            by_tile.setdefault(tile, {})[day] = hrefs
    if not by_tile:
        return []
    most = max(map(len, by_tile.values()))
    tile = keep if keep in by_tile else max((name for name in by_tile if 2 * len(by_tile[name]) >= most), key=lambda name: (name[:2] == zone, name))
    return [(day, tile, by_tile[tile][day]) for day in sorted(by_tile[tile], reverse=True)]


def newest_day(items: Sequence[dict[str, Any]], tile: Optional[str]) -> Optional[date]:
    """The newest day among the search's passes of the photo's tile, clear or not and whatever their files: what "a pass has
    come since" is asked against. A pass of another tile is no news of these squares. No tile: of any."""
    days = [str(item.get("datetime") or "")[:10] for item in items if tile is None or _tile_of(item) == tile]
    return max((date.fromisoformat(day) for day in days if day), default=None)


class NoPicture(Exception):
    """Why there is no picture, in plain words a reader can be shown."""


def in_worker(fn: Callable[..., T], *args: Any) -> T:
    """raster_process.run; a worker that was stopped, or work that took too long, is a picture that could not be read (NoPicture)."""
    try:
        return raster_process.run(fn, *args)
    except (BrokenProcessPool, TimeoutError) as why:
        raise NoPicture("The satellite's pictures could not be read just now.") from why


def _spread(items: Sequence[Any], piles: int) -> list[list[Any]]:
    return [list(items[i::piles]) for i in range(min(piles, len(items)))]


def clear_passes(passes: list[tuple[date, str, dict[str, str]]], bbox: Sequence[float]
                  ) -> tuple[Optional[str], list[tuple[date, dict[str, str], Grid, np.ndarray]], list[date]]:
    """Every pass's class map, read together: (a tile to leave out because its scenes do not hold the whole
    box, the passes with clear ground as (day, band addresses, grid, usable squares), the days that could not be read)."""
    piles = _spread(passes, raster_process.WORKERS)
    with ThreadPoolExecutor(max_workers=len(piles)) as pool:
        answers = list(pool.map(lambda pile: raster_process.run(_class_maps, [p[2]["scl"] for p in pile], list(bbox),
                                                                READ_ENV), piles))
    clear: list[tuple[date, dict[str, str], Grid, np.ndarray]] = []
    failed: list[date] = []
    for pile, results in zip(piles, answers):
        for (day, tile, hrefs), (kind, got) in zip(pile, results):
            if kind == "edge":
                return tile, [], []
            if kind == "error":
                failed.append(day)
                logger.warning("satellite view: class map of %s could not be read: %s", day, got)
                continue
            grid = Grid(got[0][0], tuple(got[0][1]), tuple(got[0][2]))  # type: ignore[arg-type]
            if got[1].mean() >= SKIP_BELOW_CLEAR:
                clear.append((day, hrefs, grid, got[1]))
    return None, sorted(clear, key=lambda item: item[0], reverse=True), failed


def looked_until(newest: Optional[date], unread: Sequence[date], since: date) -> Optional[date]:
    """The newest pass that need not be looked at again: the newest the search held or, when one since `since` could not be read,
    the day before it. Until 2026-12-23 such a pass was taken as seen: one failed download, and a photo kept an older day until
    the satellite came again."""
    missed = [day for day in unread if day >= since]
    return min(newest, min(missed) - timedelta(days=1)) if newest and missed else newest


def plants_view(bbox: Sequence[float], today: date, tile: Optional[str] = None) -> Plants:
    """The newest clear look at each 10 m square of bbox (west, south, east, north), reading back in time until
    every square has a sharp one or LOOKBACKS runs out. Raises NoPicture.

    Each step back reads every pass's class map at once (one small file a pass), then the three bands of the
    passes with clear ground, newest first and PASSES_AT_ONCE at a time, stopping as soon as the picture is
    whole and has an earlier look to be compared with. tile: the one the photo's squares are of already.
    """
    stac = STACService("earth_search", use_pystac=False)
    looks: list[Look] = []
    grid: Optional[Grid] = None
    skip_tiles: frozenset[str] = frozenset()
    read = extra = 0
    failed: list[date] = []
    newest_pass: Optional[date] = None
    start = today + timedelta(days=1)
    for days in LOOKBACKS:
        end, start = start - timedelta(days=1), today - timedelta(days=days)
        found = stac.search_imagery(bbox=list(bbox), datetime_range=f"{start.isoformat()}/{end.isoformat()}",
                                    max_cloud_cover=101.0, limit=250)
        if "error" in found:
            logger.warning("satellite view: scene search failed: %s", found["error"])
            raise NoPicture("The satellite's pictures could not be searched just now.")
        clear: list[tuple[date, dict[str, str], Grid, np.ndarray]] = []
        for _ in range(3):  # a tile whose scenes stop short of the box is left out and the step read again
            passes = passes_of(found.get("items") or [], skip_tiles, tile, zone_of((bbox[0] + bbox[2]) / 2))
            if not passes or (looks and passes[0][1] != tile):  # squares of two tiles are never put in one picture
                break
            read += len(passes)
            left_out, clear, class_failures = clear_passes(passes, bbox)
            if left_out is None:
                failed += class_failures
                tile = passes[0][1]
                break
            skip_tiles |= {left_out}
        newest_pass = max(filter(None, (newest_pass, newest_day(found.get("items") or [], tile))), default=None)
        if grid is None and clear:
            grid = clear[0][2]
        waiting = [item for item in clear if item[2] == grid]
        while waiting:
            batch, waiting = waiting[:PASSES_AT_ONCE], waiting[PASSES_AT_ONCE:]
            with ThreadPoolExecutor(max_workers=len(batch)) as pool:
                results = list(pool.map(
                    lambda item: raster_process.run(_bands, item[1]["red"], item[1]["nir"], item[1]["blue"],
                                                    (item[2].crs, item[2].transform, item[2].shape), READ_ENV), batch))
            for (day, _, _, usable), (kind, got) in zip(batch, results):
                if kind == "error":
                    failed.append(day)
                    logger.warning("satellite view: bands of %s could not be read: %s", day, got)
                    continue
                red, nir, blue = got
                looks.append(look_from_bands(day, red, nir, blue, usable & ((red > 0) | (nir > 0))))
            if _all_sharp(looks):
                extra += len(batch)
                if _enough(looks) or extra > EARLIER_PASSES:
                    waiting = []
        if _all_sharp(looks):
            break
    if not looks or grid is None:
        if failed and len(failed) >= read:
            raise NoPicture("The satellite's pictures could not be read just now.")
        raise NoPicture(f"No satellite pass saw this ground clearly in the last {LOOKBACKS[-1]} days.")
    ndvi, seen, from_haze = newest_clear(looks)
    if not (seen > 0).any():  # class maps showed clear ground, but the bands held no value there
        raise NoPicture(f"No satellite pass saw this ground clearly in the last {LOOKBACKS[-1]} days.")
    change, moved = change_since(looks, ndvi, seen, from_haze)
    newest_pass = looked_until(newest_pass, failed, date.fromordinal(int(seen[seen > 0].min())))
    return Plants(grid=grid, ndvi=ndvi, seen=seen, hazy=from_haze, change=change, passes_read=read, newest_pass=newest_pass, moved=moved,
                  tile=tile)


# --- Soil moisture ---------------------------------------------------------------------------------------------


def _read_soil(url: str, bbox: Sequence[float], env: dict[str, str]) -> tuple[str, Any]:
    """In a raster worker: every 100 m square of the file that touches bbox.
    ("grid", (stored values, west, north, step)), ("unpublished", None) or ("error", message)."""
    try:
        with rasterio.Env(**env), rasterio.open(url) as ds:
            box = from_bounds(*bbox, transform=ds.transform)
            left, top = int(np.floor(box.col_off)), int(np.floor(box.row_off))
            right, bottom = int(np.ceil(box.col_off + box.width)), int(np.ceil(box.row_off + box.height))
            window = Window(left, top, right - left, bottom - top).intersection(Window(0, 0, ds.width, ds.height))
            values = ds.read(1, window=window)
            west, _, _, north = window_bounds(window, ds.transform)
            return "grid", (values, float(west), float(north), float(ds.res[0]))
    except Exception as why:  # noqa: BLE001 - a worker returns what happened; the caller logs it
        return ("unpublished", None) if "HTTP response code: 404" in str(why) else ("error", f"{type(why).__name__}: {why}")


def _newest_soil(bbox: Sequence[float], today: date) -> tuple[str, Any]:
    """(the newest ten days FAO has published, that file's squares over bbox). Raises NoPicture."""
    period = wapor_service.dekad_of(today)
    for _ in range(SOIL_TRIES):
        kind, got = in_worker(_read_soil, wapor_service.raster_url(SOIL_LAYER, period), list(bbox),
                                       wapor_service.GDAL_COG_ENV)
        if kind == "grid":
            return period, got
        if kind == "error":
            logger.warning("satellite view: soil moisture for %s could not be read: %s", period, got)
            raise NoPicture("FAO's soil moisture file could not be read just now.")
        period = wapor_service.dekad_before(period)
    raise NoPicture("FAO has not published soil moisture for the last weeks.")


def soil_view(bbox: Sequence[float], today: date, newest: Optional[tuple[str, Any]] = None) -> Soil:
    """The newest published ten days of FAO's soil moisture over bbox, and where the photo's centre sits in its
    own last year. `newest` is _newest_soil's answer when the caller has already asked. Raises NoPicture."""
    period, got = newest or _newest_soil(bbox, today)
    centre, low, high = _centre_in_its_year(bbox, period)
    return replace(_soil(period, got, today), centre=centre, year_low=low, year_high=high)


def soil_on(bbox: Sequence[float], period: str, today: date) -> Soil:
    """FAO's soil moisture over bbox in one earlier ten-day period, without its place in the year. Raises NoPicture."""
    kind, got = in_worker(_read_soil, wapor_service.raster_url(SOIL_LAYER, period), list(bbox), wapor_service.GDAL_COG_ENV)
    if kind != "grid":
        logger.warning("satellite view: soil moisture for %s could not be read: %s", period, got or kind)
        raise NoPicture("FAO's soil moisture file could not be read just now.")
    return _soil(period, got, today)


def soil_of(bbox: Sequence[float], today: date, period: Optional[str] = None) -> Soil:
    """FAO's soil moisture over bbox in one ten-day period, or in the newest it has published, without its place in the year: that takes
    thirty-seven files. Raises NoPicture."""
    return soil_on(bbox, period, today) if period else _soil(*_newest_soil(bbox, today), today)


def _soil(period: str, got: tuple[np.ndarray, float, float, float], today: date) -> Soil:
    """The squares of one period's file (_read_soil) as shares of 100. Raises NoPicture."""
    scale, offset = wapor_service.LAYERS[SOIL_LAYER][:2]  # stored value to a share of 1
    values, west, north, step = got
    percent = np.where(values == wapor_service.NODATA, np.nan, (values.astype(np.float32) * scale + offset) * 100.0)
    if not np.isfinite(percent).any():
        raise NoPicture("FAO's soil moisture holds no value for this ground.")
    _, ends = wapor_service.dekad_days(period)
    return Soil(period=period, percent=percent, west=west, north=north, step=step,
                first_estimate=(today - ends).days < wapor_service.SETTLED_AFTER_DAYS, centre=None, year_low=None, year_high=None)


def _centre_in_its_year(bbox: Sequence[float], period: str) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """The centre's reading for `period`, and its lowest and highest over the SOIL_YEAR_STEPS periods before."""
    west, south, east, north = bbox
    periods = [period]
    for _ in range(SOIL_YEAR_STEPS):
        periods.append(wapor_service.dekad_before(periods[-1]))
    readings = wapor_service.point_series(SOIL_LAYER, periods, (south + north) / 2, (west + east) / 2)
    now = readings.get(period)
    before = [value * 100.0 for code, value in readings.items() if code != period and value is not None]
    if now is None or len(before) < SOIL_YEAR_STEPS * 2 // 3:
        return (None if now is None else now * 100.0), None, None
    return now * 100.0, min(before), max(before)


# --- One view of a photo, kept for the day -------------------------------------------------------------------

# A view takes many remote reads to make (40 s to 2 minutes on a laptop, 2026-11-23), and neither source
# changes more than once in a few days, so a view is used for FRESH_HOURS whatever the calendar says: a view
# kept by its day was made again for everyone at midnight UTC. A restart (every deploy) empties memory, so it
# is also kept on the cache volume, like the rain files.
# Each night the views of the photos in farm projects are made ahead (refresh, run by the pipelines'
# nightly_satellite_views), so a view lasts until the next night's run and a little over. A photo the night has not
# reached yet gets its view on the first ask, and that one lasts as long.
FRESH_HOURS = 26
_views: TTLCache = TTLCache(maxsize=32, ttl=FRESH_HOURS * 3600)  # box -> (view, when its kept file was written)
_views_lock = threading.Lock()
_KEEP_DIR = Path(os.environ.get("SATELLITE_VIEW_CACHE_DIR", "/tmp/ingabe_cache/satellite_view"))
KEEP_DAYS = 3  # files older than this are cleared when a new one is written


def _keep_path(key: tuple[float, ...]) -> Path:
    return _KEEP_DIR / (hashlib.sha256(repr(key).encode()).hexdigest()[:24] + ".npz")


def _keep(key: tuple[float, ...], made: View) -> bool:
    """Write the view to the cache volume and say whether it was written; a disk that cannot be written is logged
    and the view is made again. The app and the night's run (another process) both write here."""
    plants, soil = made.plants, made.soil
    assert plants is not None and soil is not None
    change = plants.change
    facts = {
        "bbox": list(made.bbox), "today": made.today.isoformat(), "crs": plants.grid.crs,
        "transform": list(plants.grid.transform), "passes_read": plants.passes_read,
        "newest_pass": plants.newest_pass.isoformat() if plants.newest_pass else None, "tile": plants.tile,
        "change": None if change is None else [change.now.isoformat(), change.before.isoformat(), change.median, change.squares],
        "soil": [soil.period, soil.west, soil.north, soil.step, soil.first_estimate, soil.centre, soil.year_low, soil.year_high],
    }
    try:
        _KEEP_DIR.mkdir(parents=True, exist_ok=True)
        for old in (*_KEEP_DIR.glob("*.npz"), *_KEEP_DIR.glob("*.part")):  # a .part is a write that never finished
            try:
                if time.time() - old.stat().st_mtime > KEEP_DAYS * 86400:
                    old.unlink(missing_ok=True)
            except OSError:  # the other process finished or cleared it meanwhile
                continue
        path = _keep_path(key)
        part = path.with_suffix(f".{os.getpid()}-{threading.get_ident()}.part")
        with open(part, "wb") as out:
            np.savez_compressed(out, ndvi=plants.ndvi, seen=plants.seen, hazy=plants.hazy, percent=soil.percent,
                                moved=np.zeros(0) if plants.moved is None else plants.moved, facts=np.array(json.dumps(facts)))
        part.replace(path)
    except OSError:
        logger.warning("satellite view: could not keep the view on disk; it will be made again", exc_info=True)
        return False
    return True


def _written(key: tuple[float, ...]) -> Optional[float]:
    """When the box's kept view was written, or None when there is none."""
    try:
        return _keep_path(key).stat().st_mtime
    except OSError:
        return None


def _kept(key: tuple[float, ...], however_old: bool = False) -> Optional[View]:
    """The view kept on the cache volume for this box while it is fresh, or None (also when it cannot be read).
    however_old gives it past its freshness too: the night's refresh starts from it."""
    path = _keep_path(key)
    written = _written(key)
    if written is None or (not however_old and time.time() - written > FRESH_HOURS * 3600):
        return None
    try:
        with np.load(path) as kept:
            facts = json.loads(str(kept["facts"]))
            ndvi, seen, from_haze, percent = kept["ndvi"], kept["seen"], kept["hazy"], kept["percent"]
            moved = kept["moved"] if "moved" in kept.files and kept["moved"].size else None
    except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile):
        logger.warning("satellite view: the kept view could not be read; making it again", exc_info=True)
        return None
    change = facts["change"]
    if (change is not None and moved is None) or "tile" not in facts:
        return None  # kept before 2026-12-23: how far the plants moved was known for the box around the photo only, and no tile
    plants = Plants(
        grid=Grid(facts["crs"], tuple(facts["transform"]), tuple(ndvi.shape)),  # type: ignore[arg-type]
        ndvi=ndvi, seen=seen, hazy=from_haze, passes_read=int(facts["passes_read"]),
        newest_pass=date.fromisoformat(facts["newest_pass"]) if facts.get("newest_pass") else None,
        change=None if change is None else Change(date.fromisoformat(change[0]), date.fromisoformat(change[1]),
                                                  float(change[2]), int(change[3])), moved=moved, tile=facts["tile"])
    period, west, north, step, first, centre, low, high = facts["soil"]
    soil = Soil(period=period, percent=percent, west=west, north=north, step=step, first_estimate=bool(first),
                centre=centre, year_low=low, year_high=high)
    return View(bbox=key, today=date.fromisoformat(facts["today"]), plants=plants, plants_missing=None, soil=soil,  # type: ignore[arg-type]
                soil_missing=None)


_making: dict[tuple[float, ...], threading.Lock] = {}  # one making of a box's view at a time; others wait for it


def _key(bbox: Sequence[float]) -> tuple[float, ...]:
    return tuple(round(float(v), 5) for v in bbox)


def box_name(bbox: Sequence[float]) -> str:
    """The name everything kept of one photo's box goes by."""
    return repr(_key(bbox))


def _held(key: tuple[float, ...]) -> Optional[View]:
    """The box's view in this process's memory, unless a newer one has been written to the cache volume since (the
    night's refresh runs in another process). Call with _views_lock held."""
    held = _views.get(key)
    if held is None:
        return None
    written = _written(key)
    if (written is not None and written > held[1]) or time.time() - held[1] > FRESH_HOURS * 3600:
        del _views[key]
        return None
    return held[0]


def _hold(key: tuple[float, ...], made: View, written: Optional[float]) -> None:
    """Hold the view in memory as of when its kept file was written (now, when it could not be written)."""
    with _views_lock:
        _views[key] = (made, written or time.time())


def fresh(bbox: Sequence[float]) -> bool:
    """Whether a whole view of bbox is already kept and fresh, so that asking for it costs nothing."""
    key = _key(bbox)
    with _views_lock:
        if _held(key) is not None:
            return True
    written = _written(key)
    return written is not None and time.time() - written <= FRESH_HOURS * 3600


def ready(bbox: Sequence[float]) -> Optional[View]:
    """The fresh, whole view of bbox that is already kept (memory, else the cache volume), or None. No satellite is
    read, so a card or a field panel may ask every time it opens; None means "not made yet", never "nothing there"."""
    return _ready(_key(bbox))[0]


def _ready(key: tuple[float, ...]) -> tuple[Optional[View], float]:
    """(the fresh kept view, the stamp it is held under) read in one go, so that what is worked out from the view
    is filed under that view's own stamp and never under a newer one the night wrote meanwhile."""
    with _views_lock:
        held = _held(key)
        if held is not None:
            return held, _views[key][1]
    written = _written(key)  # before the read, as in _view_once
    made = _kept(key)
    if made is None:
        return None, 0.0
    stamp = written or time.time()
    with _views_lock:
        _views[key] = (made, stamp)
    return made, stamp


def view(bbox: Sequence[float], today: date) -> View:
    """Plants and soil over bbox. Each part that cannot be had says why; the other still comes.
    A whole view is used for FRESH_HOURS (memory and the cache volume); its `today` is the day it was made.
    Asked for twice at once (the photo's cards warm it while its reader asks Sage), it is made once."""
    key = _key(bbox)
    with _views_lock:
        kept = _held(key)
        making = _making.setdefault(key, threading.Lock())
    if kept is not None:
        return kept
    with making:
        return _view_once(key, bbox, today)


NOT_A_BOX = "This picture's place on the map could not be read, so the satellite cannot be matched to it."


def too_wide(bbox: Sequence[float]) -> Optional[str]:
    """Why no square-by-square view is made of this box, in plain words, or None when one is. Reads nothing and
    never raises: a box that is not one (a side of no length, a latitude off the globe) is said as such, since a
    photo's cards ask this while they are being listed."""
    try:
        return _too_wide(_key(bbox), bbox)
    except (ValueError, TypeError):
        return NOT_A_BOX


def _too_wide(key: tuple[float, ...], bbox: Sequence[float]) -> Optional[str]:
    """Why no square-by-square view is made of this box, or None. Raises ValueError when it is not a box."""
    west, south, east, north = key
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise ValueError(f"not a box in latitude and longitude: {bbox}")
    km2 = (east - west) * 111.32 * float(np.cos(np.radians((south + north) / 2))) * (north - south) * 110.57
    if km2 > MAX_AREA_KM2:
        return f"This picture covers about {km2:,.0f} km2, too wide for a square-by-square satellite view."
    return None


def _view_once(key: tuple[float, ...], bbox: Sequence[float], today: date) -> View:
    with _views_lock:
        kept = _held(key)
    if kept is not None:  # made by the caller we waited for
        return kept
    wide = _too_wide(key, bbox)
    if wide:
        return View(bbox=key, today=today, plants=None, plants_missing=wide, soil=None, soil_missing=None)  # type: ignore[arg-type]
    written = _written(key)  # before the read: a file the night writes meanwhile is newer than this stamp
    kept = _kept(key)
    if kept is not None:
        _hold(key, kept, written)
        return kept
    return _make(key, bbox, today)[0]


def _make(key: tuple[float, ...], bbox: Sequence[float], today: date) -> tuple[View, bool]:
    """Read the satellites for both parts; a whole view is kept in memory and on the cache volume.
    Returns (the view, whether it is now on the cache volume)."""
    plants = soil = None
    plants_missing = soil_missing = None
    before = _kept(key, however_old=True)
    tile = before.plants.tile if before and before.plants else None
    with ThreadPoolExecutor(max_workers=2) as pool:
        plants_job = pool.submit(plants_view, bbox, today, tile)
        soil_job = pool.submit(soil_view, bbox, today)
        try:
            plants = plants_job.result()
        except NoPicture as why:
            plants_missing = str(why)
        try:
            soil = soil_job.result()
        except NoPicture as why:
            soil_missing = str(why)
    made = View(bbox=key, today=today, plants=plants, plants_missing=plants_missing, soil=soil, soil_missing=soil_missing)  # type: ignore[arg-type]
    on_disk = False
    if plants is not None and soil is not None:  # a part that failed is asked for again next time
        on_disk = _keep(key, made)
        _hold(key, made, _written(key) if on_disk else None)
    return made, on_disk


# --- Made ahead, each night -----------------------------------------------------------------------------------


def _newest_pass_since(bbox: Sequence[float], since: date, today: date, tile: Optional[str]) -> Optional[date]:
    """The newest pass of the photo's tile the search holds from `since` to today, clear or not; `since` itself when there
    is none newer; None when the search could not be made."""
    found = STACService("earth_search", use_pystac=False).search_imagery(
        bbox=list(bbox), datetime_range=f"{since.isoformat()}/{today.isoformat()}", max_cloud_cover=101.0, limit=250)
    if "error" in found:
        logger.warning("satellite view: scene search failed: %s", found["error"])
        return None
    return max(newest_day(found.get("items") or [], tile) or since, since)


def _soil_may_be_newer(soil: Soil, today: date) -> bool:
    """Whether FAO can hold something this reading does not: the next ten days have ended (their file comes 2 to 6
    days later), or this first estimate is old enough to have been replaced."""
    ends = wapor_service.dekad_days(soil.period)[1]
    next_ends = wapor_service.dekad_days(wapor_service.dekad_of(ends + timedelta(days=1)))[1]
    return today > next_ends or (soil.first_estimate and (today - ends).days >= wapor_service.SETTLED_AFTER_DAYS)


MADE, NOTHING_NEW, SOIL_AGAIN = "made", "nothing new", "soil moisture read again"
KEPT_OLDER, NOT_WHOLE, NOT_CHECKED, NOT_KEPT, TOO_WIDE = (
    "new pass not read, older view kept", "not whole", "not checked", "not kept", "too wide")
LEFT_FRESH = frozenset({MADE, NOTHING_NEW, SOIL_AGAIN, KEPT_OLDER})  # a fresh view is on the cache volume


def refresh(bbox: Sequence[float], today: date) -> str:
    """Have a fresh view of bbox kept, for the night's run, reading the satellites again only for what is new.

    One search says whether a pass has come since the kept view was made (4 seconds, against the 30 to 60 of reading
    every pass again; measured 2026-11-23). With none, the kept view is stamped fresh as it is, and soil moisture is
    read again only when FAO has published a newer period, or has replaced this one's first estimate.

    Returns which happened. A fresh view is on the cache volume after MADE, NOTHING_NEW, SOIL_AGAIN and KEPT_OLDER
    (a new pass has come but a part could not be read: the kept view stays, and the next night tries again). It is
    not after NOT_WHOLE (no view was kept before and a part could not be had: the first ask tries again),
    NOT_CHECKED (the search failed: the kept view is left as it is), NOT_KEPT (the volume could not be written)
    and TOO_WIDE."""
    key = _key(bbox)
    if _too_wide(key, bbox):
        return TOO_WIDE
    with _views_lock:
        making = _making.setdefault(key, threading.Lock())
    with making:
        old = _kept(key, however_old=True)
        if old and old.plants and withdrawn_pictures.touch(old.plants.tile, old.plants.days):
            old = None  # a picture it shows is no longer one to go by
        if old is None or old.plants is None or old.soil is None or old.plants.newest_pass is None:
            made, on_disk = _make(key, bbox, today)
            if made.plants is None or made.soil is None:
                return NOT_WHOLE
            return MADE if on_disk else NOT_KEPT
        newest = _newest_pass_since(bbox, old.plants.newest_pass, today, old.plants.tile)
        if newest is None:
            return NOT_CHECKED
        soil, did = old.soil, NOTHING_NEW
        if newest > old.plants.newest_pass:
            made, on_disk = _make(key, bbox, today)
            if made.plants is not None and made.soil is not None:
                return MADE if on_disk else NOT_KEPT
            did = KEPT_OLDER
        elif _soil_may_be_newer(old.soil, today):
            # FAO's file comes 2 to 6 days after its ten days end. Until it is there, asking which period is the
            # newest is two or three small reads; the centre's year of readings (20 s) is read only for a new period.
            # A period older than the kept one is one file failing to open, not news: the kept reading stays.
            try:
                newest_soil = _newest_soil(bbox, today)
                starts, ends = wapor_service.dekad_days(old.soil.period)
                replaced = old.soil.first_estimate and (today - ends).days >= wapor_service.SETTLED_AFTER_DAYS
                newer = wapor_service.dekad_days(newest_soil[0])[0] > starts
                if newer or (replaced and newest_soil[0] == old.soil.period):
                    soil, did = soil_view(bbox, today, newest_soil), SOIL_AGAIN
            except NoPicture as why:
                logger.warning("satellite view: soil moisture was not read again (%s); the kept reading stays", why)
        again = View(bbox=old.bbox, today=today, plants=old.plants, plants_missing=None, soil=soil, soil_missing=None)
        if not _keep(key, again):
            return NOT_KEPT
        _hold(key, again, _written(key))
        return did


# --- Hexagons to draw -------------------------------------------------------------------------------------------


def _blocks(values: np.ndarray, side: int, how: str) -> np.ndarray:
    """values in blocks of side x side squares: their mean, their oldest day, or whether any is set."""
    if side == 1:
        return values
    rows, cols = -(-values.shape[0] // side) * side, -(-values.shape[1] // side) * side
    if how == "any":
        padded = np.zeros((rows, cols), dtype=bool)
    else:
        padded = np.full((rows, cols), np.nan, dtype=np.float64)
    padded[: values.shape[0], : values.shape[1]] = values
    cut = padded.reshape(rows // side, side, cols // side, side)
    if how == "any":
        return cut.any(axis=(1, 3))
    with np.errstate(all="ignore"):
        return np.nanmean(cut, axis=(1, 3)) if how == "mean" else np.nanmin(cut, axis=(1, 3))


def day_words(day: date, today: date) -> str:
    return f"{day.day} {day:%b}" if day.year == today.year else f"{day.day} {day:%b %Y}"


def hexagon_sizes(area_m2: float, square_m: float) -> list[int]:
    """The hexagon sizes (H3 resolutions) a picture of area_m2 measured in squares of square_m is drawn in, widest
    first. The smallest is the finest that still holds HEX_OVER_SQUARE squares; wider ones are added while the
    picture holds HEX_FEWEST of them."""
    def area(size: int) -> float:
        return float(h3.average_hexagon_area(size, unit="m^2"))

    finest = max((size for size in range(16) if area(size) >= HEX_OVER_SQUARE * square_m * square_m), default=0)
    sizes = [finest]
    while len(sizes) < HEX_SIZES and sizes[0] > 0 and area_m2 / area(sizes[0] - 1) >= HEX_FEWEST:
        sizes.insert(0, sizes[0] - 1)
    return sizes


def _near(ground: Any, whole: Polygon) -> Any:
    """The part of a shape around a hexagon: what cutting that hexagon needs. A district's outline has thousands of corners."""
    west, south, east, north = whole.bounds
    pad = east - west  # the straight cuts lie well outside the hexagon
    near = shapely.clip_by_rect(ground, west - pad, south - pad, east + pad, north + pad)
    return near if shapely.is_valid(near) else ground  # that quick cut does not promise a clean shape


_Cut = tuple[dict[str, Any], float, tuple[float, float]]  # a hexagon's outline, the share of it left, a point inside what is left


def _polygons(rings: Sequence[Sequence[Sequence[float]]]) -> np.ndarray:
    """A shape without holes for each ring of corners, all made in one go."""
    many = [len(ring) for ring in rings]
    points = np.array([point for ring in rings for point in ring], dtype=np.float64).reshape(-1, 2)
    return np.asarray(shapely.polygons(shapely.linearrings(points, indices=np.repeat(np.arange(len(rings)), many))), dtype=object)


def _rounded(rings: Sequence[Sequence[Sequence[float]]]) -> list[list[list[float]]]:
    return [[[round(float(x), 7), round(float(y), 7)] for x, y in ring] for ring in rings]


def _cut(cell: int, whole: Polygon, frame: Any) -> Optional[_Cut]:
    """A hexagon that reaches over the frame, cut to it; None when nothing is left."""
    left = whole.intersection(_near(frame, whole))
    parts = [part for part in getattr(left, "geoms", [left]) if isinstance(part, Polygon) and part.area > 0]
    if not parts:  # nothing, or only a point or a line of it
        return None
    lat, lon = h3_numbers.cell_to_latlng(cell)
    at = (lon, lat)
    if not frame.covers(shapely.Point(at)):
        point = max(parts, key=lambda part: part.area).representative_point()
        at = (float(point.x), float(point.y))
    rounded = [_rounded([list(ring.coords) for ring in (part.exterior, *part.interiors)]) for part in parts]
    outline = {"type": "Polygon", "coordinates": rounded[0]} if len(rounded) == 1 else {"type": "MultiPolygon", "coordinates": rounded}
    return outline, float(sum(part.area for part in parts) / whole.area), (round(at[0], 7), round(at[1], 7))


def _inside(cells: np.ndarray, bbox: Sequence[float], ground: Any = None) -> list[Optional[_Cut]]:
    """Each hexagon cut to the photo's frame, or to the photo's own shape when `ground` gives it (photo_shape); None when nothing
    of it is left. A hexagon's value is the mean of the measured ground under it, so it is not drawn over ground outside the photo
    that was not measured. Which hexagons lie wholly inside is asked of all of them at once: most do, and nothing is cut of them."""
    corners = [[(lng, lat) for lat, lng in h3_numbers.cell_to_boundary(int(cell))] for cell in cells]
    wholes = _polygons(corners)
    west, south, east, north = bbox
    frame = box(west, south, east, north) if ground is None else ground
    asked = _prepared(frame)
    whole_in, touches = shapely.covers(asked, wholes), shapely.intersects(asked, wholes)
    cuts: list[Optional[_Cut]] = []
    for cell, ring, whole, inside, touching in zip(cells, corners, wholes, whole_in, touches):
        if inside:
            lat, lon = h3_numbers.cell_to_latlng(int(cell))
            cuts.append(({"type": "Polygon", "coordinates": _rounded([ring + ring[:1]])}, 1.0, (round(lon, 7), round(lat, 7))))
        else:
            cuts.append(_cut(int(cell), whole, frame) if touching else None)
    return cuts


@dataclass(frozen=True)
class _Squares:
    """The measured squares of a grid, ready to be laid under hexagons."""

    index: np.ndarray  # [row, column] of the joined squares: which of the measured ones lies there, or -1
    corner: tuple[float, float]  # west and north of the first
    size: tuple[float, float]  # how wide and how tall one is, in the grid's own coordinates
    to_grid: Optional[Callable[[np.ndarray], np.ndarray]]  # longitudes and latitudes to those; None for a grid that is in them


_AT_ONCE = 1_000_000  # edges times squares worked on together: some 100 MB


def _shared(outlines: np.ndarray, place: np.ndarray, squares: np.ndarray) -> np.ndarray:
    """How much ground each square (its west, south, east and north) shares with the outline at `place` of the outlines.

    Exact, and in one go: walking round a shape, the ground under each of its edges is added going one way and taken off going the
    other, and under a straight edge the part of it that lies in a square has a formula. Cutting the shapes against each other gives
    the same to a billionth of a square, and took most of the time of a drawing (2026-12-24: a cell 4.1 s, now 1.0; a district 13 s,
    now 4)."""
    parts, of_outline = shapely.get_parts(outlines, return_index=True)
    rings, of_part = shapely.get_rings(parts, return_index=True)
    points, of_ring = shapely.get_coordinates(rings, return_index=True)
    follows = of_ring[1:] == of_ring[:-1]
    start, end, ring = points[:-1][follows], points[1:][follows], of_ring[:-1][follows]
    # the ground a ring holds counts for its outside and against its holes, whichever way round it is written
    hole = np.concatenate([[False], of_part[1:] == of_part[:-1]])
    middle = points[np.searchsorted(of_ring, ring)]  # near the edge, so that no digits are lost
    turn = np.bincount(ring, weights=(start[:, 0] - middle[:, 0]) * (end[:, 1] - middle[:, 1])
                       - (end[:, 0] - middle[:, 0]) * (start[:, 1] - middle[:, 1]), minlength=len(rings))
    sign = np.where(hole, 1.0, -1.0) * np.sign(turn)
    owner = of_outline[of_part[ring]]  # rises: the edges of one outline lie together
    first, count = np.searchsorted(owner, np.arange(len(outlines))), np.bincount(owner, minlength=len(outlines))

    shared = np.zeros(len(place))
    ends = np.cumsum(count[place])
    cuts = np.searchsorted(ends, np.arange(_AT_ONCE, ends[-1] if ends.size else 0, _AT_ONCE))
    for some in np.split(np.arange(len(place)), cuts):
        many = count[place[some]]
        pair = np.repeat(np.arange(len(some)), many)
        edge = np.arange(many.sum()) - np.repeat(np.cumsum(many) - many, many) + first[place[some]][pair]
        west, south, east, north = squares[some][pair].T
        wide, tall = east - west, north - south
        x0, x1 = start[edge, 0] - west, end[edge, 0] - west
        y0, y1 = start[edge, 1] - south, end[edge, 1] - south
        steep = np.divide(y1 - y0, x1 - x0, out=np.zeros_like(x0), where=x1 != x0)
        left, right = np.clip(x0, 0, wide), np.clip(x1, 0, wide)
        low, high = y0 + (left - x0) * steep, y0 + (right - x0) * steep
        # the height under the edge, held between the square's foot and its top, summed from left to right
        up_to = lambda y: np.where(y <= 0, 0.0, np.where(y >= tall, tall * (y - tall / 2), y * y / 2))  # noqa: E731
        level = np.abs(high - low) < 1e-6 * tall
        under = np.where(level, np.clip((low + high) / 2, 0, tall),
                         np.divide(up_to(high) - up_to(low), high - low, out=np.zeros_like(low), where=~level))
        shared[some] = np.bincount(pair, weights=sign[ring[edge]] * (right - left) * under, minlength=len(some))
    return shared


def _placed(bbox: Sequence[float], size: int, under: _Squares, ground: Any = None
            ) -> tuple[list[tuple[dict[str, Any], float, tuple[float, float]]], np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """The hexagons of one size that touch the photo's frame, and the squares under each: (each hexagon's cut to the frame,
    then for every pairing of a hexagon with a square under it the hexagon's place in that list, the square's place among the
    given ones and how much ground they share, and last how much of each hexagon's ground was measured).

    Every square counts by the ground it shares with the hexagon, the way a field's figure is made (_mixed). Until 2026-12-23 a
    square counted whole for the hexagon its middle fell in: against the exact average, figures were up to 0.11 NDVI and 7 points
    of slope off at one farm (reports/satellite_accuracy_2026-12-23, outside this repository)."""
    west, south, east, north = bbox
    pad = 2 * float(h3.average_hexagon_edge_length(size, unit="m")) / 111_000  # a hexagon's width, in degrees
    around = np.array(sorted(h3_numbers.geo_to_cells(box(west - pad, south - pad, east + pad, north + pad), size)), dtype=np.uint64)
    cuts_around = _inside(around, bbox, ground)
    touching = np.array([cut is not None for cut in cuts_around], dtype=bool)
    cells, cuts = around[touching], [cut for cut in cuts_around if cut is not None]
    nothing = np.zeros(0, dtype=np.int64)
    if not cuts:
        return [], nothing, nothing, nothing.astype(np.float64), nothing.astype(np.float64)
    plain = np.array([outline["type"] == "Polygon" and len(outline["coordinates"]) == 1 for outline, _, _ in cuts])
    outlines = np.empty(len(cuts), dtype=object)
    outlines[plain] = _polygons([outline["coordinates"][0] for (outline, _, _), one in zip(cuts, plain) if one]) if plain.any() else []
    outlines[~plain] = [shape(outline) for (outline, _, _), one in zip(cuts, plain) if not one]
    if under.to_grid is not None:
        outlines = shapely.transform(outlines, under.to_grid)
    place, squares, bounds = _under(outlines, under)
    ground_shared = _shared(outlines, place, bounds)
    touching_only = ground_shared <= 0
    place, squares, ground_shared = place[~touching_only], squares[~touching_only], ground_shared[~touching_only]
    held = np.bincount(place, weights=ground_shared, minlength=len(cuts))
    # one mostly over ground nothing measured has no figure
    return cuts, place, squares, ground_shared, np.where(held >= HEX_MEASURED * shapely.area(outlines), held, 0)


def _squares_at(grid: Grid, side: int, rows: np.ndarray, cols: np.ndarray) -> _Squares:
    """The squares at (rows, cols) of a grid joined side x side."""
    a, _, c, _, e, f = grid.transform  # a north-up grid: the two turning terms are 0
    index = np.full((int(rows.max()) + 1, int(cols.max()) + 1), -1, dtype=np.int64)
    index[rows, cols] = np.arange(rows.size)
    to_grid = None
    if grid.crs != "EPSG:4326":
        turned = Transformer.from_crs("EPSG:4326", grid.crs, always_xy=True).transform
        to_grid = lambda points: np.column_stack(turned(points[:, 0], points[:, 1]))  # noqa: E731
    return _Squares(index, (c, f), (a * side, -e * side), to_grid)


def _under(outlines: np.ndarray, squares: _Squares) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For every pairing of an outline with a measured square in the box around it: (the outline's place, the square's place among
    the measured ones, the square's west, south, east and north). The squares lie in rows and columns, so which are near is
    counted, not searched."""
    (west, north), (wide, tall) = squares.corner, squares.size
    down, across = squares.index.shape
    box_of = shapely.bounds(outlines)
    c0, c1 = (np.clip(np.floor((box_of[:, at] - west) / wide).astype(np.int64), low, across - 1) for at, low in ((0, 0), (2, -1)))
    r0, r1 = (np.clip(np.floor((north - box_of[:, at]) / tall).astype(np.int64), low, down - 1) for at, low in ((3, 0), (1, -1)))
    broad, high = np.maximum(c1 - c0 + 1, 0), np.maximum(r1 - r0 + 1, 0)
    many = broad * high
    place = np.repeat(np.arange(len(outlines)), many)
    nth = np.arange(many.sum()) - np.repeat(np.cumsum(many) - many, many)
    rows, cols = r0[place] + nth // broad[place], c0[place] + nth % broad[place]
    found = squares.index[rows, cols]
    there = found >= 0
    place, rows, cols, found = place[there], rows[there], cols[there], found[there]
    return place, found, np.column_stack((west + cols * wide, north - (rows + 1) * tall, west + (cols + 1) * wide, north - rows * tall))


def value_hexagons(values: np.ndarray, grid: Grid, bbox: Sequence[float], ground: Any, square_m: float,
                   said: Callable[[float], dict[str, Any]], finest_m: Optional[float] = None, most: int = MAX_SQUARES) -> dict[str, Any]:
    """Any one measure over the photo as hexagons of the plants' sizes: {"geojson", "sizes", "square_m", "latitude"}.
    values: one number a square of `grid`, nan where there is none. said(mean of a hexagon) gives its properties, with its
    `figure`: what the map writes on it (_with_figure). finest_m: for ground wider than a farm (place_land), the square its smallest
    hexagon is sized by."""
    side = max(1, int(np.ceil(np.sqrt(np.isfinite(values).sum() / most))))
    joined = _blocks(values, side, "mean")
    rows, cols = np.nonzero(np.isfinite(joined))
    drawn: dict[str, Any] = {"geojson": {"type": "FeatureCollection", "features": []}, "sizes": [], "square_m": square_m * side,
                             "latitude": (bbox[1] + bbox[3]) / 2}
    if rows.size == 0:
        return drawn
    under = _squares_at(grid, side, rows, cols)
    values_of = joined[rows, cols].astype(np.float64)
    sized_by = SQUARE_M * side if finest_m is None else max(finest_m, square_m * side)
    drawn["sizes"] = sizes = hexagon_sizes(rows.size * (square_m * side) ** 2, sized_by)
    for size in sizes:
        cuts, place, squares, shared, held = _placed(bbox, size, under, ground)
        total = np.bincount(place, weights=values_of[squares] * shared, minlength=len(cuts))
        for i, (outline, share, at) in enumerate(cuts):
            if held[i]:
                drawn["geojson"]["features"] += _with_figure({**said(float(total[i] / held[i])), "h3_resolution": size}, outline,
                                                            at if size == sizes[-1] and share >= READING_NEEDS else None)
    return drawn


def in_one_piece(ground: Any, area_m2: float, figure: dict[str, Any], square_m: float) -> dict[str, Any]:
    """A measure over land too small to be divided, shaped as value_hexagons gives it: the whole of it in one colour, with its own figure
    (`figure`: what `said` gives) where it is widest. In hexagons a parcel of 300 m2 read 20% on the map and 21% in its key."""
    sizes = [size for size in range(16) if h3.average_hexagon_area(size, unit="m^2") <= area_m2]
    size = sizes[0] if sizes else 15  # written from the zoom at which a hexagon of its own size would be
    lon, lat = shapely.get_coordinates(shapely.maximum_inscribed_circle(ground))[0]
    return {"geojson": {"type": "FeatureCollection", "features": _with_figure(
        {**figure, "h3_resolution": size}, mapping(shapely.transform(ground, lambda points: np.round(points, 7))), (round(float(lon), 7), round(float(lat), 7)))},
            "sizes": [size], "square_m": square_m, "latitude": float(lat)}


def hexagons_in(area_m2: float, square_m: float) -> float:
    """How many of the smallest hexagons drawn for squares this wide the land would hold."""
    return area_m2 / h3.average_hexagon_area(hexagon_sizes(0, square_m)[0], unit="m^2")


def _with_figure(properties: dict[str, Any], outline: dict[str, Any], at: Optional[Sequence[float]]) -> list[dict[str, Any]]:
    """A hexagon and, with `at`, the point where the map writes its `figure` once there is room for it. A point of its own: a
    hexagon cut by a tile's edge would be written on twice."""
    figure = properties.pop("figure")
    hexagon = {"type": "Feature", "properties": properties, "geometry": outline}
    return [hexagon] if at is None else [hexagon, {
        "type": "Feature", "properties": {**properties, "reading": figure}, "geometry": {"type": "Point", "coordinates": list(at)}}]


def plants_hexagons(plants: Plants, bbox: Sequence[float], ground: Any = None) -> dict[str, Any]:
    """The plants picture as hexagons inside the photo's frame, or its own shape (`ground`): {"geojson", "sizes", "square_m", "main_day",
    "latitude"}.

    Every size covers the whole frame wherever a pass saw the ground. A hexagon says the mean NDVI of the squares
    under it, its class in ndvi_classes' words, the day most of it was seen (with its year: the layer is saved on
    a map and read on later days), whether that is an older or a newer look than the photo's main one, and, on the
    wider sizes, its weakest square: the reason to zoom in."""
    count = int((plants.seen > 0).sum())
    side = max(1, int(np.ceil(np.sqrt(count / MAX_SQUARES))))
    ndvi = _blocks(plants.ndvi, side, "mean")
    seen = _blocks(np.where(plants.seen > 0, plants.seen, np.nan), side, "oldest")
    haze = _blocks(plants.hazy, side, "any")
    rows, cols = np.nonzero(np.isfinite(ndvi) & np.isfinite(seen))
    main = plants.main_day
    square_m = SQUARE_M * side
    drawn: dict[str, Any] = {"geojson": {"type": "FeatureCollection", "features": []}, "sizes": [], "square_m": square_m,
                             "main_day": main, "latitude": (bbox[1] + bbox[3]) / 2}
    if rows.size == 0:
        return drawn
    under = _squares_at(plants.grid, side, rows, cols)
    values_of, days_of, hazes_of = ndvi[rows, cols].astype(np.float64), seen[rows, cols].astype(np.int64), haze[rows, cols].astype(np.float64)
    distinct = np.unique(days_of)
    drawn["sizes"] = sizes = hexagon_sizes(rows.size * square_m * square_m, square_m)
    features = drawn["geojson"]["features"]
    for size in sizes:
        cuts, place, squares, shared, held = _placed(bbox, size, under, ground)
        values, days, hazes = values_of[squares], days_of[squares], hazes_of[squares]
        with np.errstate(all="ignore"):
            mean = np.bincount(place, weights=values * shared, minlength=len(cuts)) / held
        most_shared, weakest = np.zeros(len(cuts)), np.full(len(cuts), np.inf)
        np.maximum.at(most_shared, place, shared)
        in_it = shared >= most_shared[place] / 2  # a square that only reaches in from the edge is not the hexagon's weakest
        np.minimum.at(weakest, place[in_it], values[in_it])
        votes = np.stack([np.bincount(place, weights=(days == day) * shared, minlength=len(cuts)) for day in distinct])
        most = distinct[np.argmax(votes, axis=0)]  # a tie goes to the older day
        mixed = votes.max(axis=0) < MIXED_COVERS * held
        through_haze = np.bincount(place, weights=hazes * shared, minlength=len(cuts)) > (1 - MIXED_COVERS) * held
        for i, (outline, share, at) in enumerate(cuts):
            if held[i] == 0:  # no pass saw the ground under it
                continue
            day = date.fromordinal(int(most[i]))
            value = round(float(mean[i]), 2)
            cls = ndvi_classes.ndvi_class(value)
            older = (main - day).days >= OLDER_AFTER_DAYS
            newer = (day - main).days >= OLDER_AFTER_DAYS
            properties: dict[str, Any] = {"plants": ndvi_classes.ground_label(cls) if cls else "", "ndvi": value}
            if size != sizes[-1]:
                properties["weakest"] = round(float(weakest[i]), 2)
            properties.update({"seen_on": f"{day.day} {day:%b %Y}", "older": bool(older), "newer": bool(newer),
                               "h3_resolution": size, "figure": f"{value:.2f}"})
            notes = (["Seen earlier than most of the photo"] if older else []) + (
                ["Seen later than most of the photo"] if newer else []) + (
                ["Parts of it were seen on other days"] if mixed[i] else []) + (
                ["Seen through haze: may look less green than it is"] if through_haze[i] else [])
            if notes:
                properties["note"] = "; ".join(notes)
            features += _with_figure(properties, outline, at if size == sizes[-1] and share >= READING_NEEDS else None)
    return drawn


def period_words(period: str, today: Optional[date] = None) -> str:
    """The ten days in words, "1-10 Nov"; with the year when it is not today's, or when no today is given."""
    starts, ends = wapor_service.dekad_days(period)
    year = "" if today is not None and ends.year == today.year else f" {ends.year}"
    return f"{starts.day}-{ends.day} {ends:%b}{year}"


def soil_band(percent: float) -> tuple[str, str]:
    """(the band's words, its colour) for a soil moisture reading."""
    index = max((i for i, (low, _) in enumerate(SOIL_BANDS) if percent >= low), default=0)
    low, colour = SOIL_BANDS[index]
    if index == 0:
        return f"Below {SOIL_BANDS[1][0]:g}%", colour
    if index == len(SOIL_BANDS) - 1:
        return f"{low:g}% and above", colour
    return f"{low:g}-{SOIL_BANDS[index + 1][0]:g}%", colour


def soil_hexagons(soil: Soil, bbox: Sequence[float], ground: Any = None) -> dict[str, Any]:
    """Soil moisture as hexagons inside the photo's frame: {"geojson", "sizes", "latitude"}. Each hexagon says the
    mean reading of the squares under it and the ten days it is for. With each comes a point carrying the same
    facts, which is where the map writes the reading (a hexagon cut by a tile's edge would otherwise be labelled
    twice); a hexagon with less than READING_NEEDS of itself inside the frame gets none."""
    rows, cols = np.nonzero(np.isfinite(soil.percent))
    drawn: dict[str, Any] = {"geojson": {"type": "FeatureCollection", "features": []}, "sizes": [], "latitude": (bbox[1] + bbox[3]) / 2}
    if rows.size == 0:
        return drawn
    under = _squares_at(soil_grid(soil), 1, rows, cols)
    values_of = soil.percent[rows, cols].astype(np.float64)
    words = period_words(soil.period)
    drawn["sizes"] = sizes = hexagon_sizes(rows.size * SOIL_SQUARE_M * SOIL_SQUARE_M, SOIL_SQUARE_M)
    features = drawn["geojson"]["features"]
    for size in sizes:
        cuts, place, squares, shared, held = _placed(bbox, size, under, ground)
        with np.errstate(all="ignore"):
            mean = np.bincount(place, weights=values_of[squares] * shared, minlength=len(cuts)) / held
        for i, (outline, share, at) in enumerate(cuts):
            if held[i] == 0:  # FAO's file holds no value under it
                continue
            value = round(float(mean[i]))  # whole, as it is written: a tenth kept here was rounded a second time by each reader
            properties: dict[str, Any] = {"moisture": value, "band": soil_band(value)[0], "period": words, "h3_resolution": size}
            if soil.first_estimate:
                properties["note"] = "FAO's first estimate"
            features.append({"type": "Feature", "properties": properties, "geometry": outline})
            if share >= READING_NEEDS:
                features.append({"type": "Feature", "properties": {**properties, "reading": f"{value:.0f}%"},
                                 "geometry": {"type": "Point", "coordinates": list(at)}})
    return drawn


# --- One field of the photo -----------------------------------------------------------------------------------

# Whole squares a field must hold before its NDVI is said. A square on the field's edge takes in the neighbour's crop,
# the path or the hedge, so only squares lying wholly inside the outline count; and Sentinel-2 places a square within
# a few metres, not to the metre, so one or two squares can sit half on the neighbour without our knowing. With four
# the middle value holds.
FIELD_SQUARES = 4
# And the day must have seen this much of the field. Until 2026-12-23 any four squares spoke for a field of any size: one of 120
# squares was 0.08 on a card (a corner seen in August) and 0.53 in its own year line (another corner, 22 December). Measured with
# real cloud edges over 27,957 fields at 5 places, the bar written first (typically 0.03 off, 90% within 0.06): with 60 to 70% of
# the squares seen 90% were within 0.080, with 70 to 80% within 0.057, with 90% or more within 0.013.
FIELD_MOST = 0.7
# A field without that many has a mixed figure: every square it touches, counted by the part of the field in it, so the
# figure holds some of the neighbours' land too and always says so. Measured 2026-12-23 with the outlines of 379 real
# plots drawn three times larger over squares joined to 30 m, where the truth is known, 12,953 tries at 14 boxes in 11
# districts, the bar written first (typically 0.03 off, 90% within 0.06). Plots of 100 to 150 m2 were typically 0.018 off,
# 90% within 0.054; of 300 to 500 m2 0.009 and 0.026. No plot was smaller than 100 m2, and with 60 to 70% of the figure
# on other land the bar was missed (90% within 0.064 to 0.071), so neither gets a figure.
MIXED_FROM_M2 = 100.0
UNDER_A_SQUARE = "too small for the satellite, which sees squares of {0} by {0} m."  # under MIXED_FROM_M2
MIXED_MOST_NEIGHBOURS = 0.6
MIXED_COVERS = 0.95  # of the field's own ground that one day's sharp squares must hold for a mixed figure


@dataclass(frozen=True)
class FieldSeen:
    """What the kept view holds for one field's outline."""

    whole: int  # 10 m squares lying wholly inside the field
    squares: int  # of those, the ones the view holds sharp from one day: what its figure is made of
    ndvi: Optional[float]  # the middle of those squares, or with fewer than FIELD_SQUARES of them the mixed figure
    day: Optional[date]  # the day most of the field's whole squares were seen
    older: bool  # that day is an older look than the photo's main one
    soil: Optional[float]  # soil moisture of its ground, from the 100 m squares it lies in (by_ground)
    period: Optional[str]  # the ten days that reading is for
    newer: bool = False  # that day is a newer look than the photo's main one
    neighbours: Optional[float] = None  # the share of other land in a mixed figure; None when the figure is the field's own
    too_small: bool = False  # too small, or so narrow that most of what the satellite sees there is other land
    asked: bool = True  # the view holds a picture of the plants to read the field from


def _prepared(outline: Any) -> Any:
    """A copy of an outline made ready for many questions. Never the outline itself: that changes it, and a photo's shape changed
    while another thread reads it ends the whole process (three days of one farm drawn at once, 2026-12-24)."""
    copy = shapely.from_wkb(shapely.to_wkb(outline))
    shapely.prepare(copy)
    return copy


def field_shares(outline: Any, grid: Grid) -> np.ndarray:
    """Of each square of the grid, the share that lies inside the outline (0 to 1)."""
    shares = np.zeros(grid.shape, dtype=np.float32)
    around = _squares_around(outline, grid)
    if around is not None:
        rows, cols, squares = around
        outline = _prepared(outline)
        part = shapely.contains(outline, squares).astype(np.float64)
        edge = (part == 0) & shapely.intersects(outline, squares)  # only these need cutting: few, of a whole photo
        part[edge] = shapely.area(shapely.intersection(squares[edge], outline)) / shapely.area(squares[edge])
        shares[rows, cols] = part
    return shares


def _squares_around(outline: Any, grid: Grid) -> Optional[tuple[slice, slice, np.ndarray]]:
    """The grid's squares round an outline given in the grid's own coordinates, as (rows, columns, their shapes)."""
    a, _, c, _, e, f = grid.transform  # a square is a wide and -e tall; (c, f) is the grid's top-left corner
    minx, miny, maxx, maxy = outline.bounds
    left, right = max(0, int((minx - c) // a)), min(grid.shape[1], int((maxx - c) // a) + 1)
    top, bottom = max(0, int((f - maxy) // -e)), min(grid.shape[0], int((f - miny) // -e) + 1)
    if left >= right or top >= bottom:
        return None
    cols, rows = np.meshgrid(np.arange(left, right), np.arange(top, bottom))
    return (slice(top, bottom), slice(left, right),
            shapely.box(c + cols * a, f + (rows + 1) * e, c + (cols + 1) * a, f + rows * e))


def by_ground(values: np.ndarray, grid: Grid, outline: Any) -> Optional[float]:
    """The figure of a small piece of land, a field or a registered parcel, on a map whose squares may be wider than it is (the soil's
    moisture, the slope): every square it touches, counted by the part of the land in it; None where the map holds nothing under it. The
    one way for its card on a farm and for its own map: the soil was the one square under its middle on the one and the middle of all of
    them on the other, 2 points apart, and the slope 3 (28 parcels at Murambi, 2027-01-02). `outline`: in the grid's own coordinates."""
    part = field_shares(make_valid(outline), grid)
    known = np.isfinite(values) & (part > 0)
    return float((values[known] * part[known]).sum() / part[known].sum()) if known.any() else None


def whole_squares(outline: Any, grid: Grid) -> np.ndarray:
    """The grid's squares that lie wholly inside an outline given in the grid's own coordinates: exact geometry on the
    squares around the outline, not a rule of thumb (a square's middle well inside the line misses squares that lie
    wholly inside along a straight edge: 35 of 69 Cyampirita plots lost squares that way, measured 2026-11-23)."""
    inside = np.zeros(grid.shape, dtype=bool)
    around = _squares_around(outline, grid)
    if around is not None:
        rows, cols, squares = around
        outline = _prepared(outline)
        inside[rows, cols] = shapely.contains(outline, squares)
    return inside


@dataclass(frozen=True)
class Counts:
    """How much each square of a grid counts in the figure of a small piece of land: a field of a photo, a registered parcel."""

    by: np.ndarray  # on the grid: 1 on the squares wholly inside it; or, with too few of those, the part of each square that lies in it
    neighbours: Optional[float] = None  # the share of other land in the figure; None when it is the land's own

    def figure(self, values: np.ndarray) -> float:
        """The land's figure from a value for each square, nan where there is none: the middle of its own squares, or the average by the
        ground that lies in it."""
        there = np.isfinite(values) & (self.by > 0)
        return float(np.median(values[there]) if self.neighbours is None else (values[there] * self.by[there]).sum() / self.by[there].sum())

    def part(self, there: np.ndarray) -> float:
        """How much of what counts lies in these squares, 0 to 1."""
        return float(self.by[there].sum() / self.by.sum())


def counts(outline: Any, grid: Grid, of: Optional[np.ndarray] = None) -> Optional[Counts]:
    """What the figure of a small piece of land is made of, its outline given in the grid's own coordinates: the squares that lie wholly
    inside it, or with fewer than FIELD_SQUARES of those every square it touches. None when it is too small for either, or so narrow that
    most of what the satellite sees there is other land. `of`: no other squares than these (open water is no land)."""
    shares = field_shares(outline, grid)
    if of is not None:
        shares = np.where(of, shares, 0)
    whole = shares == 1
    if whole.sum() >= FIELD_SQUARES:
        return Counts(whole.astype(np.float32))
    part = shares[shares > 0]
    if part.sum() * abs(grid.transform[0] * grid.transform[4]) < MIXED_FROM_M2 or (other := _other_land(part)) > MIXED_MOST_NEIGHBOURS:
        return None
    return Counts(shares, other)


def _enough_seen(squares: Any, whole: int) -> Any:
    """Whether a day that saw `squares` of a field's `whole` squares sharply gives the field a figure of its own."""
    return (squares >= FIELD_SQUARES) & (squares >= FIELD_MOST * whole)


def _other_land(part: np.ndarray) -> float:
    """The share of a mixed figure that is other land's: `part` is how much of each square it is made of lies in the field."""
    return float(1 - (part * part).sum() / part.sum())


def _mixed(outline: Any, plants: Plants) -> Optional[tuple[int, float, float]]:
    """(day, NDVI, share of other land in it) for a field with too few whole squares, from every square it touches,
    each counted by the part of the field in it; None when no one day saw nearly all of the field sharply."""
    shares = field_shares(outline, plants.grid)
    sharp = (shares > 0) & (plants.seen > 0) & ~plants.hazy & np.isfinite(plants.ndvi)
    if not sharp.any():
        return None
    days = np.unique(plants.seen[sharp])
    main = int(max(days, key=lambda day: float(shares[sharp & (plants.seen == day)].sum())))
    part = shares[sharp & (plants.seen == main)]
    square_m2 = abs(plants.grid.transform[0] * plants.grid.transform[4])
    if part.sum() * square_m2 < MIXED_COVERS * outline.area:
        return None
    ndvi = float((plants.ndvi[sharp & (plants.seen == main)] * part).sum() / part.sum())
    return main, ndvi, _other_land(part)


def field_through(outline: dict[str, Any], grid: Grid, stack: np.ndarray, to_grid: Callable[..., Any]) -> np.ndarray:
    """One field's NDVI on each of many days, by the rules of its own figure (field_seen): stack is [day, row, column],
    nan where that day saw nothing sharply; nan for a day that gives the field no figure."""
    on_grid = shapely_transform(to_grid, make_valid(shape(outline)))
    by = counts(on_grid, grid)
    if by is None:
        return np.full(stack.shape[0], np.nan)
    used = by.by > 0
    values, part = stack[:, used], by.by[used]
    there = np.isfinite(values)
    with np.errstate(all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # a day that saw none of it
        if by.neighbours is None:
            return np.where(_enough_seen(there.sum(axis=1), part.size), np.nanmedian(values, axis=1), np.nan)
        held = (there * part).sum(axis=1)
        square_m2 = abs(grid.transform[0] * grid.transform[4])
        return np.where(held * square_m2 >= MIXED_COVERS * on_grid.area, np.nansum(values * part, axis=1) / held, np.nan)


def field_seen(seen: View, geometry: dict[str, Any], to_grid: Optional[Callable[..., Any]] = None,
               newest: Optional[tuple[date, float]] = None) -> Optional[FieldSeen]:
    """The view's values for one field (a GeoJSON outline in latitude and longitude), or None when the outline
    cannot be read or the view holds nothing for it. No satellite is read: the squares come from the kept view.
    to_grid: longitude and latitude to the plants grid's coordinates, when the caller has it (of_fields, for
    hundreds of plots). newest: the field's newest day and figure in its kept year (satellite_season), which stands unless
    the view has a newer one: the view keeps only each square's newest look, so a day that saw all of a field can be left with
    half of it there."""
    try:
        outline = make_valid(shape(geometry))
    except Exception:  # noqa: BLE001 - a broken outline has no satellite figure; the field is still shown
        logger.warning("satellite view: a field's outline could not be read", exc_info=True)
        return None
    if outline.is_empty:
        return None
    in_all, squares, ndvi, day, older, newer = 0, 0, None, None, False, False
    neighbours, too_small = None, False
    plants = seen.plants
    if plants is not None:
        to_grid = to_grid or Transformer.from_crs("EPSG:4326", plants.grid.crs, always_xy=True).transform
        on_grid = shapely_transform(to_grid, outline)
        inside = whole_squares(on_grid, plants.grid)
        in_all = int(inside.sum())
        too_small = on_grid.area < MIXED_FROM_M2
        main = 0
        sharp = inside & (plants.seen > 0) & ~plants.hazy & np.isfinite(plants.ndvi)
        if sharp.any():
            days, counts = np.unique(plants.seen[sharp], return_counts=True)
            main = int(days[int(np.argmax(counts))])
            on_day = sharp & (plants.seen == main)
            squares = int(on_day.sum())
            if _enough_seen(squares, in_all):
                ndvi = float(np.median(plants.ndvi[on_day]))
        if ndvi is None and in_all < FIELD_SQUARES and not too_small:
            mixed = _mixed(on_grid, plants)
            too_small = mixed is not None and mixed[2] > MIXED_MOST_NEIGHBOURS
            if mixed is not None and not too_small:
                main, ndvi, neighbours = mixed
        if newest is not None and (ndvi is None or newest[0].toordinal() >= main):
            main, ndvi, too_small, neighbours = newest[0].toordinal(), newest[1], False, None
            if in_all < FIELD_SQUARES:
                shares = field_shares(on_grid, plants.grid)
                neighbours = _other_land(shares[shares > 0])
        if main:
            day = date.fromordinal(main)
            older = main <= plants.main_day.toordinal() - OLDER_AFTER_DAYS
            newer = main >= plants.main_day.toordinal() + OLDER_AFTER_DAYS
    soil, period = None, None
    if seen.soil is not None and (soil := by_ground(seen.soil.percent, soil_grid(seen.soil), outline)) is not None:
        period = seen.soil.period
    if plants is None and soil is None:
        return None
    return FieldSeen(whole=in_all, squares=squares, ndvi=ndvi, day=day, older=older, soil=soil, period=period,
                     newer=newer, neighbours=neighbours, too_small=too_small, asked=plants is not None)


class FieldWords(NamedTuple):
    """What the satellite says of one field, each part None when it says nothing of that."""

    ndvi: Optional[str]  # how green it is, the day of it and its own figure: "green plants on 19 Nov (satellite NDVI 0.52)"
    soil: Optional[str]  # the moisture of the 100 m square under its middle: "74% for 1-10 Dec"
    # the first of them in the two parts a card has room for, "NDVI 0.52, green plants" over "19 Nov"; without a figure
    # `note` says why there is none
    value: Optional[str] = None
    note: Optional[str] = None
    mixed: bool = False  # the figure holds some of the neighbours' land too, and says so
    figure: Optional[str] = None  # the NDVI alone, "0.52", and the soil's, "74%": what a map writes on the field
    soil_figure: Optional[str] = None
    # what each map of the land writes on it, by the map's kind (land_maps.words_of_fields)
    on_map: Mapping[str, str] = MappingProxyType({})
    day: Optional[date] = None  # of the NDVI: its own newest clear day, which clouds can make older than the photo's
    # the figure as the plants map writes it: with its day where that is not the map's (FieldSeen.older, newer)
    labelled: Optional[str] = None
    # how far along each map's strip its own figure lies, 0 to 1, by the map's kind: where the small drawing of it stands
    drawn: Mapping[str, float] = MappingProxyType({})


# Said wherever a field's soil moisture is: the square is far larger than most fields.
SOIL_AROUND = f"The {SOIL_SQUARE_M} m around it, seen by satellite (FAO estimate)"
MIXED_SAID = "mixed with its neighbours"
TOO_SMALL = f"Too small or narrow for the satellite, which sees squares of {SQUARE_M} m"
NOT_ALL_SEEN = "The satellite had no clear look at the whole field on one day"


def field_words(field: FieldSeen, today: date) -> FieldWords:
    """A field's figures as every surface says them. A figure that holds some of the neighbours' land says so wherever it
    is said, and a field without one says why: nothing at all left a reader guessing (Roger, 2026-12-23)."""
    ndvi, value, note, labelled, mixed = None, None, None, None, field.neighbours is not None
    cls = ndvi_classes.ndvi_class(field.ndvi)
    if field.ndvi is not None and cls is not None and field.day is not None:
        plants, day = ndvi_classes.ground_label(cls).lower(), day_words(field.day, today)
        apart = ", seen earlier than most of the photo" if field.older else ", seen later than most of the photo" if field.newer else ""
        neighbours = f", {MIXED_SAID}" if mixed else ""
        ndvi = f"{plants} on {day} (satellite NDVI {field.ndvi:.2f}{neighbours}){apart}"
        value, note = f"NDVI {field.ndvi:.2f}, {plants}", f"{day}{neighbours}{apart}"
        labelled = f"{field.ndvi:.2f} ({day})" if apart else f"{field.ndvi:.2f}"
    elif field.asked:
        note = TOO_SMALL if field.too_small else NOT_ALL_SEEN
    soil = (f"{field.soil:.0f}% for {period_words(field.period, today)}"
            if field.soil is not None and field.period is not None else None)
    return FieldWords(ndvi, soil, value, note, mixed, f"{field.ndvi:.2f}" if value and field.ndvi is not None else None,
                      f"{field.soil:.0f}%" if soil and field.soil is not None else None, day=field.day if value else None, labelled=labelled)


_fields_said: dict[tuple[float, ...], tuple[float, dict[tuple[str, Optional[tuple[date, float]]], Optional[FieldWords]]]] = {}


def of_fields(bbox: Sequence[float], outlines: dict[str, dict[str, Any]],
              newest: Mapping[str, tuple[date, float]] = MappingProxyType({})) -> dict[str, FieldWords]:
    """key -> what is said of each field outline of the photo at bbox, from the view already kept.
    {} when no fresh view is kept: nothing is read from a satellite here, and nothing waits. What was said of an
    outline is remembered for as long as the same view is held (445 plots took 0.56 s in the local container,
    2026-11-23, and a photo's cards ask on every open); keys must name the outline (field_health.key_of). newest: each
    field's newest figure in its kept year; every surface gives it through land_maps.words_of_fields."""
    key = _key(bbox)
    seen, stamp = _ready(key)
    if seen is None:
        return {}
    with _views_lock:
        remembered = _fields_said.get(key)
        if remembered is None or remembered[0] != stamp:
            remembered = (stamp, {})
            _fields_said[key] = remembered
            for gone in [k for k in _fields_said if k not in _views and k != key]:
                del _fields_said[gone]
    said = remembered[1]
    to_grid = (Transformer.from_crs("EPSG:4326", seen.plants.grid.crs, always_xy=True).transform
               if seen.plants is not None else None)
    out: dict[str, FieldWords] = {}
    for name, geometry in outlines.items():
        asked = (name, newest.get(name))
        if asked not in said:
            try:
                field = field_seen(seen, geometry, to_grid, newest.get(name))
                said[asked] = field_words(field, seen.today) if field is not None else None
            except Exception:  # noqa: BLE001 - one outline that cannot be worked out loses its own words, not every field's
                logger.warning("satellite view: a field's figure could not be worked out", exc_info=True)
                said[asked] = None
        words_of = said[asked]
        if words_of is not None:
            out[name] = words_of
    return out


# --- What the two show, in plain facts ----------------------------------------------------------------------


def _percent(share: float) -> str:
    """A share in whole percents; one that would round to nothing or to everything says that it is neither."""
    said = f"{share:.0%}"
    return "under 1%" if said == "0%" and share > 0 else "over 99%" if said == "100%" and share < 1 else said


def _sentence(text: str) -> str:
    return text[0].upper() + text[1:]


def _list(parts: Sequence[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def middle_ndvi(plants: Plants) -> float:
    """The NDVI of a typical place of the photo: the median of the land with a clear look. The sentences and the map's
    key say this one number. It was said as "the middle square", which a reader looks for in the middle of the photo."""
    return middle_of(np.where(plants.seen > 0, plants.ndvi, np.nan), plants.land)


def soil_spread(soil: Soil) -> tuple[float, float, float]:
    """(middle, lowest, highest) soil moisture across the photo's land, in percent."""
    known = np.isfinite(soil.percent)
    if soil.land is not None:  # a square the photo only touches says nothing of it
        known &= soil.land >= min(SOIL_TOUCHES, float(soil.land[known].max()))
    values = soil.percent[known]
    return middle_of(soil.percent, soil.land), float(values.min()), float(values.max())


def soil_spread_said(low: float, high: float) -> str:
    return f"from {low:.0f}% to {high:.0f}% across the photo" if round(low) != round(high) else "the same across the photo"


def soil_year_place(soil: Soil) -> Optional[str]:
    """Where the reading at the photo's centre sits in its own last year: "low", "middle" or "high" (thirds of the
    year's range); None when the year is not known."""
    if soil.centre is None or soil.year_low is None or soil.year_high is None or soil.year_high <= soil.year_low:
        return None
    place = (soil.centre - soil.year_low) / (soil.year_high - soil.year_low)
    return "low" if place < 1 / 3 else ("high" if place > 2 / 3 else "middle")


SOIL_TOUCHES = 0.1  # of a 100 m square that must be the photo's land for its reading to be in the photo's range
YEAR_PLACE_WORDS = {"low": "close to its driest of the past year",
                    "middle": "about halfway between its driest and its wettest of the past year",
                    "high": "close to its wettest of the past year"}


# What the shares are of: the second when clouds hid a part of the photo from every pass.
THIS_LAND, LAND_SEEN = "this land", "the land the satellite saw"


def _land_said(land: str, green: float, thin: float, bare: float) -> tuple[str, str]:
    """The land by how green it is: (one or two sentences to read, every share in one sentence)."""
    if green >= 0.995:
        every = f"All of {land} is green with crops or other plants."
        return every, every
    rest = " or ".join([*(["the plants are thin"] if thin else []), *(["the soil is bare"] if bare else [])])
    read = (f"{_percent(green)} of {land} is green with crops or other plants. On the rest {rest}." if green
            else f"None of {land} is green with crops or other plants: {rest}.")
    (first, is_what), *others = [(_percent(share), what) for share, what in (
        (green, "is green with crops or other plants"), (thin, "has thin plants"), (bare, "is bare soil")) if share]
    every = _list([f"{first} of {land} {is_what}", *(f"{share} {what}" for share, what in others)]) + "."
    return _sentence(read), _sentence(every)


def plants_facts(plants: Plants, today: date) -> dict[str, Any]:
    """The plants picture in numbers and sentences: {"sentences", "parts", "care", "direction", "median", "classes",
    "land", "green", "thin", "bare", "seen_said", "days"}. "land" is what the shares are of, "seen_said" the day it was seen
    ("19 Nov") or, over several days, each day's share, largest first ("66% on 19 Nov"). "parts" names each sentence
    ("covered", "seen", "older", "newer", "haze", "green", "change", "number"; only those said), so a surface with little
    room can say some of them in the same words. They are words anyone can read; "number" is the one that holds the index
    (NDVI). "care" is the sentences among them a reader must not miss even in a short answer: ground no pass saw, a look
    weeks older or newer than the main one, haze.
    "short" is every share of the land and "number" as one line, in the same numbers."""
    known = plants.seen > 0
    shares_by_day = ((date.fromordinal(int(day)), plants.share(plants.seen == day)) for day in np.unique(plants.seen[known]))
    by_day = sorted((pair for pair in shares_by_day if pair[1] > 0), key=lambda pair: pair[1], reverse=True)
    parts: dict[str, str] = {}
    land = THIS_LAND if plants.covered >= 0.999 else LAND_SEEN
    if land == THIS_LAND:
        parts["covered"] = "The satellite (Sentinel-2) saw all of this photo clearly."
    else:
        parts["covered"] = (f"The satellite (Sentinel-2) saw {_percent(plants.covered)} of this photo clearly, and did not see "
                            f"the rest in the last {LOOKBACKS[-1]} days.")
    if len(by_day) == 1:
        shown = [day_words(by_day[0][0], today)]
        parts["seen"] = f"Seen on {shown[0]}."
    else:
        shown = [f"{_percent(share)} on {day_words(day, today)}" for day, share in by_day[:4]]
        parts["seen"] = f"Seen: {_list(shown)}" + ("; the rest earlier." if len(by_day) > 4 else ".")
    main = plants.main_day
    old = plants.share(known & (plants.seen <= main.toordinal() - OLDER_AFTER_DAYS))
    if old >= 0.05:
        parts["older"] = _sentence(f"{_percent(old)} of the photo was last seen earlier and is drawn in grey: clouds hid it on "
                                   f"{day_words(main, today)}. Do not compare it with the rest.")
    # The main look can itself be the older one: at 5 of 11 other farming places (2026-11-23) a newer look, two weeks
    # or more after the main one, covered 6% to 40% of the box. It is drawn in grey like an older one, and the
    # words say why.
    later = plants.seen >= main.toordinal() + OLDER_AFTER_DAYS
    if plants.share(later) >= 0.05:
        newest = date.fromordinal(int(plants.seen[later].max()))
        parts["newer"] = _sentence(f"{_percent(plants.share(later))} of the photo was seen later (up to {day_words(newest, today)}) "
                                   f"and is drawn in grey: the newest pass saw only this part. Do not compare it with the rest, seen "
                                   f"{day_words(main, today)}.")
    haze_share = plants.share(plants.hazy)
    if haze_share >= 0.01:
        parts["haze"] = _sentence(f"{_percent(haze_share)} of the photo was seen only through haze and may look less green than it is.")
    classes = []
    for i, cls in enumerate(ndvi_classes.NDVI_CLASSES):
        upper = ndvi_classes.NDVI_CLASSES[i + 1].min_ndvi if i + 1 < len(ndvi_classes.NDVI_CLASSES) else np.inf
        with np.errstate(invalid="ignore"):
            share = plants.share(known & (plants.ndvi >= cls.min_ndvi) & (plants.ndvi < upper)) / plants.covered
        classes.append({"key": cls.key, "label": ndvi_classes.ground_label(cls), "share": share})
    share_of = {c["key"]: c["share"] for c in classes}
    green = share_of["moderate"] + share_of["dense"]
    parts["green"], every_share = _land_said(land, green, share_of["sparse"], share_of["bare"])
    median = middle_ndvi(plants)
    number = f"Greenness (NDVI) is {median:.2f} on a typical square"
    direction = None
    if plants.change is not None:
        moved = plants.change.median
        way, sure = ndvi_classes.step(moved)
        went = ("steady", "rose", "fell")[way]
        direction = went if sure else None  # thin haze can have made the step by itself: nothing is told of pests or harvests from it
        now, before = day_words(plants.change.now, today), day_words(plants.change.before, today)
        than = {"steady": "about as green as", "rose": "greener than", "fell": "less green than"}[went]
        parts["change"] = f"The land seen on {now} is {'' if direction else 'perhaps '}{than} on {before}."
        how = {"steady": f"stayed about the same ({moved:+.2f})", "rose": f"rose by {moved:.2f}",
               "fell": f"fell by {abs(moved):.2f}"}[went]
        number += f"; it {how} since {before}{'' if direction else f', {ndvi_classes.HAZE_ALONE}'}"
    parts["number"] = number + "."
    care = [parts[name] for name in ("older", "newer", "haze") if name in parts]
    if land == LAND_SEEN:
        care.insert(0, parts["covered"])
    return {"sentences": list(parts.values()), "parts": parts, "short": f"{every_share} {parts['number']}", "care": care,
            "direction": direction, "median": round(median, 2),
            "classes": classes, "land": land, "green": green, "thin": share_of["sparse"], "bare": share_of["bare"],
            "seen_said": shown,
            "days": [{"day": day.isoformat(), "share": round(share, 3)} for day, share in by_day]}


def soil_facts(soil: Soil, today: date) -> dict[str, Any]:
    """The soil moisture reading in numbers and sentences: {"sentences", "parts", "care", "position", "median", "low",
    "high"}. "parts" names each sentence ("reading", "year", "range", "first", "limits"; only those said): "year" says how
    wet the soil is for this place in words, "range" gives the figures behind that. "care" is "first" and "limits" in one
    short sentence, for an answer with little room, and "short" is "reading" and "year" as one line, in the same numbers."""
    median, low, high = soil_spread(soil)
    words = period_words(soil.period, today)
    spread = soil_spread_said(low, high)
    parts = {"reading": f"Soil moisture for {words} is {median:.0f}%, {spread} (a satellite estimate by the FAO, in squares of "
                        f"{SOIL_SQUARE_M} m)."}
    position = soil_year_place(soil)
    short = f"{median:.0f}% for {words}, {spread}"
    if position is not None:
        where = YEAR_PLACE_WORDS[position]
        short += f"; {where}"
        parts["year"] = f"The soil is {where}."
        parts["range"] = (f"The middle of the photo reads {soil.centre:.0f}%; over the year before it ran from "
                          f"{soil.year_low:.0f}% to {soil.year_high:.0f}%.")
    if soil.first_estimate:
        parts["first"] = "This is a first estimate: the FAO replaces it with a steadier one about two months later."
    parts["limits"] = ("Read it as how wet the season is, not as an exact figure for one field: it follows Rwanda's wet and dry "
                       "seasons, but was not confirmed against the rain of each week.")  # tested 2026-11-23
    care = ("Soil moisture is a first estimate: read it as how wet the season is, not as an exact figure."
            if soil.first_estimate else "Read soil moisture as how wet the season is, not as an exact figure.")
    return {"sentences": list(parts.values()), "parts": parts, "short": short + ".", "care": care, "position": position,
            # whole percents, as the sentences and the map say them: kept to a tenth, 86.53 was 87% on the map and 86% on a card
            "median": round(median), "low": round(low), "high": round(high)}


_TOGETHER = {
    ("rose", "high"): f"The plants are filling in and the soil is {YEAR_PLACE_WORDS['high']}: the rains are carrying the crop.",
    ("rose", "middle"): f"The plants are filling in and the soil is {YEAR_PLACE_WORDS['middle']}.",
    ("rose", "low"): f"The plants are still filling in while the soil is {YEAR_PLACE_WORDS['low']}: look again after the "
                     "satellite's next clear pass.",
    ("fell", "low"): f"The plants are thinning and the soil is {YEAR_PLACE_WORDS['low']}, as in a dry spell or the dry "
                     "season. A harvest makes land less green too.",
    ("fell", "middle"): f"The plants are thinning though the soil is {YEAR_PLACE_WORDS['middle']}. A harvest, pests, disease "
                        "or too much water are worth checking on the ground.",
    ("fell", "high"): f"The plants are thinning though the soil is {YEAR_PLACE_WORDS['high']}. A harvest, pests, disease or "
                      "too much water are worth checking on the ground.",
    ("steady", "high"): f"The plants have held steady and the soil is {YEAR_PLACE_WORDS['high']}.",
    ("steady", "middle"): f"The plants have held steady and the soil is {YEAR_PLACE_WORDS['middle']}.",
    ("steady", "low"): f"The plants have held steady while the soil is {YEAR_PLACE_WORDS['low']}: look again after the "
                       "satellite's next clear pass.",
}


def words(seen: View) -> dict[str, Any]:
    """What the view shows, for cards and Sage alike: {"plants", "soil", "together", "missing"}.
    "together" is a sentence only when greenness has a direction and the soil has a place in its year."""
    plants = plants_facts(seen.plants, seen.today) if seen.plants is not None else None
    soil = soil_facts(seen.soil, seen.today) if seen.soil is not None else None
    together = None
    if plants and soil and plants["direction"] and soil["position"]:
        together = _TOGETHER[(plants["direction"], soil["position"])]
    missing = [why for why in (seen.plants_missing, seen.soil_missing) if why]
    return {"plants": plants, "soil": soil, "together": together, "missing": missing}

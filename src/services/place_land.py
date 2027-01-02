"""The land of a parcel, a village, a cell, a sector or a district, seen from the satellites: its plants and the water in their leaves on
a day or over a month, how much greener it became up to then, its soil moisture over ten days, and how steep it is.

Roger, 2026-12-24, on choosing the date of a farm's maps: "this has to work to all over the country to any type of farm that we ask
or cell or districts, depends on what the users ask ... system has to sense and know exactly what, where, how map size".

A farm's year (satellite_season) is a small box on one satellite tile. A place is an outline: it can lie on several tiles and on
both of the satellite's map zones (their seam, 30 degrees east, runs through the middle of Rwanda), and it can be ten thousand
times larger. Its size decides two things, and nobody has to choose them:

- how wide a square is (side_for): 10 m to 32 km2, 20 m to 128 km2, 40 m above. The 20 m ones are the archive's own averages of
  the 10 m picture: against averaging it ourselves the NDVI of a square differed by 0.0005 (middle) and 0.005 (95 of 100), and a
  read took half a second instead of two (2026-12-24). The 40 m ones are averaged here from those: the archive's own 40 m squares
  lie 20 m aside on half of its tiles, which left a district's figure right (0.0002) and its squares 0.03 off.
- what one picture is (DAYS_UP_TO_KM2): one day, or one month. In 13 months a cell was seen whole on 27 days, a sector on 19, two
  districts on 9 and 17. So a district's picture is the middle of the month's clear looks, square by square.

Every picture says how much of the place it saw (Picture.share), and two pictures are compared only over the ground both saw
(change): clouds sit on the hills, and a month without its hills is no change of the plants.

Open water is not land. The borders of the districts along Lake Kivu run far into it: 20% of the ground inside Karongi's is lake,
drawn as bare and counted as bare until its map was looked at (2026-12-24, by eye: a check by separate code had counted the same
border and agreed to four decimals). The water comes from the yearly land map that the app's other land figures use (worldcover).

A day counts by what was seen sharply, not by the satellite's own cloud map alone: over one village that map called 17 December
2026 clear, haze hid five sixths of it, and it read 0.48 where the clear day after read 0.62. So the haze is looked for (one more
band) when the days are found, and no picture is offered that the haze took. Which days saw a place is kept; the two bands of the
plants are read for the picture that is asked for.

Three measures of one place (Roger, 2026-12-24, on the drawings of all three: "we wanna see it everywhere"), all on the same squares of
the same land, so that one never counts ground another leaves out: read with the lake, a sector on its shore was 91% wet, and 88%
without. The leaves' water is read of the days the plants are read of, through the same clouds; soil moisture is FAO's own ten days,
in squares of 100 m, which no cloud hides.

Growth and slope came on 2027-01-02, when Roger saw that a parcel had three maps where a farm has five ("there's no messy for Users to
confuse Cards on different parcels"): growth is the plants of its newest picture less those of the nearest one two weeks to two months
before, over the ground both saw, as on a farm; slope is read from the same heights (land_slope), at the middle of each of its squares.

A registered parcel is counted as a field of a drone map is (satellite_view.counts): by the squares wholly inside it, or where it holds fewer
than four of those by every square it touches, each for the part that lies in it, and then its figure is said to be mixed with its
neighbours. Of 1,971 parcels round Murambi 33 in 100 have a figure of their own, 60 a mixed one, 7 none (2027-01-02). The water in
leaves is seen in squares of 20 m, so its figure is counted by those. Tested with the outlines of 1,671 of these parcels, where the truth is
known: typically 0.01 off or less, 90 of 100 within 0.03 (the bar written first: 0.03 and 0.06).

Which days those are is read from our own disk, where the night keeps what every pass over the country saw sharply (clear_days);
the archives are asked for the last days, and for a pass that is not kept yet. Without the kept ones the 13 months of a place
take a minute or more the first time, so a question reads the weeks it is about (for_question) and the rest is read behind it
(read_rest). A day is only called the nearest to the one asked for when every day around that one was
looked at.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import logging
import math
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from types import MappingProxyType
from typing import Any, Callable, Mapping, Optional, Sequence

import numpy as np
import rasterio
import rasterio.features
import shapely
import shapely.geometry
from cachetools import TTLCache
from dateutil.relativedelta import relativedelta
from pyproj import Transformer
from shapely.ops import transform as shapely_transform

from src import worldcover
from src.services import (
    background_jobs, clear_days, ground_area, kept_files, land_slope, raster_process, registered_parcels, satellite_season, sentinel_passes, wapor_service,
)
from src.services import satellite_view as sv
from src.services.sentinel_passes import GridParts

logger = logging.getLogger(__name__)

PLANTS, GROWTH, LEAF_WATER, SOIL, SLOPE = MEASURES = ("plants", "growth", "leaf_water", "soil_moisture", "slope")  # as land_maps.LandMap.key
_BANDS = {PLANTS: ("red", "nir"), LEAF_WATER: ("swir16", "nir08")}  # NDVI, and NDMI: the second band less the first, over both
GROUND = (SLOPE, SOIL)  # they wait for no clear day, and come from other archives than the plants
LEVELS = ("village", "cell", "sector", "district")  # of the country's units: a province is larger than a picture
SIDES = ((32.0, 10), (128.0, 20), (3_000.0, 40))  # (up to this many km2, the side of a square in metres)
DAYS_UP_TO_KM2 = 150.0  # above, a picture is a month
MONTH_LOOKS = 8  # the clearest days of a month that its middle is taken of
WORTH_READING = 0.05  # of the place a day must see for a month to use it
WHOLE_DAY = satellite_season.WHOLE_FROM  # of the place a day must see to be offered as a picture of it
WHOLE_MONTH = 0.7  # the same of a month's days together
BOTH_SAW = 0.5  # of the place two pictures must both have seen to be compared
AT_ONCE = 10  # files one raster worker reads side by side: nearly all of the time is waiting for the archive
SCENE_FROM = 0.002  # of the place: a scene that saw less is not kept
KEEP_DAYS = 45  # asked for again, it is written again
MONTHS = 13  # how far back a place's pictures go
AROUND_DAYS = 45  # each side of a day asked for: the nearest picture is looked for in these
LATE_DAYS = 2  # the archive gets a pass hours to a day after it was flown: the last days are asked for again
RECENT_DAYS = 14  # when the archive cannot be searched, days this new may be missing from what is kept: every picture says its day
HEXAGONS = 10_000  # about how many of the smallest a place is drawn in: what a phone still draws at once
DAYS_KIND, PICTURE_KIND, WATER_KIND, SLOPE_KIND = "place-passes", "place-picture", "place-water", "place-slope"  # each cleared after its own time
COVER_M = 10  # the squares of the land map
LEAF_M = 20  # the narrowest squares the satellite sees the water in leaves in: on narrower ones lie copies of them
KEEP_WATER_DAYS = 400  # a new land map comes once a year
TOO_LARGE = "This place is larger than a district: ask for one of its districts."


class NothingToShow(sv.NoPicture):
    """All was read, and there is no such picture: no fault of anybody, and asking again today would not change it."""


@dataclass(frozen=True)
class Place:
    name: str
    outline: Any  # its shape, in longitude and latitude
    grid: sv.Grid
    land: np.ndarray  # the squares whose middle lies in it and that are not open water; of a parcel, every one it touches
    km2: float  # of the ground inside its border, water too
    water: float = 0.0  # the part of that ground that is open water
    within: str = ""  # where it lies ("Ruganda, Karongi"): 286 names of cells are shared by several
    counts: Mapping[str, sv.Counts] = field(default_factory=dict)  # of a parcel: how much each square counts in each measure's figure
    cannot: Mapping[str, str] = field(default_factory=dict)  # the measures it can have no figure of, and why

    @property
    def full_name(self) -> str:
        return f"{self.name} in {self.within}" if self.within else self.name

    @property
    def in_words(self) -> str:
        """What a sentence calls it: a parcel's number is nobody else's and says by itself where the parcel lies."""
        return self.name if self.counts else self.full_name

    @property
    def side(self) -> int:
        return int(self.grid.transform[0])

    @property
    def by_month(self) -> bool:
        return self.km2 > DAYS_UP_TO_KM2

    @functools.cached_property
    def drawn(self) -> Any:
        """The ground its maps colour: a parcel on the shore without the water on it; of larger places the hexagons leave that out."""
        if not self.counts or not self.water:
            return self.outline
        rows, cols = np.nonzero(self.land)
        left, top = self.grid.transform[2], self.grid.transform[5]
        squares = shapely.union_all(shapely.box(left + cols * self.side, top - (rows + 1) * self.side, left + (cols + 1) * self.side, top - rows * self.side))
        back = Transformer.from_crs(self.grid.crs, "EPSG:4326", always_xy=True).transform
        return self.outline.intersection(shapely_transform(back, squares))

    def part(self, seen: np.ndarray) -> float:
        """How much of it these squares are (packed bits, over its land): of a parcel, of what its figure is made of."""
        by = self.counts.get(PLANTS)
        return by.part(self._there(seen)) if by else _bits(seen) / int(self.land.sum())

    def _there(self, seen: np.ndarray) -> np.ndarray:
        there = np.zeros(self.grid.shape, dtype=bool)
        there[self.land] = np.unpackbits(seen, count=int(self.land.sum())).astype(bool)
        return there

    def seen_whole(self, seen: np.ndarray) -> bool:
        """Whether a day that saw these squares is a picture of all of it."""
        if not self.counts:
            return self.part(seen) >= WHOLE_DAY
        there = self._there(seen)
        of_the_bands = [self.counts[one] for one in _BANDS if one in self.counts]
        return all(by.part(there) >= (WHOLE_DAY if by.neighbours is None else sv.MIXED_COVERS) for by in of_the_bands)

    def square_of(self, measure: str) -> int:
        """The side in metres of the squares this measure of it was seen in."""
        return {SOIL: sv.SOIL_SQUARE_M, SLOPE: land_slope.SQUARE_M, LEAF_WATER: max(self.side, LEAF_M)}.get(measure, self.side)

    @property
    def hexagon_side(self) -> float:
        """The square its hexagons are sized by, in metres: the satellite's own for a village, wider for a wider place."""
        return max(float(self.side), math.sqrt(self.km2 * 1e6 / HEXAGONS / sv.HEX_OVER_SQUARE))

    @property
    def key(self) -> str:
        """What everything kept of it goes by: its ground, not its name, which several places share. What is kept lies on the
        squares of its land, so another land map makes it another place."""
        return _key(self.outline, self.grid, np.packbits(self.land).tobytes())


Stretch = tuple[date, date]  # from its first day to its last, both in it


@dataclass(frozen=True)
class Days:
    """The passes over a place in the stretches that were `read`, and the squares each saw sharply (packed bits, over the place's
    land)."""

    read: tuple[Stretch, ...]  # oldest first, none touching another
    scenes: tuple[sentinel_passes.Pass, ...]
    seen: np.ndarray
    unread: tuple[date, ...]
    half: tuple[Stretch, ...] = ()  # only one of the two archives answered for these: used now, and asked for again

    def of(self, days: Sequence[date]) -> np.ndarray:
        """The squares of the land that one of these days saw."""
        rows = [i for i, scene in enumerate(self.scenes) if scene.day in days]
        return np.bitwise_or.reduce(self.seen[rows], axis=0) if rows else np.zeros(self.seen.shape[1:], dtype=np.uint8)

    def shares(self, place: Place) -> dict[date, float]:
        """How much of the place each day saw, oldest first."""
        return {day: place.part(self.of([day])) for day in sorted({scene.day for scene in self.scenes})}


@dataclass(frozen=True)
class Picture:
    """One measure of a place: of one day, of the middle of one month's clear looks, or of ten days for soil moisture."""

    days: tuple[date, ...]  # that are in it, oldest first; of soil moisture the first of its ten
    month: bool
    values: np.ndarray  # NDVI, NDMI or percent, on the place's grid; nan outside its land and where it was not seen
    share: float  # of the place's land that it shows
    first_estimate: bool = False  # of FAO, which it puts right later
    before: tuple[date, ...] = ()  # of growth: the days in the picture it is measured from
    counts: Optional[sv.Counts] = None  # of a parcel: how much each square counts in its figure; None: all of them alike
    figure: Optional[float] = None  # of a parcel's slope, soil and growth: as its farm's card counts it (sv.by_ground, satellite_season.between)

    @property
    def when(self) -> date:
        """The day it goes by: its own, or the first of its month."""
        return self.days[-1].replace(day=1) if self.month else self.days[-1]

    @property
    def middle(self) -> float:
        """The place's own figure."""
        return self.over(np.isfinite(self.values)) if self.figure is None else self.figure

    def over(self, there: np.ndarray) -> float:
        """Its figure over these of its squares alone."""
        return float(np.median(self.values[there])) if self.counts is None else self.counts.figure(np.where(there, self.values, np.nan))

    def part_where(self, test: Callable[[np.ndarray], np.ndarray]) -> float:
        """How much of the land it shows reads so, 0 to 1."""
        seen = np.isfinite(self.values)
        so = np.zeros(seen.shape, dtype=bool)
        so[seen] = test(self.values[seen])
        return float(so.sum() / seen.sum()) if self.counts is None else self.counts.part(so) / self.counts.part(seen)


def _key(outline: Any, grid: sv.Grid, more: bytes) -> str:
    return hashlib.sha256(shapely.to_wkb(shapely.normalize(outline)) + repr(grid).encode() + more).hexdigest()[:24]


def _bits(packed: np.ndarray) -> int:
    return int(np.bitwise_count(packed).sum())


def side_for(km2: float) -> int:
    """Raises satellite_view.NoPicture for a place no picture is made of."""
    side = next((side for up_to, side in SIDES if km2 <= up_to), None)
    if side is None:
        raise NothingToShow(TOO_LARGE)
    return side


NO_LEAF_WATER = f"The satellite sees the water in leaves in squares of {LEAF_M} by {LEAF_M} m, and most of the ground in those here is the neighbours'."


def _leaves_of(ground: Any, grid: sv.Grid, land: np.ndarray, shares: np.ndarray) -> Optional[sv.Counts]:
    """How the squares count in the figure of a parcel's leaf water, which is seen in squares of LEAF_M: counted by those (sv.counts), and
    written on the narrower ones their copies lie on."""
    side, left, top = grid.transform[0], grid.transform[2], grid.transform[5]
    west, north = math.floor(left / LEAF_M) * LEAF_M, math.ceil(top / LEAF_M) * LEAF_M
    down, across = np.indices(grid.shape)
    rows, cols = ((north - top + (down + 0.5) * side) // LEAF_M).astype(int), ((left - west + (across + 0.5) * side) // LEAF_M).astype(int)
    wide = sv.Grid(grid.crs, (float(LEAF_M), 0.0, float(west), 0.0, float(-LEAF_M), float(north)), (int(rows.max()) + 1, int(cols.max()) + 1))
    dry = np.ones(wide.shape, dtype=bool)
    wet = (shares > 0) & ~land
    dry[rows[wet], cols[wet]] = False
    by = sv.counts(ground, wide, dry)
    if by is None:
        return None
    # its own squares count whole; of the others each copy counts for the ground of the parcel in it
    own = by.by[rows, cols]
    return sv.Counts(np.where(land, own, 0).astype(np.float32) if by.neighbours is None else np.where(land & (own > 0), shares, 0).astype(np.float32), by.neighbours)


def _of_a_parcel(name: str, ground: Any, grid: sv.Grid, land: np.ndarray, shares: np.ndarray) -> tuple[dict[str, sv.Counts], dict[str, str]]:
    """(how much each of these squares of a parcel counts in the figure of each measure, the measures it can have none of and why).
    Raises NothingToShow where it can have none at all."""
    by = sv.counts(ground, grid, land)
    if by is None:
        side = f"{int(grid.transform[0])} by {int(grid.transform[0])} m"
        if ground.area < sv.MIXED_FROM_M2:
            raise NothingToShow(f"{name} is {sv.UNDER_A_SQUARE.format(int(grid.transform[0]))}")
        if shares[land].sum() * grid.transform[0] ** 2 < sv.MIXED_FROM_M2:
            raise NothingToShow(f"{name} lies on the water: too little of it is land for a figure.")
        raise NothingToShow(f"{name} is too narrow for the satellite: most of what its squares of {side} see here is the neighbours' land.")
    leaves = _leaves_of(ground, grid, land, shares)
    return ({one: by for one in MEASURES if one != LEAF_WATER} | ({LEAF_WATER: leaves} if leaves else {}), {} if leaves else {LEAF_WATER: NO_LEAF_WATER})


def place(name: str, outline: Any, within: str = "", *, parcel: bool = False) -> Place:
    """A place by its outline in longitude and latitude. The first time, where it is water is read from the archive of the land map.
    `parcel`: land so small that the squares on its edge tell of its neighbours too, counted as a field is (satellite_view.counts).
    Raises satellite_view.NoPicture when it is too large or too small for a picture, or its water is not known."""
    outline = shapely.make_valid(outline)
    if land := ground_area.pieces(outline):  # a border that runs out and back along itself leaves a line beside the land
        outline = ground_area.together(land)
    middle = outline.representative_point()
    zone = f"EPSG:{(32600 if middle.y >= 0 else 32700) + int((middle.x + 180) // 6) + 1}"
    ground = shapely_transform(Transformer.from_crs("EPSG:4326", zone, always_xy=True).transform, outline)
    km2 = ground.area / 1e6
    side = side_for(km2)
    # whole multiples of the side: where the satellite's own 10 m and 20 m squares lie
    west, south, east, north = ground.bounds
    left, top = math.floor(west / side) * side, math.ceil(north / side) * side
    shape = (math.ceil((top - south) / side), math.ceil((east - left) / side))
    grid = sv.Grid(zone, (float(side), 0.0, float(left), 0.0, float(-side), float(top)), shape)
    shares = sv.field_shares(ground, grid) if parcel else None
    if shares is not None:
        inside = shares > 0
        _of_a_parcel(name, ground, grid, inside, shares)  # one that is too small is told so before anything is read
    else:
        inside = rasterio.features.geometry_mask([ground], shape, rasterio.Affine(*grid.transform), invert=True)
    if not inside.any():
        raise NothingToShow("This place is smaller than one square of the satellite.")
    dry = inside & ~open_water(outline, grid)
    if not dry.any():
        raise NothingToShow("This place is open water: there are no plants to measure.")
    counts, cannot = ({}, {}) if shares is None else _of_a_parcel(name, ground, grid, dry, shares)
    return Place(name, outline, grid, dry, km2, 1 - float(dry.sum() / inside.sum()), within, counts, cannot)


def called(unit: dict[str, Any]) -> str:
    """A unit of the country by name: "Kivumu cell", "Parcel 3/01/11/04/1554"."""
    return registered_parcels.named(unit["admin_name"]) if unit["admin_level"] == "parcel" else f"{unit['admin_name']} {unit['admin_level']}"


def of_unit(unit: dict[str, Any]) -> Place:
    """The place of a unit of the country (admin_boundaries.resolve_admin_geometry), with where it lies, the nearest first."""
    lies = ", ".join(unit["within"][level] for level in ("village", "cell", "sector", "district") if unit["within"].get(level))
    return place(called(unit), shapely.geometry.shape(unit["geometry"]), lies, parcel=unit["admin_level"] == "parcel")


def open_water(outline: Any, grid: sv.Grid) -> np.ndarray:
    """The squares of the grid that are open water. Raises satellite_view.NoPicture when that cannot be read: a lake is never
    counted as bare land without a word."""
    year = worldcover.newest_year()
    name = _key(outline, grid, str(year).encode())
    kept = kept_files.read(WATER_KIND, name)
    if kept is not None:
        return np.unpackbits(kept[1]["water"], count=math.prod(grid.shape)).astype(bool).reshape(grid.shape)
    how, got = sv.in_worker(_water, worldcover.get_rwanda_tile_urls(year), (grid.crs, grid.transform, grid.shape), worldcover.WATER_CLASS,
                                  sv.READ_ENV)
    if how == "error":
        logger.warning("place land: the land map could not be read: %s", got)
        raise sv.NoPicture("Where the lakes are could not be read just now, and without that they would count as bare land. Please ask again.")
    kept_files.keep(WATER_KIND, name, {}, KEEP_WATER_DAYS, water=got)
    return np.unpackbits(got, count=math.prod(grid.shape)).astype(bool).reshape(grid.shape)


# --- In a raster worker -------------------------------------------------------------------------------------------

def _cover(href: str, grid: GridParts, finer: int) -> np.ndarray:
    with rasterio.open(href) as src:
        return sentinel_passes.laid(src, grid, finer)


def _water(hrefs: Sequence[str], grid: GridParts, water: int, env: dict[str, str]) -> tuple[str, Any]:
    """("water", the squares of the grid that are at least half open water, packed) or ("error", why). The land map comes in one file
    for each of the satellite's zones: where two hold a square, the first says what it is."""
    try:
        finer = int(grid[1][0]) // COVER_M
        cover = np.zeros(1, dtype=np.uint8)
        for laid in sv.in_threads([lambda href=href: _cover(href, grid, finer) for href in hrefs], env, len(hrefs)):
            cover = np.where(cover > 0, cover, laid)
        return "water", np.packbits(sentinel_passes.folded(cover == water, finer).mean(axis=(1, 3)) >= 0.5)
    except Exception as why:  # noqa: BLE001 - a worker returns what happened; the caller logs it
        return "error", f"{type(why).__name__}: {why}"


def _saw(one: sentinel_passes.Pass, kept: Optional[str], enough: float, grid: GridParts, land: np.ndarray) -> tuple[str, Any]:
    """("seen", which squares of the land the pass saw sharply, packed), ("nothing", None) when that is less than `enough` of it, or
    ("error", why). From what is kept of the pass, or from its files where nothing is; ("damaged", None): what is kept cannot be read."""
    def without_clouds(clear: np.ndarray, crs: Any, transform: rasterio.Affine) -> bool:
        # looking for haze takes the larger file, and can only leave less
        sharp = clear.astype(np.uint8) * sentinel_passes.SHARP
        return bool(sentinel_passes.sharp_on(sharp, crs, transform, grid)[land].mean() >= enough)

    try:
        seen = clear_days.squares(kept, grid) if kept else sentinel_passes.sharp_on(*sentinel_passes.seen(one, grid, without_clouds), grid)
        return ("seen", np.packbits(seen[land])) if seen[land].mean() >= enough else ("nothing", None)
    except Exception as why:  # noqa: BLE001 - a worker returns what happened; the caller logs it, or has the pass read from its files
        return ("damaged", None) if kept else ("error", sentinel_passes.told(why))


def _all_saw(scenes: Sequence[tuple[sentinel_passes.Pass, Optional[str], float]], grid: GridParts, land: np.ndarray, env: dict[str, str]
             ) -> list[tuple[str, Any]]:
    return sv.in_threads([lambda one=one, kept=kept, enough=enough: _saw(one, kept, enough, grid, land) for one, kept, enough in scenes], env, AT_ONCE)


def _all_looks(scenes: Sequence[tuple[sentinel_passes.Pass, np.ndarray]], names: tuple[str, str], grid: GridParts, land: np.ndarray,
               env: dict[str, str]) -> list[tuple[str, Any]]:
    """For each scene, given with the squares it saw sharply: ("look", the second band less the first over both, on the squares of the
    land, nan where it was not seen sharply) or ("error", why)."""
    def band(one: sentinel_passes.Pass, name: str) -> tuple[str, Any]:
        try:
            return "band", sentinel_passes.band(one, name, grid)[land]
        except Exception as why:  # noqa: BLE001 - a worker returns what happened; the caller logs it
            return "error", sentinel_passes.told(why)

    bands = sv.in_threads([lambda one=one, name=name: band(one, name) for one, _ in scenes for name in names], env, AT_ONCE)
    out: list[tuple[str, Any]] = []
    for (_, seen), (less_how, less), (more_how, more) in zip(scenes, bands[::2], bands[1::2]):
        if "error" in (less_how, more_how):
            out.append(("error", less if less_how == "error" else more))
            continue
        usable = np.unpackbits(seen, count=less.size).astype(bool) & (less > 0) & (more > 0)
        out.append(("look", np.where(usable, sv.ndvi_of(less, more), np.nan).astype(np.float32)))
    return out


# --- Which days saw it ----------------------------------------------------------------------------------------------


def _parts(place: Place) -> GridParts:
    return place.grid.crs, place.grid.transform, place.grid.shape


def _merged(stretches: Sequence[Stretch]) -> tuple[Stretch, ...]:
    out: list[Stretch] = []
    for since, until in sorted(stretches):
        if out and since <= out[-1][1] + timedelta(days=1):
            out[-1] = (out[-1][0], max(out[-1][1], until))
        else:
            out.append((since, until))
    return tuple(out)


def missing(read: Sequence[Stretch], wanted: Sequence[Stretch]) -> list[Stretch]:
    """What of the wanted days was not read yet, newest first."""
    gaps: list[Stretch] = []
    for since, until in _merged(wanted):
        for start, end in read:
            if end < since or start > until:
                continue
            if start > since:
                gaps.append((since, start - timedelta(days=1)))
            since = end + timedelta(days=1)
        if since <= until:
            gaps.append((since, until))
    return gaps[::-1]


def _passes(place: Place, stretches: Sequence[Stretch]) -> tuple[list[sentinel_passes.Pass], tuple[Stretch, ...]]:
    """(the passes over the place in these days, the days only one of the two archives answered for): from the list that is kept, and
    for the days it does not have from the archives. Raises satellite_view.NoPicture when those could not be searched."""
    bbox = shapely.bounds(place.outline).tolist()
    found, rest = [], []
    for since, until in stretches:
        known, asked = clear_days.over(bbox, since, until)
        found += known
        rest += asked
    with ThreadPoolExecutor(max_workers=max(1, len(rest))) as pool:
        answers = list(pool.map(lambda stretch: sentinel_passes.search(bbox, *stretch), rest))
    for more, _ in answers:
        found += more
    return found, tuple(stretch for stretch, (_, both) in zip(rest, answers) if not both)


def _read_days(place: Place, stretches: Sequence[Stretch], workers: int = raster_process.WORKERS) -> Days:
    """What every pass in these days saw of the place, all of them side by side. Raises satellite_view.NoPicture when the archive
    could not be searched."""
    found, half = _passes(place, stretches)
    of_day = Counter(scene.day for scene in found)
    # where a picture is one day, a day's only scene must see the place whole for that day to be one. Of a parcel not every square
    # counts alike: that is weighed once its days are known (offered)
    asked = [(scene, SCENE_FROM if place.by_month or place.counts or of_day[scene.day] > 1 else WHOLE_DAY) for scene in found]
    piles = [asked[i::workers] for i in range(min(workers, len(asked)))]

    def saw(pile: Sequence[tuple[sentinel_passes.Pass, float]]) -> list[tuple[str, Any]]:
        jobs = [(scene if (path := clear_days.kept(scene)) else sentinel_passes.signed(scene), path, enough) for scene, enough in pile]
        out = sv.in_worker(_all_saw, jobs, _parts(place), place.land, sentinel_passes.READ_ENV)
        damaged = [i for i, (how, _) in enumerate(out) if how == "damaged"]
        for i in damaged:
            clear_days.drop(pile[i][0], str(jobs[i][1]))
        again = [(sentinel_passes.signed(pile[i][0]), None, pile[i][1]) for i in damaged]
        for i, one in zip(damaged, sv.in_worker(_all_saw, again, _parts(place), place.land, sentinel_passes.READ_ENV) if again else ()):
            out[i] = one
        return out

    with ThreadPoolExecutor(max_workers=max(1, len(piles))) as pool:
        answers = list(pool.map(saw, piles))
    kept, unread = [], set()
    for pile, results in zip(piles, answers):
        for (scene, _), (how, got) in zip(pile, results):
            if how == "error":
                unread.add(scene.day)
                logger.warning("place land: what %s %s saw could not be read: %s", scene.day, scene.tile, got)
            elif how == "seen":
                kept.append((scene, got))
    kept.sort(key=lambda one: (one[0].day, one[0].tile))
    width = (int(place.land.sum()) + 7) // 8
    return Days(_merged(stretches), tuple(scene for scene, _ in kept),
                np.stack([seen for _, seen in kept]) if kept else np.zeros((0, width), dtype=np.uint8), tuple(sorted(unread)), half)


def _joined(one: Days, other: Days) -> Days:
    """What was read before, and what was read now: a day in both is as it was read now."""
    again = {scene.day for scene in other.scenes} | set(other.unread)
    rows = [(scene, one.seen[i]) for i, scene in enumerate(one.scenes) if scene.day not in again]
    rows += [(scene, other.seen[i]) for i, scene in enumerate(other.scenes)]
    rows.sort(key=lambda row: (row[0].day, row[0].tile))
    unread = {day for day in one.unread if not any(since <= day <= until for since, until in other.read)} | set(other.unread)
    return Days(_merged([*one.read, *other.read]), tuple(scene for scene, _ in rows),
                np.stack([seen for _, seen in rows]) if rows else one.seen, tuple(sorted(unread)), other.half)


def kept_days(place: Place) -> Optional[Days]:
    got = kept_files.read(DAYS_KIND, place.key)
    if got is None:
        return None
    facts, arrays = got
    return Days(tuple((date.fromisoformat(since), date.fromisoformat(until)) for since, until in facts["read"]),
                tuple(sentinel_passes.Pass(date.fromisoformat(day), *one) for day, *one in facts["scenes"]), arrays["seen"],
                tuple(date.fromisoformat(day) for day in facts["unread"]))


_turns: dict[str, threading.Lock] = {}  # one reader of a place's days at a time: two would each write their own over the other's
_turns_lock = threading.Lock()


def _turn(place: Place) -> threading.Lock:
    with _turns_lock:
        return _turns.setdefault(place.key, threading.Lock())


def days_of(place: Place, wanted: Sequence[Stretch], today: date, workers: int = raster_process.WORKERS) -> Days:
    """The passes over the place in these stretches at least: what is kept, and what is missing of them read and kept too. A day
    of them that could not be read is tried again. Raises satellite_view.NoPicture."""
    with _turn(place):
        have = kept_days(place)
        gaps = missing(have.read if have else (), wanted)
        gaps += [(day, day) for day in (have.unread if have else ()) if any(since <= day <= until for since, until in wanted)]
        if have is not None and not gaps:
            return have
        try:
            got = _read_days(place, _merged(gaps), workers)
        except sv.NoPicture:
            tried_before = set(have.unread) if have else set()
            if have is None or not all((today - since).days <= RECENT_DAYS or since in tried_before for since, _ in gaps):
                raise
            logger.warning("place land: the archive could not be searched for the newest days; what is kept is shown", exc_info=True)
            return have
        have = _joined(have, got) if have else got
        settled = today - timedelta(days=LATE_DAYS)
        kept_files.keep(DAYS_KIND, place.key, {
            "read": [[since.isoformat(), min(until, settled).isoformat()] for since, until in _merged(missing(_merged(have.half), have.read)) if since <= settled],
            "unread": [day.isoformat() for day in have.unread],
            "scenes": [[scene.day.isoformat(), scene.tile, scene.name, scene.far, scene.near] for scene in have.scenes]}, KEEP_DAYS, seen=have.seen)
        return have


# --- Its pictures ------------------------------------------------------------------------------------------------------


def offered(place: Place, days: Days) -> list[date]:
    """The pictures there are, newest first: days that saw the whole place, or the first of each month whose days did together."""
    if not place.by_month:
        return [day for day in sorted({scene.day for scene in days.scenes}, reverse=True) if place.seen_whole(days.of([day]))]
    shares = days.shares(place)
    months = sorted({day.replace(day=1) for day in shares}, reverse=True)
    return [month for month in months if place.part(days.of(_looks(shares, month))) >= WHOLE_MONTH]


def _looks(shares: dict[date, float], month: date) -> list[date]:
    """The clearest days of a month, oldest first."""
    of_it = [day for day, share in shares.items() if day.replace(day=1) == month and share >= WORTH_READING]
    return sorted(sorted(of_it, key=lambda day: -shares[day])[:MONTH_LOOKS])


def picture(place: Place, days: Days, when: date, measure: str = PLANTS, drawn: Sequence[date] = ()) -> Picture:
    """The place's plants, or the water in their leaves, on one of the days or in one of the months that are offered. `drawn`: the days
    that are in it, where that is known. Raises satellite_view.NoPicture when it could not be read."""
    made = _picture(place, days, when, measure, _read_picture, drawn)
    assert made is not None
    return made


def _picture(place: Place, days: Days, when: date, measure: str,
             read_it: Optional[Callable[..., tuple[tuple[date, ...], np.ndarray]]], drawn: Sequence[date] = ()) -> Optional[Picture]:
    """`read_it` reads what is not kept; without it that is None."""
    used = list(drawn) or (_looks(days.shares(place), when) if place.by_month else [when])

    def name_of(those: Sequence[date]) -> str:
        return f"{place.key}:{'' if measure == PLANTS else measure + ':'}{','.join(day.isoformat() for day in those)}"

    def saw(those: Sequence[date]) -> str:  # a day's second scene can reach the archive after the picture was made: the same days then show more
        return hashlib.sha256(b"".join(sorted(f"{scene.day}{scene.tile}".encode() + days.seen[i].tobytes()
                                              for i, scene in enumerate(days.scenes) if scene.day in those))).hexdigest()

    kept = kept_files.read(PICTURE_KIND, name_of(used))
    if kept is not None and read_it is not None and kept[0]["saw"] != saw(used):
        kept = None
    if kept is None and read_it is None:
        return None
    if kept is not None:
        whole = kept[1]["ndvi"]  # called so for either measure
        on_land = np.where(whole == np.iinfo(np.int16).min, np.nan, whole.astype(np.float32) / satellite_season.STEPS)
        read = tuple(date.fromisoformat(day) for day in kept[0]["days"])
    else:
        assert read_it is not None
        read, on_land = read_it(place, days, used, measure)
        on_land = (np.round(on_land * satellite_season.STEPS) / satellite_season.STEPS).astype(np.float32)  # as it is kept: one figure, always
        # by the days that are in it: one that lacks a day is read again the next time, and the layer drawn from it finds it here
        kept_files.keep(PICTURE_KIND, name_of(read), {"days": [day.isoformat() for day in read], "saw": saw(read)}, KEEP_DAYS, ndvi=np.where(
            np.isfinite(on_land), np.round(on_land * satellite_season.STEPS), np.iinfo(np.int16).min).astype(np.int16))
    return _on_grid(place, measure, read, place.by_month, on_land)


def _on_grid(place: Place, measure: str, days: tuple[date, ...], month: bool, on_land: np.ndarray, first_estimate: bool = False,
             figure: Optional[float] = None) -> Picture:
    values = np.full(place.grid.shape, np.nan, dtype=np.float32)
    values[place.land] = on_land
    by = place.counts.get(measure)
    return Picture(days, month, values, by.part(np.isfinite(values)) if by else float(np.isfinite(on_land).mean()), first_estimate, counts=by, figure=figure)


def _read_picture(place: Place, days: Days, used: Sequence[date], measure: str = PLANTS) -> tuple[tuple[date, ...], np.ndarray]:
    zone = place.grid.crs[-2:]
    # where two scenes of a day overlap the place's own zone comes first, for its squares were not moved, and then the last by name, as on
    # a farm (satellite_view.passes_of)
    by_name = sorted((i for i, scene in enumerate(days.scenes) if scene.day in used), key=lambda i: days.scenes[i].tile, reverse=True)
    rows = sorted(by_name, key=lambda i: (days.scenes[i].day, days.scenes[i].tile[:2] != zone))
    piles = [rows[i::raster_process.WORKERS] for i in range(min(raster_process.WORKERS, len(rows)))]
    with ThreadPoolExecutor(max_workers=max(1, len(piles))) as pool:
        answers = list(pool.map(lambda pile: sv.in_worker(_all_looks, [(sentinel_passes.signed(days.scenes[i]), days.seen[i]) for i in pile],
                                                                _BANDS[measure], _parts(place), place.land, sentinel_passes.READ_ENV), piles))
    got = {i: one for pile, results in zip(piles, answers) for i, one in zip(pile, results)}
    looks: dict[date, np.ndarray] = {}
    failed: set[date] = set()
    for i in rows:
        scene, (how, seen) = days.scenes[i], got[i]
        if how == "error":
            failed.add(scene.day)
            logger.warning("place land: the bands of %s %s could not be read: %s", scene.day, scene.tile, seen)
            continue
        before = looks.get(scene.day)
        looks[scene.day] = seen if before is None else np.where(np.isfinite(before), before, seen)
    read = tuple(day for day in sorted(looks) if day not in failed)  # half a day's scenes are not that day
    if not read:
        raise sv.NoPicture("The satellite's pictures could not be read just now.")
    stack = np.stack([looks[day] for day in read])
    if len(read) == 1:
        return read, stack[0]
    seen_once = np.isfinite(stack).any(axis=0)
    middle = np.full(stack.shape[1], np.nan, dtype=np.float32)
    middle[seen_once] = np.nanmedian(stack[:, seen_once], axis=0)
    return read, middle


# --- How much greener it became ------------------------------------------------------------------------------------------


NO_GROWTH = "The satellite needs two clear days, two weeks to two months apart, to show growth."


def _back_from(place: Place, when: date) -> list[Stretch]:
    """Where the picture is looked for that growth up to this one is measured from, the nearest first; as satellite_season.growth does on
    a farm. Of a district the month before, or the one before that."""
    if place.by_month:
        return [(when - relativedelta(months=back), when - relativedelta(months=back - 1, days=1)) for back in (1, 2)]
    near, far = satellite_season.GROWTH_DAYS
    first = when - timedelta(days=near)
    return [(first - timedelta(days=30), first), (when - timedelta(days=far), first - timedelta(days=31))]


def can_grow(place: Place, there: Sequence[date], when: date) -> bool:
    """Whether one of these pictures is one that growth up to this one can be measured from."""
    return any(since <= day <= until for day in there for since, until in _back_from(place, when))


def _grown(place: Place, before: Picture, now: Picture) -> Optional[Picture]:
    both = now.values - before.values  # nan where either did not see the ground
    share = _share_of(place, now, np.isfinite(both))
    if share < BOTH_SAW:
        return None
    figure = satellite_season.between(before.middle, now.middle) if place.counts else None  # a parcel is seen whole on both days
    return replace(now, values=both, share=share, before=before.days, figure=figure)


def _share_of(place: Place, picture: Picture, there: np.ndarray) -> float:
    """How much of the place these squares are, as this picture of it counts them."""
    return picture.counts.part(there) if picture.counts else float(there.sum() / place.land.sum())


def growth(place: Place, days: Days, now: Picture, today: date) -> tuple[Days, Picture]:
    """(the days with those that had to be looked at, how much greener the place became up to this picture of its plants). Raises
    satellite_view.NoPicture, NothingToShow when there is no picture to measure it from."""
    for since, until in _back_from(place, now.when):
        days = days_of(place, [(since, until)], today)
        for day in (day for day in offered(place, days) if since <= day <= until):
            if (grown := _grown(place, picture(place, days, day), now)) is not None:
                return days, grown
    raise NothingToShow(NO_GROWTH)


def _kept_growth(place: Place, days: Days, now: Picture, before: Sequence[date]) -> Optional[Picture]:
    """The same from what is kept; `before`: the days it is measured from, where a layer was drawn of them."""
    if before:
        was = _picture(place, days, max(before).replace(day=1) if place.by_month else max(before), PLANTS, None, before)
        return _grown(place, was, now) if was else None
    for since, until in _back_from(place, now.when):
        if missing(days.read, [(since, until)]):
            return None
        for day in (day for day in offered(place, days) if since <= day <= until):
            was = _picture(place, days, day, PLANTS, None)
            if was is None:
                return None
            if (grown := _grown(place, was, now)) is not None:
                return grown
    return None


# --- How steep it is -----------------------------------------------------------------------------------------------------


def _middles(place: Place) -> tuple[np.ndarray, np.ndarray]:
    """(longitude, latitude) of the middle of each square of its land."""
    left, top, side = place.grid.transform[2], place.grid.transform[5], place.side
    rows, cols = np.nonzero(place.land)
    return Transformer.from_crs(place.grid.crs, "EPSG:4326", always_xy=True).transform(left + (cols + 0.5) * side, top - (rows + 0.5) * side)


def _kept_slope(place: Place) -> Optional[Picture]:
    kept = kept_files.read(SLOPE_KIND, place.key)
    return None if kept is None else _on_grid(place, SLOPE, (), False, np.where(kept[1]["tenths"] < 0, np.nan, kept[1]["tenths"] / _TENTHS).astype(np.float32),
                                              figure=kept[0]["figure"])


def slope(place: Place) -> Picture:
    """How steep the place's land is, in percent: a picture of no day, for hills do not move. Raises satellite_view.NoPicture."""
    if (kept := _kept_slope(place)) is not None:
        return kept
    got = land_slope.read(shapely.bounds(place.outline).tolist())
    if got is None:
        raise sv.NoPicture("The heights of this land could not be read just now.")
    lon, lat = _middles(place)
    step_x, _, left, _, step_y, top = got.grid.transform
    percent = got.percent[np.floor((lat - top) / step_y).astype(int), np.floor((lon - left) / step_x).astype(int)]
    if not _on_grid(place, SLOPE, (), False, percent).share:
        raise NothingToShow("There are no heights of this land.")
    kept_files.keep(SLOPE_KIND, place.key, {"figure": sv.by_ground(got.percent, got.grid, place.drawn) if place.counts else None}, land_slope.KEEP_DAYS,
                    tenths=np.where(np.isfinite(percent), np.round(percent * _TENTHS), -1).astype(np.int16))
    made = _kept_slope(place)  # as it is kept: one figure, always
    if made is None:
        raise sv.NoPicture("The slope of this land could not be kept just now.")
    return made


# --- Its soil moisture ---------------------------------------------------------------------------------------------------


_TENTHS = 10  # of a percent: what FAO's file is written in


def _soil_name(place: Place, period: str) -> str:
    return f"{place.key}:{SOIL}:{period}"


def _kept_soil(place: Place, period: str) -> Optional[tuple[Picture, date]]:
    """(the place's soil in these ten days as it is kept, the day it was read)."""
    kept = kept_files.read(PICTURE_KIND, _soil_name(place, period))
    if kept is None or "figure" not in kept[0]:  # from before 2027-01-03, when a parcel's was counted another way than on its card
        return None
    tenths = kept[1]["tenths"]
    on_land = np.where(tenths < 0, np.nan, tenths.astype(np.float32) / _TENTHS)
    return (_on_grid(place, SOIL, (wapor_service.dekad_days(period)[0],), False, on_land, kept[0]["first"], kept[0]["figure"]),
            date.fromisoformat(kept[0]["asked"]))


def _newest_kept(place: Place) -> tuple[Optional[str], Optional[date]]:
    """(the newest ten days this place's soil was read of, the day that was)."""
    kept = kept_files.read(PICTURE_KIND, _soil_name(place, "newest"))
    return (kept[0]["period"], date.fromisoformat(kept[0]["asked"])) if kept else (None, None)


def soil(place: Place, today: date, day: Optional[date] = None) -> Picture:
    """How wet the soil of the place's land is, in the ten days that `day` lies in, or in the newest FAO has published. Asked for again
    each day, for there may be newer ones, and FAO puts its first estimate right. Raises satellite_view.NoPicture."""
    period: Optional[str]
    period, asked = (wapor_service.dekad_of(day), None) if day else _newest_kept(place)
    kept = _kept_soil(place, period) if period else None
    if kept is not None and (today in (asked, kept[1]) or (day is not None and not kept[0].first_estimate)):
        return kept[0]
    try:
        got = sv.soil_of(shapely.bounds(place.outline).tolist(), today, period if day else None)
    except sv.NoPicture:
        if kept is None or (today - kept[1]).days > RECENT_DAYS:
            raise
        logger.warning("place land: FAO's soil moisture could not be asked for; what is kept is shown", exc_info=True)
        return kept[0]
    # the square of FAO's file each square of the land lies in
    lon, lat = _middles(place)
    down, across = np.floor((got.north - lat) / got.step).astype(int), np.floor((lon - got.west) / got.step).astype(int)
    held = (down >= 0) & (down < got.percent.shape[0]) & (across >= 0) & (across < got.percent.shape[1])
    on_land = np.full(lon.size, np.nan, dtype=np.float32)
    on_land[held] = got.percent[down[held], across[held]]
    if not _on_grid(place, SOIL, (), False, on_land).share:
        raise sv.NoPicture("FAO's soil moisture holds no value for this place.")
    tenths = np.where(np.isfinite(on_land), np.round(on_land * _TENTHS), -1).astype(np.int16)
    facts = {"asked": today.isoformat()}
    figure = sv.by_ground(got.percent, sv.soil_grid(got), place.drawn) if place.counts else None
    kept_files.keep(PICTURE_KIND, _soil_name(place, got.period), {**facts, "first": got.first_estimate, "figure": figure}, KEEP_DAYS, tenths=tenths)
    if day is None:
        kept_files.keep(PICTURE_KIND, _soil_name(place, "newest"), {**facts, "period": got.period}, KEEP_DAYS)
    return _on_grid(place, SOIL, (wapor_service.dekad_days(got.period)[0],), False,
                    np.where(tenths < 0, np.nan, tenths.astype(np.float32) / _TENTHS), got.first_estimate, figure)  # as it is kept: one figure, always


@dataclass(frozen=True)
class Seen:
    """A place as its maps are made from it: which pictures there are, and of each measure the one that shows, once it is read.
    land_maps.Land carries it in place of a farm's view and year."""

    place: Place
    days: Days
    offered: tuple[date, ...]  # the pictures of its plants and their leaves' water, newest first
    pictures: Mapping[str, Picture]  # by the measure
    whole: bool  # every day of the last months was looked at, not only those a question was about
    # the layer of a map it is shown by (ready): its measure, the days in it, and of growth those it is measured from
    layer: Optional[tuple[str, tuple[date, ...], tuple[date, ...]]] = None

    def showing(self, measure: str, picture: Picture) -> "Seen":
        return replace(self, pictures=MappingProxyType({**self.pictures, measure: picture}))


def first_day(today: date) -> date:
    return today.replace(day=1) - relativedelta(months=MONTHS)


def _every_day(today: date) -> list[Stretch]:
    return [(first_day(today), today)]


def _around(place: Place, day: date, today: date) -> list[Stretch]:
    """The days to look at for the picture nearest to this one: whole months where a picture is a month."""
    since, until = day - timedelta(days=AROUND_DAYS), day + timedelta(days=AROUND_DAYS)
    if place.by_month:
        since, until = day.replace(day=1) - relativedelta(months=1), day.replace(day=1) + relativedelta(months=2, days=-1)
    since, until = max(since, first_day(today)), min(until, today)
    return [(since, until)] if since <= until else []


def _has_near(place: Place, there: Sequence[date], day: date, today: date) -> bool:
    return any(since <= when <= until for when in there for since, until in _around(place, day, today))


def _nearest(place: Place, there: Sequence[date], day: date) -> date:
    return min(there, key=lambda when: abs((when - (day.replace(day=1) if place.by_month else day)).days))


def for_question(place: Place, today: date, asked: Sequence[date] = (), measure: str = PLANTS) -> Seen:
    """The place with its newest picture of this measure, and the pictures nearest to the days `asked` for. The weeks around them are
    read, half a minute the first time. Where the last weeks hold no picture, the months before are looked at only as far back as the
    newest one: the rest is read behind the answer (start_reading_months). Where the weeks around a day asked for hold none, every day
    is, so that the nearest one is the nearest there is. Raises satellite_view.NoPicture."""
    if measure in place.cannot:
        raise NothingToShow(place.cannot[measure])
    if measure in GROUND:
        return _seen(place, kept_days(place) or NO_DAYS, None, today, {measure: soil(place, today) if measure == SOIL else slope(place)})
    if measure == GROWTH:  # of its plants, each day asked for with the weeks before it that its growth is measured from
        seen = for_question(place, today, [*asked, *(day - timedelta(days=satellite_season.GROWTH_DAYS[0] + AROUND_DAYS) for day in asked)])
        return with_measure(seen, GROWTH, today) if PLANTS in seen.pictures else seen
    lately = (today.replace(day=1) - relativedelta(months=1), today)
    days = days_of(place, [lately, *(stretch for day in asked for stretch in _around(place, day, today))], today)
    there = offered(place, days)
    if not all(_has_near(place, there, day, today) for day in asked):
        read_rest(place, today, raster_process.WORKERS)  # a month at a time: a question that is stopped goes on from there the next time
        days = days_of(place, _every_day(today), today)
        there = offered(place, days)
    since = lately[0]  # every day from here on was looked at: a picture among them is the newest there is
    while not any(since <= when for when in there) and since > first_day(today):
        until, since = since - timedelta(days=1), since - relativedelta(months=1)
        days = days_of(place, [(since, until)], today)
        there = offered(place, days)
    if not there:
        return _seen(place, days, there, today, {})
    # side by side with the pictures it is compared with: each is kept, and the comparison finds them there
    with ThreadPoolExecutor(max_workers=raster_process.WORKERS) as pool:
        beside = [pool.submit(picture, place, days, when, measure) for when in {_nearest(place, there, day) for day in asked} - {there[0]}]
        now = picture(place, days, there[0], measure)
    for one in beside:
        if (why := one.exception()) is not None:  # the comparison asks for it again, and says so when it cannot be read
            logger.warning("place land: a picture to compare with could not be read: %s", why)
    return _seen(place, days, there, today, {measure: now})


NO_DAYS = Days((), (), np.zeros((0, 0), dtype=np.uint8), ())


def ready(place: Place, today: date, measure: str, drawn: Sequence[date], before: Sequence[date] = ()) -> Seen:
    """The place as one layer of a map shows it, a layer of this measure, from what is kept: its newest picture is the one that is `drawn`
    (the days in it), for the satellites may have passed since, and somebody else may have asked. Of the other measures what there
    is for the same time; a layer of the slope has no time, and the others are the newest. `before`: of a layer of growth, the days it is
    measured from. No satellite is read."""
    layer = (measure, tuple(drawn), tuple(before))
    days, soil_of = kept_days(place) or NO_DAYS, _newest_kept(place)[0]
    if measure == SOIL:
        there, soil_of, drawn = offered(place, days), wapor_service.dekad_of(max(drawn)), ()
    elif measure == SLOPE:
        there = offered(place, days)
    else:
        last = max(drawn).replace(day=1) if place.by_month else max(drawn)
        there = [last, *(when for when in offered(place, days) if when < last)]
    pictures = {one: _picture(place, days, there[0], one, None, drawn) for one in _BANDS if one not in place.cannot} if there else {}
    plants = pictures.get(PLANTS)
    return replace(_seen(place, days, there, today, {
        **pictures, GROWTH: _kept_growth(place, days, plants, before) if plants else None, **_kept_ground(place, soil_of)}), layer=layer)


def _kept_ground(place: Place, soil_of: Optional[str]) -> dict[str, Optional[Picture]]:
    soil = _kept_soil(place, soil_of) if soil_of else None
    return {SLOPE: _kept_slope(place), SOIL: soil[0] if soil else None}


def without_plants(place: Place, today: date) -> Seen:
    """The place with what is kept of its slope and its soil alone: what there is to show while its newest clear day is looked for, or
    when the satellite's archive is away."""
    return _seen(place, NO_DAYS, (), today, _kept_ground(place, _newest_kept(place)[0]))


def _seen(place: Place, days: Days, there: Optional[Sequence[date]], today: date, pictures: Mapping[str, Optional[Picture]]) -> Seen:
    settled = today - timedelta(days=LATE_DAYS + 1)  # the last days are never settled: they do not make a place unread
    return Seen(place, days, tuple(offered(place, days) if there is None else there),
                MappingProxyType({measure: one for measure, one in pictures.items() if one is not None}),
                not missing(days.read, [(first_day(today), settled)]))


def with_measure(seen: Seen, measure: str, today: date) -> Seen:
    """The place with this measure too, read now where it is not kept: of the days its plants show, or the newest of its soil. Raises
    satellite_view.NoPicture, NothingToShow when it has no such picture."""
    if measure in seen.place.cannot:
        raise NothingToShow(seen.place.cannot[measure])
    if measure == SOIL:
        return seen.showing(SOIL, soil(seen.place, today))
    if measure in seen.pictures:
        return seen
    if measure == SLOPE:
        return seen.showing(SLOPE, slope(seen.place))
    if measure == GROWTH:
        seen = with_measure(seen, PLANTS, today)
        if PLANTS not in seen.pictures:
            raise NothingToShow(NO_GROWTH)
        days, grown = growth(seen.place, seen.days, seen.pictures[PLANTS], today)
        return replace(seen, days=days).showing(GROWTH, grown)
    other = next((seen.pictures[one] for one in _BANDS if one in seen.pictures), None)
    if other is None:  # neither its plants nor their water was read yet
        asked = for_question(seen.place, today, (), measure)
        return replace(asked, pictures=MappingProxyType({**seen.pictures, **asked.pictures}))
    return seen.showing(measure, picture(seen.place, seen.days, other.when, measure, other.days))


# On threads nobody waits for, each kind on its own: behind the months of the place before it, which take minutes, a parcel's other maps
# would wait as long. No more begin than there are threads (_start): a list that is open asks again and gets its turn, and a card
# that was closed again never takes one.
_BESIDE, _MAPS_AT_ONCE = ThreadPoolExecutor(max_workers=2, thread_name_prefix="place-maps"), 2
_GROUNDS, _GROUNDS_AT_ONCE = ThreadPoolExecutor(max_workers=2, thread_name_prefix="place-ground"), 2
_BEHIND, _MONTHS_AT_ONCE = ThreadPoolExecutor(max_workers=1, thread_name_prefix="place-rest"), 1
_WORKERS_BEHIND = max(1, raster_process.WORKERS - 1)  # one is left for whoever asks something meanwhile


_RETRY_S = 15 * 60  # a reading that failed is not started again sooner
NOT_SEEN = "The satellite has not seen this land clearly enough yet."
NOT_MADE = "This map could not be made just now."  # by a fault of ours, which the log tells

# (a place, the layer it is shown by, a measure) -> why it has no such map just now, in words for the reader: an open list asks every
# few seconds, and would have it read again each time
_why_not: TTLCache = TTLCache(maxsize=4096, ttl=_RETRY_S)
_why_not_lock = threading.Lock()


def why_not(seen: Seen, measure: str) -> Optional[str]:
    """Why this map of the place did not come when it was last read for; None when it was not tried in the last minutes."""
    with _why_not_lock:
        return _why_not.get((seen.place.key, seen.layer, measure))


def _note(seen: Seen, measure: str, why: str) -> None:
    with _why_not_lock:
        _why_not.setdefault((seen.place.key, seen.layer, measure), why)


def newest(place: Place, today: date, measures: Sequence[str]) -> tuple[Seen, list[str]]:
    """(the place with the newest picture of each of these measures, those that could not be read just now). Raises
    satellite_view.NoPicture when none could."""
    seen: Optional[Seen] = None
    last: Optional[sv.NoPicture] = None
    unread: list[str] = []
    for measure in measures:
        try:
            if seen is None:
                seen = for_question(place, today, (), PLANTS if measure == GROWTH else measure)
                if measure != GROWTH:
                    continue
            seen = with_measure(seen, measure, today)
        except NothingToShow as why:  # its layer stays as it is: nothing newer can be drawn, and that is no failure
            logger.info("place land: no %s of a place to show: %s", measure, why)
        except sv.NoPicture as why:
            logger.warning("place land: %s of a place could not be read: %s", measure, why)
            last = why
            unread.append(measure)
        except Exception:  # noqa: BLE001 - one map that cannot be made keeps none of the others from being drawn again
            logger.exception("place land: %s of a place could not be made", measure)
            unread.append(measure)
    if seen is None:
        raise last or sv.NoPicture(NOT_MADE if unread else "Nothing of this place was asked for.")
    return seen, unread


def _start(name: str, threads: ThreadPoolExecutor, at_once: int, read: Callable[..., None], *args: Any) -> bool:
    """Whether it goes on, or waits for its turn: then whoever still looks asks again."""
    async def work(_: Any) -> None:
        await asyncio.get_running_loop().run_in_executor(threads, functools.partial(read, *args))

    before = background_jobs.status(name)
    if before is not None and before.state == "failed" and time.time() - before.started < _RETRY_S:
        return False
    if background_jobs.room_for(name, at_once):
        background_jobs.start(name, work)
    return True


def start_reading_others(seen: Seen, today: date) -> bool:
    """Have the maps this place still lacks read, beside the request: they stand one tap away from the one that shows. Whether that is
    going on."""
    return _start(f"place-maps:{seen.place.key}", _BESIDE, _MAPS_AT_ONCE, _read_others, seen, today)


def start_reading_ground(place: Place, today: date) -> bool:
    """Have its slope and its soil read beside the search for its newest clear day."""
    return _start(f"place-ground:{place.key}", _GROUNDS, _GROUNDS_AT_ONCE, _read_ground, place, today)


def start_reading_months(place: Place, today: date) -> bool:
    """Have every day of its last months looked at, for its date button: minutes the first time. Whether that is going on."""
    return _start(f"place-months:{place.key}", _BEHIND, _MONTHS_AT_ONCE, read_rest, place, today)


def _of_the_layer(seen: Seen, today: date) -> Seen:
    """With the picture its own layer was drawn from, read again: what is kept goes after KEEP_DAYS, and the layer stays on its map."""
    assert seen.layer is not None
    measure, drawn, before = seen.layer
    if measure in seen.pictures:
        return seen
    if measure == SOIL:
        return seen.showing(SOIL, soil(seen.place, today, max(drawn)))
    if measure == SLOPE:
        return seen.showing(SLOPE, slope(seen.place))

    def read_again(those: Sequence[date], of: str) -> Picture:
        nonlocal seen
        seen = replace(seen, days=days_of(seen.place, [(min(those), max(those))], today))
        return picture(seen.place, seen.days, max(those).replace(day=1) if seen.place.by_month else max(those), of, those)

    now = read_again(drawn, PLANTS if measure == GROWTH else measure)
    if measure != GROWTH:
        return seen.showing(measure, now)
    seen = seen.showing(PLANTS, now)
    grown = _grown(seen.place, read_again(before, PLANTS), now) if before else None
    return seen.showing(GROWTH, grown) if grown else with_measure(seen, GROWTH, today)


# The quickest first, for somebody waits for each: a parcel's slope and soil take under a second, its leaves' water a few, and its growth has
# a second picture to read (measured 2027-01-02).
_ONE_AFTER_ANOTHER = (*GROUND, PLANTS, LEAF_WATER, GROWTH)


def _read_ground(place: Place, today: date) -> None:
    for measure in GROUND:
        try:
            for_question(place, today, (), measure)
        except sv.NoPicture as why:  # read again with the others, which says so to whoever waits for it
            logger.warning("place land: %s of a place could not be read ahead: %s", measure, why)
        except Exception:  # noqa: BLE001 - its slope does not keep its soil waiting, nor the other way round
            logger.exception("place land: %s of a place could not be made ahead", measure)


def _read_others(seen: Seen, today: date) -> None:
    """Each by itself: one that cannot be read keeps none of the others waiting. Why one did not come is noted for the list (why_not):
    nothing to show, as where the rains leave one clear day in two months, is no failure."""
    asked, layer = seen, seen.layer
    first = layer[0] if layer else None
    wanted = [measure for measure in MEASURES if measure not in seen.place.cannot]
    for measure in sorted(wanted, key=lambda one: (one != first, _ONE_AFTER_ANOTHER.index(one))):  # what the layer itself shows leads
        try:
            seen = _of_the_layer(seen, today) if measure == first else with_measure(seen, measure, today)
        except sv.NoPicture as why:
            if not isinstance(why, NothingToShow):
                logger.warning("place land: %s of a place could not be read ahead: %s", measure, why)
            _note(asked, measure, str(why))
        except Exception:  # noqa: BLE001 - one map that cannot be made keeps none of the others waiting, and is not begun again at every look
            logger.exception("place land: %s of a place could not be made ahead", measure)
            _note(asked, measure, NOT_MADE)
    there = ready(seen.place, today, *layer) if layer else seen  # as the list will find it
    for measure in wanted:
        if measure not in there.pictures:
            _note(asked, measure, NOT_SEEN)  # all was read, and no day showed it


def read_rest(place: Place, today: date, workers: int = _WORKERS_BEHIND) -> None:
    """Look at every day of the last months, a month at a time, newest first: who asks about the place meanwhile waits for one
    piece, not for all of them. Raises satellite_view.NoPicture."""
    end = today
    while end >= first_day(today):
        start = max(end.replace(day=1), first_day(today))
        days_of(place, [(start, end)], today, workers)
        end = start - timedelta(days=1)


@dataclass(frozen=True)
class Change:
    before: float  # the place's figure over the ground both pictures of one measure saw
    now: float
    share: float  # of the place that both saw


def change(place: Place, before: Picture, now: Picture) -> Optional[Change]:
    """How the place's figure moved, over the ground both pictures saw; None when that is less than half of it."""
    both = np.isfinite(before.values) & np.isfinite(now.values)
    share = _share_of(place, now, both)
    return Change(before.over(both), now.over(both), share) if share >= BOTH_SAW else None

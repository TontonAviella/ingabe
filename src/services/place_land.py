"""The plants of a village, a cell, a sector or a district, seen from the satellite on a day or over a month.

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

Which days those are is read from our own disk, where the night keeps what every pass over the country saw sharply (clear_days);
the archives are asked for the last days, and for a pass that is not kept yet. Without the kept ones the 13 months of a place
take a minute or more the first time, so a question reads the weeks it is about (for_question) and the rest is read behind it
(read_rest). A day is only called the nearest to the one asked for when every day around that one was
looked at.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable, Optional, Sequence

import numpy as np
import rasterio
import rasterio.features
import shapely
import shapely.geometry
from dateutil.relativedelta import relativedelta
from pyproj import Transformer
from shapely.ops import transform as shapely_transform

from src import worldcover
from src.services import background_jobs, clear_days, kept_files, raster_process, satellite_season, sentinel_passes
from src.services import satellite_view as sv
from src.services.sentinel_passes import GridParts

logger = logging.getLogger(__name__)

LEVELS = ("village", "cell", "sector", "district")  # of the country's units: a province is larger than a picture
SIDES = ((32.0, 10), (128.0, 20), (3_000.0, 40))  # (up to this many km2, the side of a square in metres)
DAYS_UP_TO_KM2 = 150.0  # above, a picture is a month
MONTH_LOOKS = 8  # the clearest days of a month that its middle is taken of
WORTH_READING = 0.05  # of the place a day must see for a month to use it
WHOLE_DAY = satellite_season.WHOLE_FROM  # of the place a day must see to be offered as a picture of it
WHOLE_MONTH = 0.7  # the same of a month's days together
AT_ONCE = 10  # files one raster worker reads side by side: nearly all of the time is waiting for the archive
SCENE_FROM = 0.002  # of the place: a scene that saw less is not kept
KEEP_DAYS = 45  # asked for again, it is written again
MONTHS = 13  # how far back a place's pictures go
AROUND_DAYS = 45  # each side of a day asked for: the nearest picture is looked for in these
LATE_DAYS = 2  # the archive gets a pass hours to a day after it was flown: the last days are asked for again
RECENT_DAYS = 14  # when the archive cannot be searched, days this new may be missing from what is kept: every picture says its day
HEXAGONS = 10_000  # about how many of the smallest a place is drawn in: what a phone still draws at once
DAYS_KIND, PICTURE_KIND, WATER_KIND = "place-passes", "place-picture", "place-water"
COVER_M = 10  # the squares of the land map
KEEP_WATER_DAYS = 400  # a new land map comes once a year
TOO_LARGE = "This place is larger than a district: ask for one of its districts."


@dataclass(frozen=True)
class Place:
    name: str
    outline: Any  # its shape, in longitude and latitude
    grid: sv.Grid
    land: np.ndarray  # the squares whose middle lies in it and that are not open water
    km2: float  # of the ground inside its border, water too
    water: float = 0.0  # the part of that ground that is open water
    within: str = ""  # where it lies ("Ruganda, Karongi"): 286 names of cells are shared by several

    @property
    def full_name(self) -> str:
        return f"{self.name} in {self.within}" if self.within else self.name

    @property
    def side(self) -> int:
        return int(self.grid.transform[0])

    @property
    def by_month(self) -> bool:
        return self.km2 > DAYS_UP_TO_KM2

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

    def shares(self, land: int) -> dict[date, float]:
        """How much of the place each day saw, oldest first."""
        return {day: _bits(self.of([day])) / land for day in sorted({scene.day for scene in self.scenes})}


@dataclass(frozen=True)
class Picture:
    """One day, or the middle of one month's clear looks."""

    days: tuple[date, ...]  # that are in it, oldest first
    month: bool
    ndvi: np.ndarray  # nan outside the place and where it was not seen
    share: float  # of the place's land that it shows

    @property
    def when(self) -> date:
        """The day it goes by: its own, or the first of its month."""
        return self.days[-1].replace(day=1) if self.month else self.days[-1]

    @property
    def middle(self) -> float:
        return float(np.nanmedian(self.ndvi))


def _key(outline: Any, grid: sv.Grid, more: bytes) -> str:
    return hashlib.sha256(shapely.to_wkb(shapely.normalize(outline)) + repr(grid).encode() + more).hexdigest()[:24]


def _bits(packed: np.ndarray) -> int:
    return int(np.bitwise_count(packed).sum())


def side_for(km2: float) -> int:
    """Raises satellite_view.NoPicture for a place no picture is made of."""
    side = next((side for up_to, side in SIDES if km2 <= up_to), None)
    if side is None:
        raise sv.NoPicture(TOO_LARGE)
    return side


def place(name: str, outline: Any, within: str = "") -> Place:
    """A place by its outline in longitude and latitude. The first time, where it is water is read from the archive of the land map.
    Raises satellite_view.NoPicture when it is too large for a picture, or its water is not known."""
    outline = shapely.make_valid(outline)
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
    inside = rasterio.features.geometry_mask([ground], shape, rasterio.Affine(*grid.transform), invert=True)
    if not inside.any():
        raise sv.NoPicture("This place is smaller than one square of the satellite.")
    land = inside & ~open_water(outline, grid)
    if not land.any():
        raise sv.NoPicture("This place is open water: there are no plants to measure.")
    return Place(name, outline, grid, land, km2, 1 - float(land.sum() / inside.sum()), within)


def of_unit(unit: dict[str, Any]) -> Place:
    """The place of a unit of the country (admin_boundaries.resolve_admin_geometry), with where it lies, the nearest first."""
    lies = ", ".join(unit["within"][level] for level in ("cell", "sector", "district") if unit["within"].get(level))
    return place(f"{unit['admin_name']} {unit['admin_level']}", shapely.geometry.shape(unit["geometry"]), lies)


def open_water(outline: Any, grid: sv.Grid) -> np.ndarray:
    """The squares of the grid that are open water. Raises satellite_view.NoPicture when that cannot be read: a lake is never
    counted as bare land without a word."""
    year = worldcover.newest_year()
    name = _key(outline, grid, str(year).encode())
    kept = kept_files.read(WATER_KIND, name)
    if kept is not None:
        return np.unpackbits(kept[1]["water"], count=math.prod(grid.shape)).astype(bool).reshape(grid.shape)
    how, got = raster_process.run(_water, worldcover.get_rwanda_tile_urls(year), (grid.crs, grid.transform, grid.shape), worldcover.WATER_CLASS,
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


def _all_looks(scenes: Sequence[tuple[sentinel_passes.Pass, np.ndarray]], grid: GridParts, land: np.ndarray, env: dict[str, str]
               ) -> list[tuple[str, Any]]:
    """For each scene, given with the squares it saw sharply: ("ndvi", its NDVI on the squares of the land, nan where it was not seen
    sharply) or ("error", why)."""
    def band(one: sentinel_passes.Pass, name: str) -> tuple[str, Any]:
        try:
            return "band", sentinel_passes.band(one, name, grid)[land]
        except Exception as why:  # noqa: BLE001 - a worker returns what happened; the caller logs it
            return "error", sentinel_passes.told(why)

    bands = sv.in_threads([lambda one=one, name=name: band(one, name) for one, _ in scenes for name in ("red", "nir")], env, AT_ONCE)
    out: list[tuple[str, Any]] = []
    for (_, seen), (red_how, red), (nir_how, nir) in zip(scenes, bands[::2], bands[1::2]):
        if "error" in (red_how, nir_how):
            out.append(("error", red if red_how == "error" else nir))
            continue
        usable = np.unpackbits(seen, count=red.size).astype(bool) & (red > 0) & (nir > 0)
        out.append(("ndvi", np.where(usable, sv.ndvi_of(red, nir), np.nan).astype(np.float32)))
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
    # where a picture is one day, a day's only scene must see the place whole for that day to be one
    asked = [(scene, SCENE_FROM if place.by_month or of_day[scene.day] > 1 else WHOLE_DAY) for scene in found]
    piles = [asked[i::workers] for i in range(min(workers, len(asked)))]

    def saw(pile: Sequence[tuple[sentinel_passes.Pass, float]]) -> list[tuple[str, Any]]:
        jobs = [(scene if (path := clear_days.kept(scene)) else sentinel_passes.signed(scene), path, enough) for scene, enough in pile]
        out = raster_process.run(_all_saw, jobs, _parts(place), place.land, sentinel_passes.READ_ENV)
        damaged = [i for i, (how, _) in enumerate(out) if how == "damaged"]
        for i in damaged:
            clear_days.drop(pile[i][0], str(jobs[i][1]))
        again = [(sentinel_passes.signed(pile[i][0]), None, pile[i][1]) for i in damaged]
        for i, one in zip(damaged, raster_process.run(_all_saw, again, _parts(place), place.land, sentinel_passes.READ_ENV) if again else ()):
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
    land = int(place.land.sum())
    shares = days.shares(land)
    if not place.by_month:
        return [day for day in reversed(shares) if shares[day] >= WHOLE_DAY]
    months = sorted({day.replace(day=1) for day in shares}, reverse=True)
    return [month for month in months if _bits(days.of(_looks(shares, month))) / land >= WHOLE_MONTH]


def _looks(shares: dict[date, float], month: date) -> list[date]:
    """The clearest days of a month, oldest first."""
    of_it = [day for day, share in shares.items() if day.replace(day=1) == month and share >= WORTH_READING]
    return sorted(sorted(of_it, key=lambda day: -shares[day])[:MONTH_LOOKS])


def picture(place: Place, days: Days, when: date) -> Picture:
    """The place on one of the days, or in one of the months, that are offered. Raises satellite_view.NoPicture when it could not
    be read."""
    made = _picture(place, days, when, _read_picture)
    assert made is not None
    return made


def _picture(place: Place, days: Days, when: date, read_it: Optional[Callable[..., tuple[tuple[date, ...], np.ndarray]]],
             drawn: Sequence[date] = ()) -> Optional[Picture]:
    """`read_it` reads what is not kept; without it that is None. `drawn`: the days that are in it, where that is known."""
    used = list(drawn) or (_looks(days.shares(int(place.land.sum())), when) if place.by_month else [when])
    name = f"{place.key}:{','.join(day.isoformat() for day in used)}"
    kept = kept_files.read(PICTURE_KIND, name)
    # a day's second scene can reach the archive after the picture was made: the same days then show more
    saw = hashlib.sha256(b"".join(sorted(f"{scene.day}{scene.tile}".encode() + days.seen[i].tobytes()
                                         for i, scene in enumerate(days.scenes) if scene.day in used))).hexdigest()
    if kept is not None and read_it is not None and kept[0]["saw"] != saw:
        kept = None
    if kept is None and read_it is None:
        return None
    if kept is not None:
        whole = kept[1]["ndvi"]
        on_land = np.where(whole == np.iinfo(np.int16).min, np.nan, whole.astype(np.float32) / satellite_season.STEPS)
        read = tuple(date.fromisoformat(day) for day in kept[0]["days"])
    else:
        assert read_it is not None
        read, on_land = read_it(place, days, used)
        on_land = (np.round(on_land * satellite_season.STEPS) / satellite_season.STEPS).astype(np.float32)  # as it is kept: one figure, always
        if len(read) == len(used):  # one that lacks a day is read again the next time
            kept_files.keep(PICTURE_KIND, name, {"days": [day.isoformat() for day in read], "saw": saw}, KEEP_DAYS, ndvi=np.where(
                np.isfinite(on_land), np.round(on_land * satellite_season.STEPS), np.iinfo(np.int16).min).astype(np.int16))
    ndvi = np.full(place.grid.shape, np.nan, dtype=np.float32)
    ndvi[place.land] = on_land
    return Picture(read, place.by_month, ndvi, float(np.isfinite(on_land).mean()))


def _read_picture(place: Place, days: Days, used: Sequence[date]) -> tuple[tuple[date, ...], np.ndarray]:
    zone = place.grid.crs[-2:]
    # where two scenes of a day overlap the place's own zone comes first: its squares were not moved
    rows = sorted((i for i, scene in enumerate(days.scenes) if scene.day in used),
                  key=lambda i: (days.scenes[i].day, days.scenes[i].tile[:2] != zone, days.scenes[i].tile))
    piles = [rows[i::raster_process.WORKERS] for i in range(min(raster_process.WORKERS, len(rows)))]
    with ThreadPoolExecutor(max_workers=max(1, len(piles))) as pool:
        answers = list(pool.map(lambda pile: raster_process.run(_all_looks, [(sentinel_passes.signed(days.scenes[i]), days.seen[i]) for i in pile],
                                                                _parts(place), place.land, sentinel_passes.READ_ENV), piles))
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


@dataclass(frozen=True)
class Seen:
    """A place as its maps are made from it: which pictures there are, and the one that shows. land_maps.Land carries it in place of a
    farm's view and year."""

    place: Place
    days: Days
    offered: tuple[date, ...]  # newest first
    picture: Optional[Picture]
    whole: bool  # every day of the last months was looked at, not only those a question was about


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


def for_question(place: Place, today: date, asked: Sequence[date] = ()) -> Seen:
    """The place with its newest picture, and the pictures nearest to the days `asked` for. The weeks around them are read, half a
    minute the first time; where those hold no picture every day is looked at, so that the nearest one is the nearest there
    is. Raises satellite_view.NoPicture."""
    lately = (today.replace(day=1) - relativedelta(months=1), today)
    days = days_of(place, [lately, *(stretch for day in asked for stretch in _around(place, day, today))], today)
    there = offered(place, days)
    if not any(lately[0] <= when for when in there) or not all(_has_near(place, there, day, today) for day in asked):
        read_rest(place, today, raster_process.WORKERS)  # a month at a time: a question that is stopped goes on from there the next time
        days = days_of(place, _every_day(today), today)
        there = offered(place, days)
    if not there:
        return _seen(place, days, there, today, None)
    # side by side with the pictures it is compared with: each is kept, and the comparison finds them there
    with ThreadPoolExecutor(max_workers=raster_process.WORKERS) as pool:
        beside = [pool.submit(picture, place, days, when) for when in {_nearest(place, there, day) for day in asked} - {there[0]}]
        now = picture(place, days, there[0])
    for one in beside:
        if (why := one.exception()) is not None:  # the comparison asks for it again, and says so when it cannot be read
            logger.warning("place land: a picture to compare with could not be read: %s", why)
    return _seen(place, days, there, today, now)


def ready(place: Place, today: date, drawn: Sequence[date]) -> Seen:
    """The place as one layer of a map shows it, from what is kept: its newest picture is the one that is `drawn` (the days in it), for
    the satellites may have passed since, and somebody else may have asked. No satellite is read."""
    last = max(drawn).replace(day=1) if place.by_month else max(drawn)
    days = kept_days(place) or Days((), (), np.zeros((0, 0), dtype=np.uint8), ())
    return _seen(place, days, [last, *(when for when in offered(place, days) if when < last)], today, _picture(place, days, last, None, drawn))


def _seen(place: Place, days: Days, there: Sequence[date], today: date, now: Optional[Picture]) -> Seen:
    settled = today - timedelta(days=LATE_DAYS + 1)  # the last days are never settled: they do not make a place unread
    return Seen(place, days, tuple(there), now, not missing(days.read, [(first_day(today), settled)]))


_BEHIND = ThreadPoolExecutor(max_workers=1, thread_name_prefix="place-rest")  # one place at a time, on threads nobody waits for
_WORKERS_BEHIND = max(1, raster_process.WORKERS - 1)  # one is left for whoever asks something meanwhile


_RETRY_S = 15 * 60  # a reading that failed is not started again sooner


def start_reading_rest(place: Place, today: date) -> bool:
    """Have the rest of its last months looked at, beside the request: minutes, the first time of a place. Whether that is going on."""
    async def work(_: Any) -> None:
        await asyncio.get_running_loop().run_in_executor(_BEHIND, read_rest, place, today)

    name = f"place-land:{place.key}"
    before = background_jobs.status(name)
    if before is not None and before.state == "failed" and time.time() - before.started < _RETRY_S:
        return False
    background_jobs.start(name, work)
    return True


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
    before: float  # the place's figure over the ground both pictures saw
    now: float
    share: float  # of the place that both saw


def change(place: Place, before: Picture, now: Picture) -> Optional[Change]:
    """How the place's figure moved, over the ground both pictures saw; None when that is less than half of it."""
    both = np.isfinite(before.ndvi) & np.isfinite(now.ndvi)
    share = float(both.sum() / place.land.sum())
    return Change(float(np.median(before.ndvi[both])), float(np.median(now.ndvi[both])), share) if share >= 0.5 else None

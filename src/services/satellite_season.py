"""The land of a drone photo through the year, seen from the satellite.

satellite_view keeps one picture: each 10 m square's newest clear look. This keeps every clear day of the last 13 months, and
three things are read from it:
- growth: how much greener each square became between the newest whole look and one two weeks to two months before it;
- one field through the year: its NDVI on every day the satellite saw it, by the rules of its own figure;
- the water in the leaves (NDMI, near infrared against short-wave infrared), on the newest whole look.

What was measured (23 Dec 2026, one farm of 4.6 ha; reports/satellite_accuracy_2026-12-23, outside this repository): 29 to 31
clear days in 13 months for each of three fields of 200 to 520 m2, and their sowing, their two seasons and the dry months
between can be read from the line. The water in the leaves is read in 20 m squares, and there it put the squares in nearly the
order NDVI does (0.84): where it differs has not been checked against leaves. Nothing here was checked on the ground.
Roger, 2026-12-23, on the picture of the four maps: "we loved this so much, it tell the story".

A first reading of a photo opens about a hundred cloud maps and the bands of some thirty passes. After that the night's run
adds the passes that came since (satellite_ahead).
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Any, Optional, Sequence

import numpy as np
from pyproj import Transformer

from src.services import kept_files, raster_process, withdrawn_pictures
from src.services import satellite_view as sv
from src.services.stac_service import STACService

logger = logging.getLogger(__name__)

KIND = "season"
KEEP_DAYS = 14  # written again each night: one nobody writes is of a photo that is gone
YEAR_DAYS = 400  # 13 months: this season beside the same weeks a year before
SEARCH_DAYS = 80  # of one search: two or three tiles over a photo, each with a pass every 3 to 5 days, stay far under its 250
CLEAR_FROM = 0.3  # of the photo that a pass must see to be read
WHOLE_FROM = 0.9  # of the photo seen sharply: a day that is a picture of all of it
GROWTH_DAYS = (sv.EARLIER_GAP_DAYS, 60)  # how much earlier the look is that growth is measured from
WATER_TRIES = 3  # newest whole days whose short-wave band is tried
# NDVI is kept in whole steps of 1/30,000. In thousandths a figure was rounded twice, and one field in eighteen said its growth
# 0.01 off (2026-12-23).
STEPS = 30_000
NOT_SEEN = "No satellite pass saw this ground clearly in the last year."


@dataclass(frozen=True)
class Water:
    day: date
    ndmi: np.ndarray  # on the 10 m grid; the bands are 20 m


@dataclass(frozen=True)
class Season:
    grid: sv.Grid
    days: tuple[date, ...]  # oldest first
    ndvi: np.ndarray  # [day, row, column]; nan where that day saw nothing sharply
    newest_pass: Optional[date]  # the newest looked at, clear or not (sv.looked_until)
    water: Optional[Water]
    tile: Optional[str] = None  # the satellite's tile its squares are of: the view's, and the same every night (sv.passes_of)


@dataclass(frozen=True)
class Growth:
    before: date
    now: date
    change: np.ndarray  # NDVI now less NDVI before; nan where one of the two saw nothing


def _bands(hrefs: Sequence[str], grid: tuple[Any, Any, Any], env: dict[str, str]) -> tuple[str, Any]:
    """In a raster worker: ("bands", one array a file, on the grid), or ("error", why)."""
    try:
        return "bands", tuple(sv.in_threads([lambda href=href: sv.read_band(href, grid) for href in hrefs], env))
    except Exception as why:  # noqa: BLE001 - a worker returns what happened; the caller logs it
        return "error", f"{type(why).__name__}: {why}"


def _read_all(jobs: Sequence[tuple[Sequence[str], sv.Grid]]) -> list[tuple[str, Any]]:
    with ThreadPoolExecutor(max_workers=raster_process.WORKERS) as pool:
        return list(pool.map(lambda job: sv.in_worker(_bands, list(job[0]), (job[1].crs, job[1].transform, job[1].shape),
                                                            sv.READ_ENV), jobs))


def _ndmi(hrefs: dict[str, str], grid: sv.Grid, ndvi: np.ndarray) -> tuple[Optional[np.ndarray], Any]:
    """(the water in the leaves of one pass where its NDVI was seen, None), or (None, why it could not be read)."""
    how, got = _read_all([((hrefs["nir08"], hrefs["swir16"]), grid)])[0]
    if how != "bands":
        return None, got
    nir, swir = (band.astype(np.float32) for band in got)
    total = nir + swir
    return np.where((total > 0) & np.isfinite(ndvi), (nir - swir) / np.where(total > 0, total, 1), np.nan).astype(np.float32), None


def _water(passes: Sequence[tuple[date, dict[str, str], sv.Grid, np.ndarray]], season_days: dict[date, np.ndarray]) -> Optional[Water]:
    tried = 0
    for day, hrefs, grid, _ in passes:  # newest first
        ndvi = season_days.get(day)
        if ndvi is None or np.isfinite(ndvi).mean() < WHOLE_FROM or not {"nir08", "swir16"} <= hrefs.keys():
            continue
        tried += 1
        ndmi, why = _ndmi(hrefs, grid, ndvi)
        if ndmi is not None:
            return Water(day, ndmi)
        logger.warning("satellite season: the leaf water of %s could not be read: %s", day, why)
        if tried == WATER_TRIES:
            break
    return None


def search(bbox: Sequence[float], since: date, today: date) -> list[dict[str, Any]]:
    """Every pass from `since` to today, in searches of SEARCH_DAYS: a search gives one page, and a year of a photo that two or
    more tiles cover does not fit on it. Raises sv.NoPicture."""
    found: list[dict[str, Any]] = []
    while since <= today:
        until = min(today, since + timedelta(days=SEARCH_DAYS - 1))
        page = STACService("earth_search", use_pystac=False).search_imagery(
            bbox=list(bbox), datetime_range=f"{since.isoformat()}/{until.isoformat()}", max_cloud_cover=101.0, limit=250)
        if "error" in page:
            logger.warning("satellite season: scene search failed: %s", page["error"])
            raise sv.NoPicture("The satellite's pictures could not be searched just now.")
        found += page.get("items") or []
        since = until + timedelta(days=1)
    return found


def read(bbox: Sequence[float], today: date, old: Optional[Season] = None) -> Season:
    """The season over bbox. old: the one kept, to which only the passes since are added. Raises sv.NoPicture."""
    since = old.newest_pass + timedelta(days=1) if old and old.newest_pass else today - timedelta(days=YEAR_DAYS)
    items = search(bbox, since, today)
    view = None if old else sv.ready(bbox)
    tile = old.tile if old else view.plants.tile if view and view.plants else None
    clear: list[tuple[date, dict[str, str], sv.Grid, np.ndarray]] = []
    skip: frozenset[str] = frozenset()
    unread: list[date] = []
    for _ in range(3):  # a tile whose scenes stop short of the box is left out and the rest read again
        passes = sv.passes_of(items, skip, tile, sv.zone_of((bbox[0] + bbox[2]) / 2))
        if not passes or (old and passes[0][1] != tile):  # a pass of another tile adds nothing to these squares
            break
        left_out, clear, unread = sv.clear_passes(passes, bbox)
        if left_out is None:
            tile = passes[0][1]
            break
        skip |= {left_out}
    grid = old.grid if old else clear[0][2] if clear else None
    clear = [one for one in clear if one[2] == grid and one[3].mean() >= CLEAR_FROM]
    seen: dict[date, np.ndarray] = {day: old.ndvi[i] for i, day in enumerate(old.days)} if old else {}
    for (day, _, _, usable), (how, got) in zip(clear, _read_all([((h["red"], h["nir"], h["blue"]), g) for _, h, g, _ in clear])):
        if how == "error":
            logger.warning("satellite season: bands of %s could not be read: %s", day, got)
            unread.append(day)
            continue
        red, nir, blue = got
        look = sv.look_from_bands(day, red, nir, blue, usable & ((red > 0) | (nir > 0)))
        if look.sharp.any():
            seen[day] = np.where(look.sharp, look.ndvi, np.nan).astype(np.float32)
    days = tuple(sorted(day for day in seen if (today - day).days <= YEAR_DAYS))
    if grid is None or not days:
        raise sv.NoPicture("The satellite's pictures could not be read just now." if unread else NOT_SEEN)
    newest = max(filter(None, (sv.newest_day(items, tile), old and old.newest_pass)), default=None)
    # one missed long ago would have every night read all the passes since
    newest = sv.looked_until(newest, unread, today - timedelta(days=GROWTH_DAYS[1]))
    return Season(grid, days, np.stack([seen[day] for day in days]), newest,
                  _water(clear, seen) or (old.water if old else None), tile)


# --- Kept ------------------------------------------------------------------------------------------------------

_held: dict[str, tuple[float, Season]] = {}
_held_lock = threading.Lock()
HELD_MOST = 8


def _keep(bbox: Sequence[float], season: Season) -> bool:
    whole = np.where(np.isfinite(season.ndvi), np.round(season.ndvi * STEPS), np.iinfo(np.int16).min).astype(np.int16)
    facts = {"crs": season.grid.crs, "transform": list(season.grid.transform), "days": [day.isoformat() for day in season.days],
             "newest_pass": season.newest_pass.isoformat() if season.newest_pass else None,
             "water_day": season.water.day.isoformat() if season.water else None, "tile": season.tile}
    water = {"water": season.water.ndmi} if season.water else {}
    return kept_files.keep(KIND, sv.box_name(bbox), facts, KEEP_DAYS, ndvi=whole, **water)


def ready(bbox: Sequence[float]) -> Optional[Season]:
    """The season kept for this box, or None ("not made yet"). No satellite is read."""
    name = sv.box_name(bbox)
    stamp = kept_files.written(KIND, name)
    if stamp is None:
        return None
    with _held_lock:
        held = _held.get(name)
    if held and held[0] == stamp:
        return held[1]
    kept = kept_files.read(KIND, name)
    if kept is None:
        return None
    facts, arrays = kept
    whole = arrays["ndvi"]
    ndvi = np.where(whole == np.iinfo(np.int16).min, np.nan, whole.astype(np.float32) / STEPS).astype(np.float32)
    season = Season(sv.Grid(facts["crs"], tuple(facts["transform"]), tuple(ndvi.shape[1:])),  # type: ignore[arg-type]
                    tuple(date.fromisoformat(day) for day in facts["days"]), ndvi,
                    date.fromisoformat(facts["newest_pass"]) if facts["newest_pass"] else None,
                    Water(date.fromisoformat(facts["water_day"]), arrays["water"]) if facts["water_day"] else None, facts["tile"])
    with _held_lock:
        while len(_held) >= HELD_MOST:
            _held.pop(next(iter(_held)))
        _held[name] = (stamp, season)
    return season


def refresh(bbox: Sequence[float], today: date) -> Season:
    """The season with every pass until today, kept. The first time reads the whole year. Raises sv.NoPicture."""
    if sv.too_wide(bbox):
        raise sv.NoPicture(sv.too_wide(bbox))
    old = ready(bbox)
    if old and withdrawn_pictures.touch(old.tile, old.days):
        old = None  # one of its days is no longer one to go by: the year is read again
    season = read(bbox, today, old)
    _keep(bbox, season)
    return season


# --- What is read from it --------------------------------------------------------------------------------------


def _whole_days(season: Season) -> list[int]:
    return [i for i in range(len(season.days)) if np.isfinite(season.ndvi[i]).mean() >= WHOLE_FROM]


def whole_days(season: Season) -> list[date]:
    """The days that are a picture of all of the photo, oldest first."""
    return [season.days[i] for i in _whole_days(season)]


def until(season: Season, day: date) -> Season:
    """The season as it stood on `day`, one of its days: what is read from it is then of that day. Without leaf water, which is
    kept for the newest day alone (water_on)."""
    upto = season.days.index(day) + 1
    return replace(season, days=season.days[:upto], ndvi=season.ndvi[:upto], water=None)


def water_on(bbox: Sequence[float], season: Season, day: date) -> Water:
    """The water in the leaves on one of the season's days, read from that day's own pass. Raises sv.NoPicture."""
    if season.water and season.water.day == day:
        return season.water
    # another tile's squares lie elsewhere: its pass of the same day says nothing of these
    passes = [hrefs for on, tile, hrefs in sv.passes_of(search(bbox, day, day), frozenset(), season.tile)
              if on == day and season.tile in (None, tile)]
    if not passes or not {"nir08", "swir16"} <= passes[0].keys():
        raise sv.NoPicture("The satellite's archive holds no leaf water for that day.")
    ndmi, why = _ndmi(passes[0], season.grid, season.ndvi[season.days.index(day)])
    if ndmi is None:
        logger.warning("satellite season: the leaf water of %s could not be read: %s", day, why)
        raise sv.NoPicture("The leaf water of that day could not be read just now.")
    return Water(day, ndmi)


def growth(season: Season) -> Optional[Growth]:
    """From the newest whole look back to the nearest one GROWTH_DAYS before it; None when there are not two such."""
    whole = _whole_days(season)
    if not whole:
        return None
    now = whole[-1]
    near, far = GROWTH_DAYS
    before = next((i for i in reversed(whole) if near <= (season.days[now] - season.days[i]).days <= far), None)
    if before is None:
        return None
    return Growth(season.days[before], season.days[now], season.ndvi[now] - season.ndvi[before])


def between(before: float, now: float) -> float:
    """How much greener a field or a registered parcel became, from its figures on the two days: the difference of the two as they are
    written, so that whoever takes the one from the other finds this. On its farm's card, and on its own map."""
    return round(round(now, 2) - round(before, 2), 2)


def growth_of(line: Sequence[tuple[str, float]], grown: Optional[Growth]) -> Optional[float]:
    """How much greener a field became between the two days of the growth map, from its own year (of_fields), so the card's
    two readings give this figure; None when either day gave it none."""
    figures = dict(line)
    before, now = (figures.get(day.isoformat()) for day in (grown.before, grown.now)) if grown else (None, None)
    return between(before, now) if before is not None and now is not None else None


def of_fields(bbox: Sequence[float], outlines: dict[str, dict[str, Any]]) -> dict[str, list[tuple[str, float]]]:
    """key -> [(day, NDVI)] of each outline, oldest first, on every day the satellite gives it a figure. {} until a season is
    kept."""
    season = ready(bbox)
    return lines_of(season, outlines) if season else {}


def lines_of(season: Season, outlines: dict[str, dict[str, Any]]) -> dict[str, list[tuple[str, float]]]:
    """The same from a season in hand."""
    to_grid = Transformer.from_crs("EPSG:4326", season.grid.crs, always_xy=True).transform
    said: dict[str, list[tuple[str, float]]] = {}
    for key, outline in outlines.items():
        try:
            line = sv.field_through(outline, season.grid, season.ndvi, to_grid)
        except Exception:  # noqa: BLE001 - one outline that cannot be read loses its own line, not every field's
            logger.warning("satellite season: a field's year could not be worked out", exc_info=True)
            continue
        said[key] = [(day.isoformat(), round(float(value), 2)) for day, value in zip(season.days, line) if np.isfinite(value)]
    return said

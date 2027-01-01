"""How each satellite pass over Rwanda saw the ground, sharply, through haze or not at all, kept on our own disk.

To say on which days the satellite saw a place, the cloud map and the haze of every pass over it are looked at: some thirty passes
for two months, some two hundred for a year. The files lie in archives far away, and it took 8 to 10 s for the two months of one
sector and minutes for its year, for each place anew (24 December 2026). What is looked for is one small answer a square, the same for
every place under the pass: so it is worked out once for the whole country and kept, a fraction of a megabyte a pass. From our own
disk the same two months took 0.35 s.

The night's run adds the passes since (add): the newest first, and the days of the 13 months that are still missing as far as its
time goes. Who asks about a place reads what is kept from here and the rest from the archives (place_land), so nothing waits for
the night: the last days are always asked for again.
"""

from __future__ import annotations

import json
import logging
import math
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

import numpy as np
import rasterio
from rasterio.errors import RasterioIOError
from rasterio.warp import transform_bounds

from src.services import kept_files, raster_process, withdrawn_pictures
from src.services import satellite_view as sv
from src.services import sentinel_passes as passes

logger = logging.getLogger(__name__)

COUNTRY = (28.83, -2.87, 30.92, -1.02)  # Rwanda with some 2 km around it: no place lies at the edge of what is kept
SETTLED_DAYS = 4  # an archive gets a pass hours to days after it was flown: the last days are searched again
SEARCH_DAYS = 10  # of one search: some 60 passes over the country
_LIST = "passes.json"
RULE = "2026-12-24"  # how a square is judged (satellite_view.hazy, SCL_UNUSABLE) and written: give it another name when that changes
_STEP = 0.01  # degrees: only how the country's box is written as a grid
_COUNTRY_GRID: passes.GridParts = ("EPSG:4326", (_STEP, 0.0, COUNTRY[0], 0.0, -_STEP, COUNTRY[3]),
                                   (math.ceil((COUNTRY[3] - COUNTRY[1]) / _STEP), math.ceil((COUNTRY[2] - COUNTRY[0]) / _STEP)))


@dataclass(frozen=True)
class Known:
    """The passes over the country from `since` to `until`, newest first; every day between was searched in both archives."""

    since: date
    until: date
    passes: tuple[passes.Pass, ...]


def _folder() -> Path:
    return kept_files.ROOT / "clear-days" / RULE


def _file(one: passes.Pass) -> Path:
    return _folder() / one.tile / f"{one.name}.tif"


_held: Optional[tuple[float, Known]] = None
_held_lock = threading.Lock()


def known() -> Optional[Known]:
    """The kept list, or None before the first run."""
    global _held
    path = _folder() / _LIST
    try:
        written = path.stat().st_mtime
        with _held_lock:
            if _held is not None and _held[0] == written:
                return _held[1]
            facts = json.loads(path.read_text())
            got = Known(date.fromisoformat(facts["since"]), date.fromisoformat(facts["until"]), tuple(
                passes.Pass(date.fromisoformat(day), tile, name, far, near) for day, tile, name, far, near in facts["passes"]))
            _held = (written, got)
            return got
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError):
        logger.warning("clear days: the kept list of passes could not be read; the archives are asked", exc_info=True)
        return None


def _write(it: Known) -> None:
    path = _folder() / _LIST
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(f".{os.getpid()}.part")
    part.write_text(json.dumps({"since": it.since.isoformat(), "until": it.until.isoformat(), "passes": [
        [one.day.isoformat(), one.tile, one.name, one.far, one.near] for one in it.passes]}, separators=(",", ":")))
    part.replace(path)


def kept(one: passes.Pass) -> Optional[str]:
    """Where the squares this pass saw sharply are kept, or None."""
    path = _file(one)
    return str(path) if path.exists() else None


def squares(path: str, grid: passes.GridParts) -> np.ndarray:
    """In a raster worker: the squares of a place's grid that a kept pass saw sharply."""
    finer = passes.finer_than(grid)
    with rasterio.open(path) as src:
        return passes.sharp_of(passes.laid(src, grid, finer), finer)


# --- Made at night ----------------------------------------------------------------------------------------------------


def _make(one: passes.Pass, path: str, env: dict[str, Any]) -> Optional[str]:
    """In a raster worker: work out what the pass saw sharply over the country and keep it. Returns why it could not be."""
    try:
        with rasterio.Env(**env):
            # over so much ground the far archive's own 20 m squares are less to fetch: 35 MB a pass against 240
            how, crs, transform = passes.seen(one, _COUNTRY_GRID, lambda clear, *_: bool(clear.any()), near_first=False)
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            made = f"{path}.{os.getpid()}.part"
            with rasterio.open(made, "w", driver="GTiff", width=how.shape[1], height=how.shape[0], count=1, dtype="uint8", nbits=2, tiled=True,
                               blockxsize=256, blockysize=256, compress="DEFLATE", crs=crs, transform=transform) as out:
                out.write(how, 1)
            with rasterio.open(made) as written:  # on a full disk a file is cut off without an error, and reads 0: nothing seen
                if not np.array_equal(written.read(1), how):
                    raise OSError("what was written is not what was read; is the disk full?")
            os.replace(made, path)
        return None
    except Exception as why:  # noqa: BLE001 - a worker returns what happened; the caller logs it
        Path(f"{path}.{os.getpid()}.part").unlink(missing_ok=True)
        return passes.told(why)


def drop(one: passes.Pass, path: str) -> None:
    """A kept file that cannot be read goes, and the next night makes it again."""
    Path(path).unlink(missing_ok=True)
    logger.warning("clear days: what was kept of %s could not be read; it is made again", one.name)


def _searched(since: date, today: date) -> Known:
    """Every pass over the country in these days; `until` ends before the first stretch that one of the archives did not answer."""
    starts = [since + timedelta(days=at) for at in range(0, (today - since).days + 1, SEARCH_DAYS)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        answers = list(pool.map(lambda start: passes.search(COUNTRY, start, min(today, start + timedelta(days=SEARCH_DAYS - 1))), starts))
    until = next((start - timedelta(days=1) for start, (_, both) in zip(starts, answers) if not both), today)
    return Known(since, until, tuple(one for found, _ in reversed(answers) for one in found))


def add(first: date, today: date, budget_s: float, *, clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """Look for the passes since the last run, and keep what each saw, one after the other, newest first, until the time is up: what is left is made the
    next night. `first`: the oldest day anybody asks for; what is older is let go. Returns {"passes": known in all, "made",
    "failed": [names], "left": not made yet, "until"}. An archive that does not answer leaves the list as far as it was, and `until`
    says so (behind). Raises satellite_view.NoPicture when there is no list yet and none could be made."""
    started, before = clock(), known()
    whole = before is None or before.since > first or before.until < first
    since = first if before is None or whole else max(first, before.until - timedelta(days=SETTLED_DAYS))
    try:
        new = _searched(since, today)
    except sv.NoPicture:
        if before is None or whole:
            raise
        new = Known(since, since - timedelta(days=1), ())
    if before is None or whole:
        if new.until < since:
            raise sv.NoPicture("The archives' lists of satellite passes could not be read just now.")
        now = Known(first, new.until, new.passes)
    else:
        # by one archive alone a pass can be missing, go by its other name, or lack its second half: what was known stays as it was
        alone = new.until < today
        stay = tuple(one for one in before.passes if first <= one.day and (one.day < since or alone))
        there = {_which(one) for one in stay}
        both = sorted((*(one for one in new.passes if _which(one) not in there), *stay), key=lambda one: one.day, reverse=True)
        now = Known(first, max(new.until, min(before.until, today)), tuple(both))
    _write(now)
    missing = [one for one in now.passes if kept(one) is None]
    made, failed = 0, []
    for one in missing:
        if clock() - started > budget_s:
            break
        try:
            why = raster_process.run(_make, passes.signed(one), str(_file(one)), passes.READ_ENV)
        except Exception as stopped:  # noqa: BLE001 - it took too long, or its worker died: that pass, not the night
            why = passes.told(stopped)
        raster_process.fresh()  # a clear tile takes 0.5 GB, and a worker that made five of them had grown to 1.1 (2026-12-24)
        made += why is None
        if why is not None:
            failed.append(one.name)
            logger.warning("clear days: %s could not be made: %s", one.name, why)
    _let_go({one.name for one in now.passes})
    return {"passes": len(now.passes), "made": made, "failed": failed, "left": len(missing) - made - len(failed), "until": now.until.isoformat()}


def behind(night: dict[str, Any], today: date) -> Optional[str]:
    """What is wrong when the kept maps no longer keep up with the satellites, or None. One pass that cannot be read is not: it is
    tried again each night, and a question reads it from the archives."""
    until = date.fromisoformat(night["until"])
    if (today - until).days > SETTLED_DAYS:
        return f"one of the two archives has not answered for the days since {until}"
    if len(night["failed"]) > max(3, night["made"]):
        return f"{len(night['failed'])} passes could not be read, and {night['made']} could"
    return None


def _let_go(names: set[str]) -> None:
    """Clear what is kept of passes that are no longer on the list, and what a stopped run left half written."""
    for path in _folder().glob("*/*"):
        if path.suffix != ".tif" or path.stem not in names:
            path.unlink(missing_ok=True)
    for other in _folder().parent.iterdir():  # made by another rule
        if other.name != RULE:
            shutil.rmtree(other) if other.is_dir() else other.unlink(missing_ok=True)


def _which(one: passes.Pass) -> tuple[str, str, date]:
    return one.name.split("_")[0], one.tile, one.day


def over(outline_box: Sequence[float], since: date, until: date) -> tuple[list[passes.Pass], list[tuple[date, date]]]:
    """(the known passes of these days that may have seen the box, the days that must be asked of the archives)."""
    have = known()
    settled = have.until - timedelta(days=SETTLED_DAYS) if have else None
    if have is None or settled is None or since > settled or until < have.since:
        return [], [(since, until)]
    start, end = max(since, have.since), min(until, settled)
    rest = [(since, start - timedelta(days=1))] if since < start else []
    rest += [(end + timedelta(days=1), until)] if end < until else []
    there = withdrawn_pictures.kept(have.passes, lambda one: one.name)
    return [one for one in there if start <= one.day <= end and _touches(one, outline_box)], rest


_boxes: dict[str, tuple[float, float, float, float]] = {}  # a tile's part of the country never moves


def _touches(one: passes.Pass, box: Sequence[float]) -> bool:
    if one.tile not in _boxes:
        path = kept(one)
        if path is None:
            return True  # not made yet: reading it says so
        try:
            with rasterio.open(path) as src:
                _boxes[one.tile] = transform_bounds(src.crs, "EPSG:4326", *src.bounds)
        except RasterioIOError:
            logger.warning("clear days: %s could not be opened", path, exc_info=True)
            return True
    west, south, east, north = _boxes[one.tile]
    return not (box[2] < west or box[0] > east or box[3] < south or box[1] > north)

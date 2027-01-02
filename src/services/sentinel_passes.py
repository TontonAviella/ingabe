"""Sentinel-2's passes and their files, read from the nearest archive that has them.

The same pictures lie in two open archives: Earth Search's in America, which the app has always read, and the Planetary Computer's
in the Netherlands, much nearer to a server in Germany. Measured from there on 24 December 2026: the bands of a cell took 0.7 s
from the near one and 3.1 s from the far one, of a sector 1.9 and 3.4 s.

They hold the same numbers, written in two ways:
- the near one's reflectances stand 1,000 higher, and where that leaves nothing or less (dark water) the far one writes 1;
- the far one's 20 m squares are the average of four of 10 m, rounded. The near one's own 20 m squares are smoothed another way,
  up to 950 off, so they are never read: its 10 m squares are averaged here.
Written like that, three places (squares of 10, 20 and 40 m; 22 files) were the same in every square.

Neither has every pass: in 13 months over Rwanda the near one lacks 13 May 2026 and the far one a tile of 4 December. A pass is
known by its satellite, its tile and its day, for two satellites can see a tile on the same day.
"""

from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Callable, Optional, Sequence

import httpx
import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.io import DatasetReader, MemoryFile
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds
from rasterio.windows import Window

from src.services import planetary_store, satellite_season, web_tls, withdrawn_pictures
from src.services import satellite_view as sv

logger = logging.getLogger(__name__)

NAMES = {"red": "B04", "nir": "B08", "blue": "B02", "scl": "SCL"}
# The two bands of the water in the leaves, 20 m wide in both archives. No list that is kept holds their addresses: each lies beside
# the pass's other files (address).
BESIDE = {"nir08": "B8A", "swir16": "B11"}
OFFSET = 1000  # of the near archive's reflectances, since processing baseline 4 (January 2022)
CLASS_M = 20  # the squares of the scene's class map, and the finest a haze is looked for in
UNSEEN, HAZY, SHARP = 0, 1, 2  # how a pass saw a square: under cloud or not at all, through haze, or sharply
_STRIP = 1024  # rows of a file read in one go
_LINES = 8  # side by side
READ_ENV = {name: value for name, value in sv.READ_ENV.items()
            if name != "CPL_VSIL_CURL_ALLOWED_EXTENSIONS"}  # a near address ends in its token, not in .tif

GridParts = tuple[str, tuple[float, ...], tuple[int, int]]  # as satellite_view.Grid: its zone, its transform, (rows, columns)


@dataclass(frozen=True)
class Pass:
    """One satellite over one tile on one day, and the addresses of its files by NAMES in each archive that has it."""

    day: date
    tile: str
    name: str
    far: dict[str, str]
    near: dict[str, str]


# --- Which there are ------------------------------------------------------------------------------------------------


def _near_items(bbox: Sequence[float], since: date, until: date) -> list[dict[str, Any]]:
    answer = httpx.post(f"{planetary_store.API}/stac/v1/search", timeout=httpx.Timeout(30.0, connect=10.0), headers={"User-Agent": "mundi.ai/1.0"}, json={
        "collections": ["sentinel-2-l2a"], "bbox": list(bbox), "limit": 1000,
        "datetime": f"{since.isoformat()}T00:00:00Z/{until.isoformat()}T23:59:59Z"}, verify=web_tls.context())
    answer.raise_for_status()
    return answer.json()["features"]


def _near_pass(item: dict[str, Any]) -> tuple[tuple[str, str, str], str, dict[str, str]]:
    """((satellite, tile, day), when it was processed, its files), from an item named like
    S2C_MSIL2A_20261127T081301_R078_T35MRT_20261127T114004."""
    satellite, _, _, _, tile, processed = str(item["id"]).split("_")
    return ((satellite, tile[1:], str(item["properties"]["datetime"])[:10]), processed,
            {name: item["assets"][asset]["href"] for name, asset in NAMES.items()})


def paired(far: Sequence[dict[str, Any]], near: Sequence[dict[str, Any]]) -> list[Pass]:
    """The passes of both archives' lists, newest first, a day's later one before its earlier one."""
    found: dict[tuple[str, str, str], list[tuple[str, dict[str, str]]]] = {}
    when: dict[tuple[str, str, str], str] = {}
    for item in far:
        for day, tile, hrefs in sv.scenes_of([item]):
            key = (str(item["id"]).split("_")[0], tile, day.isoformat())
            if any(item["id"] == name for name, _ in found.setdefault(key, [])):
                continue
            found[key].append((str(item["id"]), {name: hrefs[name] for name in NAMES}))
            when[key] = str(item["datetime"])
    also: dict[tuple[str, str, str], tuple[str, dict[str, str], str]] = {}
    for item in near:
        if float(item["properties"].get("s2:processing_baseline") or 0) < 4:
            continue  # its reflectances stand on another foot
        key, processed, files = _near_pass(item)
        if key not in also or processed > also[key][0]:  # one processed again is there twice
            also[key] = (processed, files, str(item["properties"]["datetime"]))
    passes: list[tuple[str, Pass]] = []
    for key, scenes_of_it in found.items():
        both = also.get(key) if len(scenes_of_it) == 1 else None  # of two halves of a pass nothing says which is which
        for name, files in scenes_of_it:
            passes.append((when[key], Pass(date.fromisoformat(key[2]), key[1], name, files, both[1] if both else {})))
    for key, (_, files, taken) in also.items():
        if key not in found:
            passes.append((taken, Pass(date.fromisoformat(key[2]), key[1], "_".join((key[0], key[1], key[2].replace("-", ""), "near")), {}, files)))
    return [one for _, one in sorted(passes, key=lambda it: (it[0][:16], it[1].name), reverse=True)]


_PATIENCE_S = 5.0  # a search that failed sooner costs nothing to ask again
_SILENT_S = 120.0  # an archive that let a search wait for nothing is left out this long: a question asks for the last days three times
_silent: dict[str, float] = {}  # until when
# A satellite passes over any ground every two to three days: an archive that answers with nothing for so many days has not looked. Such
# an answer was kept as the truth, and a place had no clear day for the 45 days it is kept (found in the review of 2027-01-02).
NO_PASS_DAYS = 12


class Silent(Exception):
    """The archive did not answer a search a short while ago."""


def _asked(archive: str, other: str, look: Callable[..., list[dict[str, Any]]], bbox: Sequence[float], since: date, until: date) -> list[dict[str, Any]]:
    """What an archive's search gives. One that has just been silent is not waited for again, unless the other one is silent too."""
    begun = time.monotonic()
    if begun < _silent.get(archive, 0.0) and begun >= _silent.get(other, 0.0):
        raise Silent(f"the {archive} archive did not answer a short while ago")
    try:
        found = look(bbox, since, until)
    except Exception:
        if time.monotonic() - begun > _PATIENCE_S:
            _silent[archive] = time.monotonic() + _SILENT_S
        raise
    if not found and (until - since).days >= NO_PASS_DAYS:
        raise sv.NoPicture("The satellite's pictures could not be searched just now.")
    return found


def search(bbox: Sequence[float], since: date, until: date) -> tuple[list[Pass], bool]:
    """(every pass over the box in these days, whether both archives answered). Raises satellite_view.NoPicture when neither did."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        far = pool.submit(_asked, "far", "near", satellite_season.search, bbox, since, until)
        near = pool.submit(_asked, "near", "far", _near_items, bbox, since, until)
    if (why := near.exception()) is not None:
        logger.warning("sentinel passes: the near archive could not be searched: %s: %s", type(why).__name__, why)
        return paired(far.result(), []), False
    if (why := far.exception()) is not None:
        logger.warning("sentinel passes: the far archive could not be searched: %s: %s", type(why).__name__, why)
        return paired([], _stand(near.result())), False
    return paired(far.result(), _stand(near.result())), True


def _stand(near: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Without the pictures ESA has taken back (the far archive's search leaves them out itself)."""
    return withdrawn_pictures.kept(near, lambda item: item["id"])


def signed(one: Pass) -> Pass:
    """The pass with the near archive's key on its addresses: good for most of an hour, so ask just before reading. Without a key
    the near archive is left out, where the far one has the pass."""
    near = {name: planetary_store.signed(href) for name, href in one.near.items()}
    return replace(one, near={} if one.far and any(near[name] == href and planetary_store.needs_key(href) for name, href in one.near.items()) else near)


# --- Reading them, in a raster worker --------------------------------------------------------------------------------


def told(why: Exception) -> str:
    """An error in words for the log, without the key an address may carry."""
    return re.sub(r"\?[^\s'\"]+", "", f"{type(why).__name__}: {why}")


def folded(values: np.ndarray, by: int) -> np.ndarray:
    rows, cols = values.shape
    return values.reshape(rows // by, by, cols // by, by)


def laid(src: DatasetReader, grid: GridParts, finer: int = 1) -> np.ndarray:
    """A file on the grid, each square the file's nearest one; 0 where the file holds nothing."""
    zone, transform, (rows, cols) = grid
    with WarpedVRT(src, crs=zone, transform=rasterio.Affine(*transform) * rasterio.Affine.scale(1 / finer), width=cols * finer,
                   height=rows * finer, resampling=Resampling.nearest, src_nodata=0, nodata=0) as on_grid:
        return on_grid.read(1)


def _lay(values: np.ndarray, crs: Any, transform: rasterio.Affine, grid: GridParts, finer: int = 1) -> np.ndarray:
    with MemoryFile() as held:
        with held.open(driver="GTiff", width=values.shape[1], height=values.shape[0], count=1, dtype=values.dtype, crs=crs, transform=transform) as out:
            out.write(values, 1)
        with held.open() as src:
            return laid(src, grid, finer)


def _window(src: DatasetReader, square_m: int, grid: GridParts, wider: int) -> Window:
    """The file's part around the grid, `wider` squares more on each side, in squares of square_m that start where the file's do."""
    across, down = (round(size * src.transform.a / square_m) for size in (src.width, src.height))
    zone, transform, (rows, cols) = grid
    side, left, top = transform[0], transform[2], transform[5]
    west, south, east, north = transform_bounds(zone, src.crs, left, top - rows * side, left + cols * side, top)
    c0, c1 = (int(np.clip(at, 0, across)) for at in ((west - src.transform.c) // square_m - wider, (east - src.transform.c) // square_m + 1 + wider))
    r0, r1 = (int(np.clip(at, 0, down)) for at in ((src.transform.f - north) // square_m - wider, (src.transform.f - south) // square_m + 1 + wider))
    return Window(c0, r0, max(0, c1 - c0), max(0, r1 - r0))  # type: ignore[call-arg]


def _in_strips(href: str, options: dict[str, Any], part: Window, by: int, made: Callable[[np.ndarray], np.ndarray],
               rows: Optional[np.ndarray]) -> np.ndarray:
    """A window, given in squares of `by` x `by` of the file's own, read side by side over several lines to the archive: over one,
    a whole tile took a minute, over eight 16 s. `rows`: those of it that are asked for; a strip without any is left 0."""
    height = _STRIP // by  # they start where the file's own blocks do
    out = np.zeros((part.height, part.width), dtype=np.uint16)

    def strip(first: int) -> None:
        top, end = max(first, part.row_off), min(first + height, part.row_off + part.height)
        here = slice(top - part.row_off, end - part.row_off)
        if rows is not None and not rows[here].any():
            return
        with rasterio.open(href, **options) as src:
            window = Window(part.col_off * by, top * by, part.width * by, (end - top) * by)  # type: ignore[call-arg]
            out[here] = made(src.read(1, window=window))

    firsts = range(part.row_off // height * height, part.row_off + part.height, height)
    sv.in_threads([lambda first=first: strip(first) for first in firsts], READ_ENV, _LINES)
    return out


def _as_far(raw: np.ndarray, by: int) -> np.ndarray:
    """The near archive's 10 m squares in the far one's numbers, `by` x `by` of them averaged, halves up."""
    values = np.where(raw > 0, np.maximum(raw, OFFSET + 1) - OFFSET, 0).astype(np.uint16)
    if by == 1:
        return values
    total, there = folded(values, by).sum(axis=(1, 3), dtype=np.uint32), folded(raw > 0, by).sum(axis=(1, 3), dtype=np.uint32)
    return ((2 * total + there) // np.maximum(2 * there, 1)).astype(np.uint16)


def _read_band(href: str, near: bool, square_m: int, grid: GridParts, wider: int, rows: Optional[np.ndarray] = None, own_m: int = 10
               ) -> tuple[np.ndarray, Any, rasterio.Affine]:
    """A band around the grid in the file's own squares of 10 or 20 m: (its numbers as the far archive writes them, zone, transform).
    own_m: how wide the band's squares are."""
    options: dict[str, Any] = {"overview_level": 0} if square_m > own_m and not near else {}  # the far one's own average of its 10 m squares
    with rasterio.open(href, **options) as src:
        by = round(square_m / src.transform.a)
        part, crs = _window(src, square_m, grid, wider), src.crs
        where = src.transform * rasterio.Affine.scale(by) * rasterio.Affine.translation(part.col_off, part.row_off)
    if part.width == 0 or part.height == 0:
        return np.zeros((1, 1), dtype=np.uint16), crs, where
    return _in_strips(href, options, part, by, (lambda raw: _as_far(raw, by)) if near else (lambda raw: raw), rows), crs, where


def address(files: dict[str, str], name: str) -> Optional[str]:
    """Where one archive has a band of a pass; None where that is not known."""
    if name not in BESIDE:
        return files.get(name)
    path, mark, key = files.get("nir", "").partition("?")  # a near address ends in its key, which is good for its whole folder
    beside = re.sub(r"/B08\.tif$", f"/{BESIDE[name]}.tif", path) if path.endswith("/B08.tif") else re.sub(
        r"/R10m/([^/]+)_B08_10m\.tif$", rf"/R20m/\1_{BESIDE[name]}_20m.tif", path)
    return beside + mark + key if beside != path else None


def _from_either(one: Pass, name: str, read: Callable[[str, bool], Any], near_first: bool = True) -> Any:
    """What read(address, whether it is the near archive's) gives of the first archive that can be read."""
    last: Optional[Exception] = None
    for files, near in sorted(((one.near, True), (one.far, False)), key=lambda way: way[1] != near_first):
        href = address(files, name)
        if href is not None:
            try:
                return read(href, near)
            except Exception as why:  # noqa: BLE001 - the other archive is asked; the last one's reason is raised
                last = why
    raise last or FileNotFoundError(f"no archive has {name} of {one.name}")


def band(one: Pass, name: str, grid: GridParts) -> np.ndarray:
    """A band on the grid, in the numbers the far archive writes; 0 where any part of a square holds nothing. A band of 20 m squares
    gives the four 10 m ones of each the same number."""
    side, own_m = int(grid[1][0]), CLASS_M if name in BESIDE else 10
    values, crs, transform = _from_either(one, name, lambda href, near: _read_band(href, near, max(own_m, min(side, CLASS_M)), grid, 1, own_m=own_m))
    if side <= CLASS_M:
        return _lay(values, crs, transform, grid)
    parts = folded(_lay(values, crs, transform, grid, side // CLASS_M), side // CLASS_M)
    return np.where((parts > 0).all(axis=(1, 3)), parts.mean(axis=(1, 3), dtype=np.float32), 0)


def _classes(href: str, grid: GridParts, wider: int) -> tuple[np.ndarray, Any, rasterio.Affine]:
    with rasterio.open(href) as src:
        part = _window(src, CLASS_M, grid, wider)
        where = src.transform * rasterio.Affine.translation(part.col_off, part.row_off)
        return (src.read(1, window=part) if part.width and part.height else np.zeros((1, 1), dtype=np.uint8)), src.crs, where


def seen(one: Pass, grid: GridParts, enough: Callable[[np.ndarray, Any, rasterio.Affine], bool], near_first: bool = True
          ) -> tuple[np.ndarray, Any, rasterio.Affine]:
    """(how the pass saw the 20 m squares around the grid: UNSEEN, HAZY or SHARP, their zone, their transform), on the file's own
    squares. Clouds are looked at first; when those left not `enough`, nothing is said to be seen."""
    wider = 3  # haze is looked for in the squares around a square (satellite_view.hazy)
    classes, crs, transform = _from_either(one, "scl", lambda href, _: _classes(href, grid, wider))
    clear = np.asarray(np.isin(classes, list(sv.SCL_UNUSABLE), invert=True))
    if not enough(clear, crs, transform):
        return np.zeros(clear.shape, dtype=np.uint8), crs, transform
    rows = np.asarray(clear.any(axis=1))
    rows = rows | np.append(rows[1:], False) | np.append(False, rows[:-1])  # and their neighbours
    blue, _, _ = _from_either(one, "blue", lambda href, near: _read_band(href, near, CLASS_M, grid, wider, rows), near_first)
    how = np.where(sv.hazy(blue, CLASS_M), np.uint8(HAZY), np.uint8(SHARP))
    return np.where(clear & (blue > 0), how, np.uint8(UNSEEN)), crs, transform


def sharp_on(squares: np.ndarray, crs: Any, transform: rasterio.Affine, grid: GridParts) -> np.ndarray:
    """The squares of a place's grid that were seen sharply, from how the 20 m ones were."""
    return sharp_of(_lay(squares, crs, transform, grid, finer_than(grid)), finer_than(grid))


def finer_than(grid: GridParts) -> int:
    return max(1, int(grid[1][0]) // CLASS_M)


def sharp_of(laid_squares: np.ndarray, finer: int) -> np.ndarray:
    """A square wider than 20 m was seen sharply when no part of it was under cloud and half of it or more was free of haze: haze is a
    matter of the ground around a square, and bright roofs and bare soil look like it. Asking it of every part left bare ground out
    of a district by the hundred hectares, and its plants read 0.003 to 0.006 greener than they are (2026-12-24)."""
    if finer == 1:
        return np.asarray(laid_squares == SHARP)
    parts = folded(laid_squares, finer)
    return np.asarray((parts != UNSEEN).all(axis=(1, 3)) & (2 * (parts == SHARP).sum(axis=(1, 3)) >= finer * finer))

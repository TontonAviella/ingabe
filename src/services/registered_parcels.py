"""The registered parcels: the National Land Authority's public parcel map, the smallest level of places below the village, and which
parcel a field lies on.

A parcel is a piece of land with a number (UPI) in the land register; a field is what grows as one. They are not the same: one
parcel can hold five fields, and one field can lie on several parcels. So a field is never given a parcel's size, only said to lie
on it, and nothing here says who owns or rents the land: the public map does not hold that.

The map is asked over the web in squares of about 1.1 km, once for everyone who looks there, and kept on the cache volume. When it
cannot be read again later, what is kept still holds. Switch: REGISTERED_PARCELS (off by default). Rules:
docs/rules/REGISTERED_PARCELS_RULES.md.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable, Hashable, Iterable, Mapping, Optional, Sequence, TypeVar

import httpx
from shapely import STRtree, make_valid
from shapely.affinity import translate
from shapely.errors import ShapelyError
from shapely.geometry import shape
from shapely.ops import polylabel

from src.services import background_jobs, field_facts, ground_area, satellite_view, web_tls

logger = logging.getLogger(__name__)
T = TypeVar("T")
K = TypeVar("K", bound=Hashable)

SERVICE = "https://geodata.rw/server/rest/services/LAISData"
KIGALI = frozenset({"Gasabo", "Kicukiro", "Nyarugenge"})  # one layer for the three
SOURCE = "National Land Authority's parcel map"
MIN_SHARE = 0.05  # of a field: with less than this on a parcel, the two maps' lines only fail to meet
WHOLE_SHARE = 0.95  # and so a field with this much of it on one parcel lies on that parcel
LINES_M = 2.0  # how far these lines and a drone photo may lie apart: measured on one farm, the rules say how
PAGE = 2000  # the most the service gives at once
MOST_PARCELS = 10_000  # a square of farm land holds up to about a thousand parcels, one of the city some thousands
TIMEOUT_S = 20  # without a sign of the service
DEADLINE_S = 60  # for a whole answer: one that trickles in would hold the line for everybody
WAIT_S = 25  # as long as somebody is left waiting: the page itself waits 30 s. The reading goes on for whoever asks next
AWAY_S = 60  # after a failure the service is left alone this long: everyone who looks at a map would ask it again
KEPT_DAYS = 30  # land is divided and sold: read again after this
CLEARED_DAYS = 180  # nobody looked there for so long: while the map is away an old square is better than none
MOST_KEPT = 5_000  # files; Rwanda is about 21,000 squares, and somebody can look at all of them
BORDER_DEG = 0.002  # our district borders run up to some 70 m beside the register's: a district this near is asked too
SQUARES_A_DEGREE = 100  # the map is read in squares of a hundredth of a degree
MAX_SQUARES = 40  # for one photo: 6 by 6 km

NOT_NOW = "The land register's map is not answering just now. Try again in a minute."
NO_NUMBER = "A parcel number looks like 3/01/11/04/1554: province, district, sector, cell and the parcel's own number."
NO_SUCH = "The land register's map has no parcel {}."

_LABEL_DEG = 1e-6  # a number's place in its parcel, to about 10 cm
_AWAY = [(LINES_M * math.cos(k * math.pi / 4), LINES_M * math.sin(k * math.pi / 4)) for k in range(8)]
_FORM = "3"  # of a kept file, part of its name: raise it when `_parcel` keeps something else, so no older file is read
_KEEP_DIR = Path(os.environ.get("REGISTERED_PARCELS_CACHE_DIR", "/tmp/ingabe_cache/registered_parcels"))

# The districts by the first two parts of a parcel's number, as the National Institute of Statistics numbers them.
_DISTRICTS = {
    "1": ("Nyarugenge", "Gasabo", "Kicukiro"),
    "2": ("Nyanza", "Gisagara", "Nyaruguru", "Huye", "Nyamagabe", "Ruhango", "Muhanga", "Kamonyi"),
    "3": ("Karongi", "Rutsiro", "Rubavu", "Nyabihu", "Ngororero", "Rusizi", "Nyamasheke"),
    "4": ("Rulindo", "Gakenke", "Musanze", "Burera", "Gicumbi"),
    "5": ("Rwamagana", "Nyagatare", "Gatsibo", "Kayonza", "Kirehe", "Ngoma", "Bugesera"),
}
_NUMBER = re.compile(r"(?<![\d/])([1-5])\s*/\s*(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{1,6})(?![\d/])")
_USE_CODE = re.compile(r"^[A-Z]+\d*[A-Z]*-")  # "A1-Agriculture zone": the zone's code before its name

Square = tuple[int, int]  # its west and south sides, in hundredths of a degree


class NotRead(RuntimeError):
    """The parcel map gave no answer that can be used."""


@dataclass(frozen=True)
class Parcels:
    read_on: date
    features: list[dict[str, Any]]  # GeoJSON; properties: what _parcel keeps


def enabled() -> bool:
    """REGISTERED_PARCELS: 1/true/yes shows the registered parcels (default off: their routes answer 404)."""
    return os.environ.get("REGISTERED_PARCELS", "0").strip().lower() in {"1", "true", "yes"}


def numbers_in(text: str) -> list[str]:
    """The parcel numbers in a text, each once, as the register writes them: "3/1/11/4/1554" is 3/01/11/04/1554."""
    found = (f"{province}/{int(district):02}/{int(sector):02}/{int(cell):02}/{int(own)}"
             for province, district, sector, cell, own in _NUMBER.findall(text))
    return list(dict.fromkeys(found))


def district_of(upi: str) -> Optional[str]:
    """The district that a parcel's number names; None when there is no such district."""
    province, district = upi.split("/")[:2]
    names = _DISTRICTS.get(province, ())
    return names[int(district) - 1] if 0 < int(district) <= len(names) else None


def squares(bounds: Sequence[float]) -> Optional[list[Square]]:
    """The squares of the map that a box (west, south, east, north) lies in; None when it is wider than one photo."""
    west, south, east, north = (math.floor(v * SQUARES_A_DEGREE) for v in bounds)
    if (east - west + 1) * (north - south + 1) > MAX_SQUARES:
        return None
    return [(x, y) for x in range(west, east + 1) for y in range(south, north + 1)]


def bounds_of(square: Square) -> tuple[float, float, float, float]:
    x, y = square
    return x / SQUARES_A_DEGREE, y / SQUARES_A_DEGREE, (x + 1) / SQUARES_A_DEGREE, (y + 1) / SQUARES_A_DEGREE


def on_earth(square: Square) -> bool:
    x, y = square
    return -180 * SQUARES_A_DEGREE <= x < 180 * SQUARES_A_DEGREE and -90 * SQUARES_A_DEGREE <= y < 90 * SQUARES_A_DEGREE


def border_box(square: Square) -> tuple[float, float, float, float]:
    """The box in which a district must lie to be asked about this square."""
    west, south, east, north = bounds_of(square)
    return west - BORDER_DEG, south - BORDER_DEG, east + BORDER_DEG, north + BORDER_DEG


def _size(area_m2: float) -> str:
    """A parcel's size as fields' sizes are said, to compare them, and to the square metre as the register has it."""
    said, exact = field_facts.area_said(area_m2 / 10_000), f"{area_m2:,.0f} m²"
    return exact if said.endswith("m²") else f"{said} ({exact})"


def _parcel(feature: dict[str, Any]) -> Optional[dict[str, Any]]:
    """A parcel as it is kept; None for a row without a number or an outline that can be drawn. `number` is the last part of its UPI, which is what
    tells neighbours apart; `at` is where on it that number is written; `farm`: whether the land use plan has it as farm land, None
    where the map does not say (Kigali)."""
    said, geometry = feature.get("properties") or {}, feature.get("geometry") or {}
    if not said.get("upi") or geometry.get("type") not in ("Polygon", "MultiPolygon"):
        return None
    upi, size, zone = str(said["upi"]).strip(), said.get("size"), str(said.get("main_zoning") or "").strip()
    try:
        whole = ground_area.pieces(make_valid(shape(geometry)))
        at = polylabel(whole[0], _LABEL_DEG) if whole else shape(geometry).centroid
        if at.is_empty:
            return None
    except (ShapelyError, KeyError, IndexError, TypeError, ValueError):  # corners that are missing or no numbers
        return None
    return {"type": "Feature", "geometry": geometry,
            "properties": {"upi": upi, "number": upi.rsplit("/", 1)[-1],
                           **{level: said.get(level) for level in ("village", "cell", "sector", "district")},
                           "use": _USE_CODE.sub("", zone) or None, "farm": bool(re.match(r"A\d", zone)) if zone else None,
                           "area_m2": round(float(size), 1) if size is not None else None,
                           "size": _size(float(size)) if size else None, "at": [round(at.x, 6), round(at.y, 6)]}}


_away: dict[str, float] = {}  # until when it is left alone, by layer; "" for all of them
_asking = ThreadPoolExecutor(2, thread_name_prefix="land-register")  # a public service: two questions at once, whoever asks


def _answer(client: httpx.Client, url: str, asked: dict[str, Any], until: float) -> dict[str, Any]:
    """One answer of the service, whole and in time."""
    parts = []
    with client.stream("GET", url, params=asked) as answer:
        answer.raise_for_status()
        for part in answer.iter_bytes():
            parts.append(part)
            if time.monotonic() > until:
                raise httpx.ReadTimeout("the answer takes too long")
    said = json.loads(b"".join(parts))
    if not isinstance(said, dict) or not isinstance(said.get("features"), list):  # a refusal comes with status 200
        raise NotRead("the parcel map refused the question")
    if not all(isinstance(row, dict) and "upi" in (row.get("properties") or {}) for row in said["features"]):
        raise NotRead("the parcel map's rows have another form")
    return said


def _ask(district: str, **which: Any) -> list[dict[str, Any]]:
    """Every parcel of the public map of a district that `which` picks. NotRead when any part is missing: half a map would say of a
    field that it lies on no parcel. Only _asked's two threads call this."""
    layer, zone = ("Kigali_Parcels/FeatureServer/11", "") if district in KIGALI else (f"{district}_Parcels_Zoning/FeatureServer/0", ",main_zoning")
    begun = time.monotonic()
    if begun < max(_away.get("", 0.0), _away.get(layer, 0.0)):
        raise NotRead("the parcel map failed a moment ago and is left alone")
    asked = {"where": "1=1", "outSR": 4326, "outFields": f"upi,size,village,cell,sector,district{zone}", "geometryPrecision": 6,
             "orderByFields": "upi", "resultRecordCount": PAGE, "f": "geojson", **which}
    found: list[dict[str, Any]] = []
    rows = 0
    try:
        with httpx.Client(timeout=TIMEOUT_S, headers={"User-Agent": "mundi.ai/1.0"}, verify=web_tls.context()) as client:
            while rows < MOST_PARCELS:
                said = _answer(client, f"{SERVICE}/{layer}/query", {**asked, "resultOffset": rows}, begun + DEADLINE_S)
                page = said["features"]
                rows += len(page)
                found += [p for p in map(_parcel, page) if p]
                # it says that there is more in one of two places, by its version; a full page is asked on without that
                more = said.get("exceededTransferLimit") or (said.get("properties") or {}).get("exceededTransferLimit")
                if more and not page:
                    raise NotRead("the parcel map has more and does not give it")
                if not more and len(page) < PAGE:
                    break
            else:
                raise NotRead(f"more than {MOST_PARCELS} parcels in one square")
    except (httpx.HTTPError, ValueError, NotRead) as why:
        # a service that is not there is left alone; one map of it that fails, or one square too heavy for it, does not close the others
        gone = isinstance(why, (httpx.NetworkError, httpx.ConnectTimeout)) or (
            isinstance(why, httpx.HTTPStatusError) and why.response.status_code in (502, 503))
        _away["" if gone else layer] = time.monotonic() + AWAY_S
        raise NotRead(f"the parcel map could not be read: {type(why).__name__}: {why}") from why
    if len(found) < rows:
        logger.warning("registered parcels: %d of %d rows of %s have no number or no outline", rows - len(found), rows, layer)
        if not found:  # there are parcels, and none can be shown: that is not "no parcels here"
            raise NotRead("no row of the parcel map has an outline that can be drawn")
    return found


def _in_turn(until: float, work: Callable[..., T], *args: Any) -> T | NotRead:
    """The work once its turn comes, unless whoever asked has given up by then: the line would be full of questions nobody waits for."""
    if time.monotonic() > until:
        return NotRead("its turn came too late")
    try:
        return work(*args)
    except NotRead as why:
        return why  # given back, not raised: with nobody left to hear it, it would be logged as an error of ours


async def _asked(what: str, work: Callable[..., T], *args: Any) -> T:
    """What `work` reads from the service: once for however many ask at a time, and in line behind the two questions before it."""
    async def run() -> T | NotRead:
        return await asyncio.get_running_loop().run_in_executor(_asking, _in_turn, time.monotonic() + WAIT_S, work, *args)

    try:
        said = await background_jobs.shared(f"registered-parcels:{what}", run, wait_s=WAIT_S)
    except background_jobs.StillRunning as why:
        raise NotRead("the parcel map takes long; what it is reading is kept for whoever asks next") from why
    if isinstance(said, NotRead):
        raise NotRead(str(said)) from said
    return said


def read(square: Square, districts: Iterable[str]) -> list[dict[str, Any]]:
    """Every parcel that touches the square, from the public map of the districts it lies in."""
    maps = {"Kigali" if district in KIGALI else district: district for district in sorted(districts)}
    box = ",".join(f"{v:.7f}" for v in bounds_of(square))
    found = [p for district in maps.values()
             for p in _ask(district, geometry=box, geometryType="esriGeometryEnvelope", inSR=4326, spatialRel="esriSpatialRelIntersects")]
    once = {p["properties"]["upi"]: p for p in found}
    return [once[upi] for upi in sorted(once)]


def _path(name: str) -> Path:
    return _KEEP_DIR / f"{name}.{_FORM}.json"


def _name(square: Square) -> str:
    return "square_{}_{}".format(*square)


def _kept(name: str) -> Optional[Parcels]:
    try:
        said = json.loads(_path(name).read_text())
        return Parcels(date.fromisoformat(said["read_on"]), said["features"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("registered parcels: the kept file %s could not be read; asking again", name, exc_info=True)
        return None


def kept(square: Square) -> Optional[Parcels]:
    """What was read of this square before, however old; None when nothing is kept."""
    return _kept(_name(square))


_cleared_at: Optional[float] = None


def _clear() -> None:
    """Once a day: files nobody wrote for CLEARED_DAYS, and the oldest ones beyond MOST_KEPT."""
    global _cleared_at
    if _cleared_at is not None and time.monotonic() - _cleared_at < 86_400:
        return
    _cleared_at = time.monotonic()
    written = []
    for path in (*_KEEP_DIR.glob("*.json"), *_KEEP_DIR.glob("*.part")):
        try:
            written.append((path.stat().st_mtime, path))
        except FileNotFoundError:  # another process cleared it, or finished writing it
            continue
    for k, (at, path) in enumerate(sorted(written, reverse=True)):
        if k >= MOST_KEPT or time.time() - at > CLEARED_DAYS * 86_400:
            path.unlink(missing_ok=True)


def _keep(name: str, parcels: Parcels) -> None:
    path = _path(name)
    half = path.with_suffix(f".{uuid.uuid4().hex[:8]}.part")  # another process can be keeping it at once
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        half.write_text(json.dumps({"read_on": parcels.read_on.isoformat(), "features": parcels.features}, separators=(",", ":")))
        half.replace(path)
        _clear()
    except OSError:  # the parcels hold all the same
        logger.exception("registered parcels: what was read could not be kept")


def _of_cell(upi: str) -> Path:
    """Where the squares are noted that hold parcels of the same cell: a parcel is found by its number without asking again."""
    return _KEEP_DIR / "cells" / "-".join(upi.split("/")[:-1])


def _note_cells(square: Square, features: Sequence[dict[str, Any]]) -> None:
    try:
        for cell in {_of_cell(upi) for p in features if numbers_in(upi := p["properties"]["upi"]) == [upi]}:
            cell.mkdir(parents=True, exist_ok=True)
            (cell / _name(square)).touch()
    except OSError:
        logger.exception("registered parcels: the cells of a square could not be noted")


def fresh(parcels: Optional[Parcels], today: date) -> bool:
    return parcels is not None and today - parcels.read_on < timedelta(days=KEPT_DAYS)


def _read_and_keep(square: Square, districts: Sequence[str], today: date) -> Parcels:
    now = Parcels(today, read(square, districts))
    _keep(_name(square), now)
    _note_cells(square, now.features)
    return now


async def _or_before(before: Optional[Parcels], what: str, work: Callable[..., T], *args: Any) -> T | Parcels:
    """What the service says now; while it cannot be read, what was read of it before. NotRead without that."""
    try:
        return await _asked(what, work, *args)
    except NotRead as why:
        if before is None:
            raise
        logger.warning("registered parcels: %s was not read again (%s); what was read on %s holds", what, why, before.read_on)
        return before


async def of_square(square: Square, districts: Callable[[], Awaitable[Sequence[str]]], today: date) -> Parcels:
    """The parcels of one square: what is kept, or read now from the maps of the `districts` it lies in. NotRead without either."""
    before = await asyncio.to_thread(kept, square)
    if before is not None and fresh(before, today):
        return before
    if not (lies_in := await districts()):  # outside Rwanda, or its borders are not loaded: nothing is read, so nothing is kept
        return Parcels(today, [])
    return await _or_before(before, _name(square), _read_and_keep, square, lies_in, today)


def joined(parts: Sequence[Parcels]) -> Parcels:
    """Squares side by side as one map, each parcel once: one that lies across a side is in both. As old as its oldest square."""
    once = {p["properties"]["upi"]: p for part in parts for p in part.features}
    return Parcels(min(part.read_on for part in parts), list(once.values()))


def kept_within(bounds: Sequence[float]) -> Optional[Parcels]:
    """What is kept of a box, without asking the map; None unless all of it is."""
    there = []
    for square in squares(bounds) or ():
        if (part := kept(square)) is None:
            return None
        there.append(part)
    return joined(there) if there else None


def _kept_one(upi: str, today: date) -> Optional[Parcels]:
    """The parcel from the squares its cell is noted in, or from when it was asked for alone; the newest that is kept."""
    noted, newest = _of_cell(upi), None
    for name in [*sorted(p.name for p in (noted.iterdir() if noted.is_dir() else ())), _alone(upi)]:
        there = _kept(name)
        one = next((p for p in there.features if p["properties"]["upi"] == upi), None) if there else None
        if there and one and (newest is None or there.read_on > newest.read_on):
            newest = Parcels(there.read_on, [one])
            if fresh(newest, today):
                break
    return newest


def _alone(upi: str) -> str:
    return "parcel_" + upi.replace("/", "-")


def _look_up(district: str, upi: str, today: date) -> Optional[Parcels]:
    one = next((parcel for parcel in _ask(district, where=f"upi='{upi}'") if parcel["properties"]["upi"] == upi), None)
    if one is None:
        return None
    _keep(_alone(upi), now := Parcels(today, [one]))
    return now


async def find(upi: str, today: date) -> Optional[Parcels]:
    """The one parcel with this number (numbers_in), from what is kept or else asked for; None when the map has none. NotRead when
    it is not kept and the map is away."""
    # it goes into the register's own question: anything but a number could change that question, and one the register refuses
    # leaves its map alone for a minute, for everybody
    district = district_of(upi) if numbers_in(upi) == [upi] else None
    if district is None:
        return None
    before = await asyncio.to_thread(_kept_one, upi, today)
    if fresh(before, today):
        return before
    return await _or_before(before, upi, _look_up, district, upi, today)


def named(upi: str) -> str:
    """What a parcel is called beside places of other kinds."""
    return f"Parcel {upi}"


async def unit(upi: str, today: date) -> dict[str, Any]:
    """The parcel as the units of the country are given (admin_boundaries.resolve_admin_geometry): the level below the village. With
    `parcel`, what the register says of it, and `read_on`; or why there is none, in words for the reader (`away`: only for now)."""
    if not enabled():
        return {"status": "error", "error": "There are no registered parcels here."}
    if numbers_in(upi) != [upi]:
        return {"status": "error", "error": NO_NUMBER}
    try:
        found = await find(upi, today)
    except NotRead as why:
        logger.warning("registered parcel by its number: %s", why)
        return {"status": "error", "away": True, "place": named(upi), "error": f"I could not look up {named(upi).lower()}. {NOT_NOW}"}
    if found is None:
        return {"status": "error", "place": named(upi), "error": NO_SUCH.format(upi)}
    one = found.features[0]
    said = one["properties"]
    return {"status": "success", "admin_level": "parcel", "admin_name": upi, "geometry": one["geometry"], "parcel": said,
            "within": {level: said[level] for level in ("village", "cell", "sector", "district") if said[level]},
            "read_on": found.read_on}


def told(parcels: Parcels) -> dict[str, Any]:
    """The parcels as the app sends them, with the day they were read and how far their lines may be off. `too_small`: under how many
    square metres the satellite has nothing of a parcel, and how that is said; the page keeps no such limit of its own."""
    return {"type": "FeatureCollection", "features": parcels.features, "read_on": parcels.read_on.isoformat(), "source": SOURCE, "lines_m": LINES_M,
            "too_small": {"under_m2": satellite_view.MIXED_FROM_M2, "says": satellite_view.UNDER_A_SQUARE.format(satellite_view.SQUARE_M).capitalize()}}


@dataclass(frozen=True)
class _Under:
    share: float  # of the field, as the two maps lie
    least: float  # of the field, wherever within LINES_M the photo may lie
    ha: float  # of the field, on this parcel
    parcel: dict[str, Any]

    @property
    def said(self) -> dict[str, Any]:
        return self.parcel["properties"]


class _Ground:
    """The parcels ready to be asked about one field after another."""

    def __init__(self, parcels: Parcels) -> None:
        self._parcels = parcels.features
        self._shapes = [make_valid(shape(p["geometry"])) for p in self._parcels]
        self._tree = STRtree(self._shapes)

    def under(self, outline: dict[str, Any]) -> tuple[list[_Under], list[_Under]]:
        """The parcels a field lies on, the one with most of it first, and those it may only come close to: a drone photo without a
        fixed station is a metre or two off, and a strip that can vanish with that is no part of a field."""
        land = make_valid(shape(outline))
        lat = land.centroid.y
        field = ground_area.in_metres(land, lat)
        if not field.area:
            return [], []
        moved = [translate(field, *away) for away in _AWAY]
        found = []
        for i in self._tree.query(land, predicate="intersects"):
            around = ground_area.in_metres(self._shapes[i], lat)
            share = around.intersection(field).area / field.area
            if share >= MIN_SHARE:
                found.append(_Under(share, min(around.intersection(m).area for m in moved) / field.area, share * field.area / 10_000,
                                    self._parcels[i]))
        found.sort(key=lambda one: (-one.share, one.said["upi"]))
        on = [one for k, one in enumerate(found) if k == 0 or one.least >= MIN_SHARE]
        return on, [one for one in found if one not in on]


def _part(share: float) -> str:
    """A share of a field, no finer than the two maps allow."""
    if share >= WHOLE_SHARE:
        return "nearly all of the field"
    fives = max(round(share * 20) * 5, 5)
    return "about half of the field" if fives == 50 else f"about {fives}% of the field"


def _close(one: _Under, near: list[_Under]) -> Optional[str]:
    if near:
        return f"Close to the line with {' and '.join(n.said['number'] for n in near)}"
    return "Too close to its line to be sure" if one.least < MIN_SHARE else None


def of_field(parcels: Parcels, outline: dict[str, Any]) -> dict[str, Any]:
    """The parcels a field lies on, the one with most of it first, and what its card says: {"parcels": [{"upi", "number", "size", "part",
    "share", "at", "geometry"}], "said", "note"}; `said` and `note` are None when it lies on none."""
    on, near = _Ground(parcels).under(outline)
    if not on:
        return {"parcels": [], "said": None, "note": None}
    listed = [{**{k: one.said[k] for k in ("upi", "number", "size", "at")}, "part": _part(one.share), "share": round(one.share, 3),
               "geometry": one.parcel["geometry"]} for one in on]
    close = _close(on[0], near)
    if len(on) > 1:
        return {"parcels": listed, "said": f"On {len(on)} parcels", "note": close}
    size = on[0].said["size"]
    says = [f"{size} in the land register" if size else "No size in the land register", *([use] if (use := on[0].said["use"]) else [])]
    if on[0].share + sum(n.share for n in near) < WHOLE_SHARE:
        says.append(f"{_part(on[0].share)[0].upper()}{_part(on[0].share)[1:]} is on it")
    return {"parcels": listed, "said": listed[0]["upi"], "note": ". ".join([*says, *([close] if close else [])])}


def lands_said(parcels: Parcels, outlines: Mapping[K, dict[str, Any]]) -> dict[K, str]:
    """The parcels each of these fields lies on, a line for each; a field on none is left out."""
    ground, said = _Ground(parcels), {}
    for field, outline in outlines.items():
        on, near = ground.under(outline)
        if on:
            each = [f"{one.said['upi']} ({_part(one.share)}; the parcel is {one.said['size'] or 'without a size'} in the land register)" for one in on]
            said[field] = ", ".join(each) + (f". {close}" if (close := _close(on[0], near)) else "")
    return said


def by_parcel(parcels: Parcels, fields: Sequence[tuple[dict[str, Any], dict[str, Any]]]) -> list[dict[str, Any]]:
    """The parcels that these fields lie on, for a list that goes by the land: each with its number, its size, how much of it they
    cover (`covered`), and its fields as they were given, with the part of the field that is on it (`part`) and whether most of the
    field is (`most`). In the order of the fields; those on no parcel come last, under a parcel of None. A field with `itself` is the
    parcel, which a photo's answers go by (photo_parcels): it stands with the fields on it and covers nothing."""
    ground, on, covered = _Ground(parcels), {}, {}
    none: list[dict[str, Any]] = []
    for field, outline in fields:
        under = ground.under(outline)[0]
        if itself := field.get("itself"):  # and not under a smaller or larger one that shares its land in the register
            under = [one for one in under if one.said["upi"] == itself] or under[:1]
        if not under:
            none.append({**field, "part": None, "most": True})
        for k, one in enumerate(under):
            upi = one.said["upi"]
            on.setdefault(upi, {"upi": upi, "number": one.said["number"], "size": one.said["size"], "fields": []})["fields"].append(
                {**field, "part": _part(one.share), "most": k == 0})
            if not field.get("itself"):
                covered[upi] = covered.get(upi, 0.0) + one.ha
    return [*({**row, "covered": field_facts.area_said(covered[upi]) if upi in covered else None} for upi, row in on.items()),
            *([{"upi": None, "number": None, "size": None, "covered": None, "fields": none}] if none else [])]

"""Satellite pictures ESA has taken back: our archives go on offering them, and no figure of ours may rest on one.

ESA sometimes withdraws a picture after it was published. The two archives we read copy what ESA publishes and do not take it away
again: on 1 January 2027 five pictures of 20 October 2026 over Rwanda were still in both, and in ESA's own list no more. So each
night ESA's list of the country's pictures is set beside ours (look), and what it lacks is left out of every search of ours (kept).
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable, Iterable, Optional, Sequence, TypeVar

import httpx

from src.services import kept_files, web_tls

logger = logging.getLogger(__name__)

ESA = "https://catalogue.dataspace.copernicus.eu/odata/v1/Products"
DAYS = 90  # looked back each night; what was withdrawn before stays on the list
SETTLED_DAYS = 3  # ESA gives a picture up to 20 hours after it was flown: a newer one that it lacks is late, not withdrawn
BELIEVED = 0.1  # with a larger share of our pictures missing, ESA's list is what is wrong, not our pictures
SILENT_DAYS = 14  # without an answer from ESA for this long the nightly job fails, so that somebody looks
_PAGE, _PAGES = 1000, 10
_SATELLITE, _TILE, _DAY = re.compile(r"^(S2[A-Z])_"), re.compile(r"_T?(\d{2}[A-Z]{3})(?:_|$)"), re.compile(r"_(\d{4})(\d{2})(\d{2})(?:T|_|$)")

Picture = tuple[str, str, str]  # satellite, tile, day
Named = TypeVar("Named")


@dataclass(frozen=True)
class Withdrawn:
    pictures: frozenset[Picture]
    asked: Optional[date]  # when ESA last answered


def which(name: object) -> Optional[Picture]:
    """The picture a name is of, in ESA's way of writing or an archive's: S2B_MSIL2A_20261020T081301_N0513_R078_T35MRT_20261020T114004,
    S2B_35MRT_20261020_0_L2A. None for a name of something else."""
    found = [pattern.search(str(name or "")) for pattern in (_SATELLITE, _TILE, _DAY)]
    if None in found:
        return None
    satellite, tile, day = found
    return satellite.group(1), tile.group(1), "-".join(day.groups())  # type: ignore[union-attr]


_held: Optional[tuple[float, Withdrawn]] = None
_lock = threading.Lock()


def _path():
    return kept_files.ROOT / "withdrawn" / "pictures.json"


def known() -> Withdrawn:
    """The list as the last night left it."""
    global _held
    try:
        written = _path().stat().st_mtime
        with _lock:
            if _held is None or _held[0] != written:
                facts = json.loads(_path().read_text())
                _held = (written, Withdrawn(frozenset((s, t, d) for s, t, d in facts["pictures"]), date.fromisoformat(facts["asked"])))
            return _held[1]
    except FileNotFoundError:
        return Withdrawn(frozenset(), None)


def kept(found: Iterable[Named], name: Callable[[Named], object]) -> list[Named]:
    """What a search found, without the pictures ESA took back."""
    gone = known().pictures
    return [one for one in found if which(name(one)) not in gone]


def touch(tile: Optional[str], days: Iterable[date]) -> bool:
    """Whether something kept of this tile and these days may rest on a picture ESA has taken back since."""
    on = {day.isoformat() for day in days}
    return any(day in on and tile in (None, its) for _, its, day in known().pictures)


def _esa_has(box: Sequence[float], since: date, until: date) -> set[Picture]:
    west, south, east, north = box
    corners = ",".join(f"{x} {y}" for x, y in ((west, south), (east, south), (east, north), (west, north), (west, south)))
    asked: Optional[dict[str, str]] = {
        "$filter": ("Collection/Name eq 'SENTINEL-2' and contains(Name,'MSIL2A') and "
                    f"OData.CSC.Intersects(area=geography'SRID=4326;POLYGON(({corners}))') and "
                    f"ContentDate/Start ge {since.isoformat()}T00:00:00.000Z and ContentDate/Start le {until.isoformat()}T23:59:59.999Z"),
        "$orderby": "ContentDate/Start", "$top": str(_PAGE)}
    url, there = ESA, set()
    with httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0), headers={"User-Agent": "mundi.ai/1.0"}, verify=web_tls.context()) as client:
        for _ in range(_PAGES):
            page = client.get(url, params=asked)
            page.raise_for_status()
            facts: dict[str, Any] = page.json()
            there |= {one for product in facts["value"] if (one := which(product["Name"]))}
            if not facts.get("@odata.nextLink"):
                return there
            url, asked = facts["@odata.nextLink"], None
    raise ValueError(f"ESA's list does not end after {_PAGES} pages")


def look(box: Sequence[float], ours: Iterable[object], today: date) -> Withdrawn:
    """Set ESA's list of a box's pictures beside ours (their names), and keep which of ours it lacks. The box is the whole country's:
    nobody's land is told. Raises httpx.HTTPError when ESA does not answer, and ValueError when its answer cannot be right; the list
    then stays as it was. A picture on the list is asked for again each night, for our own searches leave it out and so never name
    it; one that ESA has given again comes off."""
    since, until = today - timedelta(days=DAYS), today - timedelta(days=SETTLED_DAYS)
    named = {one for name in ours if (one := which(name))} | known().pictures
    have = {one for one in named if since.isoformat() <= one[2] <= until.isoformat()}
    missing = have - _esa_has(box, since, until)
    if len(missing) > BELIEVED * len(have):
        raise ValueError(f"ESA's list lacks {len(missing)} of our {len(have)} pictures: it cannot be whole")
    older = {one for one in known().pictures if one[2] < since.isoformat()}
    now = Withdrawn(frozenset(missing | older), today)
    if new := now.pictures - known().pictures:
        logger.warning("ESA has taken back %d pictures: %s", len(new), ", ".join("_".join(one) for one in sorted(new)))
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(f".{os.getpid()}.part")
    part.write_text(json.dumps({"asked": today.isoformat(), "pictures": sorted(now.pictures)}))
    part.replace(path)
    return now

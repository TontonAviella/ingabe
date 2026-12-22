"""What two open sources say of the place a photo was taken: its soil (iSDAsoil's estimate) and the water used there
(WaPOR, seen from the satellite).

Both are read over the web and are the same for everyone who asks about the place. They are read once, while the photo's
questions are being listed (refresh), or when an answer is opened before that (soil, water), and kept on the cache volume:
the list can then give the figure itself ("about 1.2 mm a day"), and nobody is asked again. Until 2026-12-22 the list could
only promise one. What could not be read is not kept.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Optional

from src.services import isdasoil_service, wapor_service

logger = logging.getLogger(__name__)

# what is read of the soil, by the name a farmer knows it by ("Extractable Phosphorus" is the laboratory's)
SOIL = {"nitrogen_total": "Nitrogen", "phosphorous_extractable": "Phosphorus", "potassium_extractable": "Potassium",
        "ph": "Acidity (pH)"}
WATER_DAYS = (45, 5)  # how long ago the weeks read begin and end: the satellite's newest figures are some days old
WATER_KEPT_DAYS = 5  # a new figure comes out every ten days; the soil's estimate does not change

_KEEP_DIR = Path(os.environ.get("PLACE_READINGS_CACHE_DIR", "/tmp/ingabe_cache/place_readings"))
_keeping = threading.Lock()


@dataclass(frozen=True)
class Water:
    mm_a_day: float
    start: date
    end: date


@dataclass(frozen=True)
class Readings:
    soil: Optional[dict[str, Any]] = None  # iSDAsoil's properties by name, as query_soil_point gives them
    water: Optional[Water] = None

    @property
    def whole(self) -> bool:
        return self.soil is not None and self.water is not None


def read_soil(lon: float, lat: float) -> Optional[dict[str, Any]]:
    """The soil's estimate from its source; None when no figure could be read."""
    result = isdasoil_service.query_soil_point(lon, lat, properties=list(SOIL))
    properties = result.get("properties") if result.get("status") == "success" else None
    if not any((entry or {}).get("value") is not None for entry in (properties or {}).values()):
        logger.warning("soil estimate unavailable at %.4f, %.4f: %s", lat, lon, result.get("error"))
        return None
    return properties


def read_water(lon: float, lat: float, today: date) -> Optional[Water]:
    """The water used over the last weeks from its source; None when there is no figure."""
    start, end = (today - timedelta(days=days) for days in WATER_DAYS)
    result = wapor_service.query_et(lat, lon, date_from=start, date_to=end)
    mean = (result.get("summary") or {}).get("mean_et_mm_per_day") if result.get("status") == "success" else None
    if mean is None:
        logger.warning("water use unavailable at %.4f, %.4f: %s", lat, lon, result.get("error"))
        return None
    return Water(float(mean), start, end)


def _path(lon: float, lat: float) -> Path:
    return _KEEP_DIR / (hashlib.sha256(f"{lon:.5f},{lat:.5f}".encode()).hexdigest()[:24] + ".json")


def kept(lon: float, lat: float, today: date) -> Readings:
    """What was read of this place before, without what has grown old: a small file read, nothing over the web."""
    try:
        said = json.loads(_path(lon, lat).read_text())
        water = said["water"] and Water(said["water"]["mm_a_day"], *(date.fromisoformat(said["water"][k]) for k in ("start", "end")))
        fresh = water and today - water.end < timedelta(days=WATER_DAYS[1] + WATER_KEPT_DAYS)
        return Readings(said["soil"], water if fresh else None)
    except FileNotFoundError:
        return Readings()
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("place readings: the kept file could not be read; asking again", exc_info=True)
        return Readings()


def _keep(lon: float, lat: float, now: Readings) -> None:
    path = _path(lon, lat)
    water = now.water and {"mm_a_day": now.water.mm_a_day, "start": now.water.start.isoformat(), "end": now.water.end.isoformat()}
    half = path.with_suffix(f".{uuid.uuid4().hex[:8]}.part")  # another process can be keeping this place at once
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        half.write_text(json.dumps({"soil": now.soil, "water": water}))
        half.replace(path)
    except OSError:  # the figures hold all the same
        logger.exception("place readings: what was read could not be kept")


def _read(lon: float, lat: float, today: date, *, soil: bool = True, water: bool = True) -> Readings:
    """What is kept, with the parts asked for read now, and kept, when they are not or have grown old."""
    before = kept(lon, lat, today)
    now = Readings(before.soil or (read_soil(lon, lat) if soil else None),
                   before.water or (read_water(lon, lat, today) if water else None))
    if now != before:
        with _keeping:  # the list and an answer can be reading one place at once: neither drops what the other has kept
            others = kept(lon, lat, today)
            _keep(lon, lat, Readings(now.soil or others.soil, now.water or others.water))
    return now


def soil(lon: float, lat: float, today: date) -> Optional[dict[str, Any]]:
    """The soil's estimate, kept or read now; None when no figure could be read."""
    return _read(lon, lat, today, water=False).soil


def water(lon: float, lat: float, today: date) -> Optional[Water]:
    """The water used over the last weeks, kept or read now; None when there is no figure."""
    return _read(lon, lat, today, soil=False).water


def refresh(lon: float, lat: float, today: date) -> Readings:
    """Read and keep what is not kept or has grown old. RuntimeError when a part is still not there to be given again (the
    other part is kept all the same)."""
    _read(lon, lat, today)
    now = kept(lon, lat, today)
    if not now.whole:
        raise RuntimeError(f"could not be read and kept: {'soil estimate' if now.soil is None else 'water use'}")
    return now

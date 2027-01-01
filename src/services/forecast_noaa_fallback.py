"""The second weather source: NOAA's GEFS, the average of its 31 runs every 25 km, for when Open-Meteo does not answer.

NOAA puts each run on AWS as public files (one for every 6 hours, up to 10 days ahead); only the three figures needed are read out of
each, and NOAA is never told for which place. Rewritten on 2027-01-01: until then the files could not be read at all (a library was
missing) and the answer was a success without a single day in it. What is known of no day is left out, a day's rain is the whole
day's or none, and days are those of the place (Rwanda's begin at 22:00 UTC).
"""

from __future__ import annotations

import http.client
import logging
import re
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Optional

import numpy as np
import rasterio
from rasterio.errors import RasterioError
from rasterio.io import MemoryFile
from rasterio.windows import Window

from src.services import land_slope, web_tls
from src.services.forecast_openmeteo import apply_terrain_correction, assess_daily_risk, assess_period_risk

logger = logging.getLogger(__name__)

_FILES = "https://noaa-gefs-pds.s3.amazonaws.com/gefs.{run:%Y%m%d/%H}/atmos/pgrb2sp25/geavg.t{run:%H}z.pgrb2s.0p25.f{hour:03d}"
_STEP_H = 6
_LAST_H = 240  # the files of 25 km end after ten days
_TILE_DEG = 5  # the part of the world kept of each file: every place of Rwanda lies in two of them
_FIGURES = {"TMAX:2 m above ground": "warmest", "TMIN:2 m above ground": "coldest", "APCP:surface": "rain", "HGT:surface": "height"}

SOURCE = "NOAA GEFS, the average of 31 runs, one figure every 25 km (the usual four models did not answer)"
LIMITS = [
    "One weather model alone: how sure it is cannot be told by comparing models.",
    "It is the average of 31 runs, so a heavy shower comes out smaller than it may fall.",
    "It says nothing of wind, soil moisture or evaporation.",
]


# HTTPError, URLError and a time-out are all OSErrors; a connection cut in the middle of a file is not.
UNREAD = (OSError, http.client.HTTPException)


def _get(url: str, span: Optional[tuple[int, Optional[int]]] = None) -> bytes:
    """A file, or its bytes from `span[0]` up to `span[1]` (None: its end). Asked twice; a file that is not there once."""
    headers = {"User-Agent": "ingabe/1.0"} | ({"Range": f"bytes={span[0]}-{'' if span[1] is None else span[1] - 1}"} if span else {})
    for last in (False, True):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=15, context=web_tls.context()) as answer:
                return answer.read()
        except UNREAD as why:
            if last or (isinstance(why, urllib.error.HTTPError) and why.code == 404):
                raise
    raise AssertionError("unreachable")


def _places_of(index: str, hour: int) -> dict[str, tuple[int, Optional[int]]]:
    """Where each figure of the last six hours lies in the file (its first byte, and the next figure's)."""
    lines = [line.split(":") for line in index.splitlines() if line.count(":") >= 6]
    found = {}
    for at, line in enumerate(lines):
        figure = _FIGURES.get(f"{line[3]}:{line[4]}")
        period = re.match(r"(\d+)-(\d+) hour ", line[5])
        if figure == "height" or (figure and period and (int(period[1]), int(period[2])) == (hour - _STEP_H, hour)):
            found[figure] = (int(line[1]), int(lines[at + 1][1]) if at + 1 < len(lines) else None)
    return found


def _square(message: bytes, tile: tuple[int, int]) -> np.ndarray:
    """One figure over a tile of the world: a value for each quarter of a degree, from its north-west corner, edges included."""
    south, west = tile
    with rasterio.Env(GRIB_NORMALIZE_UNITS="YES"), MemoryFile(message, ext=".grib2") as held, held.open() as file:  # degrees Celsius
        column, row = ~file.transform * (west % 360 if file.bounds.right > 181 else west, south + _TILE_DEG)
        size = round(_TILE_DEG / file.transform.a) + 1
        return file.read(1, window=Window(round(column - 0.5), round(row - 0.5), size, size), masked=True).astype(float).filled(np.nan)  # type: ignore[call-arg]


@lru_cache(maxsize=256)
def _step(run: datetime, hour: int, tile: tuple[int, int]) -> dict[str, np.ndarray]:
    """The figures of the six hours that end `hour` hours after the run (hour 0: the model's own height of the ground)."""
    url = _FILES.format(run=run, hour=hour)
    return {figure: _square(_get(url, span), tile) for figure, span in _places_of(_get(f"{url}.idx").decode(), hour).items() if (figure == "height") == (hour == 0)}


def _at(square: np.ndarray, tile: tuple[int, int], lat: float, lon: float) -> Optional[float]:
    """The value at a place, between the four around it; None when one of them is not known."""
    per_degree = (square.shape[0] - 1) / _TILE_DEG
    down, along = (tile[0] + _TILE_DEG - lat) * per_degree, (lon - tile[1]) * per_degree
    row, column = min(int(down), square.shape[0] - 2), min(int(along), square.shape[1] - 2)
    around = square[row:row + 2, column:column + 2]
    weights = np.outer([1 - (down - row), down - row], [1 - (along - column), along - column])
    value = float((around * weights).sum())
    return value if np.isfinite(value) else None


def _newest_run(today: date, days: int) -> Optional[datetime]:
    """The newest run that holds all of today and has come in up to the last day asked for (or as far as the files go)."""
    for back in range(0, 49, _STEP_H):  # a run later than 00:00 lacks this morning
        run = datetime(today.year, today.month, today.day, tzinfo=timezone.utc) - timedelta(hours=back)
        try:
            _get(f"{_FILES.format(run=run, hour=min(_LAST_H, back + 24 * days))}.idx")
            return run
        except UNREAD:
            continue
    return None


def _days(steps: dict[datetime, dict[str, Optional[float]]], first: date, days: int, offset: timedelta) -> list[dict[str, Any]]:
    """Each day of the place from its four six-hour steps (told by the middle of each), as far as all four are known."""
    told = []
    for day in (first + timedelta(days=n) for n in range(days)):
        of_day = [step for end, step in steps.items() if (end - timedelta(hours=_STEP_H / 2) + offset).date() == day]
        figures: dict[str, Any] = {"date": day.isoformat()}
        for name, figure, whole in (("temperature_max", "warmest", max), ("temperature_min", "coldest", min), ("precipitation_mm", "rain", sum)):
            values = [value for step in of_day if (value := step.get(figure)) is not None]
            if len(values) == 24 // _STEP_H:
                figures[name] = {"mean": round(whole(values), 1), "n_models": 1}
        if len(figures) > 1:
            told.append(figures)
    return told


def fetch_gefs(lat: float, lon: float, forecast_days: int, now: Optional[datetime] = None) -> dict[str, Any]:
    """The forecast in the shape of the first source's, `daily` empty when NOAA does not answer either."""
    offset = timedelta(hours=round(lon / 15))  # Rwanda: two hours
    today = ((now or datetime.now(timezone.utc)) + offset).date()
    run = _newest_run(today, forecast_days)
    if run is None:
        return {"model": "GEFS", "daily": [], "error": "NOAA's forecast files could not be read"}
    tile = (int(lat // _TILE_DEG) * _TILE_DEG, int(lon // _TILE_DEG) * _TILE_DEG)
    begin = int((datetime(today.year, today.month, today.day, tzinfo=timezone.utc) - run).total_seconds() // 3600)
    hours = [0, *range(begin + _STEP_H, min(_LAST_H, begin + 24 * forecast_days) + 1, _STEP_H)]
    steps: dict[datetime, dict[str, Optional[float]]] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        asked = {pool.submit(_step, run, hour, tile): hour for hour in hours}
        for done in as_completed(asked):
            try:
                steps[run + timedelta(hours=asked[done])] = {figure: _at(square, tile, lat, lon) for figure, square in done.result().items()}
            except (*UNREAD, RasterioError) as why:
                logger.warning("NOAA's forecast: the step of %s h of the run %s could not be read: %s", asked[done], run, why)
    model_height = steps.pop(run, {}).get("height")
    daily = _days(steps, today, forecast_days, offset)
    terrain = apply_terrain_correction(daily, model_height, land_slope.height(lat, lon) if daily else None)
    assess_daily_risk(daily)
    return {"model": "GEFS", "models_used": ["NOAA GEFS"], "source": SOURCE, "limits": LIMITS, "resolution_km": 25, "init_time": run.isoformat(),
            "location": {"lat": lat, "lon": lon}, "terrain_correction": terrain, "recent": [], "daily": daily,
            **({"risk_summary": assess_period_risk(daily)} if daily else {"error": "NOAA's forecast files could not be read"})}

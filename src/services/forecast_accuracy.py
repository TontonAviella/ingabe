"""How right our weather forecast was: what it said one and three days ahead, beside what was then observed.

Until 2027-01-01 the forecast of the days to come was compared with observations nine days old: the two never met, and the answer
was always "0 comparisons", told as a success. Open-Meteo keeps what each model said on earlier days, so the same models we serve
are asked what they said then, and averaged as in our own forecast.
"""

from __future__ import annotations

import json
import logging
import urllib.parse
import urllib.request
from datetime import date, timedelta
from typing import Any, Mapping, Optional, Sequence

import asyncpg
import numpy as np

from src.database.pool import BorrowingConnection
from src.services import web_tls

logger = logging.getLogger(__name__)

EARLIER_RUNS = "https://previous-runs-api.open-meteo.com/v1/forecast"
# Three of the four models we serve (forecast_openmeteo): what GraphCast said on earlier days is not kept there.
MODELS = ("ecmwf_ifs025", "gfs_global", "icon_global")
AHEAD = {"one_day_ahead": 1, "three_days_ahead": 3}
RAINY_MM = 1.0  # a day with this much is a day of rain, as the World Meteorological Organization counts them
MOST_DAYS = 60
OBSERVED_BEHIND = 9  # days: how late AgERA5 comes
SOURCES = "Open-Meteo's record of earlier forecasts (ECMWF IFS, GFS, ICON, averaged) and AgERA5 (Copernicus)"
LIMITS = ("The forecast is for the middle of each district; what was observed is the average over the district's box from the AgERA5 "
          "reanalysis, a model fed with measurements, not a rain gauge. GraphCast, the fourth model in our forecast, is not in this check.")

Key = tuple[str, date]


def said_earlier(places: Sequence[tuple[str, float, float]], since: date, until: date) -> dict[int, dict[Key, tuple[float, float]]]:
    """{days ahead: {(place, day): (highest temperature, rain)}}: each day as the models' average foretold it. Blocking."""
    wanted = [f"{what}_previous_day{ahead}" for ahead in AHEAD.values() for what in ("temperature_2m", "precipitation")]
    query = urllib.parse.urlencode({
        "latitude": ",".join(f"{lat:.4f}" for _, lat, _ in places), "longitude": ",".join(f"{lon:.4f}" for _, _, lon in places),
        "hourly": ",".join(wanted), "models": ",".join(MODELS), "timezone": "Africa/Kigali",
        "start_date": since.isoformat(), "end_date": until.isoformat()}, safe=",")
    request = urllib.request.Request(f"{EARLIER_RUNS}?{query}", headers={"User-Agent": "mundi.ai/1.0"})
    with urllib.request.urlopen(request, timeout=40, context=web_tls.context()) as answer:
        told = json.loads(answer.read())
    days = [since + timedelta(days=n) for n in range((until - since).days + 1)]
    found: dict[int, dict[Key, tuple[float, float]]] = {ahead: {} for ahead in AHEAD.values()}
    for (name, _, _), here in zip(places, told if isinstance(told, list) else [told], strict=True):
        for ahead, of in found.items():
            def by_day(what: str) -> np.ndarray:  # [model, day, hour]
                hours = [here["hourly"][f"{what}_previous_day{ahead}_{model}"] for model in MODELS]
                return np.array(hours, dtype=float).reshape(len(MODELS), len(days), 24)
            # a day a model lacks an hour of is a day it did not foretell; the average is of the models that did
            highest, rain = by_day("temperature_2m").max(axis=2), by_day("precipitation").sum(axis=2)
            both = np.isfinite(highest) & np.isfinite(rain)
            for n, day in enumerate(days):
                if both[:, n].any():
                    of[name, day] = float(highest[both[:, n], n].mean()), float(rain[both[:, n], n].mean())
    return found


def compared(said: Mapping[Key, tuple[float, float]], was: Mapping[Key, tuple[Optional[float], Optional[float]]]) -> Optional[dict[str, Any]]:
    """The two side by side over the days both have; None when they share none."""
    met = [(said[key], was[key]) for key in said.keys() & was.keys()]
    warm = np.array([then[0] - seen[0] for then, seen in met if seen[0] is not None])
    rain = np.array([(then[1], seen[1]) for then, seen in met if seen[1] is not None]).reshape(-1, 2)
    if not len(warm) and not len(rain):
        return None
    out: dict[str, Any] = {}
    if len(warm):
        out["highest_temperature"] = {"district_days_compared": len(warm), "off_by_c_on_average": round(float(np.abs(warm).mean()), 1),
                                      "forecast_minus_observed_c": round(float(warm.mean()), 1)}
    if len(rain):
        foretold, fell = (rain >= RAINY_MM).T
        out["rain"] = {"district_days_compared": len(rain), "off_by_mm_a_day_on_average": round(float(np.abs(rain[:, 0] - rain[:, 1]).mean()), 1),
                       "forecast_minus_observed_mm_a_day": round(float((rain[:, 0] - rain[:, 1]).mean()), 1),
                       "district_days_it_rained": int(fell.sum()), "of_those_foretold": int((foretold & fell).sum()),
                       "district_days_it_stayed_dry": int((~fell).sum()), "of_those_foretold_dry": int((~foretold & ~fell).sum())}
    return out


async def observed(conn: asyncpg.Connection | BorrowingConnection, names: Sequence[str], since: date) -> dict[Key, tuple[Optional[float], Optional[float]]]:
    """{(district, day): (highest temperature, rain)} of the kept weather record; None where a figure is missing."""
    rows = await conn.fetch("SELECT district, observation_date, temperature_max, precipitation FROM weather_daily_cache "
                            "WHERE observation_date >= $1 AND district = ANY($2::text[])", since, list(names))
    return {(r["district"], r["observation_date"]): (r["temperature_max"], r["precipitation"]) for r in rows}

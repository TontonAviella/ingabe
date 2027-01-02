# Copyright (C) 2025 Ingabe Ltd.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.

"""Copernicus AgERA5 weather data service for Rwanda agriculture.

Downloads daily agrometeorological indicators from the Copernicus Climate
Data Store (CDS) and aggregates them to district level using zonal
statistics against PostGIS district boundaries.

Data source:
  - AgERA5 "Agrometeorological indicators from 1979 to present"
  - Dataset ID: sis-agrometeorological-indicators
  - Resolution: 0.1 degree (~11 km) daily
  - Variables: 2m temperature, precipitation, solar radiation

Requires:
  - cdsapi package (pip install cdsapi)
  - CDSAPI_URL and CDSAPI_KEY environment variables
  - OR ~/.cdsapirc configuration file
"""

import asyncio
import logging
import os
import re
import tempfile
import zipfile
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import numpy as np

from src.services import data_coverage, web_tls

logger = logging.getLogger(__name__)

# Rwanda bounding box (used for spatial subsetting)
RWANDA_BBOX = {
    "north": 0.0,
    "south": -3.0,
    "east": 31.0,
    "west": 28.5,
}

# AgERA5 variable mapping
# AgERA5 version 1_1 stopped updating on 2026-06-10; 2_0 is current, with
# data about 8 days behind today (CDS constraints.json, checked 2026-10-04).
AGERA5_VERSION = "2_0"

# key = our internal name, value = CDS API variable name + statistic
# (statistic None: the variable takes no statistic in version 2_0, and CDS
# rejects the whole request if one is sent)
AGERA5_VARIABLES = {
    "temperature_mean": {
        "variable": "2m_temperature",
        "statistic": "24_hour_mean",
        "unit": "K",
        "display_unit": "C",
        "convert": lambda k: round(k - 273.15, 1),  # Kelvin to Celsius
    },
    "temperature_max": {
        "variable": "2m_temperature",
        "statistic": "24_hour_maximum",
        "unit": "K",
        "display_unit": "C",
        "convert": lambda k: round(k - 273.15, 1),
    },
    "temperature_min": {
        "variable": "2m_temperature",
        "statistic": "24_hour_minimum",
        "unit": "K",
        "display_unit": "C",
        "convert": lambda k: round(k - 273.15, 1),
    },
    "precipitation": {
        "variable": "precipitation_flux",
        "statistic": None,
        "unit": "mm d-1",
        "display_unit": "mm/day",
        "convert": lambda mm: round(float(mm), 1),  # Already in mm/day
    },
    "solar_radiation": {
        "variable": "solar_radiation_flux",
        "statistic": None,
        "unit": "J m-2 day-1",
        "display_unit": "MJ/m2/day",
        "convert": lambda j: round(j / 1e6, 2),  # J -> MJ
    },
}


class WeatherService:
    """Service for downloading and processing AgERA5 weather data."""

    def __init__(self):
        self._client = None

    def is_configured(self) -> bool:
        """Check if CDS API credentials are available."""
        # Check env vars first
        if os.environ.get("CDSAPI_KEY"):
            return True
        # Check for config file
        cdsapirc = Path.home() / ".cdsapirc"
        return cdsapirc.exists()

    def _get_client(self):
        """Get or create CDS API client."""
        if self._client is None:
            try:
                import cdsapi

                # cdsapi reads from env vars CDSAPI_URL + CDSAPI_KEY
                # or from ~/.cdsapirc
                url = os.environ.get(
                    "CDSAPI_URL", "https://cds.climate.copernicus.eu/api"
                )
                key = os.environ.get("CDSAPI_KEY")
                if key:
                    self._client = cdsapi.Client(url=url, key=key, quiet=True)
                else:
                    self._client = cdsapi.Client(quiet=True)
            except ImportError:
                logger.error("cdsapi package not installed — pip install cdsapi")
                return None
            except Exception as e:
                logger.error("Failed to create CDS API client: %s", e)
                return None
        return self._client

    def download_agera5_month(self, days: List[date]) -> Dict[str, Any]:
        """Download every AgERA5 variable over Rwanda for some days of one month.

        One request a variable brings all the days asked for (about a minute,
        for one day or for thirty). Days not published yet are simply not in the answer.

        Returns:
            {"days": {date: {variable key: grid}}, "errors": [text, ...]}
        """
        months = {(day.year, day.month) for day in days}
        if len(months) != 1:
            raise ValueError(f"One month at a time, got {sorted(months)}")
        (year, month), = months

        client = self._get_client()
        if client is None:
            return {"days": {}, "errors": ["CDS API client not available"]}

        by_day: Dict[date, Dict[str, Any]] = {}
        errors: List[str] = []
        for var_key, var_info in AGERA5_VARIABLES.items():
            request = {
                "variable": [var_info["variable"]],
                "year": [str(year)],
                "month": [f"{month:02d}"],
                "day": [f"{day.day:02d}" for day in sorted(days)],
                "version": [AGERA5_VERSION],
                "area": [RWANDA_BBOX["north"], RWANDA_BBOX["west"], RWANDA_BBOX["south"], RWANDA_BBOX["east"]],
            }
            if var_info["statistic"]:
                request["statistic"] = [var_info["statistic"]]

            logger.info("Downloading AgERA5 %s for %d days of %d-%02d", var_key, len(days), year, month)
            try:
                with tempfile.TemporaryDirectory() as folder:
                    archive = os.path.join(folder, "agera5.zip")
                    client.retrieve("sis-agrometeorological-indicators", request, archive)
                    for day, grid in self._read_archive(archive, var_key).items():
                        by_day.setdefault(day, {})[var_key] = grid
            except Exception as e:  # noqa: BLE001 - reported to the caller, which decides
                logger.error("AgERA5 %s for %d-%02d failed: %s", var_key, year, month, e)
                errors.append(f"{var_key} {year}-{month:02d}: {e}")

        return {"days": by_day, "errors": errors}

    def download_agera5_day(self, target_date: date) -> Dict[str, Any]:
        """One day of download_agera5_month, in the shape aggregate_to_districts takes."""
        month = self.download_agera5_month([target_date])
        return {
            "date": str(target_date),
            "variables": month["days"].get(target_date, {}),
            "errors": month["errors"] or None,
        }

    def _read_archive(self, zip_path: str, var_key: str) -> Dict[date, Dict[str, Any]]:
        """The grids in a downloaded zip, by day: one NetCDF a day, with the day in its name (..._20260201_...).

        Read through rasterio's GDAL (it has the netCDF driver); the image has
        no netCDF4/h5netcdf, so xarray's default engines cannot open the file.
        """
        import rioxarray  # lazy: heavy, and only the daily job reads these files

        grids: Dict[date, Dict[str, Any]] = {}
        with zipfile.ZipFile(zip_path) as archive, tempfile.TemporaryDirectory() as folder:
            for name in archive.namelist():
                if not name.endswith(".nc"):
                    continue
                stamp = re.search(r"_(\d{8})_", os.path.basename(name))
                if stamp is None:
                    raise ValueError(f"No day in the name of {name}")
                opened = rioxarray.open_rasterio(archive.extract(name, folder), mask_and_scale=True, decode_times=False)
                if isinstance(opened, list):  # one entry per NetCDF subdataset
                    opened = opened[0]
                grid = opened[list(opened.data_vars)[0]] if hasattr(opened, "data_vars") else opened
                # GDAL exposes the grid as (time) / y (latitude) / x (longitude); a file holds one time
                grids[datetime.strptime(stamp[1], "%Y%m%d").date()] = {
                    "values": grid.values[0] if grid.values.ndim == 3 else grid.values,
                    "lats": grid.coords["y"].values,
                    "lons": grid.coords["x"].values,
                    "unit": AGERA5_VARIABLES[var_key]["unit"],
                    "display_unit": AGERA5_VARIABLES[var_key]["display_unit"],
                }
                opened.close()
        if not grids:
            raise ValueError("The download holds no NetCDF file")
        return grids

    def aggregate_to_districts(
        self,
        weather_data: Dict[str, Any],
        district_geometries: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Aggregate gridded weather data to district-level zonal stats.

        Args:
            weather_data: Output from download_agera5_day()
            district_geometries: List of dicts with 'district' and 'geom_wkt' keys

        Returns:
            List of dicts with district-level weather stats
        """
        variables = weather_data.get("variables", {})
        if not variables:
            return []

        district_stats = []

        for dist_info in district_geometries:
            district_name = dist_info["district"]
            bbox = dist_info.get("bbox")  # (west, south, east, north)

            stats = {"district": district_name, "date": weather_data.get("date")}

            for var_key, var_data in variables.items():
                if var_data is None:
                    continue

                values = var_data["values"]
                lats = var_data["lats"]
                lons = var_data["lons"]
                convert_fn = AGERA5_VARIABLES[var_key]["convert"]

                if bbox:
                    # Simple bbox-based zonal stats (fast, good enough for 0.1 deg)
                    west, south, east, north = bbox
                    lat_mask = (lats >= south) & (lats <= north)
                    lon_mask = (lons >= west) & (lons <= east)

                    # Create 2D mask
                    lat_idx = np.where(lat_mask)[0]
                    lon_idx = np.where(lon_mask)[0]

                    if len(lat_idx) == 0 or len(lon_idx) == 0:
                        continue

                    subset = values[
                        lat_idx[0] : lat_idx[-1] + 1,
                        lon_idx[0] : lon_idx[-1] + 1,
                    ]

                    # Filter out NaN/nodata
                    valid = subset[np.isfinite(subset)]
                    if len(valid) == 0:
                        continue

                    raw_mean = float(np.mean(valid))
                    stats[var_key] = convert_fn(raw_mean)
                else:
                    # Fallback: use all Rwanda data
                    valid = values[np.isfinite(values)]
                    if len(valid) == 0:
                        continue
                    raw_mean = float(np.mean(valid))
                    stats[var_key] = convert_fn(raw_mean)

            district_stats.append(stats)

        return district_stats


    def fetch_openmeteo_districts(
        self,
        district_centroids: List[Dict[str, Any]],
        past_days: int = 10,
    ) -> List[Dict[str, Any]]:
        """Fetch recent weather from Open-Meteo for district centroids.

        Open-Meteo is free, requires no API key, and provides observed
        weather up to yesterday plus today's partial data.  This fills
        the gap between AgERA5's ~5-day latency and the current date.

        Args:
            district_centroids: List of dicts with 'district', 'lat', 'lon'
            past_days: How many past days to request (default 10)

        Returns:
            List of per-district-per-day dicts matching DuckDB schema
        """
        import urllib.request
        import json as _json

        results: List[Dict[str, Any]] = []

        # Build bulk request — Open-Meteo supports multi-location in one call
        lats = ",".join(str(d["lat"]) for d in district_centroids)
        lons = ",".join(str(d["lon"]) for d in district_centroids)

        url = (
            f"https://api.open-meteo.com/v1/forecast?"
            f"latitude={lats}&longitude={lons}"
            f"&daily=temperature_2m_max,temperature_2m_min,temperature_2m_mean,"
            f"precipitation_sum,shortwave_radiation_sum"
            f"&past_days={past_days}"
            f"&timezone=Africa/Kigali"
            f"&forecast_days=1"
        )

        try:
            req = urllib.request.Request(url, headers={"User-Agent": "mundi.ai/1.0"})
            with urllib.request.urlopen(req, timeout=30, context=web_tls.context()) as resp:
                data = _json.loads(resp.read().decode())
        except Exception as e:
            logger.error("Open-Meteo request failed: %s", e)
            return []

        # Open-Meteo returns a list when multiple locations are requested
        if isinstance(data, dict) and "daily" in data:
            # Single location response — wrap in list
            data = [data]

        for idx, district_info in enumerate(district_centroids):
            district_name = district_info["district"]
            if idx >= len(data):
                break

            loc_data = data[idx]
            daily = loc_data.get("daily", {})
            dates = daily.get("time", [])
            t_mean = daily.get("temperature_2m_mean", [])
            t_max = daily.get("temperature_2m_max", [])
            t_min = daily.get("temperature_2m_min", [])
            precip = daily.get("precipitation_sum", [])
            solar = daily.get("shortwave_radiation_sum", [])

            for i, dt_str in enumerate(dates):
                results.append({
                    "district": district_name,
                    "date": dt_str,
                    "temperature_mean": round(t_mean[i], 1) if i < len(t_mean) and t_mean[i] is not None else None,
                    "temperature_max": round(t_max[i], 1) if i < len(t_max) and t_max[i] is not None else None,
                    "temperature_min": round(t_min[i], 1) if i < len(t_min) and t_min[i] is not None else None,
                    "precipitation": round(precip[i], 1) if i < len(precip) and precip[i] is not None else None,
                    "solar_radiation": round(solar[i], 2) if i < len(solar) and solar[i] is not None else None,
                    "source": "nwp-reanalysis",
                })

        logger.info(
            "Open-Meteo: fetched %d records for %d districts (%d past days)",
            len(results), len(district_centroids), past_days,
        )
        return results


# Module-level singleton
_weather_service: Optional[WeatherService] = None


def get_weather_service() -> Optional[WeatherService]:
    """Get the weather service singleton."""
    global _weather_service
    if _weather_service is None:
        _weather_service = WeatherService()
    return _weather_service


# --- The weather of past days, as Sage tells it ----------------------------------------------------------------------
# Our record (AgERA5, to about nine days ago) and the weather service read the same day differently: on half of the days by more than 1 °C and 2 mm. Until 2027-01-02 the
# days on record came from the one and the newest from the other, and the warmer of two weeks was told as the colder one in 29 of 100 cases (270 days of 2026, 30
# districts). So the days of one answer come from one source, are added up here, and are called warmer or colder only from where another record of the same days agrees:
# it says the opposite in 2 of 100 cases for a day, 16 with "perhaps" and 5 for a week. Rain gets no such word: the satellites' rain says the opposite in 29 of 100
# cases, however large the difference (docs/rules/PAST_WEATHER_RULES.md).

SERVICE_REACH = 92  # days back the weather service gives
LONGEST = 1100  # days of one answer: three years
WARMER_DAY, PERHAPS_WARMER_DAY, WARMER_WEEK = 3.0, 1.0, 1.0  # °C between the highest temperatures of two days, or of two weeks on average
OUR_RECORD, THE_SERVICE = "AgERA5", "weather models"
_TOLD_AS = {"temperature_mean_c": "temperature_mean", "temperature_max_c": "temperature_max", "temperature_min_c": "temperature_min",
            "precipitation_mm_day": "precipitation", "solar_radiation_mj_m2_day": "solar_radiation"}


def _as_told(row: Mapping[str, Any], day: date, source: str) -> Dict[str, Any]:
    return {"district": row["district"], "date": day.isoformat(), **{told: row[key] for told, key in _TOLD_AS.items()}, "source": source}


def _covers(sources: Sequence[str], district: Optional[str]) -> Dict[str, Any]:
    """What one figure stands for, for Sage to say: ours is the mean of a district, the service's the square at its middle."""
    notes = {OUR_RECORD: data_coverage.describe("agera5", "district")["note"],
             THE_SERVICE: data_coverage.point_sample_note("weather_models", district or "each district", "district")}
    return {"note": " ".join(notes[source] for source in sources)}


def in_all(rows: Sequence[Mapping[str, Any]], days: int) -> Dict[str, Any]:
    """`days` days of one district added up, for Sage to add up nothing herself. A day without a figure is not known, which is not 0 mm."""
    def of(key: str) -> List[float]:
        return [row[key] for row in rows if row.get(key) is not None]

    rain, highest, lowest = of("precipitation_mm_day"), of("temperature_max_c"), of("temperature_min_c")
    told: Dict[str, Any] = {"days": days, "rain_mm": round(sum(rain), 1) if rain else None}
    if len(rain) < days:
        told["rain_not_known_on_days"] = days - len(rain)  # so at least that much rain fell
    return {**told, "highest_temperature_c_on_average": round(sum(highest) / len(highest), 1) if highest else None,
            "lowest_temperature_c_on_average": round(sum(lowest) / len(lowest), 1) if lowest else None}


def _compared(now: float, before: float, sure: float, perhaps: float) -> str:
    change = round(now - before, 1)
    word = "warmer than" if change > 0 else "colder than"
    return word if abs(change) >= sure else f"perhaps {word}" if abs(change) >= perhaps else "about as warm as"


def lately(rows: Sequence[Mapping[str, Any]], yesterday: date) -> Optional[Dict[str, Any]]:
    """The last seven days of one district against the seven before, and yesterday against the day before, in words. `rows` are all of one source; None where a day is
    missing."""
    by_day = {row["date"]: row for row in rows if row["temperature_max_c"] is not None and row["precipitation_mm_day"] is not None}
    days = [by_day.get((yesterday - timedelta(days=back)).isoformat()) for back in range(14)]
    full = [day for day in days if day is not None]
    if len(full) < len(days):
        return None
    week, before = in_all(full[:7], 7), in_all(full[7:], 7)
    warm, was_warm = (span["highest_temperature_c_on_average"] for span in (week, before))
    rain, rained = (span["rain_mm"] for span in (week, before))
    reached, had_reached = full[0]["temperature_max_c"], full[1]["temperature_max_c"]
    return {
        "last_seven_days": week, "seven_days_before": before,
        "said": [f"The seven days to {yesterday} were {_compared(warm, was_warm, WARMER_WEEK, WARMER_WEEK)} the seven before: a highest temperature of {warm} °C on average, "
                 f"after {was_warm} °C.",
                 f"{yesterday} was {_compared(reached, had_reached, WARMER_DAY, PERHAPS_WARMER_DAY)} the day before: up to {reached} °C, after {had_reached} °C.",
                 f"{rain} mm of rain in the seven days to {yesterday} and {rained} mm in the seven before. Which of the two had more rain is not sure: satellites and weather "
                 "models disagree on that in 3 of 10 cases."],
    }


def _spans(days: Sequence[date]) -> List[str]:
    """Days in a row as one span: "2026-10-01 to 2026-10-04"."""
    spans: List[List[date]] = []
    for day in days:
        if spans and day - spans[-1][1] == timedelta(days=1):
            spans[-1][1] = day
        else:
            spans.append([day, day])
    return [str(first) if first == last else f"{first} to {last}" for first, last in spans]


async def past_weather(conn: Any, district: Optional[str], since: Optional[date], until: Optional[date], today: Optional[date] = None) -> Dict[str, Any]:
    """The weather of the days from `since` to `until` (30 days to yesterday when not given) in a district, or in all of them.

    All days from our record when it holds them; else all from the weather service when it reaches back that far; else the older ones from the record and the newer
    ones from the service, and then the answer says from which day on. Today is a forecast and stands by itself. Raises LookupError for a district nobody knows."""
    today = today or datetime.now(ZoneInfo("Africa/Kigali")).date()  # the days of the record and of the service are Rwanda's; the server runs on UTC
    yesterday = today - timedelta(days=1)
    last = min(until or yesterday, yesterday)
    first = max(since or last - timedelta(days=29), last - timedelta(days=LONGEST))
    asked = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    places = [dict(row) for row in await conn.fetch(
        "SELECT district, round(ST_Y(ST_Centroid(geom))::numeric, 4)::float8 AS lat, round(ST_X(ST_Centroid(geom))::numeric, 4)::float8 AS lon "
        "FROM rwanda_district_boundaries WHERE $1::text IS NULL OR lower(district) = lower($1) ORDER BY district", district)]
    record = await conn.fetch(
        "SELECT district, observation_date, temperature_mean, temperature_max, temperature_min, precipitation, solar_radiation FROM weather_daily_cache "
        "WHERE ($1::text IS NULL OR lower(district) = lower($1)) AND observation_date BETWEEN $2 AND $3", district, first, last)
    names = {place["district"] for place in places} | {row["district"] for row in record}
    if district and not names:
        raise LookupError(f"No district is called {district}. Ask which district is meant.")
    held = {(row["district"], row["observation_date"]): _as_told(row, row["observation_date"], OUR_RECORD) for row in record}
    lacking = [day for day in asked if any((name, day) not in held for name in names)]
    wants_today = until is None or until >= today

    served: Dict[tuple[str, date], Dict[str, Any]] = {}
    ask = bool(places) and (wants_today or any(day >= today - timedelta(days=SERVICE_REACH) for day in lacking))
    if ask and (service := get_weather_service()):
        back = min(max((today - first).days, 14), SERVICE_REACH)  # two weeks at least, to hold the last one against the one before
        for row in await asyncio.to_thread(service.fetch_openmeteo_districts, places, past_days=back):
            day = date.fromisoformat(row["date"])
            served[row["district"], day] = _as_told(row, day, THE_SERVICE)

    if lacking and all((name, day) in served for name in names for day in asked):
        told = {(name, day): served[name, day] for name in names for day in asked}
    else:
        told = {**{key: row for key, row in served.items() if lacking and first <= key[1] <= last}, **held}
    rows = sorted(told.values(), key=lambda row: (row["date"], row["district"]), reverse=True)
    sources = sorted({row["source"] for row in rows})  # our record first
    months = sorted({f"{day:%Y-%m}" for day in asked})
    answer: Dict[str, Any] = {
        "from": str(first), "to": str(last), "sources": sources, "rows": rows, "service_silent": ask and not served,
        "in_all": {name: in_all([row for row in rows if row["district"] == name], len(asked)) for name in sorted(names)} if rows else {},
        "data_coverage": _covers(sources, places[0]["district"] if len(places) == 1 else None),
    }
    if len(names) == 1 and len(months) > 1:
        answer["by_month"] = {month: in_all([row for row in rows if row["date"].startswith(month)], sum(f"{day:%Y-%m}" == month for day in asked)) for month in months}
        answer["rain_of_two_months"] = "Which of two months had more rain is not sure either: satellites and weather models disagree on it in 2 of 10 cases, even when 100 mm lie between."
    if len(sources) > 1:
        theirs = _spans(sorted({day for (_, day), row in told.items() if row["source"] == THE_SERVICE}))
        answer["two_sources"] = (f"The {THE_SERVICE} give these days: {', '.join(theirs)}; {OUR_RECORD} gives the others. The two read the same day differently, on half of the days "
                                 "by more than 1 °C and 2 mm: do not compare days or weeks of the one with those of the other. To compare with older days, ask for days up to "
                                 f"{max(day for (_, day) in held)} only.")
    if since and since < first:
        answer["cut_to"] = f"The newest {LONGEST} days of these: ask for older ones by themselves."
    if unknown := _spans([day for day in asked if not any((name, day) in told for name in names)]):
        answer["not_known"] = unknown
    if len(places) == 1:
        if compared := lately([row for (_, day), row in served.items() if day <= yesterday], yesterday):
            answer["lately"] = compared
        if wants_today and (now := served.get((places[0]["district"], today))):
            answer["today"] = now
    return answer

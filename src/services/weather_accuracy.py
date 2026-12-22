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

"""Weather accuracy engine for agricultural insurance.

Answers the question: "Can we trust our weather data enough to
underwrite insurance for a given district/season?"

The rating is about the last season that is over, and needs all of its parts:
  1. compute_binary_accuracy  — our daily rain (AgERA5) against CHIRPS: POD, FAR, HSS, CSI
  2. compute_ndvi_concordance — did the plants answer the rain
  3. the share of the season's days with rain on record
A missing part, or less than MIN_COVERAGE of the days, gives no rating, never a
higher one. A day without a record is unknown: neither wet nor dry.
detect_dry_spells finds runs of dry days in the same record.

Tables: weather_daily_cache (district, observation_date, precipitation, ...)
and agri_indices_cache (admin_name, week_start, ndvi_mean, ...).
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from itertools import groupby
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

from src.services import forecast_fusion

logger = logging.getLogger(__name__)

RATED = "success"
NOT_RATED = "not_rated"

MIN_COVERAGE = 0.8  # share of days that must be known, as insurance_engine._dry_spells asks
REFERENCE_TIMEOUT_S = 60.0  # for CHIRPS days not kept on disk yet; past it they count as missing
UNKNOWN_DAYS_NOTE = "Days without a record are unknown, neither wet nor dry."

# agri_indices_cache holds a row a day about the seven days before it, so one satellite picture comes back
# in several rows; a new look is a new value at least this many days after the last one.
MIN_DAYS_BETWEEN_LOOKS = 7
MAX_DAYS_BETWEEN_LOOKS = 31
MIN_TELLING_WINDOWS = 5  # with fewer, one window moves the score by more than 20 points
NDVI_SCREENED_SINCE = date(2026, 12, 16)  # rows computed before this were not checked for cloud
NIGHTLY_ROW_DAYS = 7  # the nightly job's rows start a week before they are computed; Sage's answers leave others

_DateLike = Union[str, date]


def _as_date(value: _DateLike) -> date:
    """A date from Sage's text ("2026-02-01") or from code; asyncpg takes only date objects."""
    return value if isinstance(value, date) else date.fromisoformat(value)


def _period(date_from: Optional[_DateLike], date_to: Optional[_DateLike], default_days: int) -> Tuple[date, date]:
    end = _as_date(date_to) if date_to else date.today()
    start = _as_date(date_from) if date_from else end - timedelta(days=default_days)
    return start, end


@dataclass(frozen=True)
class Season:
    """Season A: 1 September to 31 January. Season B: 1 February to 30 June. `year` is the year it starts."""
    label: str
    year: int

    @property
    def start(self) -> date:
        return date(self.year, 9, 1) if self.label == "A" else date(self.year, 2, 1)

    @property
    def end(self) -> date:
        return date(self.year + 1, 1, 31) if self.label == "A" else date(self.year, 6, 30)

    @property
    def name(self) -> str:
        return f"Season A {self.year}/{(self.year + 1) % 100:02d}" if self.label == "A" else f"Season B {self.year}"


def last_completed_season(label: Optional[str], today: date) -> Season:
    """The last season that is over; with a label other than A or B, whichever of the two ended last."""
    asked = (label or "").upper()
    over = [
        season for year in (today.year - 2, today.year - 1, today.year) for season in (Season("A", year), Season("B", year))
        if season.end < today and asked in ("", season.label)
    ] or [last_completed_season(None, today)]
    return max(over, key=lambda season: season.end)


async def _rain_rows(conn, district: Optional[str], start: date, end: date) -> List[Any]:
    """The days with rain on record, by district and day."""
    return await conn.fetch(
        "SELECT district, observation_date, precipitation FROM weather_daily_cache "
        "WHERE precipitation IS NOT NULL AND observation_date BETWEEN $1 AND $2 "
        "AND ($3::text IS NULL OR district ILIKE $3) ORDER BY district, observation_date",
        start, end, f"%{district}%" if district else None,
    )


def _rain_on_record(rows: List[Any], start: date, end: date, districts: Iterable[str] = ()) -> Dict[str, Any]:
    """How many of the period's days the rain is known for; with several districts, in the one that has the fewest.
    `districts` are those asked about: one without a single row has 0 days."""
    known: Dict[str, set] = {name: set() for name in districts}
    for r in rows:
        known.setdefault(r["district"], set()).add(r["observation_date"])
    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "days": min((len(days) for days in known.values()), default=0),
        "days_in_period": (end - start).days + 1,
        "note": UNKNOWN_DAYS_NOTE,
    }


# ---------------------------------------------------------------------------
# 1. Binary Accuracy Scorer
# ---------------------------------------------------------------------------

@dataclass
class BinaryMetrics:
    """Standard binary forecast verification metrics."""
    hits: int = 0          # forecast YES, observed YES
    misses: int = 0        # forecast NO, observed YES
    false_alarms: int = 0  # forecast YES, observed NO
    correct_neg: int = 0   # forecast NO, observed NO
    n_total: int = 0

    def add(self, forecast: bool, observed: bool) -> None:
        self.n_total += 1
        if forecast and observed:
            self.hits += 1
        elif observed:
            self.misses += 1
        elif forecast:
            self.false_alarms += 1
        else:
            self.correct_neg += 1

    def merge(self, other: "BinaryMetrics") -> None:
        self.hits += other.hits
        self.misses += other.misses
        self.false_alarms += other.false_alarms
        self.correct_neg += other.correct_neg
        self.n_total += other.n_total

    @property
    def pod(self) -> Optional[float]:
        """Probability of Detection (hit rate). Range 0-1, perfect = 1."""
        denom = self.hits + self.misses
        return round(self.hits / denom, 3) if denom > 0 else None

    @property
    def far(self) -> Optional[float]:
        """False Alarm Ratio. Range 0-1, perfect = 0."""
        denom = self.hits + self.false_alarms
        return round(self.false_alarms / denom, 3) if denom > 0 else None

    @property
    def csi(self) -> Optional[float]:
        """Critical Success Index (threat score). Range 0-1, perfect = 1."""
        denom = self.hits + self.misses + self.false_alarms
        return round(self.hits / denom, 3) if denom > 0 else None

    @property
    def hss(self) -> Optional[float]:
        """Heidke Skill Score. Range -1 to 1, 0 = no skill, 1 = perfect."""
        n = self.n_total
        if n == 0:
            return None
        expected = (
            (self.hits + self.misses) * (self.hits + self.false_alarms)
            + (self.correct_neg + self.misses) * (self.correct_neg + self.false_alarms)
        ) / n
        denom = n - expected
        if abs(denom) < 1e-6:
            return 0.0
        return round(
            ((self.hits + self.correct_neg) - expected) / denom, 3
        )

    @property
    def accuracy_pct(self) -> Optional[float]:
        """Simple accuracy percentage."""
        if self.n_total == 0:
            return None
        return round(100.0 * (self.hits + self.correct_neg) / self.n_total, 1)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hits": self.hits,
            "misses": self.misses,
            "false_alarms": self.false_alarms,
            "correct_negatives": self.correct_neg,
            "n_total": self.n_total,
            "pod": self.pod,
            "far": self.far,
            "csi": self.csi,
            "hss": self.hss,
            "accuracy_pct": self.accuracy_pct,
        }


@dataclass
class ContinuousMetrics:
    """Standard continuous verification metrics."""
    errors: List[float] = field(default_factory=list)

    @property
    def n(self) -> int:
        return len(self.errors)

    @property
    def mae(self) -> Optional[float]:
        if not self.errors:
            return None
        return round(sum(abs(e) for e in self.errors) / len(self.errors), 2)

    @property
    def bias(self) -> Optional[float]:
        if not self.errors:
            return None
        return round(sum(self.errors) / len(self.errors), 2)

    @property
    def rmse(self) -> Optional[float]:
        if not self.errors:
            return None
        return round(math.sqrt(sum(e ** 2 for e in self.errors) / len(self.errors)), 2)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "n": self.n,
            "mae": self.mae,
            "bias": self.bias,
            "rmse": self.rmse,
        }


async def compute_binary_accuracy(
    conn,
    district: Optional[str] = None,
    date_from: Optional[_DateLike] = None,
    date_to: Optional[_DateLike] = None,
    threshold_mm: float = 5.0,
    reference_timeout_s: float = REFERENCE_TIMEOUT_S,
) -> Dict[str, Any]:
    """Did our rain record (AgERA5) see the rain that CHIRPS saw, day by day?

    CHIRPS is the reference because it is independent: AgERA5 is made from ERA5, so
    agreeing with ERA5 would prove nothing. A day is wet from threshold_mm up.
    A hit is a day both call wet, a miss one that only CHIRPS does, a false alarm one
    that only AgERA5 does. Only days known to both count. Default period: 90 days.
    """
    start, end = _period(date_from, date_to, 90)
    rows = await _rain_rows(conn, district, start, end)
    if not rows:
        return {
            "status": "no_data",
            "error": "No observed weather data in cache for the specified period",
            "n_observations": 0,
            "rain_on_record": _rain_on_record(rows, start, end),
        }

    centroids = await conn.fetch(
        "SELECT district, ST_Y(ST_Centroid(geom)) AS lat, ST_X(ST_Centroid(geom)) AS lon "
        "FROM rwanda_district_boundaries WHERE $1::text IS NULL OR district ILIKE $1",
        f"%{district}%" if district else None,
    )
    centroid_map = {r["district"]: (float(r["lat"]), float(r["lon"])) for r in centroids}

    overall = BinaryMetrics()
    overall_errors = ContinuousMetrics()
    per_district: Dict[str, Dict[str, Any]] = {}
    matched_days: List[int] = []
    deadline = time.monotonic() + reference_timeout_s

    for name, group in groupby(rows, key=lambda r: r["district"]):
        ours = {r["observation_date"].isoformat(): float(r["precipitation"]) for r in group}
        reference: Dict[str, Optional[float]] = {}
        if name in centroid_map:
            lat, lon = centroid_map[name]
            reference, _ = await asyncio.to_thread(
                forecast_fusion.fetch_chirps_daily, lat, lon, list(ours), max(0.0, deadline - time.monotonic()))

        binary, errors, reference_mm = BinaryMetrics(), ContinuousMetrics(), 0.0
        for day, our_mm in ours.items():
            their_mm = reference.get(day)
            if their_mm is None:
                continue
            binary.add(our_mm >= threshold_mm, their_mm >= threshold_mm)
            errors.errors.append(our_mm - their_mm)
            reference_mm += their_mm

        matched_days.append(binary.n_total)
        overall.merge(binary)
        overall_errors.errors.extend(errors.errors)
        if binary.n_total:
            per_district[name] = {
                "binary": binary.to_dict(),
                "continuous": errors.to_dict(),
                "our_rain_mm": round(reference_mm + sum(errors.errors), 1),
                "chirps_rain_mm": round(reference_mm, 1),
            }

    return {
        "status": "success",
        "reference": "CHIRPS",
        "threshold_mm": threshold_mm,
        "n_observations": overall.n_total,
        "n_districts": len(per_district),
        "rain_on_record": _rain_on_record(rows, start, end, centroid_map),
        "days_compared": min(matched_days),
        "overall_binary": overall.to_dict(),
        "overall_continuous": overall_errors.to_dict(),
        "per_district": per_district,
        "min_sample_warning": (
            "Results may be unreliable with fewer than 20 matched days per district"
            if min(matched_days) < 20 else None
        ),
    }


# ---------------------------------------------------------------------------
# 2. Dry Spell Detector
# ---------------------------------------------------------------------------

@dataclass
class DrySpell:
    """A detected dry spell event."""
    district: str
    start_date: str
    end_date: str
    duration_days: int
    avg_precip_mm: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "district": self.district,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "duration_days": self.duration_days,
            "avg_precipitation_mm_day": self.avg_precip_mm,
        }


async def detect_dry_spells(
    conn,
    district: Optional[str] = None,
    date_from: Optional[_DateLike] = None,
    date_to: Optional[_DateLike] = None,
    threshold_mm: float = 2.0,
    min_duration_days: int = 10,
) -> Dict[str, Any]:
    """Detect historical dry spells from observed weather data.

    Scans weather_daily_cache for consecutive days where daily
    precipitation < threshold_mm for at least min_duration_days.
    A day without a record ends a spell: a gap can shorten one, never invent
    one, so `rain_on_record` says how much of the period was seen.

    Args:
        conn: asyncpg connection
        district: Optional district filter
        date_from: Start date (default: 180 days before date_to)
        date_to: End date (default: today)
        threshold_mm: Daily precipitation threshold (mm)
        min_duration_days: Minimum consecutive days to qualify

    Returns:
        Dict with dry_spells list, summary stats, and per-district counts
    """
    start, end = _period(date_from, date_to, 180)
    rows = await _rain_rows(conn, district, start, end)
    on_record = _rain_on_record(rows, start, end)

    if not rows:
        return {
            "status": "no_data",
            "error": "No observed weather data for the specified period",
            "dry_spells": [],
            "rain_on_record": on_record,
        }

    # Group by district, scan for consecutive dry days
    dry_spells: List[DrySpell] = []

    for d_name, group in groupby(rows, key=lambda r: r["district"]):
        sorted_days = sorted(group, key=lambda r: r["observation_date"])

        streak_start = None
        streak_precips: List[float] = []
        prev_date = None

        for r in sorted_days:
            obs_date = r["observation_date"]
            precip = float(r["precipitation"])

            # Check if this is a consecutive day
            is_consecutive = (
                prev_date is not None
                and (obs_date - prev_date).days == 1
            )

            if precip < threshold_mm:
                if streak_start is None or not is_consecutive:
                    # Start new streak
                    # But first, check if previous streak qualifies
                    if streak_start and len(streak_precips) >= min_duration_days:
                        dry_spells.append(DrySpell(
                            district=d_name,
                            start_date=str(streak_start),
                            end_date=str(prev_date),
                            duration_days=len(streak_precips),
                            avg_precip_mm=round(sum(streak_precips) / len(streak_precips), 2),
                        ))
                    streak_start = obs_date
                    streak_precips = [precip]
                else:
                    streak_precips.append(precip)
            else:
                # Wet day — end streak
                if streak_start and len(streak_precips) >= min_duration_days:
                    dry_spells.append(DrySpell(
                        district=d_name,
                        start_date=str(streak_start),
                        end_date=str(prev_date),
                        duration_days=len(streak_precips),
                        avg_precip_mm=round(sum(streak_precips) / len(streak_precips), 2),
                    ))
                streak_start = None
                streak_precips = []

            prev_date = obs_date

        # End of district — check final streak
        if streak_start and len(streak_precips) >= min_duration_days:
            dry_spells.append(DrySpell(
                district=d_name,
                start_date=str(streak_start),
                end_date=str(prev_date),
                duration_days=len(streak_precips),
                avg_precip_mm=round(sum(streak_precips) / len(streak_precips), 2),
            ))

    # Summary
    per_district_counts: Dict[str, int] = {}
    for ds in dry_spells:
        per_district_counts[ds.district] = per_district_counts.get(ds.district, 0) + 1

    return {
        "status": "success",
        "threshold_mm_day": threshold_mm,
        "min_duration_days": min_duration_days,
        "total_dry_spells": len(dry_spells),
        "districts_affected": len(per_district_counts),
        "longest_spell_days": max((ds.duration_days for ds in dry_spells), default=0),
        "dry_spells": [ds.to_dict() for ds in dry_spells],
        "per_district_counts": per_district_counts,
        "rain_on_record": on_record,
    }


# ---------------------------------------------------------------------------
# 3. NDVI-Weather Cross-Validator
# ---------------------------------------------------------------------------

def _looks(rows: List[Any]) -> List[Tuple[date, float]]:
    """The separate satellite looks in one district's rows, oldest first: see MIN_DAYS_BETWEEN_LOOKS."""
    looks: List[Tuple[date, float]] = []
    for r in rows:
        day, ndvi = r["week_start"], float(r["ndvi_mean"])
        if not looks or (ndvi != looks[-1][1] and (day - looks[-1][0]).days >= MIN_DAYS_BETWEEN_LOOKS):
            looks.append((day, ndvi))
    return looks


async def compute_ndvi_concordance(
    conn,
    district: Optional[str] = None,
    date_from: Optional[_DateLike] = None,
    date_to: Optional[_DateLike] = None,
    ndvi_lag_days: int = 10,
) -> Dict[str, Any]:
    """Did the plants answer the rain on record?

    Between two satellite looks, dry days (< 2 mm a day) with plants fading, or wet
    days (>= 5 mm a day) with plants steady or greening, agree; the opposite
    disagrees. Anything else cannot tell and is counted apart, never as agreement.
    The rain is read ndvi_lag_days earlier than the looks, and a window whose rain is
    known for less than MIN_COVERAGE of its days is left out. No score with fewer
    than MIN_TELLING_WINDOWS windows that can tell. `days_covered` is how much of the
    period the windows span, in the district where they span the least.

    A weak check: on Season B 2026 another district's rain scored as well (0.78) as
    the district's own (0.79), so it can show a wrong season, not a wrong district.

    Default period: 180 days.
    """
    start, end = _period(date_from, date_to, 180)
    ndvi_rows = await conn.fetch(
        "SELECT admin_name, week_start, ndvi_mean FROM agri_indices_cache "
        "WHERE admin_level = 'district' AND ndvi_mean IS NOT NULL AND computed_at >= $1 "
        "AND computed_at::date - week_start = $5 AND week_start BETWEEN $2 AND $3 AND ($4::text IS NULL OR admin_name ILIKE $4) "
        "ORDER BY admin_name, week_start, computed_at",
        datetime.combine(NDVI_SCREENED_SINCE, datetime.min.time()), start, end, f"%{district}%" if district else None,
        NIGHTLY_ROW_DAYS,
    )
    if not ndvi_rows:
        return {
            "status": "insufficient_data",
            "error": "No cloud-checked plant readings (NDVI) for the specified period",
            "concordance_score": None,
            "days_covered": 0,
        }

    rain: Dict[str, Dict[date, float]] = {}
    for r in await _rain_rows(conn, district, start - timedelta(days=ndvi_lag_days), end):
        rain.setdefault(r["district"], {})[r["observation_date"]] = float(r["precipitation"])

    agree = disagree = neutral = 0
    anomalies: List[Dict[str, Any]] = []
    per_district: Dict[str, Dict[str, Any]] = {}

    for name, group in groupby(ndvi_rows, key=lambda r: r["admin_name"]):
        d_agree = d_disagree = d_neutral = d_covered = 0
        looks = _looks(list(group))
        for (prev_day, prev_ndvi), (day, ndvi) in zip(looks, looks[1:]):
            length = (day - prev_day).days
            if length > MAX_DAYS_BETWEEN_LOOKS:
                continue
            first = prev_day - timedelta(days=ndvi_lag_days)
            known = [mm for mm in (rain.get(name, {}).get(first + timedelta(days=i)) for i in range(length)) if mm is not None]
            if len(known) < MIN_COVERAGE * length:
                continue
            d_covered += length
            daily_mm, change = sum(known) / len(known), ndvi - prev_ndvi
            is_dry, is_wet = daily_mm < 2.0, daily_mm >= 5.0
            if (is_dry and change < -0.02) or (is_wet and change >= -0.02):
                d_agree += 1
            elif (is_dry and change > 0.02) or is_wet:
                d_disagree += 1
                anomalies.append({
                    "district": name,
                    "period": f"{prev_day} to {day}",
                    "type": "dry_but_ndvi_rose" if is_dry else "wet_but_ndvi_dropped",
                    "detail": f"Avg precip {daily_mm:.1f}mm/day but NDVI changed by {change:+.3f}",
                    "possible_cause": (
                        "irrigation, shallow groundwater, or weather data underestimates rainfall" if is_dry else
                        "harvest, flood damage, waterlogging, pest/disease, or weather data overestimates rainfall"
                    ),
                })
            else:
                d_neutral += 1

        agree, disagree, neutral = agree + d_agree, disagree + d_disagree, neutral + d_neutral
        per_district[name] = {
            "concordant": d_agree, "discordant": d_disagree, "cannot_tell": d_neutral, "days_covered": d_covered,
            "concordance_score": _concordance_score(d_agree, d_disagree),
        }

    score = _concordance_score(agree, disagree)
    return {
        "status": "success" if score is not None else "insufficient_data",
        "ndvi_lag_days": ndvi_lag_days,
        "concordance_score": score,
        "concordant_events": agree,
        "discordant_events": disagree,
        "cannot_tell_events": neutral,
        "days_covered": min(d["days_covered"] for d in per_district.values()),
        "windows_needed": MIN_TELLING_WINDOWS,
        "anomalies": anomalies[:20],  # cap at 20 for token budget
        "per_district": per_district,
        "interpretation": _interpret_concordance(score),
    }


def _concordance_score(agree: int, disagree: int) -> Optional[float]:
    telling = agree + disagree
    return round(agree / telling, 2) if telling >= MIN_TELLING_WINDOWS else None


def _interpret_concordance(score: Optional[float]) -> str:
    if score is None:
        return "Insufficient data to assess weather-vegetation concordance"
    if score >= 0.85:
        return "HIGH concordance — weather record is well-supported by vegetation response"
    if score >= 0.70:
        return "MODERATE concordance — weather record mostly matches vegetation, some anomalies"
    if score >= 0.50:
        return "LOW concordance — significant mismatches between weather and vegetation data"
    return "VERY LOW concordance — weather data does not match vegetation response, do not use for insurance"


# ---------------------------------------------------------------------------
# 4. Insurance Confidence Rating
# ---------------------------------------------------------------------------

def _missing_parts(binary: Dict[str, Any], ndvi: Dict[str, Any]) -> List[str]:
    """What keeps the season from being rated, in plain words."""
    on_record = binary["rain_on_record"]
    needed = MIN_COVERAGE * on_record["days_in_period"]
    missing = []
    if on_record["days"] < needed:
        missing.append(f"rain is on record for {on_record['days']} of the season's {on_record['days_in_period']} days")
    elif binary["days_compared"] < needed:
        missing.append(f"the independent rain record (CHIRPS) could be read for {binary['days_compared']} of the season's "
                       f"{on_record['days_in_period']} days")
    elif binary["overall_binary"]["pod"] is None:
        missing.append("the independent rain record (CHIRPS) has no wet day to check against")
    if ndvi["days_covered"] < needed or ndvi["concordance_score"] is None:
        missing.append(f"cloud-checked plant readings cover {ndvi['days_covered']} of the season's {on_record['days_in_period']} days"
                       if ndvi["days_covered"] < needed else "too few weeks had rain or drought that plants can confirm")
    return missing


def _recommendation(rating: int) -> str:
    if rating >= 90:
        return "SUITABLE for index insurance underwriting"
    if rating >= 70:
        return "USABLE with caveats — recommend periodic ground-truth checks"
    if rating >= 50:
        return "MARGINAL — supplement with rain gauge data before underwriting"
    return "NOT RECOMMENDED — weather data quality insufficient for insurance"


async def compute_insurance_accuracy(
    conn,
    district: Optional[str] = None,
    season: Optional[str] = None,
    threshold_mm: float = 5.0,
    today: Optional[date] = None,
    reference_timeout_s: float = REFERENCE_TIMEOUT_S,
) -> Dict[str, Any]:
    """Rate the weather record of a district (or all) over the last completed season.

    confidence_rating, 0-100: 40% our rain against CHIRPS (0.6 POD + 0.4 HSS), 35% NDVI
    concordance, 25% share of the season's days on record.
      90+ = suitable for index insurance underwriting
      70-89 = usable with caveats
      50-69 = marginal, recommend ground-truth supplementation
      <50 = not recommended for insurance
    It is None, with status NOT_RATED and what is missing, unless every part is there.
    """
    rated = last_completed_season(season, today or date.today())
    period = {"district": district, "date_from": rated.start, "date_to": rated.end}
    binary = await compute_binary_accuracy(conn, **period, threshold_mm=threshold_mm, reference_timeout_s=reference_timeout_s)
    dry_spells = await detect_dry_spells(conn, **period)
    ndvi = await compute_ndvi_concordance(conn, **period)

    missing = _missing_parts(binary, ndvi)
    rating: Optional[int] = None
    if missing:
        recommendation = f"NOT RATED YET — for {rated.name}, {' and '.join(missing)}"
    else:
        metrics, on_record = binary["overall_binary"], binary["rain_on_record"]
        rating = round(100 * (
            0.4 * (0.6 * metrics["pod"] + 0.4 * max(0.0, metrics["hss"]))
            + 0.35 * ndvi["concordance_score"]
            + 0.25 * on_record["days"] / on_record["days_in_period"]
        ))
        recommendation = _recommendation(rating)

    return {
        "status": NOT_RATED if missing else RATED,
        "district": district or "all",
        "season": rated.name,
        "period": f"{rated.start} to {rated.end}",
        "season_note": "The rating is about the last season that is over. A season still running is not rated.",
        "threshold_mm": threshold_mm,
        "confidence_rating": rating,
        "missing": missing,
        "recommendation": recommendation,
        "components": {
            "binary_accuracy": binary,
            "dry_spells": dry_spells,
            "ndvi_concordance": ndvi,
        },
    }

# Copyright (C) 2025 Ingabe Ltd.
# AGPL-3.0-or-later

"""Tests for weather accuracy engine (insurance metrics)."""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta

import asyncpg
import pytest
import pytest_asyncio

from src.database.pool import _build_postgres_url
from src.services import forecast_fusion, legacy_tool_shim, weather_service
from src.services.legacy_tool_shim import LegacyToolContext, execute_legacy_tool
from src.services.weather_accuracy import (
    NOT_RATED,
    RATED,
    BinaryMetrics,
    ContinuousMetrics,
    Season,
    compute_binary_accuracy,
    compute_insurance_accuracy,
    compute_ndvi_concordance,
    detect_dry_spells,
    last_completed_season,
)

RUN_TAG = uuid.uuid4().hex[:8]
_DISTRICT = f"_test_days_{RUN_TAG}"

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def _get_conn() -> asyncpg.Connection:
    return await asyncpg.connect(_build_postgres_url())


async def _cleanup(conn, district: str) -> None:
    """Remove test data seeded into cache tables."""
    await conn.execute(
        "DELETE FROM weather_daily_cache WHERE district = $1", district
    )
    await conn.execute(
        "DELETE FROM agri_indices_cache WHERE admin_name = $1", district
    )


# ---------------------------------------------------------------------------
# Unit Tests (no DB)
# ---------------------------------------------------------------------------


class TestBinaryMetrics:
    def test_perfect_detection(self):
        m = BinaryMetrics(hits=10, misses=0, false_alarms=0, correct_neg=10, n_total=20)
        assert m.pod == 1.0
        assert m.far == 0.0
        assert m.csi == 1.0
        assert m.hss == 1.0
        assert m.accuracy_pct == 100.0

    def test_no_skill(self):
        m = BinaryMetrics(hits=5, misses=5, false_alarms=5, correct_neg=5, n_total=20)
        assert m.pod == 0.5
        assert m.far == 0.5
        assert m.csi is not None
        assert m.hss is not None
        assert abs(m.hss) < 0.1

    def test_empty(self):
        m = BinaryMetrics()
        assert m.pod is None
        assert m.far is None
        assert m.hss is None
        assert m.accuracy_pct is None

    def test_serializable(self):
        m = BinaryMetrics(hits=3, misses=1, false_alarms=2, correct_neg=4, n_total=10)
        s = json.dumps(m.to_dict())
        assert "pod" in s
        assert "hss" in s


class TestContinuousMetrics:
    def test_basic(self):
        m = ContinuousMetrics(errors=[1.0, -1.0, 2.0, -2.0])
        assert m.n == 4
        assert m.mae == 1.5
        assert m.bias == 0.0
        assert m.rmse is not None

    def test_empty(self):
        m = ContinuousMetrics()
        assert m.mae is None
        assert m.bias is None
        assert m.rmse is None


class TestLastCompletedSeason:
    @pytest.mark.parametrize("label, today, name", [
        ("A", date(2026, 12, 22), "Season A 2025/26"),  # A 2026/27 is still running
        ("A", date(2027, 1, 31), "Season A 2025/26"),
        ("A", date(2027, 2, 1), "Season A 2026/27"),
        ("B", date(2026, 12, 22), "Season B 2026"),
        ("b", date(2026, 6, 30), "Season B 2025"),
        (None, date(2026, 12, 22), "Season B 2026"),
        (None, date(2026, 3, 1), "Season A 2025/26"),
        ("C", date(2026, 12, 22), "Season B 2026"),
    ])
    def test_a_running_season_is_never_the_one_rated(self, label, today, name):
        assert last_completed_season(label, today).name == name

    def test_dates(self):
        assert (Season("A", 2025).start, Season("A", 2025).end) == (date(2025, 9, 1), date(2026, 1, 31))
        assert (Season("B", 2026).start, Season("B", 2026).end) == (date(2026, 2, 1), date(2026, 6, 30))


# ---------------------------------------------------------------------------
# DB Integration Tests
# ---------------------------------------------------------------------------


class TestWeatherOfCertainDays:
    """Sage's tool, with the real database: it was given days as text, refused them unheard, and told our own record as missing."""

    @pytest.fixture
    def recent(self, monkeypatch):
        asked = []

        class Service:
            def fetch_openmeteo_districts(self, places, past_days):
                asked.append(past_days)
                return [{"district": _DISTRICT, "date": str(date.today() - timedelta(days=n)), "temperature_mean": 1.0, "temperature_max": 1.0,
                         "temperature_min": 1.0, "precipitation": 99.0, "solar_radiation": 1.0} for n in range(past_days)]

        monkeypatch.setattr(weather_service, "get_weather_service", lambda: Service())
        return asked

    async def _ask(self, conn, **arguments):
        return await execute_legacy_tool("get_weather_stats", LegacyToolContext(
            user_id=str(uuid.uuid4()), partner_id="", conversation_id=0, map_id="M0", project_id="P0", conn=conn, arguments=arguments))

    async def test_the_days_on_record_are_told(self, recent):
        conn = await _get_conn()
        try:
            await _cleanup(conn, _DISTRICT)
            held = [date.today() - timedelta(days=n) for n in range(8, 60)]
            await conn.executemany("INSERT INTO weather_daily_cache (district, observation_date, precipitation) VALUES ($1, $2, $3)",
                                   [(_DISTRICT, day, 1.5) for day in held])
            first, last = held[40], held[20]
            told = await self._ask(conn, district=_DISTRICT.upper(), date_from=str(first), date_to=str(last))
            days = told["each_day"]
            assert days["columns"][0] == "date" and [row[0] for row in days["rows"]] == [str(day) for day in held[20:41]]
            assert told["in_all"][_DISTRICT]["rain_mm"] == 31.5 and recent == []  # nobody outside is asked for old days
            one_day = await self._ask(conn, district=_DISTRICT, date_from=f"{last}T00:00:00Z", date_to=str(last))
            assert one_day["count"] == 1
        finally:
            await _cleanup(conn, _DISTRICT)
            await conn.close()

    async def test_the_newest_days_bring_the_others_from_the_service_outside(self, recent, monkeypatch):
        conn = await _get_conn()
        try:
            await _cleanup(conn, _DISTRICT)
            await conn.execute("INSERT INTO rwanda_district_boundaries (district, geom) VALUES ($1, ST_Multi(ST_GeomFromText("
                               "'POLYGON((29 -2, 29.1 -2, 29.1 -2.1, 29 -2.1, 29 -2))', 4326)))", _DISTRICT)
            held = date.today() - timedelta(days=5)
            await conn.execute("INSERT INTO weather_daily_cache (district, observation_date, precipitation) VALUES ($1, $2, 1.5)", _DISTRICT, held)
            told = await self._ask(conn, district=_DISTRICT, date_from=str(held - timedelta(days=1)))
            assert told["sources"] == [weather_service.THE_SERVICE] and told["in_all"][_DISTRICT]["rain_mm"] == 99.0 * told["count"]  # not a day of the record among them
            both = await self._ask(conn, district=_DISTRICT, date_from=str(held - timedelta(days=weather_service.SERVICE_REACH)))
            assert both["sources"] == [weather_service.OUR_RECORD, weather_service.THE_SERVICE] and both["two_sources"]
            monkeypatch.setattr(legacy_tool_shim, "_WEATHER_ROWS", 3)
            short = await self._ask(conn, district=_DISTRICT, date_from=str(held - timedelta(days=1)))
            assert len(short["each_day"]["rows"]) == 3 and short["count"] == told["count"] and "Only the newest 3 rows" in short["cut"] and "cut" not in told
            before = await self._ask(conn, district=_DISTRICT, date_from="2001-01-01", date_to="2001-01-31")
            assert (before["status"], before["message"]) == ("no_data", "The weather of these days is not in our record. It is not known: say so.")
            unknown = await self._ask(conn, district="Nowhere", date_from=str(held))
            assert unknown["error"] == "No district is called Nowhere. Ask which district is meant."
            assert "A day is given as" in (await self._ask(conn, district=_DISTRICT, date_from="last week"))["error"]
        finally:
            await conn.execute("DELETE FROM rwanda_district_boundaries WHERE district = $1", _DISTRICT)
            await _cleanup(conn, _DISTRICT)
            await conn.close()


class TestDrySpellDetector:
    async def test_detects_synthetic_dry_spell(self):
        """Seed 20 consecutive dry days, verify detection."""
        district = "_test_dry_spell_detect"
        conn = await _get_conn()
        try:
            await _cleanup(conn, district)
            today = date.today()

            # 5 wet days, then 20 consecutive dry days
            for i in range(5):
                d = today - timedelta(days=30 - i)
                await conn.execute(
                    "INSERT INTO weather_daily_cache "
                    "(district, observation_date, precipitation, temperature_mean, "
                    "temperature_max, temperature_min, solar_radiation) "
                    "VALUES ($1, $2, $3, 20.0, 25.0, 15.0, 18.0)",
                    district, d, 12.0,
                )
            for i in range(20):
                d = today - timedelta(days=25 - i)
                await conn.execute(
                    "INSERT INTO weather_daily_cache "
                    "(district, observation_date, precipitation, temperature_mean, "
                    "temperature_max, temperature_min, solar_radiation) "
                    "VALUES ($1, $2, $3, 20.0, 25.0, 15.0, 18.0)",
                    district, d, 0.3,
                )

            result = await detect_dry_spells(
                conn,
                district=district,
                threshold_mm=2.0,
                min_duration_days=10,
            )

            assert result["status"] == "success"
            assert result["total_dry_spells"] >= 1
            spells = result["dry_spells"]
            assert len(spells) >= 1
            assert spells[0]["duration_days"] >= 10
            assert spells[0]["district"] == district
            # JSON-serializable
            json.dumps(result)
        finally:
            await _cleanup(conn, district)
            await conn.close()

    async def test_no_data(self):
        conn = await _get_conn()
        try:
            result = await detect_dry_spells(
                conn,
                district="NonexistentDistrict999",
            )
            assert result["status"] == "no_data"
        finally:
            await conn.close()


    async def test_sage_sends_dates_as_text_and_a_lost_day_is_not_a_dry_one(self):
        district = f"_test_gap_{RUN_TAG}"
        conn = await _get_conn()
        try:
            # Dry on 1-8 and 10-17 March; the 9th was never recorded.
            await _put_rain(conn, district, {date(2026, 3, d): 0.0 for d in range(1, 18) if d != 9})
            result = await detect_dry_spells(conn, district=district, date_from="2026-03-01", date_to="2026-03-31")
            assert result["dry_spells"] == []
            assert (result["rain_on_record"]["days"], result["rain_on_record"]["days_in_period"]) == (16, 31)
        finally:
            await _cleanup(conn, district)
            await conn.close()


# ---------------------------------------------------------------------------
# The rating, over Season B 2027 (the first one whose plant readings are all cloud-checked)
# ---------------------------------------------------------------------------

SEASON = Season("B", 2027)
AFTER = date(2027, 7, 20)
SEASON_DAYS = [SEASON.start + timedelta(days=i) for i in range((SEASON.end - SEASON.start).days + 1)]


class _WithCentroid:
    """The real database, except for the district's place on the map: a made-up district has no outline."""

    def __init__(self, conn, *districts):
        self.conn, self.districts = conn, districts

    async def fetch(self, sql, *params):
        if "rwanda_district_boundaries" in sql:
            return [{"district": name, "lat": -2.0, "lon": 30.0} for name in self.districts]
        return await self.conn.fetch(sql, *params)


async def _put_rain(conn, district, by_day):
    await conn.executemany(
        "INSERT INTO weather_daily_cache (district, observation_date, precipitation) VALUES ($1, $2, $3)",
        [(district, day, mm) for day, mm in by_day.items()],
    )


async def _put_plants(conn, district, by_day, computed_at=None):
    await conn.executemany(
        "INSERT INTO agri_indices_cache (admin_level, admin_name, week_start, ndvi_mean, computed_at) VALUES ('district', $1, $2, $3, $4)",
        [(district, day, ndvi, datetime.combine(computed_at or day + timedelta(days=7), datetime.min.time())) for day, ndvi in by_day.items()],
    )


def _wet_and_dry(day: date) -> float:
    """Sixteen wet days, then sixteen dry ones, and so on."""
    return 8.0 if ((day - SEASON.start).days // 16) % 2 == 0 else 0.0


def _plants_that_answer() -> dict[date, float]:
    """A row a day, as the nightly job writes; the picture changes every 8 days and follows the rain of 10 days before."""
    ndvi, rows = 0.5, {}
    for i, day in enumerate(SEASON_DAYS):
        if i and i % 8 == 0:
            before = [_wet_and_dry(day - timedelta(days=18 - k)) for k in range(8)]
            ndvi = round(ndvi + (0.03 if sum(before) / 8 >= 5 else -0.03), 3)
        rows[day] = ndvi
    return rows


@pytest_asyncio.fixture(loop_scope="function")
async def place():
    district = f"_test_rating_{RUN_TAG}_{uuid.uuid4().hex[:6]}"
    conn = await _get_conn()
    yield _WithCentroid(conn, district), district
    await _cleanup(conn, district)
    await conn.close()


@pytest.fixture
def chirps(monkeypatch):
    """CHIRPS saw what `rain` says; a day it does not have is None. Nothing goes to the network."""
    asked = []

    def _set(rain):
        def fetch(lat, lon, dates, timeout_s=None):
            asked.append(dates)
            return {day: rain(date.fromisoformat(day)) for day in dates}, set()
        monkeypatch.setattr(forecast_fusion, "fetch_chirps_daily", fetch)
        monkeypatch.setattr(forecast_fusion, "_fetch_observed", lambda *a, **k: pytest.fail("ERA5 is not independent"))
        return asked
    return _set


LEAD = [SEASON.start - timedelta(days=i) for i in range(1, 11)]


async def _rate(conn, district, **more):
    result = await compute_insurance_accuracy(conn, district=district, season="B", today=AFTER, **more)
    json.dumps(result)
    return result


class TestInsuranceAccuracy:
    async def test_a_whole_season_of_rain_is_rated_without_any_plants(self, place, chirps):
        """Rain alone since 22 December 2026: the plants neither raise, lower nor block the rating."""
        conn, district = place
        asked = chirps(_wet_and_dry)
        await _put_rain(conn.conn, district, {day: _wet_and_dry(day) for day in SEASON_DAYS})
        result = await _rate(conn, district)
        assert (result["status"], result["season"], result["confidence_rating"]) == (RATED, "Season B 2027", 100)
        assert set(result["components"]) == {"binary_accuracy", "dry_spells"}
        assert asked == [[day.isoformat() for day in SEASON_DAYS]]  # the season's own days, not the last 150

    @pytest.mark.parametrize("every_day_mm", [0.0, 9.0])
    async def test_a_record_that_says_the_same_every_day_scores_nothing(self, place, chirps, every_day_mm):
        """Rain every day catches every rainy day: with POD in the rating it scored 60, above our own record in 20 districts."""
        conn, district = place
        chirps(_wet_and_dry)
        await _put_rain(conn.conn, district, {day: every_day_mm for day in SEASON_DAYS})
        result = await _rate(conn, district)
        assert (result["status"], result["confidence_rating"]) == (RATED, 0)
        assert result["recommendation"].startswith("NOT RECOMMENDED")

    async def test_the_rating_is_the_skill(self, place, chirps):
        """Our record adds a false wet day for every second dry one: all rain caught, yet far from 100."""
        conn, district = place
        chirps(_wet_and_dry)
        await _put_rain(conn.conn, district, {day: 8.0 if day.toordinal() % 2 else _wet_and_dry(day) for day in SEASON_DAYS})
        result = await _rate(conn, district)
        metrics = result["components"]["binary_accuracy"]["overall_binary"]
        assert metrics["pod"] == 1.0 and 0.4 < metrics["hss"] < 0.6
        assert result["confidence_rating"] == round(100 * metrics["hss"])

    async def test_right_days_with_wrong_amounts_say_so(self, place, chirps):
        conn, district = place
        chirps(_wet_and_dry)
        await _put_rain(conn.conn, district, {day: 3 * _wet_and_dry(day) for day in SEASON_DAYS})
        result = await _rate(conn, district)
        totals = result["components"]["binary_accuracy"]["per_district"][district]
        assert result["confidence_rating"] == 100 and totals["our_rain_mm"] == 3 * totals["chirps_rain_mm"]
        assert "not whether the amounts are right" in result["rating_note"]

    async def test_a_month_of_rain_is_not_a_season(self, place, chirps):
        """22 December 2026: the live table held 31 days, and 100 of 100 was possible."""
        conn, district = place
        chirps(_wet_and_dry)
        await _put_rain(conn.conn, district, {day: _wet_and_dry(day) for day in SEASON_DAYS[-31:]})
        result = await _rate(conn, district)
        assert (result["status"], result["confidence_rating"]) == (NOT_RATED, None)
        assert "rain is on record for 31 of the season's 150 days" in result["recommendation"]

    async def test_a_district_without_any_rain_is_not_passed_over(self, place, chirps):
        conn, district = place
        chirps(_wet_and_dry)
        await _put_rain(conn.conn, district, {day: _wet_and_dry(day) for day in SEASON_DAYS})
        result = await _rate(_WithCentroid(conn.conn, district, f"{district}_empty"), district)
        assert result["missing"] == ["rain is on record for 0 of the season's 150 days"]

    async def test_chirps_not_read_in_time_gives_no_rating(self, place, chirps):
        conn, district = place
        chirps(lambda day: _wet_and_dry(day) if day.month < 4 else None)
        await _put_rain(conn.conn, district, {day: _wet_and_dry(day) for day in SEASON_DAYS})
        result = await _rate(conn, district)
        assert result["confidence_rating"] is None
        assert "CHIRPS" in result["missing"][0] and "59 of the season's 150 days" in result["missing"][0]


class TestComputeBinaryAccuracy:
    async def test_a_miss_is_rain_that_only_chirps_saw_and_a_lost_day_does_not_count(self, place, chirps):
        conn, district = place
        days = [date(2026, 3, d) for d in range(1, 6)]
        chirps(dict(zip(days, [9.0, 9.0, 9.0, 0.0, None])).get)
        await _put_rain(conn.conn, district, dict(zip(days, [9.0, None, 1.0, 7.0, 9.0])))
        result = await compute_binary_accuracy(conn, district=district, date_from=days[0], date_to=days[-1])
        got = result["overall_binary"]
        assert (got["hits"], got["misses"], got["false_alarms"], got["correct_negatives"]) == (1, 1, 1, 0)
        assert result["n_observations"] == result["days_compared"] == 3
        assert result["rain_on_record"]["days"] == 4
        totals = result["per_district"][district]
        assert (totals["our_rain_mm"], totals["chirps_rain_mm"]) == (17.0, 18.0)


class TestNDVIConcordance:
    async def _score(self, conn, district):
        return await compute_ndvi_concordance(conn, district=district, date_from=SEASON.start, date_to=SEASON.end)

    async def test_one_picture_in_eight_rows_is_one_look(self, place):
        conn, district = place
        await _put_rain(conn.conn, district, {day: _wet_and_dry(day) for day in LEAD + SEASON_DAYS})
        await _put_plants(conn.conn, district, _plants_that_answer())
        result = await self._score(conn, district)
        assert result["concordance_score"] == 1.0
        assert result["concordant_events"] + result["cannot_tell_events"] <= len(SEASON_DAYS) // 8

    async def test_weeks_that_cannot_tell_are_not_agreement(self, place):
        conn, district = place
        await _put_rain(conn.conn, district, {day: 3.5 for day in LEAD + SEASON_DAYS})  # neither dry nor wet
        await _put_plants(conn.conn, district, _plants_that_answer())
        result = await self._score(conn, district)
        assert (result["status"], result["concordance_score"], result["concordant_events"]) == ("insufficient_data", None, 0)
        assert result["cannot_tell_events"] > 10

    async def test_rain_that_was_not_recorded_is_not_drought(self, place):
        conn, district = place
        await _put_rain(conn.conn, district, {SEASON_DAYS[0]: 8.0})
        fading = {day: round(0.6 - 0.03 * (i // 8), 3) for i, day in enumerate(SEASON_DAYS)}
        await _put_plants(conn.conn, district, fading)
        assert (await self._score(conn, district))["concordance_score"] is None

    async def test_what_somebody_asked_sage_is_not_a_weekly_reading(self, place):
        conn, district = place
        await _put_rain(conn.conn, district, {day: _wet_and_dry(day) for day in LEAD + SEASON_DAYS})
        await _put_plants(conn.conn, district, _plants_that_answer(), computed_at=AFTER)
        assert (await self._score(conn, district))["days_covered"] == 0

    async def test_readings_from_before_the_cloud_check_are_left_out(self, place):
        conn, district = place
        year_before = {day - timedelta(days=365): ndvi for day, ndvi in _plants_that_answer().items()}
        await _put_plants(conn.conn, district, year_before)
        result = await compute_ndvi_concordance(conn, district=district, date_from=date(2026, 2, 1), date_to=date(2026, 6, 30))
        assert (result["status"], result["days_covered"]) == ("insufficient_data", 0)


class TestToolsJsonValid:
    def test_tools_json_valid(self):
        import pathlib

        tools_path = pathlib.Path("src/geoprocessing/tools.json")
        data = json.loads(tools_path.read_text())
        assert isinstance(data, list)

        names = {t["function"]["name"] for t in data}
        assert "detect_dry_spells" in names
        assert "get_insurance_accuracy" in names
        assert "get_forecast_accuracy" in names

        # Verify get_forecast_accuracy has lookback_days param
        for t in data:
            if t["function"]["name"] == "get_forecast_accuracy":
                props = t["function"]["parameters"]["properties"]
                assert "lookback_days" in props
                break

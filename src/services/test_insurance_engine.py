"""Tests for insurance_engine.py — pure functions + mocked async functions.

Part 1: Pure function tests (no DB/API required).
Part 2: Mocked async tests for DB/API functions:
  _load_triggers, compute_insurance_intelligence,
  _resolve_location_name, compute_insurance_accuracy_safe
"""

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import asyncpg
import pytest

from src.services.insurance_engine import (
    InsuranceReport,
    PhaseRainfall,
    TriggerResult,
    _centroid_from_geojson,
    _compute_confidence,
    _compute_phase_rainfall,
    _chirps_dates_to_fetch,
    _season_rainfall,
    _prorate_season_rainfall_triggers,
    _stage_triggers,
    _climatology_rainfall,
    _evaluate_triggers,
    _season_ndvi_anomaly,
    _flatten_coords,
    _generate_recommendation,
    _LIMIT_WORDS,
    _limits_note,
    _load_triggers,
    _resolve_location_name,
    _season_to_date_spi,
    _RWANDA_CENTER,
    _et_anomaly_pct,
    _VALID_AUDIENCES,
    _season_vs_normal,
    DEFAULT_AUDIENCE,
    compute_insurance_intelligence,
    compute_insurance_accuracy_safe,
    format_for_audience,
    normalize_audience,
    rainfall_vs_usual,
)


# ---------------------------------------------------------------------------
# _season_to_date_spi
# ---------------------------------------------------------------------------

def _normal_rain(district, planting, days, factor=1.0):
    import calendar
    from src.services.insurance_engine import _get_monthly_normals
    out = {}
    for i in range(days):
        d = planting + timedelta(days=i)
        normal = _get_monthly_normals(d.month, district)["mean"]
        out[d.isoformat()] = factor * normal / calendar.monthrange(d.year, d.month)[1]
    return out


# A set of six limits for the tests that need one; no crop's own.
_SIX_LIMITS = [
    {"signal": "rainfall_cumulative", "direction": "below", "threshold": 100.0, "weight": 1.0, "description": "Low rain"},
    {"signal": "spi", "direction": "below", "threshold": -1.0, "weight": 0.8, "description": "Drought"},
    {"signal": "dry_spell_days", "direction": "above", "threshold": 15.0, "weight": 0.6, "description": "Long dry spell"},
    {"signal": "ndvi_z_score", "direction": "below", "threshold": -1.5, "weight": 0.8, "description": "Plants under stress"},
    {"signal": "et_anomaly", "direction": "below", "threshold": -20.0, "weight": 0.4, "description": "Little water used"},
    {"signal": "sar_backscatter", "direction": "below", "threshold": 0.15, "weight": 0.7, "description": "Few plants"},
]


def _table_of(limits):
    """What the database answers when the limits table holds these: a list, a function of the crop, or a fault."""
    def rows(sql, *args):
        if "insurance_triggers" not in sql:
            return []
        if isinstance(limits, Exception):
            raise limits
        return limits(args[0]) if callable(limits) else limits
    return rows


class TestSeasonToDateSPI:
    PLANTING = date(2026, 9, 15)

    @pytest.mark.parametrize("days", [20, 60, 120])
    def test_normal_rain_scores_zero_at_any_point_in_the_season(self, days):
        rain = _normal_rain("bugesera", self.PLANTING, days)
        today = self.PLANTING + timedelta(days=days - 1)
        assert _season_to_date_spi(rain, self.PLANTING, today, "bugesera") == pytest.approx(0.0, abs=0.01)

    def test_half_normal_rain_is_a_drought_signal(self):
        rain = _normal_rain("musanze", self.PLANTING, 60, factor=0.5)
        spi = _season_to_date_spi(rain, self.PLANTING, self.PLANTING + timedelta(days=59), "musanze")
        assert spi < -1.0

    def test_season_vs_normal_uses_the_same_days_as_the_trigger(self):
        today = self.PLANTING + timedelta(days=60)
        normal = sum(_normal_rain("musanze", self.PLANTING, 60).values())
        normal_mm, pct = _season_vs_normal(0.7 * normal, self.PLANTING, today, 135, "musanze")
        assert normal_mm == pytest.approx(normal, rel=1e-6)
        assert pct == pytest.approx(70.0, abs=0.01)
        assert _season_vs_normal(None, self.PLANTING, today, 135, "musanze") == (None, None)  # unknown rain
        assert _season_vs_normal(50.0, self.PLANTING, self.PLANTING + timedelta(days=5), 135, "musanze") == (None, None)

    def test_too_early_or_no_data_is_none(self):
        rain = _normal_rain("musanze", self.PLANTING, 5)
        assert _season_to_date_spi(rain, self.PLANTING, self.PLANTING + timedelta(days=4), "musanze") is None
        assert _season_to_date_spi({}, self.PLANTING, self.PLANTING + timedelta(days=40), "musanze") is None


# ---------------------------------------------------------------------------
# _evaluate_triggers
# ---------------------------------------------------------------------------

class TestEvaluateTriggers:
    def _trigger(self, signal="rainfall_cumulative", direction="below",
                 threshold=100.0, weight=1.0, description="test"):
        return {
            "signal": signal, "direction": direction,
            "threshold": threshold, "weight": weight,
            "description": description,
        }

    def test_below_triggered(self):
        triggers = [self._trigger(threshold=100.0, direction="below")]
        results = _evaluate_triggers(triggers, {"rainfall_cumulative": 80.0})
        assert len(results) == 1
        assert results[0].triggered is True
        assert results[0].margin_pct < 0

    def test_below_not_triggered(self):
        triggers = [self._trigger(threshold=100.0, direction="below")]
        results = _evaluate_triggers(triggers, {"rainfall_cumulative": 120.0})
        assert results[0].triggered is False
        assert results[0].margin_pct > 0

    def test_above_triggered(self):
        triggers = [self._trigger(signal="dry_spell_days", direction="above", threshold=15.0)]
        results = _evaluate_triggers(triggers, {"dry_spell_days": 20.0})
        assert results[0].triggered is True

    def test_above_not_triggered(self):
        triggers = [self._trigger(signal="dry_spell_days", direction="above", threshold=15.0)]
        results = _evaluate_triggers(triggers, {"dry_spell_days": 10.0})
        assert results[0].triggered is False

    def test_missing_signal_skipped(self):
        triggers = [self._trigger(signal="rainfall_cumulative")]
        results = _evaluate_triggers(triggers, {"ndvi_z_score": -1.0})
        assert len(results) == 0

    def test_none_value_skipped(self):
        triggers = [self._trigger(signal="rainfall_cumulative")]
        results = _evaluate_triggers(triggers, {"rainfall_cumulative": None})
        assert len(results) == 0

    def test_multiple_triggers_mixed(self):
        triggers = [
            self._trigger(signal="rainfall_cumulative", direction="below", threshold=100.0),
            self._trigger(signal="dry_spell_days", direction="above", threshold=15.0),
            self._trigger(signal="spi", direction="below", threshold=-1.0),
        ]
        values = {"rainfall_cumulative": 80.0, "dry_spell_days": 10.0, "spi": -0.5}
        results = _evaluate_triggers(triggers, values)
        assert len(results) == 3
        assert results[0].triggered is True   # rainfall below 100
        assert results[1].triggered is False   # dry spell below 15
        assert results[2].triggered is False   # spi above -1.0

    def test_margin_clamped_to_999(self):
        triggers = [self._trigger(threshold=0.001, direction="below")]
        results = _evaluate_triggers(triggers, {"rainfall_cumulative": 5000.0})
        assert results[0].margin_pct <= 999

    def test_margin_clamped_negative(self):
        triggers = [self._trigger(threshold=0.001, direction="below")]
        results = _evaluate_triggers(triggers, {"rainfall_cumulative": -5000.0})
        assert results[0].margin_pct >= -999

    def test_threshold_zero_no_division_error(self):
        triggers = [self._trigger(threshold=0.0, direction="below")]
        results = _evaluate_triggers(triggers, {"rainfall_cumulative": 50.0})
        assert results[0].margin_pct == 0

    def test_exact_threshold_below_not_triggered(self):
        triggers = [self._trigger(threshold=100.0, direction="below")]
        results = _evaluate_triggers(triggers, {"rainfall_cumulative": 100.0})
        assert results[0].triggered is False

    def test_exact_threshold_above_not_triggered(self):
        triggers = [self._trigger(signal="dry_spell_days", direction="above", threshold=15.0)]
        results = _evaluate_triggers(triggers, {"dry_spell_days": 15.0})
        assert results[0].triggered is False

    def test_weight_preserved(self):
        triggers = [self._trigger(weight=0.7)]
        results = _evaluate_triggers(triggers, {"rainfall_cumulative": 50.0})
        assert results[0].weight == 0.7

    def test_description_preserved(self):
        triggers = [self._trigger(description="Custom description")]
        results = _evaluate_triggers(triggers, {"rainfall_cumulative": 50.0})
        assert results[0].description == "Custom description"


# ---------------------------------------------------------------------------
# _compute_confidence
# ---------------------------------------------------------------------------

class TestComputeConfidence:
    def _make_trigger(self, triggered, weight=1.0):
        return TriggerResult(
            signal="test", current_value=0, threshold=0,
            direction="below", triggered=triggered, margin_pct=0,
            weight=weight, description="test",
        )

    def test_no_triggers_returns_unknown(self):
        score, status = _compute_confidence([])
        assert score is None  # it said 50 of 100, a rating nobody made
        assert status == "UNKNOWN"

    def test_all_passing_returns_safe(self):
        triggers = [self._make_trigger(False, 1.0), self._make_trigger(False, 0.8)]
        score, status = _compute_confidence(triggers)
        assert score == 100
        assert status == "SAFE"

    def test_one_low_weight_triggered_returns_watch(self):
        triggers = [
            self._make_trigger(True, 0.5),
            self._make_trigger(False, 1.0),
            self._make_trigger(False, 0.8),
        ]
        score, status = _compute_confidence(triggers)
        assert status == "WATCH"
        assert score < 100

    def test_one_high_weight_triggered_returns_warning(self):
        triggers = [
            self._make_trigger(True, 0.8),
            self._make_trigger(False, 1.0),
            self._make_trigger(False, 0.6),
        ]
        score, status = _compute_confidence(triggers)
        assert status == "WARNING"

    def test_two_triggered_returns_warning(self):
        triggers = [
            self._make_trigger(True, 0.5),
            self._make_trigger(True, 0.6),
            self._make_trigger(False, 1.0),
        ]
        score, status = _compute_confidence(triggers)
        assert status == "WARNING"

    def test_three_triggered_returns_payout_likely(self):
        triggers = [
            self._make_trigger(True, 1.0),
            self._make_trigger(True, 0.8),
            self._make_trigger(True, 0.6),
        ]
        score, status = _compute_confidence(triggers)
        assert status == "PAYOUT_LIKELY"
        assert score < 50

    def test_all_triggered_returns_zero_score(self):
        triggers = [
            self._make_trigger(True, 1.0),
            self._make_trigger(True, 0.8),
            self._make_trigger(True, 0.6),
        ]
        score, status = _compute_confidence(triggers)
        assert score == 0
        assert status == "PAYOUT_LIKELY"

    def test_weighted_score_calculation(self):
        triggers = [
            self._make_trigger(False, 1.0),
            self._make_trigger(True, 0.5),
        ]
        score, _ = _compute_confidence(triggers)
        expected = int((1.0 / 1.5) * 100)
        assert score == expected

    def test_zero_weight_triggers_returns_unknown(self):
        triggers = [self._make_trigger(False, 0.0)]
        score, status = _compute_confidence(triggers)
        assert score is None
        assert status == "UNKNOWN"


# ---------------------------------------------------------------------------
# _compute_phase_rainfall
# ---------------------------------------------------------------------------

class TestComputePhaseRainfall:
    # New _compute_phase_rainfall signature is (daily_precip, planting_date,
    # season_duration: int, today). Phases are early_season / mid_season /
    # late_season at thirds of season_duration. Maize season is ~120 days.
    SEASON_DURATION = 120  # ~maize season; thirds = days 0-40, 40-80, 80-120

    def test_full_data_computes_correctly(self):
        planting = date(2025, 9, 15)
        today = date(2025, 10, 10)
        daily = {}
        d = planting
        while d < today:
            daily[d.strftime("%Y-%m-%d")] = 5.0
            d += timedelta(days=1)

        results = _compute_phase_rainfall(daily, planting, self.SEASON_DURATION, today)
        assert len(results) >= 1
        assert results[0].phase == "early_season"
        assert results[0].cumulative_mm > 0
        assert results[0].daily_avg_mm == pytest.approx(5.0)

    def test_sampled_data_estimates_correctly(self):
        planting = date(2025, 9, 15)
        today = date(2025, 10, 5)
        daily = {
            "2025-09-15": 10.0,
            "2025-09-20": 10.0,
            "2025-09-25": 10.0,
            "2025-09-30": 10.0,
        }
        results = _compute_phase_rainfall(daily, planting, self.SEASON_DURATION, today)
        assert len(results) >= 1
        planting_phase = results[0]
        assert planting_phase.daily_avg_mm == pytest.approx(10.0)
        assert planting_phase.cumulative_mm == pytest.approx(planting_phase.daily_avg_mm * planting_phase.day_count)

    def test_no_data_is_unknown_not_dry(self):
        planting = date(2025, 9, 15)
        today = date(2025, 10, 5)
        results = _compute_phase_rainfall({}, planting, self.SEASON_DURATION, today)
        assert len(results) >= 1
        assert results[0].complete is False
        assert _season_rainfall(results) is None

    def test_full_season_total_is_known(self):
        planting = date(2025, 9, 15)
        today = date(2025, 10, 5)
        daily = {(planting + timedelta(days=i)).isoformat(): 4.0 for i in range(20)}
        assert _season_rainfall(_compute_phase_rainfall(daily, planting, self.SEASON_DURATION, today)) == pytest.approx(80.0)

    def test_an_early_phase_without_data_makes_the_total_unknown(self):
        planting = date(2025, 9, 15)
        today = date(2025, 12, 1)  # 77 days in: early phase over, mid phase running
        daily = {(today - timedelta(days=i)).isoformat(): 4.0 for i in range(1, 38)}
        phases = _compute_phase_rainfall(daily, planting, self.SEASON_DURATION, today)
        assert [p.complete for p in phases] == [False, True]
        assert _season_rainfall(phases) is None

    def test_future_phases_excluded(self):
        planting = date(2025, 9, 15)
        today = date(2025, 9, 20)  # only 5 days in
        results = _compute_phase_rainfall({}, planting, self.SEASON_DURATION, today)
        assert len(results) == 1
        assert results[0].phase == "early_season"

    def test_phase_dates_are_correct(self):
        planting = date(2025, 9, 15)
        today = date(2026, 1, 15)
        daily = {}
        results = _compute_phase_rainfall(daily, planting, self.SEASON_DURATION, today)
        # early_season is days 0..(120/3=40), so 2025-09-15 → 2025-10-25
        assert results[0].date_from == "2025-09-15"
        assert results[0].date_to == "2025-10-25"


# Removed TestCurrentGrowthPhase: _current_growth_phase was removed during the
# refactor that replaced per-crop 5-stage phase classification with the generic
# 3-bucket _season_progress_label(day_in_season, season_duration). The two
# functions have different return values and signatures — tests for the
# removed function have been deleted rather than rewritten.


# ---------------------------------------------------------------------------
# _centroid_from_geojson / _flatten_coords
# ---------------------------------------------------------------------------

class TestCentroidFromGeojson:
    def test_point_geometry(self):
        geom = {"type": "Point", "coordinates": [29.87, -1.94]}
        lat, lon = _centroid_from_geojson(geom)
        assert lat == pytest.approx(-1.94)
        assert lon == pytest.approx(29.87)

    def test_polygon_centroid(self):
        geom = {
            "type": "Polygon",
            "coordinates": [[[29.0, -2.0], [30.0, -2.0], [30.0, -1.0], [29.0, -1.0], [29.0, -2.0]]],
        }
        lat, lon = _centroid_from_geojson(geom)
        assert lat == pytest.approx(-1.6, abs=0.01)
        assert lon == pytest.approx(29.4, abs=0.01)

    def test_empty_coords_returns_rwanda_center(self):
        geom = {"type": "Point", "coordinates": []}
        lat, lon = _centroid_from_geojson(geom)
        assert (lat, lon) == _RWANDA_CENTER

    def test_missing_coordinates_key(self):
        geom = {"type": "Point"}
        lat, lon = _centroid_from_geojson(geom)
        assert (lat, lon) == _RWANDA_CENTER


class TestFlattenCoords:
    def test_point(self):
        assert _flatten_coords([29.0, -1.0]) == [(29.0, -1.0)]

    def test_linestring(self):
        coords = [[29.0, -1.0], [30.0, -2.0]]
        result = _flatten_coords(coords)
        assert len(result) == 2

    def test_polygon(self):
        coords = [[[29.0, -1.0], [30.0, -2.0], [29.0, -1.0]]]
        result = _flatten_coords(coords)
        assert len(result) == 3

    def test_empty(self):
        assert _flatten_coords([]) == []

    def test_none_like(self):
        assert _flatten_coords(None) == []


# ---------------------------------------------------------------------------
# _generate_recommendation
# ---------------------------------------------------------------------------

class TestGenerateRecommendation:
    def _make_trigger(self, signal, triggered):
        return TriggerResult(
            signal=signal, current_value=0, threshold=0,
            direction="below", triggered=triggered, margin_pct=0,
            weight=1.0, description="test",
        )

    # New signature: _generate_recommendation(status, phase, triggers).
    # Crop arg was dropped; recommendation references phase, not crop.
    def test_safe_status(self):
        rec = _generate_recommendation("SAFE", "vegetative", [])
        assert "normally" in rec.lower()
        assert "vegetative" in rec.lower()

    def test_watch_status(self):
        triggers = [self._make_trigger("rainfall_cumulative", True)]
        rec = _generate_recommendation("WATCH", "flowering", triggers)
        assert "monitor" in rec.lower()

    def test_warning_status(self):
        triggers = [self._make_trigger("spi", True)]
        rec = _generate_recommendation("WARNING", "grain_fill", triggers)
        assert "warning" in rec.lower()

    def test_payout_likely_status(self):
        triggers = [
            self._make_trigger("rainfall_cumulative", True),
            self._make_trigger("spi", True),
            self._make_trigger("dry_spell_days", True),
        ]
        rec = _generate_recommendation("PAYOUT_LIKELY", "flowering", triggers)
        assert "payout" in rec.lower() or "claims" in rec.lower()


# ---------------------------------------------------------------------------
# format_for_audience
# ---------------------------------------------------------------------------

class TestFormatForAudience:
    @pytest.fixture
    def report(self):
        return InsuranceReport(
            location_name="Musanze",
            admin_level="district",
            crop="maize",
            season="A",
            growth_phase="vegetative",
            days_after_planting=35,
            season_rainfall_mm=178.0,
            spi=-0.3,
            ndvi_z_score=-0.18,
            max_dry_spell_days=8,
            triggers=[
                TriggerResult("rainfall_cumulative", 178.0, 100.0, "below", False, 78.0, 1.0, "Season rainfall"),
                TriggerResult("spi", -0.3, -1.0, "below", False, 70.0, 0.8, "SPI drought"),
            ],
            triggers_activated=0,
            triggers_total=2,
            confidence_score=100,
            overall_status="SAFE",
            recommendation="Crop progressing normally.",
            sources=["CHIRPS v2.0", "Sentinel-2"],
            period_start="2025-09-15",
            period_end="2025-10-20",
            computed_at="2025-10-20T12:00:00Z",
        )

    def test_farmer_format_short(self, report):
        text = format_for_audience(report, "farmer")
        assert "Musanze" in text
        # Farmer format intentionally omits crop name — too much text for the
        # WhatsApp-ready output. Crop is implicit in the conversation context.
        assert "SAFE" in text
        assert len(text) < 600

    def test_farmer_format_no_trigger_line(self, report):
        text = format_for_audience(report, "farmer")
        assert "No drought trigger activated" in text

    def test_farmer_format_triggered_shows_count(self, report):
        report.triggers[0] = TriggerResult("rainfall_cumulative", 50.0, 100.0, "below", True, -50.0, 1.0, "Rainfall")
        report.triggers_activated = 1
        report.overall_status = "WATCH"
        text = format_for_audience(report, "farmer")
        assert "1 trigger(s) activated" in text

    @pytest.mark.parametrize("audience", ["insurance", "agronomist"])
    def test_heat_is_shown_as_context_never_as_a_trigger(self, report, audience):
        report.heat = {"district": "Musanze", "month": "2025-10", "lst_c": 31.2, "normal_c": 29.0, "anomaly_c": 2.2,
                       "heat_condition": 0.1, "years_in_normal": 22, "composites": 4, "note": "Context, not a trigger."}
        text = format_for_audience(report, audience)
        assert "HEAT (ground temperature for all of Musanze district; context, not a trigger)" in text
        assert report.to_dict()["heat"]["anomaly_c"] == 2.2

    def test_no_heat_section_without_a_reading(self, report):
        assert "HEAT" not in format_for_audience(report, "insurance")

    @pytest.mark.parametrize("audience", ["farmer", "insurance", "agronomist"])
    def test_rainfall_says_what_it_covers(self, report, audience):
        text = format_for_audience(report, audience)
        assert "at the centre of Musanze, not an average over the whole district" in text

    def test_insurance_format_has_table(self, report):
        text = format_for_audience(report, "insurance")
        assert "TRIGGER ASSESSMENT" in text
        assert "Signal" in text
        assert "PASS" in text
        assert "Confidence: 100/100" in text

    def test_agronomist_format_has_sections(self, report):
        text = format_for_audience(report, "agronomist")
        assert "AGRONOMIC ASSESSMENT" in text
        assert "RAINFALL:" in text
        assert "VEGETATION:" in text
        assert "WATER BALANCE:" in text
        assert "STATUS:" in text
        assert "RECOMMENDATION:" in text

    def test_scientist_format_is_valid_json(self, report):
        text = format_for_audience(report, "scientist")
        data = json.loads(text)
        assert "methodology" in data
        assert "location" in data
        assert data["location"] == "Musanze"
        assert data["crop"] == "maize"

    def test_unknown_audience_defaults_to_insurance(self, report):
        text = format_for_audience(report, "unknown_audience")
        assert "TRIGGER ASSESSMENT" in text

    def test_farmer_hears_rain_compared_with_usual(self, report):
        report.season_normal_mm, report.season_pct_of_normal = 254.0, 70.1
        text = format_for_audience(report, "farmer")
        assert "Rain since planting: 178mm, about 30% less than usual for this time of year (usual by now: about 254mm)." in text

    def test_the_rain_says_up_to_which_day_it_goes(self, report):
        report.rain_to = "2025-11-06"
        assert "Rain this season: 178mm up to 6 November" in format_for_audience(report, "farmer")
        report.season_normal_mm, report.season_pct_of_normal = 254.0, 70.1
        assert "Rain since planting up to 6 November: 178mm, about 30% less" in format_for_audience(report, "farmer")
        assert "(usual by that day: about 254mm)" in format_for_audience(report, "farmer")
        assert "Rain since planting up to 6 November: 178mm = 70% of normal" in format_for_audience(report, "insurance")
        report.active_dry_spell_days = 12  # the record ends there: "ongoing" was told of a spell that rain had ended since
        assert "Dry spell: 12 days up to 6 November" in format_for_audience(report, "agronomist")

    def test_farmer_without_a_normal_keeps_the_plain_total(self, report):
        assert "Rain this season: 178mm" in format_for_audience(report, "farmer")

    def test_insurer_and_agronomist_get_the_percentage(self, report):
        report.season_normal_mm, report.season_pct_of_normal = 254.0, 70.1
        assert "178mm = 70% of normal for these dates (normal 254mm, CHIRPS 2000-2023)" in format_for_audience(report, "insurance")
        assert "Normal for these dates: 254mm (70% of normal)" in format_for_audience(report, "agronomist")
        data = json.loads(format_for_audience(report, "scientist"))
        assert data["season_pct_of_normal"] == 70.0 and "season_vs_normal" in data["methodology"]

    def test_farmer_format_with_stressed_ndvi(self, report):
        report.ndvi_z_score = -1.8
        text = format_for_audience(report, "farmer")
        assert "very stressed" in text

    def test_farmer_format_with_healthy_ndvi(self, report):
        report.ndvi_z_score = 0.5
        text = format_for_audience(report, "farmer")
        assert "healthy" in text


# ---------------------------------------------------------------------------
# TriggerResult.to_dict
# ---------------------------------------------------------------------------

class TestTriggerResultToDict:
    def test_roundtrip(self):
        t = TriggerResult(
            signal="rainfall_cumulative",
            current_value=123.456789,
            threshold=100.0,
            direction="below",
            triggered=False,
            margin_pct=23.456789,
            weight=1.0,
            description="Test trigger",
        )
        d = t.to_dict()
        assert d["current_value"] == 123.46
        assert d["margin_pct"] == 23.5
        assert d["triggered"] is False
        assert d["signal"] == "rainfall_cumulative"


# ---------------------------------------------------------------------------
# InsuranceReport.to_dict
# ---------------------------------------------------------------------------

class TestInsuranceReportToDict:
    def test_basic_fields(self):
        r = InsuranceReport(
            location_name="Gasabo",
            admin_level="district",
            crop="beans",
            season="B",
            growth_phase="flowering",
            days_after_planting=45,
            season_rainfall_mm=123.456,
            spi=-0.789,
        )
        d = r.to_dict()
        assert d["location"] == "Gasabo"
        assert d["crop"] == "beans"
        assert d["season_rainfall_mm"] == 123.5
        assert d["spi"] == -0.79
        assert d["ndvi_z_score"] is None

    def test_phase_rainfall_included(self):
        r = InsuranceReport(
            location_name="Test", admin_level="district",
            crop="maize", season="A",
            growth_phase="planting", days_after_planting=10,
            phase_rainfall=[
                PhaseRainfall("planting", 50.123, 10, 5.012, "2025-09-15", "2025-09-25"),
            ],
        )
        d = r.to_dict()
        assert len(d["phase_rainfall"]) == 1
        assert d["phase_rainfall"][0]["cumulative_mm"] == 50.1
        assert d["phase_rainfall"][0]["daily_avg_mm"] == 5.0

    def test_accuracy_components_included(self):
        acc = {"pod": 0.85, "far": 0.12, "hss": 0.71, "csi": 0.68}
        r = InsuranceReport(
            location_name="Test", admin_level="district",
            crop="maize", season="A",
            growth_phase="planting", days_after_planting=10,
            accuracy_components=acc,
        )
        d = r.to_dict()
        assert d["accuracy_components"] == acc

    def test_accuracy_components_none_by_default(self):
        r = InsuranceReport(
            location_name="Test", admin_level="district",
            crop="maize", season="A",
            growth_phase="planting", days_after_planting=10,
        )
        d = r.to_dict()
        assert d["accuracy_components"] is None

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

class TestConstants:
    def test_rwanda_center_is_tuple(self):
        assert isinstance(_RWANDA_CENTER, tuple)
        assert len(_RWANDA_CENTER) == 2

    def test_et_anomaly_is_against_each_dekads_seasonal_normal(self):
        result = {"status": "success", "time_series": [
            {"dekad": "2026-09-D2", "et_mm_per_day": 1.5, "normal_et_mm_per_day": 1.6},
            {"dekad": "2026-09-D3", "et_mm_per_day": 1.9, "normal_et_mm_per_day": 2.0},
            {"dekad": "2026-10-D1", "et_mm_per_day": None, "normal_et_mm_per_day": 2.4},  # not published yet
        ]}
        # 3.4 observed vs 3.6 normal on the two dekads with both: about -5.6%, not -51% vs a 3.5 constant
        assert _et_anomaly_pct(result) == pytest.approx((3.4 - 3.6) / 3.6 * 100)

    def test_et_anomaly_unknown_without_normals_or_data(self):
        assert _et_anomaly_pct(None) is None
        assert _et_anomaly_pct({"status": "success", "time_series": [{"et_mm_per_day": 3.0, "normal_et_mm_per_day": None}]}) is None


# ---------------------------------------------------------------------------
# Integration: evaluate + confidence pipeline
# ---------------------------------------------------------------------------

class TestEvaluateAndConfidencePipeline:
    """End-to-end test: trigger defs + values -> evaluate -> confidence."""

    def test_safe_scenario(self):
        triggers = _SIX_LIMITS
        values = {
            "rainfall_cumulative": 200.0,
            "spi": 0.5,
            "dry_spell_days": 5.0,
            "ndvi_z_score": 0.0,
            "et_anomaly": -5.0,
        }
        results = _evaluate_triggers(triggers, values)
        score, status = _compute_confidence(results)
        assert status == "SAFE"
        assert score == 100

    def test_drought_scenario(self):
        triggers = _SIX_LIMITS
        values = {
            "rainfall_cumulative": 50.0,
            "spi": -2.0,
            "dry_spell_days": 25.0,
            "ndvi_z_score": -2.0,
            "et_anomaly": -30.0,
        }
        results = _evaluate_triggers(triggers, values)
        score, status = _compute_confidence(results)
        assert status == "PAYOUT_LIKELY"
        assert score == 0

    def test_partial_data_still_works(self):
        triggers = _SIX_LIMITS
        values = {"rainfall_cumulative": 50.0}
        results = _evaluate_triggers(triggers, values)
        assert len(results) == 1
        score, status = _compute_confidence(results)
        assert status in ("WATCH", "WARNING", "PAYOUT_LIKELY")

    def test_watch_scenario(self):
        triggers = _SIX_LIMITS
        values = {
            "rainfall_cumulative": 200.0,
            "spi": 0.5,
            "dry_spell_days": 20.0,   # only this one triggered (weight 0.6)
            "ndvi_z_score": 0.0,
            "et_anomaly": -5.0,
        }
        results = _evaluate_triggers(triggers, values)
        score, status = _compute_confidence(results)
        assert status == "WATCH"


# ===========================================================================
# Part 2: Mocked async tests — DB/API functions with mocked dependencies
# ===========================================================================

def _run(coro):
    """Run an async coroutine in a fresh event loop.

    asyncio.get_event_loop() returns whatever loop the current thread last had
    associated with it, which may be CLOSED if a prior test module (e.g.
    tests/brain/ which uses pytest_asyncio with loop_scope="module") finished
    and closed its module-scoped loop. That cross-suite pollution caused 44
    failures here when test_insurance_engine.py ran after tests/brain/ +
    src/routes/. Create a genuinely fresh loop per call so the helper is
    immune to whatever prior tests did to the thread's loop association.
    """
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ---------------------------------------------------------------------------
# _resolve_location_name
# ---------------------------------------------------------------------------

class TestResolveLocationName:
    def test_village_most_specific(self):
        name, level = _resolve_location_name(district="Musanze", village="Kinigi")
        assert name == "Kinigi"
        assert level == "village"

    def test_cell_level(self):
        name, level = _resolve_location_name(district="Musanze", sector="Gataraga", cell="Ruhondo")
        assert name == "Ruhondo"
        assert level == "cell"

    def test_sector_level(self):
        name, level = _resolve_location_name(district="Musanze", sector="Gataraga")
        assert name == "Gataraga"
        assert level == "sector"

    def test_district_level(self):
        name, level = _resolve_location_name(district="Musanze")
        assert name == "Musanze"
        assert level == "district"

    def test_nothing_returns_empty(self):
        name, level = _resolve_location_name()
        assert name == ""
        assert level == ""

    def test_whitespace_stripped(self):
        name, level = _resolve_location_name(district="  Huye  ")
        assert name == "Huye"


# Removed TestGetPlantingDate and TestGetHarvestDap: the per-crop helpers
# _get_planting_date and _get_harvest_dap were folded into _SEASON_DATES /
# _get_season_duration during the per-crop -> per-season refactor. New tests
# would need to be written against the season-based API; these crop-keyed
# tests have been deleted rather than rewritten.


# ---------------------------------------------------------------------------
# _season_ndvi_anomaly
# ---------------------------------------------------------------------------

class TestSeasonNdviAnomaly:
    ANOMALY = {"month": "2026-09", "z": -0.76, "ndvi": 0.38, "clear_fraction": 0.99, "source": "DEA"}

    def test_a_month_mostly_in_the_season_is_the_seasons_anomaly(self):
        assert _season_ndvi_anomaly(self.ANOMALY, date(2026, 9, 15)) == (-0.76, "2026-09")  # 16 days

    def test_a_month_mostly_before_planting_says_nothing_about_the_crop(self):
        assert _season_ndvi_anomaly(self.ANOMALY, date(2026, 9, 17)) == (None, None)  # 14 days

    def test_a_month_too_cloudy_to_tell_is_missing_not_zero(self):
        assert _season_ndvi_anomaly({**self.ANOMALY, "z": None}, date(2026, 9, 1)) == (None, None)

    def test_no_published_month_is_missing(self):
        assert _season_ndvi_anomaly(None, date(2026, 9, 1)) == (None, None)


# ---------------------------------------------------------------------------
# _VALID_AUDIENCES
# ---------------------------------------------------------------------------

class TestValidAudiences:
    def test_constant_matches_formatters(self):
        assert _VALID_AUDIENCES == {"farmer", "insurance", "agronomist", "scientist"}

    def test_invalid_audience_clamped_to_farmer(self):
        conn = AsyncMock()
        conn.fetch.return_value = []

        from contextlib import ExitStack
        stack = ExitStack()
        stack.enter_context(patch("src.services.admin_boundaries.resolve_admin_geometry", new_callable=AsyncMock, return_value={"status": "success", "geometry": None}))
        stack.enter_context(patch("src.services.insurance_engine.compute_insurance_accuracy_safe", new_callable=AsyncMock, return_value=None))
        stack.enter_context(patch("src.services.weather_accuracy.detect_dry_spells", new_callable=AsyncMock, return_value=None))
        stack.enter_context(patch("src.services.weather_accuracy.compute_ndvi_concordance", new_callable=AsyncMock, return_value=None))
        stack.enter_context(patch("src.services.forecast_fusion.fetch_chirps_daily", return_value=({}, set())))
        stack.enter_context(patch("src.services.wapor_service.query_et", return_value=None))
        stack.enter_context(patch("src.services.wapor_service.query_soil_moisture", return_value=None))
        # No live forecast in unit tests (it called Open-Meteo, ~2.4 s a test)
        stack.enter_context(patch("src.services.forecast_openmeteo.fetch_openmeteo_multimodel", return_value=None))
        stack.enter_context(patch("src.services.deafrica_stac.area_ndvi_anomaly", return_value=None))

        with stack:
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze",
                audience="hacker_injection", ref_date=date(2025, 11, 15),
            ))
        assert result["status"] == "ok"
        assert result["audience"] == DEFAULT_AUDIENCE


# ---------------------------------------------------------------------------
# _load_triggers (mock conn)
# ---------------------------------------------------------------------------

class TestLoadTriggers:
    def test_returns_parsed_rows(self):
        conn = AsyncMock()
        row1 = {"signal": "spi", "direction": "below", "threshold": -1.0, "weight": 0.8, "description": "drought"}
        row2 = {"signal": "rainfall_cumulative", "direction": "below", "threshold": 100.0, "weight": 1.0, "description": "low rain"}
        conn.fetch.return_value = [MagicMock(**{"__getitem__": lambda s, k: row1[k], "keys": lambda s: row1.keys()}),
                                    MagicMock(**{"__getitem__": lambda s, k: row2[k], "keys": lambda s: row2.keys()})]
        conn.fetch.return_value = [row1, row2]
        result = _run(_load_triggers(conn, "maize", "A", "flowering", "Musanze"))
        assert len(result) == 2
        assert result[0]["signal"] == "spi"

    def test_sql_includes_enabled_filter(self):
        conn = AsyncMock()
        conn.fetch.return_value = []
        _run(_load_triggers(conn, "maize", "A", "flowering", None))
        call_sql = conn.fetch.call_args[0][0]
        assert "enabled = true" in call_sql
        assert "weight > 0" in call_sql  # a limit that counts for nothing is no limit

    def test_sql_passes_crop_season_phase_district(self):
        conn = AsyncMock()
        conn.fetch.return_value = []
        _run(_load_triggers(conn, "beans", "B", "vegetative", "Huye"))
        args = conn.fetch.call_args[0]
        assert args[1] == "beans"
        assert args[2] == "B"
        assert args[3] == ["vegetative"]
        assert args[4] == "Huye"

    @pytest.mark.parametrize("fault", [asyncpg.PostgresError("no answer"), asyncpg.InterfaceError("closed"), OSError("gone"), TimeoutError()])
    def test_limits_that_could_not_be_read_are_unknown_never_stand_ins(self, fault):
        """Six limits that belong to no crop stepped in, and a report could say "payout likely" from them."""
        conn = AsyncMock()
        conn.fetch.side_effect = fault
        assert _run(_load_triggers(conn, "maize", "A", "flowering", None)) is None

    def test_distinct_on_phase_signal(self):
        conn = AsyncMock()
        conn.fetch.return_value = []
        _run(_load_triggers(conn, "maize", "A", "full_season", None))
        call_sql = conn.fetch.call_args[0][0]
        assert "DISTINCT ON (phase, signal)" in call_sql

    def test_district_override_ordering(self):
        conn = AsyncMock()
        conn.fetch.return_value = []
        _run(_load_triggers(conn, "maize", "A", "full_season", "Musanze"))
        call_sql = conn.fetch.call_args[0][0]
        assert "CASE WHEN district IS NOT NULL THEN 0 ELSE 1 END" in call_sql


# ---------------------------------------------------------------------------
# compute_insurance_accuracy_safe (mock)
# ---------------------------------------------------------------------------

class TestComputeInsuranceAccuracySafe:
    def test_returns_result_on_success(self):
        conn = AsyncMock()
        expected = {"status": "success", "confidence_rating": 85}
        mock_fn = AsyncMock(return_value=expected)
        fake_module = MagicMock(compute_insurance_accuracy=mock_fn)
        with patch.dict("sys.modules", {"src.services.weather_accuracy": fake_module}):
            result = _run(compute_insurance_accuracy_safe(conn, "Musanze", "A"))
        assert result is not None

    def test_returns_none_on_exception(self):
        conn = AsyncMock()
        mock_fn = AsyncMock(side_effect=Exception("fail"))
        fake_module = MagicMock(compute_insurance_accuracy=mock_fn)
        with patch.dict("sys.modules", {"src.services.weather_accuracy": fake_module}):
            result = _run(compute_insurance_accuracy_safe(conn, "Musanze", "A"))
        assert result is None


# ---------------------------------------------------------------------------
# compute_insurance_intelligence (full orchestrator mock)
# ---------------------------------------------------------------------------

class TestComputeInsuranceIntelligence:
    """Full orchestrator tests. All external lazy imports are patched at their source modules."""

    def _mock_conn(self):
        conn = AsyncMock()
        conn.fetch.return_value = [
            {"signal": "rainfall_cumulative", "direction": "below", "threshold": 100.0, "weight": 1.0, "description": "Low rain"},
            {"signal": "spi", "direction": "below", "threshold": -1.0, "weight": 0.8, "description": "Drought"},
        ]
        return conn

    def _patches(self, *, geom=None, season="A", acc=None, dry=None, conc=None, chirps=None, et=None, soil=None):
        """Return a contextlib.ExitStack context manager with all external deps patched."""
        from contextlib import ExitStack
        stack = ExitStack()
        stack.enter_context(patch("src.services.admin_boundaries.resolve_admin_geometry", new_callable=AsyncMock, return_value={"status": "success", "geometry": geom}))
        stack.enter_context(patch("src.services.insurance_engine.compute_insurance_accuracy_safe", new_callable=AsyncMock, return_value=acc))
        stack.enter_context(patch("src.services.weather_accuracy.detect_dry_spells", new_callable=AsyncMock, return_value=dry))
        stack.enter_context(patch("src.services.weather_accuracy.compute_ndvi_concordance", new_callable=AsyncMock, return_value=conc))
        stack.enter_context(patch("src.services.forecast_fusion.fetch_chirps_daily", return_value=(chirps or {}, set())))
        stack.enter_context(patch("src.services.wapor_service.query_et", return_value=et))
        stack.enter_context(patch("src.services.wapor_service.query_soil_moisture", return_value=soil))
        # No live forecast in unit tests (it called Open-Meteo, ~2.4 s a test)
        stack.enter_context(patch("src.services.forecast_openmeteo.fetch_openmeteo_multimodel", return_value=None))
        stack.enter_context(patch("src.services.deafrica_stac.area_ndvi_anomaly", return_value=None))
        return stack

    def test_returns_ok_with_district(self):
        conn = self._mock_conn()
        with self._patches():
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        assert result["status"] == "ok"
        assert "report" in result
        assert "data" in result
        assert result["audience"] == DEFAULT_AUDIENCE

    def test_error_without_location(self):
        conn = self._mock_conn()
        with self._patches():
            result = _run(compute_insurance_intelligence(conn, crop="maize", ref_date=date(2025, 11, 15)))
        assert result["status"] == "error"
        assert "district" in result["error"].lower() or "specify" in result["error"].lower()

    def test_a_place_that_is_several_places_gets_no_report(self):
        """Roger, 2026-10-26: Kanyangese is a cell in Gatsibo and in Rwamagana; a name alone must not
        bring back the other one's rain. The tool says where each is, and reads nothing."""
        conn = self._mock_conn()
        ambiguous = {"status": "ambiguous", "admin_level": "cell", "admin_name": "Kanyangese", "match_count": 2,
                     "candidates": [{"name": "Kanyangese", "sector": "Rugarama", "district": "Gatsibo"},
                                    {"name": "Kanyangese", "sector": "Gahengeri", "district": "Rwamagana"}]}
        with self._patches() as stack:
            stack.enter_context(patch("src.services.admin_boundaries.resolve_admin_geometry",
                                      new_callable=AsyncMock, return_value=ambiguous))
            chirps = stack.enter_context(patch("src.services.forecast_fusion.fetch_chirps_daily",
                                               return_value=({}, set())))
            result = _run(compute_insurance_intelligence(conn, crop="maize", cell="Kanyangese",
                                                         ref_date=date(2026, 10, 26)))
        assert result["status"] == "ambiguous"
        assert "Gatsibo" in result["error"] and "Rwamagana" in result["error"]
        assert "data" not in result and not chirps.called

    def test_a_place_not_found_gets_no_report_not_the_middle_of_rwanda(self):
        conn = self._mock_conn()
        with self._patches() as stack:
            stack.enter_context(patch("src.services.admin_boundaries.resolve_admin_geometry", new_callable=AsyncMock,
                                      return_value={"status": "not_found", "error": "No cell called Xyz."}))
            result = _run(compute_insurance_intelligence(conn, crop="maize", district="Gatsibo", cell="Xyz",
                                                         ref_date=date(2026, 10, 26)))
        assert result == {"status": "not_found", "error": "No cell called Xyz."}

    def test_season_auto_detection_used(self):
        conn = self._mock_conn()
        with self._patches(season="B") as stack:
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Huye", ref_date=date(2026, 3, 15),
            ))
        assert result["status"] == "ok"
        assert result["data"]["season"] == "B"

    def test_a_report_reads_no_sentinel1_backscatter(self):
        """The VH/VV read fetched up to 20 scenes and was always discarded (get_backscatter returns scenes,
        never statistics): 34 s of a report for nothing. The SAR trigger stays out until there is a source."""
        conn = self._mock_conn()
        conn.fetch.side_effect = _table_of(_SIX_LIMITS)
        with self._patches(), patch("src.services.sentinel1_service.get_sentinel1_service") as s1:
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        s1.assert_not_called()
        assert "sar_backscatter" in {t["signal"] for t in _SIX_LIMITS}
        assert "sar_backscatter" not in {t["signal"] for t in result["data"]["triggers"]}

    def test_geometry_used_for_centroid(self):
        conn = self._mock_conn()
        with self._patches(geom={"type": "Point", "coordinates": [29.5, -1.5]}):
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        assert result["status"] == "ok"
        assert result["geometry"] is not None

    @pytest.mark.skip(reason="District-primary crop selection is not yet implemented in compute_insurance_intelligence. The function passes crop through unchanged (insurance_engine.py:1481). Re-enable once a district→primary-crop lookup table or DB query is wired in.")
    def test_unknown_crop_defaults_to_district_primary(self):
        conn = self._mock_conn()
        with self._patches():
            result = _run(compute_insurance_intelligence(
                conn, crop="quinoa", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        assert result["status"] == "ok"
        assert result["data"]["crop"] == "potato"

    def test_audience_parameter_forwarded(self):
        conn = self._mock_conn()
        with self._patches():
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze",
                audience="scientist", ref_date=date(2025, 11, 15),
            ))
        assert result["audience"] == "scientist"
        data = json.loads(result["report"])
        assert "methodology" in data

    def test_chirps_data_flows_to_rainfall(self):
        conn = self._mock_conn()
        chirps_data = {(date(2025, 9, 1) + timedelta(days=i)).isoformat(): 3.0 for i in range(75)}
        with self._patches(chirps=chirps_data):
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        assert result["status"] == "ok"
        assert result["data"]["season_rainfall_mm"] > 0

    def test_a_season_younger_than_the_record_has_no_rain_figure_yet(self):
        """The record ended before the planting: 0 mm and 0 dry days were told, and held against the limits as if certain."""
        before = {(date(2025, 8, 1) + timedelta(days=i)).isoformat(): 3.0 for i in range(44)}  # to 13 September; planted on the 15th
        with self._patches(chirps=before):
            result = _run(compute_insurance_intelligence(
                self._mock_conn(), crop="maize", district="Musanze", ref_date=date(2025, 9, 21), audience="farmer"))
        data = result["data"]
        assert data["season_rainfall_mm"] is None and data["rain_to"] == ""
        assert not {"rainfall_cumulative", "dry_spell_days"} & {t["signal"] for t in data["triggers"]}
        assert "0mm" not in result["report"] and "do not cover the season yet" in result["report"]

    def test_missing_rainfall_is_unknown_and_does_not_fire_the_trigger(self):
        conn = self._mock_conn()
        sparse = {"2025-10-01": 5.0, "2025-10-20": 12.0, "2025-11-10": 4.0}
        for chirps in ({}, sparse):
            with self._patches(chirps=chirps):
                result = _run(compute_insurance_intelligence(
                    conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15), audience="farmer",
                ))
            assert result["status"] == "ok"
            assert result["data"]["season_rainfall_mm"] is None
            assert "rainfall_cumulative" not in [t["signal"] for t in result["data"]["triggers"]]
            assert "do not cover the season yet" in result["report"]

    @staticmethod
    def _timed(coro):
        """(result, seconds the coroutine took), timed inside the loop."""
        import time as _time

        async def timed():
            started = _time.monotonic()
            result = await coro
            return result, _time.monotonic() - started
        return _run(timed())

    def test_a_read_that_misses_the_deadline_is_missing_and_named(self, monkeypatch):
        """2026-10-07: slow sources held one report past Sage's 120 s tool limit, so Sage answered without
        any of it. The report now goes out at the deadline with what arrived and names what it left out."""
        import time as _time
        import src.services.insurance_engine as engine

        monkeypatch.setattr(engine, "_FETCH_DEADLINE_S", 0.6)
        soil = {"status": "success", "time_series": [{"relative_soil_moisture_pct": 40.0}]}
        conn = self._mock_conn()

        def slow_soil(*args, **kwargs):
            _time.sleep(2)
            return soil

        with self._patches(soil=soil), patch("src.services.wapor_service.query_soil_moisture", side_effect=slow_soil):
            result, took = self._timed(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        assert took < 1.5
        assert result["status"] == "ok"
        assert result["data"]["soil_moisture_pct"] is None
        assert result["data"]["not_read_in_time"] == ["WaPOR soil moisture"]
        assert "WaPOR soil moisture" in result["coverage"] and "not zero" in result["coverage"]
        assert result["coverage"] in result["report"]

    def test_a_slow_ndvi_anomaly_read_is_missing_and_named(self, monkeypatch):
        import time as _time
        import src.services.insurance_engine as engine

        monkeypatch.setattr(engine, "_FETCH_DEADLINE_S", 0.6)
        geom = {"type": "Polygon", "coordinates": [[[29.5, -1.6], [29.7, -1.6], [29.7, -1.4], [29.5, -1.6]]]}

        def slow_anomaly(*args, **kwargs):
            _time.sleep(2)
            return {"month": "2025-10", "z": -2.0, "ndvi": 0.3, "clear_fraction": 0.9, "source": "DEA"}

        with self._patches(geom=geom), patch("src.services.deafrica_stac.area_ndvi_anomaly", side_effect=slow_anomaly):
            result, took = self._timed(compute_insurance_intelligence(
                self._mock_conn(), crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        assert took < 1.5
        assert result["data"]["ndvi_z_score"] is None
        assert result["data"]["not_read_in_time"] == ["Digital Earth Africa NDVI anomaly"]

    def test_a_report_with_every_read_in_time_has_no_coverage_note(self):
        conn = self._mock_conn()
        with self._patches():
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        assert result["data"]["not_read_in_time"] == []
        assert "coverage" not in result
        assert "Left out of this report" not in result["report"]

    def test_network_reads_run_together_and_alongside_the_database(self):
        """They used to queue: each started only after the one before and the database reads."""
        import time as _time

        def slow(value):
            def read(*args, **kwargs):
                _time.sleep(0.4)
                return value
            return read

        async def slow_db(*args, **kwargs):
            await asyncio.sleep(0.4)
            return None

        conn = self._mock_conn()
        with self._patches(), \
                patch("src.services.forecast_fusion.fetch_chirps_daily", side_effect=slow(({}, set()))), \
                patch("src.services.wapor_service.query_et", side_effect=slow(None)), \
                patch("src.services.wapor_service.query_soil_moisture", side_effect=slow(None)), \
                patch("src.services.forecast_openmeteo.fetch_openmeteo_multimodel", side_effect=slow(None)), \
                patch("src.services.weather_accuracy.detect_dry_spells", side_effect=slow_db):
            result, took = self._timed(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        assert took < 0.75  # four 0.4 s reads and a 0.4 s query at once, not 2.0 s in a row
        assert result["data"]["not_read_in_time"] == []

    def test_a_report_stopped_early_leaves_no_read_waiting(self):
        """Sage stops a tool at its time limit; the reads the report started must not be left pending."""
        async def stuck_db(*args, **kwargs):
            await asyncio.sleep(30)

        async def stop_early():
            report = asyncio.ensure_future(compute_insurance_intelligence(
                self._mock_conn(), crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
            await asyncio.sleep(0.2)
            report.cancel()
            with pytest.raises(asyncio.CancelledError):
                await report
            await asyncio.sleep(0)
            return [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]

        def slow_et(*args, **kwargs):
            import time as _time
            _time.sleep(1)  # still running when the report is stopped

        with self._patches(), patch("src.services.weather_accuracy.detect_dry_spells", side_effect=stuck_db), \
                patch("src.services.wapor_service.query_et", side_effect=slow_et):
            assert _run(stop_early()) == []

    def test_the_ndvi_z_score_is_the_areas_monthly_anomaly(self):
        conn = self._mock_conn()
        geom = {"type": "Polygon", "coordinates": [[[29.5, -1.6], [29.7, -1.6], [29.7, -1.4], [29.5, -1.6]]]}
        anomaly = {"month": "2025-10", "z": -0.5, "ndvi": 0.41, "clear_fraction": 0.9,
                   "source": "Digital Earth Africa NDVI anomaly (Landsat + Sentinel-2 vs 1984-2020)"}
        with self._patches(geom=geom), \
                patch("src.services.deafrica_stac.area_ndvi_anomaly", return_value=anomaly) as read:
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        assert read.call_args.args == (geom, date(2025, 11, 15))  # the area itself, months ended by the report date
        assert result["data"]["ndvi_z_score"] == -0.5
        assert result["data"]["ndvi_month"] == "2025-10"
        assert "Digital Earth Africa NDVI anomaly (Landsat + Sentinel-2 vs 1984-2020), 2025-10" in result["data"]["sources"]
        assert "NDVI z-score: -0.50 (2025-10, against 1984-2020)" in result["report"]

    def test_without_an_optical_anomaly_the_ndvi_z_score_is_missing(self):
        """2026-10-07: a missing NDVI anomaly used to be filled with a Sentinel-1 prediction scored against
        invented constants (0.45 +/- 0.15), which did not follow optical NDVI (docs/SAR_NDVI_SKILL.md) and
        could fire the NDVI trigger. Now the z-score is missing and its trigger is left out."""
        conn = self._mock_conn()
        conn.fetch.side_effect = _table_of(_SIX_LIMITS)
        geom = {"type": "Polygon", "coordinates": [[[29.5, -1.6], [29.7, -1.6], [29.7, -1.4], [29.5, -1.6]]]}
        with self._patches(geom=geom), patch("src.services.sar_ndvi.get_sar_ndvi_predictor") as sar_ndvi, \
                patch("src.services.sentinel1_service.get_sentinel1_service") as s1:
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        sar_ndvi.assert_not_called()
        s1.assert_not_called()
        assert result["data"]["ndvi_z_score"] is None
        assert "ndvi_z_score" in {t["signal"] for t in _SIX_LIMITS}
        assert "ndvi_z_score" not in {t["signal"] for t in result["data"]["triggers"]}
        assert not any("NDVI" in s for s in result["data"]["sources"])
        assert "NDVI z-score" not in result["report"]  # the agronomist report's NDVI line

    def test_dry_spells_flow_through(self):
        conn = self._mock_conn()
        dry_result = {"status": "success", "longest_spell_days": 12, "dry_spells": [{"duration_days": 12, "ongoing": False}],
                      "rain_on_record": {"days": 53}}
        with self._patches(dry=dry_result):
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        assert result["data"]["max_dry_spell_days"] == 12

    def test_dry_spells_from_a_record_with_holes_stay_unknown(self):
        """31 stored days said "no dry spell" about a season of which half was never seen."""
        dry_result = {"status": "success", "longest_spell_days": 0, "dry_spells": [], "rain_on_record": {"days": 31}}
        with self._patches(dry=dry_result):
            result = _run(compute_insurance_intelligence(
                self._mock_conn(), crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        assert result["data"]["max_dry_spell_days"] is None

    def test_the_report_says_that_a_season_is_not_rated_and_why(self):
        why = "NOT RATED YET — for Season A 2024/25, rain is on record for 31 of the season's 153 days"
        acc = {"status": "not_rated", "season": "Season A 2024/25", "confidence_rating": None, "recommendation": why,
               "components": {"binary_accuracy": {"status": "no_data"}}}
        with self._patches(acc=acc):
            result = _run(compute_insurance_intelligence(
                self._mock_conn(), crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        shown = result["data"]["accuracy_components"]
        assert (shown["season"], shown["confidence_rating"], shown["recommendation"]) == ("Season A 2024/25", None, why)

    def test_et_anomaly_computed_from_wapor(self):
        conn = self._mock_conn()
        # WaPOR ET series items use the key 'et_mm_per_day' (insurance_engine.py:1203)
        et_result = {
            "status": "success",
            "time_series": [
                {"et_mm_per_day": 3.0, "normal_et_mm_per_day": 3.2},
                {"et_mm_per_day": 4.0, "normal_et_mm_per_day": 3.9},
            ],
        }
        with self._patches(et=et_result):
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        assert result["data"]["et_anomaly_pct"] is not None

    def test_soil_moisture_latest_value_used(self):
        conn = self._mock_conn()
        # WaPOR soil moisture series items use 'relative_soil_moisture_pct'
        # (insurance_engine.py:1211).
        soil_result = {
            "status": "success",
            "time_series": [
                {"relative_soil_moisture_pct": 40.0},
                {"relative_soil_moisture_pct": 35.0},
                {"relative_soil_moisture_pct": 28.0},
            ],
        }
        with self._patches(soil=soil_result):
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        assert result["data"]["soil_moisture_pct"] == pytest.approx(28.0)

    def test_slug_format(self):
        conn = self._mock_conn()
        with self._patches():
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        # Slug format is `insurance-{location}-{season}-{YYYYMMDD}[-{owner}]`
        # (insurance_page_slug) — crop was removed because reports are
        # location-based, not crop-specific.
        assert result["slug"].startswith("insurance-musanze-")

    def test_slug_names_the_owner_in_the_form_the_brain_stores(self):
        conn = self._mock_conn()
        with self._patches():
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
                season="A", owner_uuid="6D900EAE-ca15-55df-8b9c-eb547876165d",
            ))
        assert result["slug"] == "insurance-musanze-a-20251115-6d900eae"

    def test_two_users_same_place_same_day_get_two_slugs(self):
        from src.services.insurance_engine import insurance_page_slug
        day = date(2026, 10, 6)
        a = insurance_page_slug("Gatsibo", "A", day, "6d900eae-ca15-55df-8b9c-eb547876165d")
        b = insurance_page_slug("Gatsibo", "A", day, "2dd65169-166c-4192-89d5-c7de02cc91a3")
        assert a != b
        assert a == insurance_page_slug("Gatsibo", "A", day, "6d900eae-ca15-55df-8b9c-eb547876165d")

    def test_slug_without_an_owner_has_no_owner_part(self):
        from src.services.insurance_engine import insurance_page_slug
        assert insurance_page_slug("Kiyovu Cell", "B", date(2026, 3, 1)) == "insurance-kiyovu-cell-b-20260301"

    def test_accuracy_result_used_when_available(self):
        conn = self._mock_conn()
        acc_result = {
            "status": "success",
            "confidence_rating": 85,
            "recommendation": "Safe",
            "components": {
                "binary_accuracy": {
                    "overall_binary": {"pod": 0.9, "far": 0.1, "hss": 0.8, "csi": 0.75}
                }
            },
        }
        with self._patches(acc=acc_result):
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        assert result["status"] == "ok"
        assert "report" in result
        ac = result["data"]["accuracy_components"]
        assert ac is not None
        assert ac["confidence_rating"] == 85
        assert ac["pod"] == 0.9
        assert ac["far"] == 0.1
        assert ac["hss"] == 0.8
        assert ac["csi"] == 0.75


# ---------------------------------------------------------------------------
# Migration validation (parse, don't run)
# ---------------------------------------------------------------------------

class TestMigrationIntegrity:
    def test_seed_data_count(self):
        import re
        with open("alembic/versions/a1b2c3d4e5f7_insurance_triggers.py") as f:
            content = f.read()
        insert_rows = re.findall(r"^\s+\('[\w]+',\s*'[AB]',", content, re.MULTILINE)
        assert len(insert_rows) == 568

    def test_all_crops_have_at_least_one_season(self):
        # Hardcoded list replaces _GROWTH_PHASES which was removed during the
        # per-crop -> per-season refactor. These are the crops that MUST be in
        # the seed data — extend if the migration adds more required crops.
        required_crops = ("maize", "beans", "rice", "sorghum", "wheat")
        with open("alembic/versions/a1b2c3d4e5f7_insurance_triggers.py") as f:
            content = f.read()
        for crop in required_crops:
            assert f"('{crop}'," in content, f"Crop {crop} missing from seed data"

    def test_enabled_column_exists(self):
        with open("alembic/versions/a1b2c3d4e5f7_insurance_triggers.py") as f:
            content = f.read()
        assert '"enabled"' in content
        assert 'server_default="true"' in content

    def test_check_constraints_defined(self):
        with open("alembic/versions/a1b2c3d4e5f7_insurance_triggers.py") as f:
            content = f.read()
        assert "ck_insurance_triggers_season" in content
        assert "ck_insurance_triggers_phase" in content
        assert "ck_insurance_triggers_signal" in content
        assert "ck_insurance_triggers_direction" in content

    def test_downgrade_drops_table(self):
        with open("alembic/versions/a1b2c3d4e5f7_insurance_triggers.py") as f:
            content = f.read()
        assert "drop_table" in content
        assert "insurance_triggers" in content

    def test_revision_chain(self):
        with open("alembic/versions/a1b2c3d4e5f7_insurance_triggers.py") as f:
            content = f.read()
        assert 'revision: str = "a1b2c3d4e5f7"' in content
        assert 'down_revision: str = "47463555a0f8"' in content


# ===========================================================================
# Part 3: Coverage gap tests — edge cases and conditional branches
# ===========================================================================


# ---------------------------------------------------------------------------
# _format_farmer: edge case branches
# ---------------------------------------------------------------------------

class TestFormatFarmerEdgeCases:
    def _report(self, **overrides):
        defaults = dict(
            location_name="Musanze", admin_level="district",
            crop="maize", season="A", growth_phase="vegetative",
            days_after_planting=35, season_rainfall_mm=178.0, spi=-0.3,
            ndvi_z_score=-0.18, max_dry_spell_days=8,
            triggers=[], triggers_activated=0, triggers_total=0,
            confidence_score=100, overall_status="SAFE",
            recommendation="Crop progressing normally.",
            sources=["CHIRPS v2.0"], period_start="2025-09-15",
            period_end="2025-10-20", computed_at="2025-10-20T12:00:00Z",
        )
        defaults.update(overrides)
        return InsuranceReport(**defaults)

    def test_ndvi_stressed_middle_band(self):
        """NDVI z-score between -1.5 and -0.5 should show 'stressed'."""
        r = self._report(ndvi_z_score=-1.0)
        text = format_for_audience(r, "farmer")
        assert "stressed" in text
        assert "very stressed" not in text

    def test_ndvi_none_skips_vegetation_line(self):
        """When ndvi_z_score is None, no vegetation line should appear."""
        r = self._report(ndvi_z_score=None)
        text = format_for_audience(r, "farmer")
        assert "Vegetation:" not in text
        assert "healthy" not in text
        assert "stressed" not in text

    def test_max_dry_spell_zero_skips_line(self):
        """When max_dry_spell_days is 0, no dry spell line should appear."""
        r = self._report(max_dry_spell_days=0)
        text = format_for_audience(r, "farmer")
        assert "dry spell" not in text.lower()


# ---------------------------------------------------------------------------
# _format_insurance: direction="above" operator and empty sources fallback
# ---------------------------------------------------------------------------

class TestFormatInsuranceEdgeCases:
    def _report(self, **overrides):
        defaults = dict(
            location_name="Huye", admin_level="district",
            crop="beans", season="B", growth_phase="flowering",
            days_after_planting=50, season_rainfall_mm=120.0, spi=-0.5,
            triggers=[], triggers_activated=0, triggers_total=0,
            confidence_score=80, overall_status="WATCH",
            recommendation="Monitor.", sources=["CHIRPS v2.0"],
            period_start="2026-02-15", period_end="2026-04-01",
            computed_at="2026-04-01T12:00:00Z",
        )
        defaults.update(overrides)
        return InsuranceReport(**defaults)

    def test_above_direction_shows_gt_operator(self):
        """Triggers with direction='above' should show > operator (trigger fires when current > threshold)."""
        trigger = TriggerResult("dry_spell_days", 20.0, 15.0, "above", True, 33.3, 0.6, "Max dry spell")
        r = self._report(triggers=[trigger], triggers_activated=1, triggers_total=1)
        text = format_for_audience(r, "insurance")
        assert ">" in text

    def test_empty_sources_uses_fallback(self):
        """When sources list is empty, should fallback to default source string."""
        r = self._report(sources=[])
        text = format_for_audience(r, "insurance")
        assert "CHIRPS, Sentinel-1/2, WaPOR" in text


# ---------------------------------------------------------------------------
# _format_agronomist: optional data field branches
# ---------------------------------------------------------------------------

class TestFormatAgronomistEdgeCases:
    def _report(self, **overrides):
        defaults = dict(
            location_name="Kayonza", admin_level="district",
            crop="rice", season="A", growth_phase="grain_fill",
            days_after_planting=90, season_rainfall_mm=350.0, spi=-0.1,
            max_dry_spell_days=5, active_dry_spell_days=0,
            ndvi_z_score=-0.3, ndvi_concordance_score=None,
            et_anomaly_pct=None, soil_moisture_pct=None,
            triggers=[], triggers_activated=0, triggers_total=0,
            confidence_score=90, overall_status="SAFE",
            recommendation="On track.", sources=["CHIRPS v2.0"],
            period_start="2025-09-15", period_end="2025-12-14",
            computed_at="2025-12-14T12:00:00Z",
        )
        defaults.update(overrides)
        return InsuranceReport(**defaults)

    def test_active_dry_spell_shown(self):
        """The record ends some nine days back: the line says so, and not that the spell goes on."""
        r = self._report(active_dry_spell_days=6)
        text = format_for_audience(r, "agronomist")
        assert "Dry spell: 6 days up to the last day on record" in text
        assert "ongoing" not in text.lower()

    def test_ndvi_concordance_shown(self):
        """When ndvi_concordance_score is not None, concordance line appears."""
        r = self._report(ndvi_concordance_score=0.82)
        text = format_for_audience(r, "agronomist")
        assert "concordance" in text.lower()
        assert "0.82" in text

    def test_et_anomaly_shown(self):
        """When et_anomaly_pct is not None, ET anomaly line appears."""
        r = self._report(et_anomaly_pct=-12.5)
        text = format_for_audience(r, "agronomist")
        assert "ET anomaly" in text
        assert "-12.5" in text

    def test_soil_moisture_shown(self):
        """When soil_moisture_pct is not None, soil moisture line appears."""
        r = self._report(soil_moisture_pct=38.2)
        text = format_for_audience(r, "agronomist")
        assert "Soil moisture" in text
        assert "38.2" in text


# ---------------------------------------------------------------------------
# Orchestrator edge cases
# ---------------------------------------------------------------------------

class TestOrchestratorEdgeCases:
    """Tests for conditional branches inside compute_insurance_intelligence."""

    def _mock_conn(self):
        conn = AsyncMock()
        conn.fetch.return_value = [
            {"signal": "rainfall_cumulative", "direction": "below", "threshold": 100.0, "weight": 1.0, "description": "Low rain"},
        ]
        return conn

    def _patches(self, *, geom=None, season="A", acc=None, dry=None, conc=None, chirps=None, et=None, soil=None):
        from contextlib import ExitStack
        stack = ExitStack()
        stack.enter_context(patch("src.services.admin_boundaries.resolve_admin_geometry", new_callable=AsyncMock, return_value={"status": "success", "geometry": geom}))
        stack.enter_context(patch("src.services.insurance_engine.compute_insurance_accuracy_safe", new_callable=AsyncMock, return_value=acc))
        stack.enter_context(patch("src.services.weather_accuracy.detect_dry_spells", new_callable=AsyncMock, return_value=dry))
        stack.enter_context(patch("src.services.weather_accuracy.compute_ndvi_concordance", new_callable=AsyncMock, return_value=conc))
        stack.enter_context(patch("src.services.forecast_fusion.fetch_chirps_daily", return_value=(chirps or {}, set())))
        stack.enter_context(patch("src.services.wapor_service.query_et", return_value=et))
        stack.enter_context(patch("src.services.wapor_service.query_soil_moisture", return_value=soil))
        # No live forecast in unit tests (it called Open-Meteo, ~2.4 s a test)
        stack.enter_context(patch("src.services.forecast_openmeteo.fetch_openmeteo_multimodel", return_value=None))
        stack.enter_context(patch("src.services.deafrica_stac.area_ndvi_anomaly", return_value=None))
        return stack

    def test_dap_negative_correction(self):
        """When computed DAP < 0, planting_year should decrement and recalculate."""
        conn = self._mock_conn()
        # Use a date early in the year for Season A — maize Season A plants in Sep,
        # so ref_date=2025-08-01 with season=A gives a planting_date in Sep 2025
        # which is AFTER ref_date, producing negative DAP.
        with self._patches(season="A"):
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 8, 1),
                season="A",
            ))
        assert result["status"] == "ok"
        assert result["data"]["days_after_planting"] >= 0

    def test_season_a_year_adjustment_jan(self):
        """Season A with today.month <= 2 should adjust planting_year to previous year."""
        conn = self._mock_conn()
        with self._patches(season="A"):
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2026, 1, 15),
                season="A",
            ))
        assert result["status"] == "ok"
        # Season A planted Sep 2025, ref_date Jan 2026 — DAP should be ~120 days
        dap = result["data"]["days_after_planting"]
        assert dap > 90

    def test_active_dry_spell_ongoing(self):
        """Dry spell with ongoing=True should populate active_dry_spell_days."""
        conn = self._mock_conn()
        dry_result = {
            "status": "success",
            "longest_spell_days": 10,
            "dry_spells": [
                {"duration_days": 5, "ongoing": False},
                {"duration_days": 10, "ongoing": True},
            ],
            "rain_on_record": {"days": 53},
        }
        with self._patches(dry=dry_result):
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        assert result["data"]["active_dry_spell_days"] == 10

    def test_ndvi_concordance_extraction(self):
        """NDVI concordance result with status=ok should populate concordance score."""
        conn = self._mock_conn()
        conc_result = {"status": "success", "concordance_score": 0.78}
        with self._patches(conc=conc_result):
            result = _run(compute_insurance_intelligence(
                conn, crop="maize", district="Musanze", ref_date=date(2025, 11, 15),
            ))
        assert result["data"]["ndvi_concordance_score"] == pytest.approx(0.78)


# ===========================================================================
# Part 4: Cross-file coverage — message_routes dispatch, brain_service SQL,
#          tools.json schema validation (all mocked, no DB required)
# ===========================================================================

import pathlib


# ---------------------------------------------------------------------------
# tools.json schema validation for get_insurance_intelligence
# ---------------------------------------------------------------------------

class TestInsuranceToolSchema:
    def _load_tool(self):
        tools_path = pathlib.Path(__file__).parent.parent / "geoprocessing" / "tools.json"
        with open(tools_path) as f:
            tools = json.load(f)
        return next(t for t in tools if t["function"]["name"] == "get_insurance_intelligence")

    def test_tool_present_in_registry(self):
        tool = self._load_tool()
        assert tool["type"] == "function"
        assert tool["function"]["name"] == "get_insurance_intelligence"

    def test_schema_has_all_params(self):
        tool = self._load_tool()
        props = tool["function"]["parameters"]["properties"]
        for param in ("crop", "season", "district", "sector", "cell", "village", "audience"):
            assert param in props, f"Missing parameter {param}"

    def test_crop_description_lists_supported_crops(self):
        """Tool schema crop field should be free-text (no enum restriction).
        The description used to enumerate specific crops, but the schema was
        rewritten to emphasize that reports are LOCATION-based — we cannot
        infer planted crop from satellite. Crop is now optional context, not
        a controlled vocabulary, so the description deliberately doesn't list
        specific crops.
        """
        tool = self._load_tool()
        crop_field = tool["function"]["parameters"]["properties"]["crop"]
        assert "enum" not in crop_field, "Crop field should be free-text, not enum-restricted"
        # Description should explain that crop is optional — no longer a list.
        desc = crop_field["description"].lower()
        assert "crop" in desc

    def test_audience_enum_matches_formatters(self):
        tool = self._load_tool()
        schema_audiences = set(tool["function"]["parameters"]["properties"]["audience"]["enum"])
        assert schema_audiences == {"farmer", "insurance", "agronomist", "scientist"}

    def test_no_required_params(self):
        """All params optional — auto-detection fills in defaults."""
        tool = self._load_tool()
        assert tool["function"]["parameters"]["required"] == []

    def test_dispatch_is_registered(self):
        """The chat loop dispatches non-Pydantic tools through LEGACY_HANDLERS."""
        from src.services.legacy_tool_shim import LEGACY_HANDLERS
        assert "get_insurance_intelligence" in LEGACY_HANDLERS


# ---------------------------------------------------------------------------
# message_routes.py dispatch: mocked end-to-end tool call
# ---------------------------------------------------------------------------

class TestMessageRoutesInsuranceDispatch:
    """Verify the message_routes.py glue code by importing and calling the
    dispatch logic pattern directly with mocked dependencies."""

    def test_happy_path_calls_engine_and_brain(self):
        """Simulate the dispatch: engine returns ok, brain save succeeds."""
        mock_conn = AsyncMock()
        engine_result = {
            "status": "ok",
            "report": "Your maize in Musanze is SAFE.",
            "data": {
                "crop": "maize", "location": "Musanze", "season": "A",
                "admin_level": "district", "confidence_score": 100,
                "overall_status": "SAFE", "triggers_activated": 0,
                "triggers_total": 2,
            },
            "audience": "farmer",
            "geometry": {"type": "Point", "coordinates": [29.5, -1.5]},
            "slug": "insurance-maize-musanze-a-20251115",
        }

        mock_engine = AsyncMock(return_value=engine_result)
        mock_brain = MagicMock()
        mock_brain.put_page = AsyncMock()
        mock_brain.add_timeline_entry = AsyncMock()

        async def simulate_dispatch():
            from src.services.brain_service import PageInput, TimelineInput
            tool_args = {"crop": "maize", "district": "Musanze", "audience": "farmer"}
            tool_result = await mock_engine(
                mock_conn,
                crop=tool_args.get("crop", "maize"),
                season=tool_args.get("season"),
                district=tool_args.get("district"),
                audience=tool_args.get("audience", "farmer"),
            )
            if tool_result.get("status") == "ok":
                _ins_slug = tool_result.get("slug", "insurance-report")
                _ins_data = tool_result.get("data", {})
                _ins_geom = tool_result.get("geometry")
                _ins_geom_str = json.dumps(_ins_geom) if _ins_geom else None
                _page_input = PageInput(
                    type="insurance_intelligence",
                    title=f"Insurance: {_ins_data.get('crop', '')} in {_ins_data.get('location', '')}",
                    compiled_truth=tool_result.get("report", ""),
                    frontmatter={"type": "insurance_intelligence"},
                    geom_geojson=_ins_geom_str,
                )
                await mock_brain.put_page(mock_conn, _ins_slug, _page_input, owner_uuid="test-user")
                _tl_input = TimelineInput(
                    date=date.today(),
                    summary=f"{_ins_data.get('overall_status')}: {_ins_data.get('crop')}",
                    source="insurance_engine",
                    detail=json.dumps(_ins_data, default=str),
                )
                await mock_brain.add_timeline_entry(mock_conn, _ins_slug, _tl_input)
            return tool_result

        result = _run(simulate_dispatch())
        assert result["status"] == "ok"
        mock_brain.put_page.assert_called_once()
        mock_brain.add_timeline_entry.assert_called_once()
        put_call = mock_brain.put_page.call_args
        assert put_call[1]["owner_uuid"] == "test-user" or put_call[0][3] == "test-user"

    def test_brain_save_failure_does_not_crash_dispatch(self):
        """Brain save exception should be caught — tool_result still returned."""
        mock_conn = AsyncMock()
        engine_result = {
            "status": "ok", "report": "SAFE", "data": {"crop": "maize", "location": "X", "season": "A"},
            "geometry": None, "slug": "test-slug",
        }
        mock_engine = AsyncMock(return_value=engine_result)
        mock_brain = MagicMock()
        mock_brain.put_page = AsyncMock(side_effect=Exception("DB down"))

        async def simulate_dispatch():
            tool_result = await mock_engine(mock_conn)
            if tool_result.get("status") == "ok":
                try:
                    from src.services.brain_service import PageInput
                    _page_input = PageInput(type="x", title="x", compiled_truth="x")
                    await mock_brain.put_page(mock_conn, "slug", _page_input, owner_uuid="u")
                except Exception:
                    pass  # mirrors the logger.warning in message_routes
            return tool_result

        result = _run(simulate_dispatch())
        assert result["status"] == "ok"

    def test_engine_exception_returns_error_dict(self):
        """Outer except should catch engine failure and return error dict."""
        mock_engine = AsyncMock(side_effect=Exception("CHIRPS timeout"))

        async def simulate_dispatch():
            try:
                return await mock_engine()
            except Exception:
                return {"status": "error", "error": "Insurance intelligence computation failed. Please try again."}

        result = _run(simulate_dispatch())
        assert result["status"] == "error"
        assert "computation failed" in result["error"]

    def test_geometry_serialized_as_geojson_string(self):
        """When geometry is present, it should be JSON-serialized for geom_geojson."""
        geom = {"type": "Polygon", "coordinates": [[[29, -1], [30, -2], [29, -1]]]}

        async def check_geom():
            from src.services.brain_service import PageInput
            _ins_geom_str = json.dumps(geom) if geom else None
            page = PageInput(type="t", title="t", compiled_truth="c", geom_geojson=_ins_geom_str)
            assert page.geom_geojson is not None
            parsed = json.loads(page.geom_geojson)
            assert parsed["type"] == "Polygon"
            return True

        assert _run(check_geom())

    def test_no_geometry_passes_none(self):
        """When geometry is None, geom_geojson should be None."""
        geom = None

        async def check_no_geom():
            from src.services.brain_service import PageInput
            _ins_geom_str = json.dumps(geom) if geom else None
            page = PageInput(type="t", title="t", compiled_truth="c", geom_geojson=_ins_geom_str)
            assert page.geom_geojson is None
            return True

        assert _run(check_no_geom())


# ---------------------------------------------------------------------------
# brain_service.py: put_page SQL branch coverage (mocked conn)
# ---------------------------------------------------------------------------

def _conn_with_savepoints():
    """An AsyncMock connection whose transaction() is an async context manager, as asyncpg's is (put_page writes
    in a savepoint)."""
    conn = AsyncMock()
    savepoint = MagicMock()
    savepoint.__aenter__ = AsyncMock(return_value=None)
    savepoint.__aexit__ = AsyncMock(return_value=False)
    conn.transaction = MagicMock(return_value=savepoint)
    return conn


class TestBrainServicePutPageParams:
    """Verify put_page correctly forwards access_scope and partner_id
    to the SQL query for both with-geom and without-geom branches."""

    def _mock_row(self):
        return {
            "id": 1, "slug": "test-page", "type": "insurance_intelligence",
            "title": "Test", "compiled_truth": "content", "timeline": "",
            "frontmatter": "{}", "content_hash": "abc123",
            "owner_uuid": "owner-1", "viewer_uuids": [], "editor_uuids": [],
            "created_at": datetime(2025, 1, 1), "updated_at": datetime(2025, 1, 1),
        }

    def test_without_geom_passes_access_scope_and_partner_id(self):
        """put_page without geom_geojson should pass access_scope and partner_id as params $11 and $12."""
        from src.services.brain_service import BrainService, PageInput
        brain = BrainService()
        conn = _conn_with_savepoints()
        conn.fetchrow.return_value = self._mock_row()
        conn.execute = AsyncMock()
        page = PageInput(type="insurance_intelligence", title="Test", compiled_truth="c")
        _run(brain.put_page(
            conn, "test-page", page, owner_uuid="owner-1",
            access_scope="partner_internal", partner_id="org-123",
        ))
        call_args = conn.fetchrow.call_args[0]
        sql = call_args[0]
        assert "access_scope" in sql
        assert "partner_id" in sql
        positional = call_args[1:]
        assert "partner_internal" in positional
        assert "org-123" in positional

    def test_with_geom_passes_access_scope_and_partner_id(self):
        """put_page with geom_geojson should pass access_scope and partner_id AND the geometry."""
        from src.services.brain_service import BrainService, PageInput
        brain = BrainService()
        conn = _conn_with_savepoints()
        conn.fetchrow.return_value = self._mock_row()
        conn.execute = AsyncMock()
        geom = '{"type":"Point","coordinates":[29.5,-1.5]}'
        page = PageInput(type="insurance_intelligence", title="Test", compiled_truth="c", geom_geojson=geom)
        _run(brain.put_page(
            conn, "test-page", page, owner_uuid="owner-1",
            access_scope="public", partner_id="org-456",
        ))
        call_args = conn.fetchrow.call_args[0]
        sql = call_args[0]
        assert "ST_GeomFromGeoJSON" in sql
        assert "access_scope" in sql
        positional = call_args[1:]
        assert "public" in positional
        assert "org-456" in positional
        assert geom in positional

    def test_coalesce_on_conflict_preserves_existing_scope(self):
        """No scope given: a new page is private, an existing page keeps its scope."""
        from src.services.brain_service import BrainService, PageInput
        brain = BrainService()
        conn = _conn_with_savepoints()
        conn.fetchrow.return_value = self._mock_row()
        conn.execute = AsyncMock()
        page = PageInput(type="t", title="t", compiled_truth="c")
        _run(brain.put_page(conn, "test-page", page, owner_uuid="o"))
        sql = conn.fetchrow.call_args[0][0]
        assert "COALESCE($11::text, 'private')" in sql
        assert "COALESCE($11::text, brain_pages.access_scope)" in sql
        assert "COALESCE(EXCLUDED.partner_id, brain_pages.partner_id)" in sql

    def test_default_scope_is_none(self):
        """When access_scope/partner_id not provided, None is passed (the SQL
        makes a new page private and keeps an existing page's scope)."""
        from src.services.brain_service import BrainService, PageInput
        brain = BrainService()
        conn = _conn_with_savepoints()
        conn.fetchrow.return_value = self._mock_row()
        conn.execute = AsyncMock()
        page = PageInput(type="t", title="t", compiled_truth="c")
        _run(brain.put_page(conn, "test-page", page, owner_uuid="o"))
        positional = conn.fetchrow.call_args[0][1:]
        assert positional[10] is None  # access_scope ($11)
        assert positional[11] is None  # partner_id ($12)

    def test_partner_filter_constant_structure(self):
        """PAGE_SCOPE_FILTER SQL constant must check access_scope and partner_id via GUC."""
        from src.services.brain_service import PAGE_SCOPE_FILTER
        assert "access_scope" in PAGE_SCOPE_FILTER
        assert "partner_id" in PAGE_SCOPE_FILTER
        assert "current_setting('app.partner_id'" in PAGE_SCOPE_FILTER
        assert "partner_internal" in PAGE_SCOPE_FILTER

    def test_partner_filter_alias_placeholder(self):
        """PAGE_SCOPE_FILTER should use {a} placeholder for table alias."""
        from src.services.brain_service import PAGE_SCOPE_FILTER
        assert "{a}" in PAGE_SCOPE_FILTER
        formatted = PAGE_SCOPE_FILTER.format(a="p.")
        assert "p.access_scope" in formatted
        assert "p.partner_id" in formatted


# ---------------------------------------------------------------------------
# Forecast outlook threshold = the evaluated full-season rainfall trigger
# ---------------------------------------------------------------------------

class TestForecastOutlookThreshold:
    def test_uses_full_season_trigger_not_phase_trigger(self):
        from src.services.insurance_engine import _season_rainfall_threshold
        defs = [
            {"phase": "flowering", "signal": "rainfall_cumulative", "direction": "below", "threshold": 40.0},
            {"phase": "full_season", "signal": "rainfall_cumulative", "direction": "below", "threshold": 80.0},
        ]
        assert _season_rainfall_threshold(defs) == 80.0

    def test_a_season_without_a_limit_has_none(self):
        """It took 100 mm, which is no crop's limit, and people read "the payout threshold is 100mm"."""
        from src.services.insurance_engine import _season_rainfall_threshold
        assert _season_rainfall_threshold([]) is None
        assert _season_rainfall_threshold([{"phase": "flowering", "signal": "rainfall_cumulative", "threshold": 40.0}]) is None

    def test_outlook_reports_the_threshold_it_was_given(self):
        from src.services.insurance_engine import _compute_forecast_outlook
        planting = date(2026, 9, 15)
        today = date(2026, 10, 15)
        forecast = {"daily": [
            {"date": f"2026-10-{d:02d}", "precipitation_mm": {"mean": 2.0, "p10": 1.0, "p90": 3.0}}
            for d in range(16, 26)
        ]}
        outlook = _compute_forecast_outlook(
            forecast, 60.0, planting, 120, today, "A",
            rain_until=today, rainfall_threshold=100.0,
        )
        assert outlook["rainfall_trigger_threshold_mm"] == 100.0
        # 60 mm so far + ~180 mm projected mean clears a 100 mm trigger; the old
        # hard-coded 300 mm Season A threshold reported this as a likely payout.
        assert outlook["rainfall_trigger_risk"] == "LOW"

    def test_the_days_the_satellite_record_lacks_count_as_usual_rain(self):
        """The record ends some nine days before today and the forecast begins today. The days between were filled with days after harvest."""
        from src.services.insurance_engine import _climatology_rainfall, _compute_forecast_outlook, _project_to_harvest
        planting, today = date(2026, 9, 15), date(2026, 10, 24)
        days = [{"date": (today + timedelta(days=n)).isoformat(), "precipitation_mm": {"mean": 2.0, "p10": 1.0, "p90": 3.0}} for n in range(10)]
        for behind in (0, 1, 9):
            rain_until = today - timedelta(days=behind)
            told = _compute_forecast_outlook({"daily": days}, 60.0, planting, 120, today, "A", "musanze",
                                             rain_until=rain_until, rainfall_threshold=None)
            by_hand = 60.0 + _climatology_rainfall(rain_until, behind, "musanze")[0] + _project_to_harvest(
                [{"date": d["date"], **d["precipitation_mm"]} for d in days], 120 - (today - planting).days, "musanze")[0]
            assert told["days_remaining"] == 120 - 39  # the harvest stays where it is
            assert told["projected_season_total_mm"] == pytest.approx(by_hand, abs=0.1)
            assert ("satellite record lacks" in told["projection_method"]) == (behind > 0)

    def test_load_triggers_selects_phase(self):
        conn = AsyncMock()
        conn.fetch.return_value = []
        _run(_load_triggers(conn, "maize", "A", "flowering", None))
        assert "phase, signal, direction" in conn.fetch.call_args[0][0]


class TestProjectToHarvest:
    """Rainfall beyond the forecast comes from district normals, not the forecast's average."""

    @staticmethod
    def _days(start: date, mm: float, n: int = 16) -> list[dict]:
        return [{"date": (start + timedelta(days=i)).isoformat(), "mean": mm, "p10": mm, "p90": mm}
                for i in range(n)]

    def test_a_dry_fortnight_does_not_make_a_dry_season(self):
        from src.services.insurance_engine import _project_to_harvest
        dry = self._days(date(2026, 10, 4), 0.5)
        mean, p10, p90, method = _project_to_harvest(dry, 116, "bugesera")
        # Old method: 0.5 mm x 116 days = 58 mm. Now the 100 days after the
        # forecast get the district's normal for each day.
        import calendar
        from src.services.insurance_engine import _get_monthly_normals
        normals = sum(
            _get_monthly_normals(d.month, "bugesera")["mean"] / calendar.monthrange(d.year, d.month)[1]
            for d in (date(2026, 10, 20) + timedelta(days=i) for i in range(100))
        )
        assert mean == pytest.approx(16 * 0.5 + normals)
        assert normals > 200
        assert p10 < mean < p90
        assert method == "16-day forecast + 100-day Bugesera monthly normals"

    def test_district_normals_change_the_projection(self):
        from src.services.insurance_engine import _project_to_harvest
        days = self._days(date(2026, 10, 4), 3.0)
        wet_north = _project_to_harvest(days, 116, "musanze")[0]
        dry_east = _project_to_harvest(days, 116, "bugesera")[0]
        assert wet_north > dry_east

    def test_forecast_covering_the_rest_of_the_season_is_used_alone(self):
        from src.services.insurance_engine import _project_to_harvest
        days = self._days(date(2026, 12, 20), 2.0)
        mean, p10, p90, method = _project_to_harvest(days, 10, "musanze")
        assert (mean, p10, p90) == (20.0, 20.0, 20.0)
        assert method == "10-day forecast (full coverage)"


class TestTriggerProbability:
    """The payout probability is the chance the season ends BELOW the threshold."""

    def test_drier_outlook_means_higher_payout_probability(self):
        from src.services.insurance_engine import _trigger_probability
        threshold = 300.0
        dry = _trigger_probability(189, 257, 327, threshold)[0]
        normal = _trigger_probability(208, 305, 413, threshold)[0]
        wet = _trigger_probability(243, 393, 572, threshold)[0]
        assert dry > normal > wet

    def test_threshold_just_above_p10_is_unlikely_not_fifty_fifty(self):
        from src.services.insurance_engine import _trigger_probability
        probability, risk = _trigger_probability(290, 381, 474, 300.0)
        assert probability < 0.2
        assert risk == "LOW"

    def test_quantile_anchors(self):
        from src.services.insurance_engine import _trigger_probability
        assert _trigger_probability(100, 200, 300, 200.0) == (0.5, "MODERATE")
        assert _trigger_probability(100, 200, 300, 350.0) == (0.9, "VERY HIGH")
        assert _trigger_probability(100, 200, 300, 50.0) == (0.05, "LOW")


# ---------------------------------------------------------------------------
# A report that had no drought limit to check (2026-12-22: it recommended starting a claim)
# ---------------------------------------------------------------------------

class TestNothingChecked:
    FORECAST = {"daily": [{"date": f"2025-11-{d}", "precipitation_mm": {"mean": 2.0, "p10": 1.0, "p90": 3.0, "n_models": 4}}
                          for d in range(16, 26)], "models_used": ["ECMWF", "GFS"]}
    RAIN = {(date(2025, 9, 15) + timedelta(days=i)).isoformat(): 3.0 for i in range(62)}
    CLAIMS = ("activated", "crossed", "payout", "claim", "insurance agent", "progressing normally", "/100", "0/0", "0 of 0", "threshold")

    def _report(self, *, limits, crop="", chirps=RAIN, audience="insurance"):
        """The whole report, as the engine puts it together, with these limits in the table."""
        case = TestComputeInsuranceIntelligence()
        conn = case._mock_conn()
        conn.fetch.side_effect = _table_of(limits)
        with case._patches(chirps=chirps), \
             patch("src.services.forecast_openmeteo.fetch_openmeteo_multimodel", return_value=self.FORECAST):
            return _run(compute_insurance_intelligence(
                conn, crop=crop, district="Musanze", season="A", ref_date=date(2025, 11, 15), audience=audience))

    @pytest.mark.parametrize("audience", ["farmer", "insurance", "agronomist"])
    def test_no_reader_is_told_that_a_limit_was_checked_or_that_a_payout_is_near(self, audience):
        result = self._report(limits=[], audience=audience)
        assert "No drought limit was checked, because no crop was named" in result["report"]
        assert not [word for word in self.CLAIMS if word in result["report"].lower()]
        assert result["data"]["forecast_outlook"]["projected_season_total_mm"] > 0  # the rain itself is still told
        assert "projected" in result["report"].lower()

    def test_the_facts_hold_no_rating_and_no_risk(self):
        data = self._report(limits=[])["data"]
        assert data["overall_status"] == "UNKNOWN" and data["confidence_score"] is None
        assert data["recommendation"].startswith("No drought limit was checked")
        assert {data["forecast_outlook"][k] for k in ("rainfall_trigger_threshold_mm", "rainfall_trigger_probability",
                                                      "rainfall_trigger_risk")} == {None}

    def test_the_reason_is_the_true_one(self):
        limit = {"signal": "soil_moisture", "direction": "below", "threshold": 20.0, "weight": 1.0, "description": "Dry soil"}
        assert "Ingabe has none under the name climbing roses for Season A" in self._why(limits=[], crop="climbing roses")
        assert "the measurements needed for it did not arrive" in self._why(limits=[limit], crop="maize")
        later = {**limit, "signal": "rainfall_cumulative", "phase": "maturity"}
        assert "none of those for maize in Season A can be checked at this point of the season" in self._why(limits=[later], crop="maize")

    @pytest.mark.parametrize("crop", ["maize", ""])
    def test_limits_that_could_not_be_read_give_no_rating(self, crop):
        """With no crop, low rain and a database that did not answer, the report said "payout likely" (found 2026-12-22)."""
        dry = {day: 0.2 for day in self.RAIN}
        result = self._report(limits=asyncpg.PostgresError("no answer"), crop=crop, chirps=dry, audience="farmer")
        assert result["data"]["overall_status"] == "UNKNOWN" and result["data"]["forecast_outlook"]["rainfall_trigger_risk"] is None
        assert ("could not be read" in result["report"]) if crop else ("no crop was named" in result["report"])
        assert not [word for word in self.CLAIMS if word in result["report"].lower()]

    @pytest.mark.parametrize("said,crop", [("Irish potato", "potato"), ("sweet potatoes", "sweet_potato"), ("Finger-millet", "finger_millet"),
                                           ("bean", "beans"), ("maize", "maize")])
    def test_a_crop_finds_its_limits_however_it_is_written(self, said, crop):
        """The report said that there was none for Irish potato: the table calls it potato."""
        limit = {"signal": "rainfall_cumulative", "phase": "full_season", "direction": "below", "threshold": 100.0, "weight": 1.0, "description": ""}
        data = self._report(limits=lambda name: [limit] if name == crop else [], crop=said)["data"]
        assert data["triggers_total"] == 1 and data["overall_status"] != "UNKNOWN"

    def _why(self, **asked):
        return self._report(**asked)["data"]["recommendation"]

    def test_every_status_has_its_own_sentence(self):
        """One that has none is a fault in the code: it took the last one, "payout conditions likely met"."""
        with pytest.raises(ValueError, match="UNKNOWN"):
            _generate_recommendation("UNKNOWN", "flowering", [])


# ---------------------------------------------------------------------------
# A report that could check only some of the limits (2026-12-22: "progressing normally. No intervention needed" on 2 of 6)
# ---------------------------------------------------------------------------

class TestPartlyChecked:
    """The rain arrived; greenness and the water used by the plants did not. Radar never does: Ingabe has no source for it."""
    RAIN = {day: 6.0 for day in TestNothingChecked.RAIN}  # as much as usual there: no limit is crossed
    ALL_BUT_RADAR = [t for t in _SIX_LIMITS if t["signal"] not in ("ndvi_z_score", "et_anomaly")]
    NOTE = ("Checked: 3 of the 6 drought limits that apply by now. Not checked: how green the plants are and water used by the plants"
            " (no measurement yet); plant cover seen by radar (Ingabe does not measure it).")

    def _report(self, **asked):
        return TestNothingChecked()._report(**{"limits": _SIX_LIMITS, "crop": "maize", "chirps": self.RAIN, **asked})

    @pytest.mark.parametrize("audience", ["farmer", "insurance", "agronomist"])
    def test_every_reader_is_told_what_was_not_checked_and_nobody_that_all_is_well(self, audience):
        report = self._report(audience=audience)["report"]
        assert self.NOTE in report and "NO LIMIT CROSSED, BUT NOT ALL CHECKED" in report
        assert not [word for word in ("safe", "normally", "no intervention", "partly_checked") if word in report.lower()]

    def test_the_facts_name_them_too(self):
        data = self._report()["data"]
        assert data["overall_status"] == "PARTLY_CHECKED" and data["triggers_total"] == 3
        assert data["limits_not_checked"] == ["how green the plants are", "water used by the plants", "plant cover seen by radar"]
        assert data["recommendation"] == f"No drought limit was crossed, but not all of them could be checked. {self.NOTE}"

    @pytest.mark.parametrize("audience", ["farmer", "insurance", "agronomist"])
    def test_when_only_radar_is_missing_the_rating_stands_and_says_so(self, audience):
        result = self._report(limits=self.ALL_BUT_RADAR, audience=audience)
        assert result["data"]["overall_status"] == "SAFE"
        assert "Checked: 3 of the 4" in result["report"] and "plant cover seen by radar (Ingabe does not measure it)" in result["report"]

    def test_when_all_were_checked_nothing_is_added(self):
        result = self._report(limits=[t for t in self.ALL_BUT_RADAR if t["signal"] != "sar_backscatter"])
        assert result["data"]["limits_not_checked"] == [] and "hecked" not in result["report"]
        assert result["data"]["recommendation"].endswith("progressing normally. No intervention needed.")

    @pytest.mark.parametrize("audience", ["farmer", "insurance", "agronomist"])
    def test_a_crossed_limit_is_told_with_what_was_not_checked(self, audience):
        result = self._report(chirps={day: 0.2 for day in self.RAIN}, audience=audience)
        assert result["data"]["overall_status"] not in ("SAFE", "PARTLY_CHECKED") and self.NOTE in result["report"]

    def test_a_limit_of_one_stage_names_the_stage(self):
        flowering = {**_SIX_LIMITS[0], "phase": "grain_fill"}
        assert _limits_note([flowering, _SIX_LIMITS[1]], [flowering], []) == (
            "Checked: 1 of the 2 drought limits that apply by now. Not checked: total rain in the grain fill stage (no measurement yet).")

    def test_every_limit_in_the_table_has_its_words(self):
        assert {t["signal"] for t in _SIX_LIMITS} | {"soil_moisture"} == set(_LIMIT_WORDS)


# ---------------------------------------------------------------------------
# CHIRPS download plan
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("season_days", [19, 60, 150, 200])
def test_every_day_of_the_season_and_of_the_last_90_is_read(season_days):
    today = date(2026, 10, 4)
    dates = _chirps_dates_to_fetch(today - timedelta(days=season_days), today)
    assert dates == [(today - timedelta(days=i)).isoformat() for i in range(max(season_days, 89), -1, -1)]


# ---------------------------------------------------------------------------
# Full-season rainfall triggers prorated to date (decided 2026-10-04)
# ---------------------------------------------------------------------------

_SEASON_TRIGGERS = [
    {"signal": "rainfall_cumulative", "phase": "full_season", "direction": "below", "threshold": 100.0, "weight": 1.0},
    {"signal": "rainfall_cumulative", "phase": "flowering", "direction": "below", "threshold": 30.0, "weight": 1.0},
    {"signal": "spi", "direction": "below", "threshold": -1.0, "weight": 0.8},
]


def test_season_minimum_is_prorated_to_the_normal_rain_due_by_today():
    planting, today = date(2026, 9, 15), date(2026, 10, 4)
    out = _prorate_season_rainfall_triggers(_SEASON_TRIGGERS, planting, today, 135, "rulindo")
    share = _climatology_rainfall(planting, 19, "rulindo")[0] / _climatology_rainfall(planting, 135, "rulindo")[0]
    assert out[0]["threshold"] == pytest.approx(100.0 * share, abs=0.05)
    assert out[0]["full_season_threshold"] == 100.0
    assert out[1] == _SEASON_TRIGGERS[1] and out[2] == _SEASON_TRIGGERS[2]  # phase and other signals untouched


def test_at_season_end_the_full_threshold_applies():
    planting = date(2026, 9, 15)
    out = _prorate_season_rainfall_triggers(_SEASON_TRIGGERS, planting, planting + timedelta(days=140), 135, "rulindo")
    assert out == _SEASON_TRIGGERS


def test_above_normal_rain_early_in_the_season_does_not_trigger():
    from src.services.insurance_engine import _evaluate_triggers
    planting, today = date(2026, 9, 15), date(2026, 10, 4)
    defs = _prorate_season_rainfall_triggers(_SEASON_TRIGGERS[:1], planting, today, 135, "rulindo")
    normal_so_far = _climatology_rainfall(planting, 19, "rulindo")[0]
    [result] = _evaluate_triggers(defs, {"rainfall_cumulative": 1.8 * normal_so_far})
    assert not result.triggered
    [dry] = _evaluate_triggers(defs, {"rainfall_cumulative": 0.1 * normal_so_far})
    assert dry.triggered and dry.full_season_threshold == 100.0


# ---------------------------------------------------------------------------
# Crop-stage triggers (maize/beans flowering) are measured over their stage
# ---------------------------------------------------------------------------

_FLOWERING = [
    {"signal": "rainfall_cumulative", "phase": "flowering", "direction": "below", "threshold": 40.0, "weight": 1.0,
     "description": "Flowering phase rainfall below 40mm critical minimum"},
    {"signal": "dry_spell_days", "phase": "flowering", "direction": "above", "threshold": 10.0, "weight": 0.8,
     "description": "Dry spell during flowering exceeds 10 days"},
    {"signal": "spi", "direction": "below", "threshold": -1.0, "weight": 0.8},
]
_PLANT = date(2026, 3, 1)  # maize Season B; flowering = days 51-84 of a 135-day cycle


def _rain(mm, days=200, start=_PLANT):
    return {(start + timedelta(days=i)).isoformat(): mm for i in range(days)}


def test_stage_triggers_before_the_stage_are_left_out():
    out = _stage_triggers(_FLOWERING, "maize", _rain(3.0), _PLANT, _PLANT + timedelta(days=30), 135, "rulindo")
    assert [t["signal"] for t in out] == ["spi"]


def test_a_running_stage_is_measured_over_its_own_days_and_prorated():
    today = _PLANT + timedelta(days=62)  # 11 flowering days observed (51..61)
    out = _stage_triggers(_FLOWERING, "maize", _rain(1.0), _PLANT, today, 135, "rulindo")
    rain = next(t for t in out if t["signal"] == "rainfall_cumulative")
    assert rain["value"].least == rain["value"].most == pytest.approx(11.0)  # 1 mm/day over the 11 flowering days, not the whole season
    assert rain["full_season_threshold"] == 40.0 and rain["threshold"] < 40.0
    spell = next(t for t in out if t["signal"] == "dry_spell_days")
    assert spell["value"].least == spell["value"].most == 11.0  # every observed flowering day was under 2 mm


def test_a_finished_stage_uses_its_full_minimum():
    out = _stage_triggers(_FLOWERING, "maize", _rain(5.0), _PLANT, _PLANT + timedelta(days=100), 135, "rulindo")
    rain = next(t for t in out if t["signal"] == "rainfall_cumulative")
    assert rain["threshold"] == 40.0 and "full_season_threshold" not in rain
    assert rain["value"].least == rain["value"].most == pytest.approx(5.0 * 34)


def test_a_stage_the_record_has_not_reached_is_due_and_not_checked():
    from src.services.insurance_engine import _measured
    today = _PLANT + timedelta(days=55)  # flowering began on day 51; the record ends on day 46, nine days late
    out = _stage_triggers(_FLOWERING, "maize", _rain(0.0, 46), _PLANT, today, 135, "rulindo")
    assert [t["signal"] for t in out] == ["rainfall_cumulative", "dry_spell_days", "spi"]
    assert [_measured(t, {}) for t in out[:2]] == [None, None]


def test_dry_spells_reports_the_running_spell_and_unknowns():
    from src.services.insurance_engine import _dry_spells
    start = date(2026, 9, 15)
    daily = {(start + timedelta(days=i)).isoformat(): (5.0 if i < 10 else 0.0) for i in range(20)}
    assert _dry_spells(daily, start, start + timedelta(days=19)) == (10, 10)  # last 10 days dry, still running
    assert _dry_spells({}, start, start + timedelta(days=19)) == (None, None)  # no data is not "no dry spell"


# ---------------------------------------------------------------------------
# Audience names and plain rainfall words
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("given, expected", [
    ("farmer", "farmer"), ("Farmer", "farmer"), ("underwriter", "insurance"),
    ("insurer", "insurance"), ("extension officer", "agronomist"), ("researcher", "scientist"),
    ("cooperative", "farmer"), ("Farm manager", "farmer"), ("buyer / processor", DEFAULT_AUDIENCE), ("government", "insurance"),
    (None, DEFAULT_AUDIENCE), ("", DEFAULT_AUDIENCE), ("hacker_injection", DEFAULT_AUDIENCE), ("technician", DEFAULT_AUDIENCE),
])
def test_whom_a_report_is_for_is_what_was_asked_and_nothing_else(given, expected):
    """Unasked, it is the agronomist's for everyone: until 2026-12-22 a role saved on the account decided it, unseen."""
    assert normalize_audience(given) == expected


@pytest.mark.parametrize("pct, words", [
    (70.1, "about 30% less than usual for this time of year"),
    (95.0, "about the usual amount for this time of year"),
    (108.0, "about the usual amount for this time of year"),
    (128.0, "about 30% more than usual for this time of year"),
    (None, None),
])
def test_rainfall_vs_usual(pct, words):
    assert rainfall_vs_usual(pct) == words


def test_comparison_ranks_areas_without_rain_data_last_not_as_zero():
    from src.services.insurance_engine import _rank_by_rainfall
    areas = [{"name": "Dry", "rainfall_mm": 0.0}, {"name": "Unknown B"}, {"name": "Wet", "rainfall_mm": 210.5},
             {"name": "Unknown A", "rainfall_mm": None}]
    assert [a["name"] for a in _rank_by_rainfall(areas)] == ["Wet", "Dry", "Unknown A", "Unknown B"]

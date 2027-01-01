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

"""Unit tests for the Rwanda ML inference service."""

import math
import random
from datetime import date, timedelta

import pytest

from src.services.ml_inference import (
    CropClassifier,
    MLInferenceService,
    get_ml_service,
)


# ============================================================================
# Unit Tests: CropClassifier.classify_from_ndvi
# ============================================================================


def test_classify_ndvi_dense_vegetation():
    """Test CropClassifier with NDVI values indicating dense vegetation (>0.6)."""
    classifier = CropClassifier()
    ndvi_values = [0.65, 0.7, 0.8, 0.9]

    result = classifier.classify_from_ndvi(ndvi_values)

    assert result["method"] == "spectral_threshold"
    assert result["total_pixels"] == 4
    assert result["mean_ndvi"] == pytest.approx(0.7625, abs=0.001)
    assert result["classification"]["dense_vegetation"]["count"] == 4
    assert result["classification"]["dense_vegetation"]["percentage"] == 100.0


def test_classify_ndvi_bare_soil():
    """Test CropClassifier with NDVI values indicating bare soil (<0.15)."""
    classifier = CropClassifier()
    ndvi_values = [0.0, 0.05, 0.08, 0.1]

    result = classifier.classify_from_ndvi(ndvi_values)

    assert result["method"] == "spectral_threshold"
    assert result["total_pixels"] == 4
    # All values fall in bare_soil range [-0.1, 0.15)
    assert result["classification"]["bare_soil"]["count"] == 4


def test_classify_ndvi_mixed_classes():
    """Test CropClassifier with NDVI values across multiple land cover classes."""
    classifier = CropClassifier()
    # Mixed: water (-0.5), bare_soil (0.0), sparse (0.2), moderate (0.4), dense (0.7)
    ndvi_values = [-0.5, 0.0, 0.2, 0.4, 0.7]

    result = classifier.classify_from_ndvi(ndvi_values)

    assert result["method"] == "spectral_threshold"
    assert result["total_pixels"] == 5
    assert result["classification"]["water"]["count"] == 1
    assert result["classification"]["bare_soil"]["count"] == 1
    assert result["classification"]["sparse_vegetation"]["count"] == 1
    assert result["classification"]["moderate_vegetation"]["count"] == 1
    assert result["classification"]["dense_vegetation"]["count"] == 1


def test_classify_ndvi_edge_cases():
    """Test CropClassifier with NDVI values exactly at thresholds."""
    classifier = CropClassifier()
    # Thresholds: water [-1, -0.1), bare [-0.1, 0.15), sparse [0.15, 0.3), moderate [0.3, 0.6), dense [0.6, 1.0]
    # Test: -1.0, -0.1, 0.0, 0.15, 0.3, 0.6, 1.0
    ndvi_values = [-1.0, -0.1, 0.0, 0.15, 0.3, 0.6, 1.0]

    result = classifier.classify_from_ndvi(ndvi_values)

    assert result["method"] == "spectral_threshold"
    assert result["total_pixels"] == 7
    # -1.0 → water, -0.1 → bare_soil, 0.0 → bare_soil, 0.15 → sparse, 0.3 → moderate, 0.6 → dense, 1.0 → excluded (>= 1.0)
    assert result["classification"]["water"]["count"] == 1  # -1.0
    assert result["classification"]["bare_soil"]["count"] == 2  # -0.1, 0.0
    assert result["classification"]["sparse_vegetation"]["count"] == 1  # 0.15
    assert result["classification"]["moderate_vegetation"]["count"] == 1  # 0.3
    assert result["classification"]["dense_vegetation"]["count"] == 1  # 0.6
    # 1.0 is excluded because upper bound is exclusive


def test_classify_ndvi_below_negative_threshold():
    """Test CropClassifier with NDVI value below -0.1 (edge case for water)."""
    classifier = CropClassifier()
    ndvi_values = [-0.5, -0.2, -0.15]

    result = classifier.classify_from_ndvi(ndvi_values)

    assert result["method"] == "spectral_threshold"
    assert result["classification"]["water"]["count"] == 3
    assert result["classification"]["water"]["percentage"] == 100.0


def test_classify_ndvi_empty_array():
    """Test CropClassifier with empty NDVI array."""
    classifier = CropClassifier()
    ndvi_values = []

    result = classifier.classify_from_ndvi(ndvi_values)

    assert result["method"] == "spectral_threshold"
    assert result["total_pixels"] == 0
    assert result["mean_ndvi"] is None
    assert result["std_ndvi"] is None
    assert result["median_ndvi"] is None
    assert result["mode_class"] is None
    assert "histogram" in result
    for class_name in classifier.CROP_THRESHOLDS.keys():
        assert result["classification"][class_name]["count"] == 0
        assert result["classification"][class_name]["percentage"] == 0


# ============================================================================
# Yield risk and growth stage: fields whose season is known
# ============================================================================


def _year(day: date, shift: float = 0.0) -> float:
    """A made-up district: two seasons a year, greenest in May and December, brown after each harvest."""
    return 0.5 + 0.15 * math.cos(2 * math.pi * (day.timetuple().tm_yday - 135 - shift) / 182.5)


def _seen(first: date, last: date, every: int, value, noise: float = 0.0, seed: int = 0) -> list[dict]:
    chance = random.Random(seed)
    return [{"date": str(first + timedelta(days=n)), "mean_ndvi": value(first + timedelta(days=n)) + chance.uniform(-noise, noise)}
            for n in range(0, (last - first).days + 1, every)]


@pytest.mark.parametrize("gap, told", [(0.0, "normal"), (-0.04, "normal"), (-0.08, "moderate"), (-0.2, "high"), (0.1, "low")])
@pytest.mark.parametrize("today", [date(2027, 2, 10), date(2027, 5, 10), date(2027, 7, 25), date(2027, 11, 1)])
@pytest.mark.parametrize("every", [1, 5, 15])
def test_risk_is_this_year_against_the_same_weeks_of_earlier_years(gap, told, today, every):
    """Whatever the time of year, harvest too, and however often the satellite looked."""
    begins = today - timedelta(days=60)
    series = _seen(date(2024, 1, 1), today, every, lambda day: _year(day) + (gap if day >= begins else 0))
    result = CropClassifier().predict_yield_risk(series)
    assert result["risk_level"] == told, result["risk_description"]


def test_without_earlier_years_the_risk_is_not_known_and_a_harvest_is_no_alarm():
    """Until 2027-01-01 every district was "high" or "moderate" after the harvest of July, and "normal" in December, from weeks alone."""
    for month in range(1, 13):
        today = date(2027, month, 20)
        result = CropClassifier().predict_yield_risk(_seen(today - timedelta(days=170), today, 7, _year))
        assert result["risk_level"] == "not_known" and result["baseline_years"] == 0
        assert "Not known yet" in result["risk_description"] and "%" not in result["risk_description"]


def test_the_fall_of_the_last_weeks_is_per_30_days_whatever_the_looks():
    for every in (1, 5, 10):
        series = _seen(date(2026, 9, 1), date(2026, 10, 15), every, lambda day: 0.6 - 0.1 / 30 * (day - date(2026, 9, 1)).days)
        assert CropClassifier().predict_yield_risk(series)["trend_slope"] == pytest.approx(-0.1, abs=1e-3)


@pytest.mark.parametrize("series, words", [([], "no ndvi data"), ([{"date": "2024-01-01", "mean_ndvi": 0.5}], "at least 2"),
                                           ([{"date": "2024-01-01"}, {"date": "2024-01-08", "mean_ndvi": 0.5}], "at least 2")])
def test_too_few_looks_are_said(series, words):
    assert words in CropClassifier().predict_yield_risk(series)["error"].lower()


def test_five_thousand_random_fields_are_told_the_stage_they_are_in():
    """The truth is the made-up season itself. Until 2027-01-01, 4,999 of 5,000 fields that were greening up read as drying off."""
    chance, classifier = random.Random(5), CropClassifier()
    told: dict[str, dict[str, int]] = {"rising": {}, "falling": {}, "steady": {}}
    for n in range(5000):
        low, high, every = chance.uniform(0.25, 0.35), chance.uniform(0.55, 0.8), chance.choice((3, 5, 7))
        truth = chance.choice(tuple(told))
        speed = {"rising": 1, "falling": -1, "steady": 0}[truth] * chance.uniform(0.09, 0.15)
        now = chance.uniform(low + 0.15, high - 0.15)
        today = date(2026, 12, 1)

        def value(day):
            ago = (today - day).days
            if ago <= 42:
                return now - speed * ago / 30
            return low + (high - low) * (0.5 + 0.5 * math.sin(ago / 30))

        stage = classifier.analyze_crop_phenology(_seen(today - timedelta(days=190), today, every, value, noise=0.01, seed=n))["current_stage"]
        told[truth][stage] = told[truth].get(stage, 0) + 1
    assert set(told["rising"]) == {"green_up"}
    assert set(told["falling"]) == {"senescence"}
    assert set(told["steady"]) <= {"stable", "peak"}


@pytest.mark.parametrize("values, stage", [
    ([0.6, 0.6, 0.6, 0.6, 0.61], "peak"), ([0.6, 0.6, 0.58, 0.35], "harvest"), ([0.3, 0.2, 0.17, 0.16], "dormant"),
])
def test_peak_harvest_and_bare_land(values, stage):
    series = [{"date": str(date(2026, 9, 1) + timedelta(days=7 * n)), "mean_ndvi": v} for n, v in enumerate(values)]
    assert CropClassifier().analyze_crop_phenology(series)["current_stage"] == stage


def test_a_stage_needs_looks_of_the_last_weeks():
    old = _seen(date(2026, 3, 1), date(2026, 6, 1), 7, _year)
    result = CropClassifier().analyze_crop_phenology([*old, {"date": "2026-10-01", "mean_ndvi": 0.5}])
    assert result["current_stage"] == "not_known"


# ============================================================================
# Unit Tests: MLInferenceService
# ============================================================================


def test_ml_service_get_status():
    """Test MLInferenceService.get_status returns expected keys."""
    service = MLInferenceService()
    status = service.get_status()

    assert "sklearn_available" in status
    assert "ml_ready" in status
    assert "available_methods" in status
    assert "method_descriptions" in status
    assert isinstance(status["available_methods"], list)
    assert "spectral_threshold" in status["available_methods"]
    assert "same_time_of_year" in status["available_methods"]
    assert "z_score_anomaly" in status["available_methods"]


def test_ml_service_classify_ndvi_delegates_to_classifier():
    """Test MLInferenceService.classify_ndvi delegates to CropClassifier."""
    service = MLInferenceService()
    ndvi_values = [0.5, 0.6, 0.7]

    result = service.classify_ndvi(ndvi_values)

    assert result["method"] == "spectral_threshold"
    assert result["total_pixels"] == 3


def test_ml_service_predict_yield_risk_delegates_to_classifier():
    """Test MLInferenceService.predict_yield_risk delegates to CropClassifier."""
    service = MLInferenceService()
    timeseries = [
        {"date": "2024-01-01", "mean_ndvi": 0.4},
        {"date": "2024-01-08", "mean_ndvi": 0.5},
    ]

    result = service.predict_yield_risk(timeseries)

    assert result["method"] == "same_time_of_year"
    assert result["observations"] == 2


def test_ml_service_singleton():
    """Test get_ml_service returns the same instance (singleton pattern)."""
    service1 = get_ml_service()
    service2 = get_ml_service()

    assert service1 is service2

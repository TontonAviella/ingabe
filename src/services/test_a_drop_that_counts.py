"""Which drop of a district's greenness is an alert."""

from __future__ import annotations

import pytest

from src.services.ml_inference import CropClassifier


def _alerts(values: list[float]) -> list[dict]:
    weeks = [{"date": f"2026-11-{n + 1:02d}", "mean_ndvi": value} for n, value in enumerate(values)]
    return CropClassifier().detect_anomalies(weeks)["anomalies"]


@pytest.mark.parametrize("last, told", [(0.655, 0), (0.62, 0), (0.6, 1), (0.3, 1)])
def test_a_drop_below_five_hundredths_is_no_alert(last, told):
    """Six steady weeks: each of these is more than two standard deviations down, and only from 0.05 on it says anything."""
    alerts = _alerts([0.67, 0.671, 0.67, 0.669, 0.67, 0.671, last])
    assert len(alerts) == told
    for alert in alerts:
        assert alert["expected_ndvi"] - alert["ndvi"] >= 0.05


def test_the_limit_itself_counts():
    """Expected 0.65, seen 0.60: 0.65 - 0.60 is 0.05000000000000004 or 0.04999999999999993 for a computer, and 0.05 for a person."""
    alerts = _alerts([0.66, 0.66, 0.66, 0.66, 0.66, 0.6])
    assert [(alert["ndvi"], alert["expected_ndvi"]) for alert in alerts] == [(0.6, 0.65)]

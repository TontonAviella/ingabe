"""What a forecast says of its days: whose day it is, and what is not known (src/services/forecast_openmeteo.py)."""

import random
from datetime import date, datetime, timezone

import pytest

from src.services import forecast_openmeteo as forecast

KIGALI = {"utc_offset_seconds": 7200}


def _rain(mean, models=4, spread=0.1):
    return {"precipitation_mm": {"mean": mean, "spread": spread, "n_models": models, "models": {f"m{i}": mean for i in range(models)}}}


def _period(*days):
    daily = [{"date": f"2027-01-{i + 1:02d}", **day} for i, day in enumerate(days)]
    forecast.assess_daily_risk(daily)
    return forecast.assess_period_risk(daily)


@pytest.mark.parametrize("utc, there", [
    (datetime(2026, 12, 31, 21, 59, tzinfo=timezone.utc), date(2026, 12, 31)), (datetime(2026, 12, 31, 22, 0, tzinfo=timezone.utc), date(2027, 1, 1)),
    (datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc), date(2027, 1, 1)),
])
def test_the_first_day_of_a_forecast_is_today_in_rwanda(monkeypatch, utc, there):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return utc

    monkeypatch.setattr(forecast, "datetime", Clock)
    assert forecast._today_there(KIGALI) == there


def test_the_rain_total_says_of_how_many_days_it_is():
    whole, holed, none = _period(*[_rain(4.0)] * 10), _period(*[_rain(4.0)] * 9, {}), _period({}, {})
    assert (whole["total_precipitation_mm"], whole["days_with_a_rain_figure"]) == (40.0, 10) and "that have a rain figure" not in whole["briefing"]
    assert (holed["total_precipitation_mm"], holed["days_with_a_rain_figure"]) == (36.0, 9)
    assert "36mm over the 9 days that have a rain figure" in holed["briefing"]
    assert none["total_precipitation_mm"] is None and none["dry_days"] == 0


def test_models_agree_only_when_they_were_asked_and_do():
    assert "agree closely" in _period(*[_rain(5.0)] * 7)["briefing"]
    alone = _period(*[_rain(5.0)] * 6, _rain(5.0, models=1))["briefing"]
    assert "only one model" in alone and "agree" not in alone
    assert "differ widely" in _period(*[_rain(5.0, spread=9.0)] * 7)["briefing"]


@pytest.mark.parametrize("wet, level", [(0.40, "LOW"), (0.46, "MODERATE"), (0.50, "MODERATE"), (0.51, "HIGH"), (0.60, "HIGH")])
def test_the_wettest_soil_is_the_highest_risk(wet, level):
    day = {"soil_moisture_0_7cm_m3m3": wet}
    forecast.assess_daily_risk([day])
    assert day["risk"]["waterlogging"] == level


def test_every_total_is_the_sum_of_the_days_it_counts():
    dice = random.Random(3)
    for _ in range(2000):
        rains = [None if dice.random() < 0.2 else round(dice.expovariate(1 / 6), 1) for _ in range(dice.randint(1, 16))]
        told = _period(*[{} if mm is None else _rain(mm) for mm in rains])
        known = [mm for mm in rains if mm is not None]
        assert told["days_with_a_rain_figure"] == len(known) and told["dry_days"] == sum(mm < 2 for mm in known)
        assert told["total_precipitation_mm"] == (pytest.approx(sum(known), abs=0.06) if known else None)


def test_a_day_without_a_dry_word_is_no_promise_of_rain():
    """Most dry days are not foreseen, so few dry days foretold must not read as enough rain."""
    told = _period(*[_rain(5.0)] * 7)
    assert told["drought_risk"] == "LOW" and told["dry_days_note"] == forecast.DRY_DAYS_NOTE
    assert "most dry days are not foreseen" in told["dry_days_note"]

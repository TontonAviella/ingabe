"""Missing days never make "too little rain" or "enough rain" wrong (src/services/rain_verdict.py)."""

import random
from datetime import date, timedelta

import pytest

from src.services import insurance_engine, rain_verdict

START = date(2026, 9, 15)
SEASON = 122


def _season(dice):
    """The rain of a season as Rwanda's are: four days of ten dry, the rest mostly small, now and then a storm."""
    return {(START + timedelta(days=i)).isoformat(): 0.0 if dice.random() < 0.4 else round(min(dice.expovariate(1 / 7), 240.0), 1)
            for i in range(SEASON)}


def _holed(true, dice):
    """The same record with some days missing: none, a few here and there, or one long gap, also at the end."""
    gone, kind = dice.choice((0, 1, 3, 12, 40)), dice.randrange(3)
    at = dice.randrange(SEASON - gone) if kind == 1 else SEASON - gone
    out = set(dice.sample(range(SEASON), gone)) if kind == 0 else set(range(at, at + gone))
    return {day: mm for i, (day, mm) in enumerate(true.items()) if i not in out}


def _last(until):
    return until - timedelta(days=1)


@pytest.mark.parametrize("signal, direction", [("rainfall_cumulative", "below"), ("rainfall_cumulative", "above"), ("dry_spell_days", "above")])
def test_what_is_said_of_a_record_with_holes_is_what_the_whole_record_says(signal, direction):
    dice, said, silent = random.Random(7), 0, 0
    figure = rain_verdict.rain if signal == "rainfall_cumulative" else rain_verdict.dry_spell
    for _ in range(4000):
        true = _season(dice)
        known = _holed(true, dice)
        until = rain_verdict.covered_until(known, START, SEASON, START + timedelta(days=SEASON))
        whole = figure(true, START, _last(until))
        assert whole.least == whole.most
        limit = whole.least * dice.choice((0.5, 0.9, 1.0, 1.1, 1.5))
        trigger = {"signal": signal, "threshold": limit, "direction": direction}
        told = insurance_engine._evaluate_triggers([trigger], {signal: figure(known, START, _last(until))})
        silent += not told
        for one in told:
            said += 1
            assert one.triggered == (whole.least < limit if direction == "below" else whole.least > limit)
        assert told or len(known) < SEASON  # with every day known it always answers
    assert said > 1000 and silent > 100


def test_the_days_not_published_yet_do_not_make_a_running_season_dry():
    """Nine days of rain are still to come from the satellite: the minimum is held against the days before them."""
    today = START + timedelta(days=60)
    known = {(START + timedelta(days=i)).isoformat(): 4.0 for i in range(51)}
    until = rain_verdict.covered_until(known, START, SEASON, today)
    assert until == START + timedelta(days=51)
    assert rain_verdict.rain(known, START, _last(until)) == rain_verdict.Between(204.0, 204.0)
    [limit] = insurance_engine._prorate_season_rainfall_triggers(
        [{"signal": "rainfall_cumulative", "phase": "full_season", "direction": "below", "threshold": 300.0}], START, until, SEASON, "huye")
    so_far, whole = (insurance_engine._climatology_rainfall(START, days, "huye")[0] for days in (51, SEASON))
    assert limit["threshold"] == pytest.approx(300.0 * so_far / whole, abs=0.1)


def test_a_season_that_is_over_counts_its_last_days_though_they_are_missing():
    known = {(START + timedelta(days=i)).isoformat(): 4.0 for i in range(SEASON - 9)}
    until = rain_verdict.covered_until(known, START, SEASON, START + timedelta(days=SEASON + 3))
    mm = rain_verdict.rain(known, START, _last(until))
    assert mm.least == 4.0 * (SEASON - 9) and mm.most == mm.least + 9 * rain_verdict.WETTEST_DAY_MM
    assert mm.against(mm.least, "below") == mm.least  # enough, whatever the missing days had
    assert mm.against(mm.least + 1, "below") is None  # 1 mm short: nine days could bring it


def test_no_record_says_nothing():
    assert rain_verdict.rain({}, START, START + timedelta(days=30)).against(50.0, "below") is None
    assert rain_verdict.dry_spell({}, START, START + timedelta(days=30)).against(10.0, "above") is None


def test_a_reader_is_told_that_days_are_missing():
    rain = {"signal": "rainfall_cumulative", "direction": "below", "threshold": 80.0}
    heat = {"signal": "et_anomaly", "direction": "below", "threshold": -10.0}
    dry = {"signal": "dry_spell_days", "direction": "above", "threshold": 10.0}
    assert insurance_engine._limits_note([rain, heat, dry], [rain, heat], [rain]) == (
        "Checked: 1 of the 3 drought limits that apply by now. Not checked: total rain (not certain yet: days are missing that could "
        "change the answer); water used by the plants (no measurement yet).")


def test_a_record_that_ends_before_the_season_says_nothing_of_it():
    """Not 0 mm and not 0 dry days: both would be held against a limit as certain."""
    assert rain_verdict.rain({}, START, START - timedelta(days=1)) is None
    assert rain_verdict.dry_spell({}, START, START - timedelta(days=1)) is None

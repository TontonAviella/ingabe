"""How right the forecast was: what it said then, beside what was observed on the same days."""

import io
import json
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from src.services import forecast_accuracy as fa
from src.services import legacy_tool_shim as shim

DAY = date(2026, 12, 10)
PLACES = [("Karongi", -2.1, 29.4), ("Huye", -2.6, 29.7)]


def _hours(per_day):
    return [value for day in per_day for value in day]


def _answer(lacks=()):
    """Two places, two days: each model says 20, 22 and 24 C at noon, and 1, 2 and 3 mm spread over the day."""
    hourly = {}
    for ahead in fa.AHEAD.values():
        for n, model in enumerate(fa.MODELS):
            warm = _hours([[10.0] * 12 + [20.0 + 2 * n + ahead] + [10.0] * 11] * 2)
            rain = _hours([[(1 + n) / 24] * 24] * 2)
            if model in lacks:
                warm[0] = None  # one hour of the first day is missing
            hourly[f"temperature_2m_previous_day{ahead}_{model}"] = warm
            hourly[f"precipitation_previous_day{ahead}_{model}"] = rain
    return [{"hourly": hourly}, {"hourly": hourly}]


@pytest.fixture
def asked(monkeypatch):
    seen = SimpleNamespace(urls=[], answer=_answer())

    def opened(request, **_):
        seen.urls.append(request.full_url)
        return io.BytesIO(json.dumps(seen.answer).encode())
    monkeypatch.setattr(fa.urllib.request, "urlopen", opened)
    return seen


def test_it_asks_what_was_said_earlier_about_days_that_are_over(asked):
    said = fa.said_earlier(PLACES, DAY, DAY + timedelta(days=1))
    assert "start_date=2026-12-10&end_date=2026-12-11" in asked.urls[0] and "previous_day1" in asked.urls[0]
    assert said[1]["Huye", DAY] == (pytest.approx(23.0), pytest.approx(2.0))  # the mean of the models' highest and of their sums
    assert said[3]["Huye", DAY] == (pytest.approx(25.0), pytest.approx(2.0))
    assert set(said[1]) == {(name, DAY + timedelta(days=n)) for name, _, _ in PLACES for n in (0, 1)}


def test_a_model_that_lacks_an_hour_did_not_foretell_that_day(asked):
    asked.answer = _answer(lacks=[fa.MODELS[2]])
    said = fa.said_earlier(PLACES, DAY, DAY + timedelta(days=1))
    assert said[1]["Huye", DAY] == (pytest.approx(22.0), pytest.approx(1.5))
    assert said[1]["Huye", DAY + timedelta(days=1)] == (pytest.approx(23.0), pytest.approx(2.0))
    asked.answer = _answer(lacks=fa.MODELS)
    assert ("Huye", DAY) not in fa.said_earlier(PLACES, DAY, DAY + timedelta(days=1))[1]


def test_the_sums_are_right_and_a_missing_figure_is_not_a_zero():
    days = [DAY + timedelta(days=n) for n in range(4)]
    said = {("Huye", day): figures for day, figures in zip(days, [(25.0, 3.0), (24.0, 0.2), (26.0, 5.0), (30.0, 9.0)])}
    was = {("Huye", days[0]): (24.0, 6.0), ("Huye", days[1]): (26.0, 2.0), ("Huye", days[2]): (None, 0.0),
           ("Karongi", days[3]): (20.0, 0.0)}  # a place nothing was foretold for
    told = fa.compared(said, was)
    assert told["highest_temperature"] == {"district_days_compared": 2, "off_by_c_on_average": 1.5, "forecast_minus_observed_c": -0.5}
    assert told["rain"] == {"district_days_compared": 3, "off_by_mm_a_day_on_average": 3.3, "forecast_minus_observed_mm_a_day": 0.1,
                            "district_days_it_rained": 2, "of_those_foretold": 1, "district_days_it_stayed_dry": 1, "of_those_foretold_dry": 0}


def test_days_that_never_meet_are_no_comparison():
    assert fa.compared({("Huye", DAY): (25.0, 1.0)}, {("Huye", DAY - timedelta(days=9)): (24.0, 1.0)}) is None


class _Record:
    """The districts and the kept weather; `days` of it."""

    def __init__(self, days):
        self.days = days

    async def fetch(self, sql, *args):
        if "weather_daily_cache" in sql:
            return [{"district": name, "observation_date": day, "temperature_max": 22.0, "precipitation": 2.0}
                    for day in self.days if day >= args[0] for name in args[1]]
        return [{"district": name, "lat": lat, "lon": lon} for name, lat, lon in PLACES if args[0] in (None, name)]


async def _asked_of_sage(days, **arguments):
    return await shim._handle_get_forecast_accuracy(SimpleNamespace(conn=_Record(days), arguments=arguments))


@pytest.mark.anyio
async def test_sage_gets_real_comparisons_or_hears_that_it_is_not_known(asked, monkeypatch):
    last = date.today() - timedelta(days=fa.OBSERVED_BEHIND)
    told = await _asked_of_sage([last - timedelta(days=1), last])
    assert told["status"] == "success" and told["one_day_ahead"]["rain"]["district_days_compared"] == 4
    assert told["three_days_ahead"]["highest_temperature"]["forecast_minus_observed_c"] == 3.0
    assert (await _asked_of_sage([]))["status"] == "no_data"

    def away(*_, **__):
        raise OSError("no route")
    monkeypatch.setattr(fa.urllib.request, "urlopen", away)
    told = await _asked_of_sage([last])
    assert told["status"] == "error" and "not known" in told["error"] and "route" not in told["error"]


@pytest.mark.anyio
async def test_a_place_nobody_knows_is_asked_about(asked, monkeypatch):
    async def nobody(*_):
        raise ValueError("There is no district called Xyz.")
    monkeypatch.setattr(shim.admin_boundaries, "one_place", nobody)
    told = await _asked_of_sage([DAY], district="Xyz")
    assert told == {"status": "not_found", "error": "There is no district called Xyz."} and not asked.urls

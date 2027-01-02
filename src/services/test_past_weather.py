"""The weather of past days as Sage tells it: one source for one answer, added up and compared by code (docs/rules/PAST_WEATHER_RULES.md)."""

from __future__ import annotations

import random
from datetime import date, timedelta
from functools import partial
from unittest.mock import AsyncMock

import pytest

from src.routes import message_routes
from src.services import legacy_tool_shim, weather_service
from src.services.legacy_tool_shim import LegacyToolContext, execute_legacy_tool

TODAY = date(2026, 12, 15)
OURS, THEIRS = weather_service.OUR_RECORD, weather_service.THE_SERVICE


def _day(back: int) -> date:
    return TODAY - timedelta(days=back)


def _read(district: str, day: date, of: str, **more: float | None) -> dict:
    """A day as either source reads it: ours 20 °C and 1 mm, the service's 21.5 °C and 4 mm, always the same."""
    hot, rain = (20.0, 1.0) if of == OURS else (21.5, 4.0)
    return {"district": district, "temperature_mean": hot - 5, "temperature_max": hot, "temperature_min": hot - 10, "precipitation": rain, "solar_radiation": 18.0, **more}


class _World:
    """Our record with the days it holds, and the weather service, which reaches back as far as it does."""

    def __init__(self, held: dict[str, set[date]], answers: bool = True):
        self.held, self.answers, self.asked = held, answers, []

    async def fetch(self, query: str, district: str | None, *days: date) -> list[dict]:
        names = [name for name in self.held if district is None or name.lower() == district.lower()]
        if "boundaries" in query:
            return [{"district": name, "lat": -2.0, "lon": 29.5} for name in names]
        return [{**_read(name, day, OURS), "observation_date": day} for name in names for day in sorted(self.held[name]) if days[0] <= day <= days[1]]

    def fetch_openmeteo_districts(self, places: list[dict], past_days: int) -> list[dict]:
        self.asked.append(past_days)
        return [{**_read(place["district"], _day(back), THEIRS), "date": str(_day(back))} for place in places for back in range(past_days + 1)] if self.answers else []


@pytest.fixture
def world(monkeypatch):
    def made(held: dict[str, set[date]], answers: bool = True) -> _World:
        there = _World(held, answers)
        monkeypatch.setattr(weather_service, "get_weather_service", lambda: there)
        return there
    return made


async def _ask(there: _World, since: date | None, until: date | None, district: str | None = "Huye") -> dict:
    return await weather_service.past_weather(there, district, since, until, TODAY)


RECORD = {_day(back) for back in range(9, 400)}  # it ends nine days ago


async def test_days_on_record_come_from_it_and_nobody_outside_is_asked(world):
    there = world({"Huye": RECORD})
    told = await _ask(there, _day(40), _day(20), "huye")
    assert (told["sources"], len(told["rows"]), told["in_all"]["Huye"]["rain_mm"], there.asked) == ([OURS], 21, 21.0, [])
    assert "One value for the whole district" in told["data_coverage"]["note"] and not {"two_sources", "lately", "today", "not_known"} & set(told)


async def test_the_newest_days_bring_all_the_others_from_their_own_source(world):
    """Until 2027-01-02 the newest days came from the service and the rest from the record: a week of the one was held against a week of the other."""
    told = await _ask(world({"Huye": RECORD}), _day(20), None)
    assert told["sources"] == [THEIRS] and {row["temperature_max_c"] for row in told["rows"]} == {21.5} and len(told["rows"]) == 20
    assert told["in_all"]["Huye"] == {"days": 20, "rain_mm": 80.0, "highest_temperature_c_on_average": 21.5, "lowest_temperature_c_on_average": 11.5}
    assert told["today"]["date"] == str(TODAY) and str(TODAY) not in {row["date"] for row in told["rows"]}  # a forecast, beside the days that are past
    assert told["lately"]["said"][0].startswith("The seven days to 2026-12-14 were about as warm as the seven before") and "centre of Huye" in told["data_coverage"]["note"]


async def test_days_too_far_back_for_the_service_are_told_from_both_and_the_answer_says_which(world):
    told = await _ask(world({"Huye": RECORD - {_day(30)}}), _day(120), None)
    assert told["sources"] == [OURS, THEIRS] and len(told["rows"]) == 120 and "not_known" not in told
    assert "give these days: 2026-11-15, 2026-12-07 to 2026-12-14; AgERA5 gives the others" in told["two_sources"] and "up to 2026-12-06 only" in told["two_sources"]
    assert list(told["by_month"]) == ["2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
    assert told["by_month"]["2026-10"]["rain_mm"] == 31.0 and sum(month["days"] for month in told["by_month"].values()) == 120
    assert told["lately"]["last_seven_days"]["rain_mm"] == told["lately"]["seven_days_before"]["rain_mm"] == 28.0  # the two weeks are both the service's


async def test_what_neither_knows_is_named_and_never_counted_as_dry(world):
    silent = world({"Huye": RECORD}, answers=False)
    told = await _ask(silent, _day(12), None)
    assert told["service_silent"] and told["sources"] == [OURS] and told["not_known"] == ["2026-12-07 to 2026-12-14"]
    assert told["in_all"]["Huye"]["rain_not_known_on_days"] == 8 and "lately" not in told and "today" not in told
    gone = await _ask(world({"Huye": RECORD}), date(2001, 1, 1), date(2001, 1, 31))
    assert gone["rows"] == [] and gone["not_known"] == ["2001-01-01 to 2001-01-31"] and gone["in_all"] == {}


async def test_all_districts_at_once_and_a_name_nobody_knows(world):
    both = {"Huye": RECORD, "Gisagara": RECORD}
    told = await _ask(world(both), _day(3), None, None)
    assert set(told["in_all"]) == {"Huye", "Gisagara"} and len(told["rows"]) == 6 and not {"lately", "by_month", "today"} & set(told)
    with pytest.raises(LookupError, match="No district is called Nowhere"):
        await _ask(world(both), None, None, "Nowhere")
    long = await _ask(world(both), _day(3000), None)
    assert long["from"] == str(_day(1 + weather_service.LONGEST)) and "ask for older ones by themselves" in long["cut_to"]


async def test_in_any_order_of_days_arriving_no_answer_compares_two_sources(world):
    """The rules of the exact model (OneSource.tla) on the real code: 400 records with days missing anywhere, each asked for days drawn by chance."""
    by_chance = random.Random(7)
    seen = set()
    for _ in range(400):
        ends, holes = by_chance.randint(1, 30), by_chance.choice([0, 0, 1, 5])
        held = {_day(back) for back in range(ends, 200)} - {_day(by_chance.randint(1, 199)) for _ in range(holes)}
        older, newer = sorted((by_chance.randint(0, by_chance.choice([0, 15, 91, 199])) for _ in range(2)), reverse=True)
        told = await _ask(world({"Huye": held}), _day(older), _day(newer))
        of = {date.fromisoformat(row["date"]): row["source"] for row in told["rows"]}
        known = {_day(back) for back in range(max(newer, 1), older + 1) if _day(back) in held or back <= weather_service.SERVICE_REACH}
        assert set(of) == known, "a day one of them knows is told, and today is not among them"
        assert ("two_sources" in told) == (len(set(of.values())) > 1) and told["sources"] == sorted(set(of.values()))
        assert all((row["temperature_max_c"] == 20.0) == (row["source"] == OURS) for row in told["rows"])
        if "lately" in told:
            assert {told["lately"][week]["highest_temperature_c_on_average"] for week in ("last_seven_days", "seven_days_before")} == {21.5}
        seen.add((len(told["sources"]), "lately" in told, "today" in told))
    assert {(1, False, False), (1, True, False), (1, True, True), (2, True, False), (2, True, True), (0, True, True)} <= seen  # every kind of answer came up


def _days(first: date, highest: list[float], rain: list[float]) -> list[dict]:
    return [{"date": str(first + timedelta(days=i)), "temperature_max_c": hot, "temperature_min_c": hot - 10, "precipitation_mm_day": wet}
            for i, (hot, wet) in enumerate(zip(highest, rain))][::-1]


def test_a_day_that_is_missing_is_not_known_and_not_dry():
    rows = _days(date(2026, 12, 1), [25.0, 27.0, 26.0], [4.0, 0.0, 2.5])
    rows[0]["precipitation_mm_day"] = None
    assert weather_service.in_all(rows, 5) == {"days": 5, "rain_mm": 4.0, "rain_not_known_on_days": 3, "highest_temperature_c_on_average": 26.0,
                                               "lowest_temperature_c_on_average": 16.0}
    assert weather_service.in_all([], 2)["rain_mm"] is None


@pytest.mark.parametrize("warmer_by, yesterday_by, week, day", [
    (1.0, 3.0, "warmer than", "warmer than"), (-1.0, -3.0, "colder than", "colder than"),
    (0.9, 2.9, "about as warm as", "perhaps warmer than"), (-0.9, -1.0, "about as warm as", "perhaps colder than"), (0.0, 0.9, "about as warm as", "about as warm as")])
def test_warmer_is_said_from_where_another_record_agrees(warmer_by, yesterday_by, week, day):
    last = [24.0 + warmer_by] * 5 + [24.0 + warmer_by - yesterday_by / 2, 24.0 + warmer_by + yesterday_by / 2]
    told = weather_service.lately(_days(date(2026, 12, 1), [24.0] * 7 + last, [1.0] * 7 + [9.0] * 7), date(2026, 12, 14))
    assert told and told["said"][0].startswith(f"The seven days to 2026-12-14 were {week} the seven before") and told["said"][1].startswith(f"2026-12-14 was {day} the day before")


def test_no_week_is_called_wetter():
    told = weather_service.lately(_days(date(2026, 12, 1), [24.0] * 14, [0.0] * 7 + [20.0] * 7), date(2026, 12, 14))
    assert told and (told["last_seven_days"]["rain_mm"], told["seven_days_before"]["rain_mm"]) == (140.0, 0.0)
    assert "140.0 mm of rain in the seven days to 2026-12-14 and 0.0 mm in the seven before" in told["said"][2] and "not sure" in told["said"][2]
    assert not any(word in " ".join(told["said"]) for word in ("wetter", "drier"))
    assert weather_service.lately(_days(date(2026, 12, 1), [24.0] * 13, [1.0] * 13), date(2026, 12, 14)) is None  # a day is missing: no comparison


async def _tool(there: _World, **arguments: object) -> dict:
    return await execute_legacy_tool("get_weather_stats", LegacyToolContext(
        user_id="u", partner_id="", conversation_id=0, map_id="M0", project_id="P0", conn=there, arguments=arguments))  # type: ignore[arg-type]


async def test_the_tool_hands_it_to_sage_with_the_sums_first_and_each_name_once(world, monkeypatch):
    monkeypatch.setattr(message_routes, "_ensure_rwanda_postgis_connection", AsyncMock(return_value="C1"))
    monkeypatch.setattr(weather_service, "past_weather", partial(weather_service.past_weather, today=TODAY))
    there = world({"Huye": RECORD})
    told = await _tool(there, district="Huye", date_from=f"{_day(40)}T00:00:00Z", date_to=str(_day(20)))
    assert (told["status"], told["count"], told["sources"]) == ("success", 21, [OURS]) and "service_silent" not in told
    days = told["each_day"]
    assert (days["district"], days["source"], days["columns"][0], len(days["rows"])) == ("Huye", OURS, "date", 21) and days["rows"][0][:3] == ["2026-11-25", 15.0, 20.0]
    assert told["postgis_connection_id"] == "C1" and "rwanda_district_boundaries" in told["kue_instructions"]
    assert list(told).index("in_all") < list(told).index("each_day")  # a later turn reads only the first 1,500 characters of it
    two = await _tool(there, district="Huye", date_from=str(_day(150)))
    assert {row[-1] for row in two["each_day"]["rows"]} == {OURS, THEIRS} and two["today"]["date"] == str(TODAY) and "not measured" in two["today_is"]
    monkeypatch.setattr(legacy_tool_shim, "_WEATHER_ROWS", 3)
    short = await _tool(there, district="Huye", date_from=str(_day(40)), date_to=str(_day(20)))
    assert len(short["each_day"]["rows"]) == 3 and short["count"] == 21 and "the sums hold all of them" in short["cut"] and short["in_all"]["Huye"]["days"] == 21
    assert "A day is given as" in (await _tool(there, district="Huye", date_from="last week"))["error"]
    assert (await _tool(there, district="Nowhere"))["error"] == "No district is called Nowhere. Ask which district is meant."
    gone = await _tool(there, district="Huye", date_from="2001-01-01", date_to="2001-01-31")
    assert (gone["status"], gone["message"]) == ("no_data", "The weather of these days is not in our record. It is not known: say so.")
    silent = await _tool(world({"Huye": RECORD}, answers=False), district="Huye", date_from=str(_day(3)))
    assert silent["status"] == "no_data" and "the weather service did not give it just now" in silent["message"]

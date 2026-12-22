"""What open sources say of a photo's place is read once, kept, and given again without asking anybody."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from src.services import isdasoil_service, place_readings, wapor_service

PLACE = (30.1247, -1.9442)
TODAY = date(2026, 12, 22)


@pytest.fixture
def sources(monkeypatch, tmp_path):
    """Both sources, with what each gives and how often it was asked."""
    state = {"soil": {"ph": {"label": "Soil pH", "value": 5.3, "likely_range": [5.1, 5.45]}}, "water": 1.23, "asked": []}

    def soil(lon, lat, properties):
        assert (lon, lat) == PLACE and properties == list(place_readings.SOIL)
        state["asked"].append("soil")
        return {"status": "success", "properties": state["soil"]} if state["soil"] else {"status": "error", "error": "offline"}

    def water(lat, lon, date_from, date_to):
        assert (lon, lat) == PLACE
        state["asked"].append(f"water {date_from} to {date_to}")
        return {"status": "success", "summary": {} if state["water"] is None else {"mean_et_mm_per_day": state["water"]}}

    monkeypatch.setattr(isdasoil_service, "query_soil_point", soil)
    monkeypatch.setattr(wapor_service, "query_et", water)
    monkeypatch.setattr(place_readings, "_KEEP_DIR", tmp_path / "readings")
    return state


def test_both_are_read_once_and_the_water_again_when_a_new_figure_is_due(sources):
    assert place_readings.kept(*PLACE, TODAY) == place_readings.Readings() and sources["asked"] == []
    read = place_readings.refresh(*PLACE, TODAY)
    assert read.whole and read.water == place_readings.Water(1.23, date(2026, 11, 7), date(2026, 12, 17))
    assert sources["asked"] == ["soil", "water 2026-11-07 to 2026-12-17"]
    assert place_readings.kept(*PLACE, TODAY) == read == place_readings.refresh(*PLACE, TODAY + timedelta(days=4))
    assert len(sources["asked"]) == 2
    later = TODAY + timedelta(days=5)
    assert place_readings.kept(*PLACE, later) == place_readings.Readings(soil=read.soil)
    sources["water"] = 2.0
    assert place_readings.refresh(*PLACE, later).water.mm_a_day == 2.0
    assert [asked.split()[0] for asked in sources["asked"]] == ["soil", "water", "water"]  # the soil is as it was
    assert place_readings.kept(30.2, -1.9442, TODAY) == place_readings.Readings()  # another place is not this one


def test_a_part_that_could_not_be_read_is_not_kept_and_the_other_is(sources):
    sources["water"] = None
    with pytest.raises(RuntimeError, match="water use"):
        place_readings.refresh(*PLACE, TODAY)
    assert place_readings.kept(*PLACE, TODAY) == place_readings.Readings(soil=sources["soil"])
    sources["water"] = 0.0  # a dry month is a figure, not a failure
    assert place_readings.refresh(*PLACE, TODAY).water.mm_a_day == 0.0
    assert [asked.split()[0] for asked in sources["asked"]] == ["soil", "water", "water"]


def test_an_answer_opened_while_the_list_is_read_does_not_drop_the_other_figure(sources, monkeypatch):
    slow = isdasoil_service.query_soil_point

    def soil(*asked, **how):
        place_readings.water(*PLACE, TODAY)  # read and kept by another while the soil is on its way
        return slow(*asked, **how)

    monkeypatch.setattr(isdasoil_service, "query_soil_point", soil)
    assert place_readings.soil(*PLACE, TODAY) == sources["soil"]
    assert place_readings.kept(*PLACE, TODAY).whole


def test_an_answer_that_is_opened_keeps_what_it_reads(sources):
    """The list could say "could not be read. Open this to try again", the answer give the figure, and the list still not
    have it; each opening asked the source again."""
    assert place_readings.water(*PLACE, TODAY) == place_readings.Water(1.23, date(2026, 11, 7), date(2026, 12, 17))
    assert [asked.split()[0] for asked in sources["asked"]] == ["water"]  # the answer about water waits for no soil
    assert place_readings.soil(*PLACE, TODAY) == sources["soil"]
    assert place_readings.kept(*PLACE, TODAY).whole and place_readings.refresh(*PLACE, TODAY).whole
    assert place_readings.soil(*PLACE, TODAY) and place_readings.water(*PLACE, TODAY)
    assert [asked.split()[0] for asked in sources["asked"]] == ["water", "soil"]


def test_a_place_that_cannot_be_kept_is_still_answered_and_the_list_is_told(sources, monkeypatch, tmp_path):
    (tmp_path / "blocked").write_text("a file where the folder would be")
    monkeypatch.setattr(place_readings, "_KEEP_DIR", tmp_path / "blocked" / "readings")
    assert place_readings.water(*PLACE, TODAY).mm_a_day == 1.23
    with pytest.raises(RuntimeError, match="read and kept"):  # else the list would start this again at every asking
        place_readings.refresh(*PLACE, TODAY)


def test_a_soil_estimate_without_any_figure_is_none(sources):
    sources["soil"] = {"ph": {"label": "Soil pH", "value": None, "error": "timed out"}}
    assert place_readings.read_soil(*PLACE) is None


def test_a_kept_file_that_cannot_be_read_is_asked_for_again(sources):
    place_readings.refresh(*PLACE, TODAY)
    (kept,) = place_readings._KEEP_DIR.iterdir()
    for damaged in ("", "[]", '{"soil": {}, "water": {"mm_a_day": 1}}'):
        kept.write_text(damaged)
        assert place_readings.kept(*PLACE, TODAY) == place_readings.Readings()
    assert place_readings.refresh(*PLACE, TODAY).whole

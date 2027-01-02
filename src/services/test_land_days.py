"""A map of the land on a day a person chooses: that day's own reading, or nothing."""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import replace
from datetime import date

import numpy as np
import pytest
import shapely
import shapely.geometry
import shapely.ops

from src.services import land_days as ld, land_maps as lm, ndvi_classes, place_land, satellite_layers, satellite_season as ss, satellite_view as sv
from src.services.test_land_maps import BOX, FIELD, GRID, TODAY, _land, _slope
from src.services.test_satellite_layers import _view

LAST, NOV, OCT, CLOUDY, AUG, YEAR_AGO = (date(2026, 12, 22), date(2026, 11, 29), date(2026, 10, 23), date(2026, 9, 18), date(2026, 8, 31),
                                         date(2025, 12, 24))
READS = {YEAR_AGO: 0.53, AUG: 0.12, CLOUDY: 0.32, OCT: 0.1, NOV: 0.36, LAST: 0.63}


def _year() -> ss.Season:
    looks = np.stack([np.full(GRID.shape, value, dtype=np.float32) for value in READS.values()])
    looks[list(READS).index(CLOUDY), :4] = np.nan  # clouds over two thirds of the farm
    return ss.Season(GRID, tuple(READS), looks, LAST, ss.Water(LAST, np.full(GRID.shape, 0.28, dtype=np.float32)), "35MQT")


def _plants(day: date, value: float) -> sv.Plants:
    return sv.Plants(GRID, np.full(GRID.shape, value, dtype=np.float32), np.full(GRID.shape, day.toordinal(), dtype=np.int32),
                     np.zeros(GRID.shape, dtype=bool), None, 1, day, "35MQT")


def _soil(period: str = "2026-12-D2", percent: float = 87.0) -> sv.Soil:
    return sv.Soil(period, np.full((3, 3), percent, dtype=np.float32), BOX[0] - 0.0005, BOX[3] + 0.0005, 0.001, False, percent, 50.0, 91.0)


@pytest.fixture
def land(monkeypatch):
    monkeypatch.setattr(ld, "_read", type(ld._read)(maxsize=8, ttl=60))
    return _land(season=_year(), slope=_slope(), view=sv.View(BOX, TODAY, _plants(LAST, 0.63), None, _soil(), None))


def test_only_days_that_are_a_picture_of_the_whole_farm_are_offered(land):
    assert ld.earlier(land, "plants") == ld.earlier(land, "leaf_water") == [NOV, OCT, AUG, YEAR_AGO]
    # growth needs a look two weeks to two months before: only two of these days have one
    assert ld.earlier(land, "growth") == [NOV, OCT]
    assert ld.earlier(land, "slope") == [] and ld.earlier(_land(), "plants") == []
    periods = ld.earlier(land, "soil_moisture")
    assert periods[:2] == [date(2026, 12, 1), date(2026, 11, 21)] and date(2025, 12, 11) in periods and periods[-1] == date(2025, 11, 11)


def test_the_quick_choices_name_the_real_day_and_none_is_far_from_what_it_is_called(land):
    listed = ld.listed(land, "plants")
    assert listed["newest"] == "22 Dec" and listed["newest_day"] == "2026-12-22" and listed["days"][-1] == {"day": "2025-12-24", "when": "24 Dec 2025"}
    assert [(one["says"], one["when"]) for one in listed["quick"]] == [
        ("A month ago", "29 Nov"), ("3 months ago", "31 Aug"), ("A year ago", "24 Dec 2025")]
    assert [(one["says"], one["when"]) for one in ld.listed(land, "soil_moisture")["quick"]] == [
        ("A month ago", "11-20 Nov"), ("3 months ago", "11-20 Sep"), ("A year ago", "11-20 Dec 2025")]
    assert ld.listed(land, "slope") == {"newest": None, "newest_day": None, "quick": [], "note": "", "days": []}
    # clouds since: the days are counted from the newest picture, and it is itself weeks old
    later = ld.listed(replace(land, today=date(2027, 1, 12)), "plants")
    assert [(one["says"], one["when"]) for one in later["quick"]][0] == ("A month before", "29 Nov 2026")


@pytest.mark.parametrize("key, day", [("plants", CLOUDY), ("plants", LAST), ("plants", date(2026, 10, 24)), ("growth", AUG), ("slope", OCT),
                                      ("soil_moisture", date(2026, 11, 12))])
def test_a_day_without_a_picture_is_refused_and_never_filled_in(land, key, day):
    with pytest.raises(ld.NotThatDay):
        ld.on(land, key, day)


def test_the_plants_of_a_day_are_that_days_own_figures_for_the_farm_and_each_field(land):
    said = ld.shown(land, "plants", OCT, {"a": FIELD})
    assert (said["legend"]["value"], said["legend"]["when"]) == ("0.10", "23 Oct 2026") and said["fields"] == {"a": "0.10"}
    assert said["legend"]["use"] == "The newest reads 0.63, 22 Dec."
    figures = {f["properties"]["ndvi"] for f in said["geojson"]["features"]}
    assert figures == {0.1} and {f["properties"]["seen_on"] for f in said["geojson"]["features"]} == {"23 Oct 2026"}
    # drawn from its own data and by no saved layer's name
    assert said["layers"] and all(layer["source"] == ld.SOURCE and "source-layer" not in layer for layer in said["layers"])
    assert lm.BY_KEY["plants"].plan(land, "").legend([])["value"] == "0.63"  # the map itself is as it was


def test_the_photos_shape_is_left_as_it_was_so_two_days_can_be_drawn_at_once(land):
    ground = shapely.box(*BOX)
    assert ld.shown(replace(land, ground=ground), "plants", OCT, {"a": FIELD})["legend"]["value"] == "0.10"
    sv.on_land(sv.View(BOX, TODAY, None, None, _soil(), None), ground)
    assert not shapely.is_prepared(ground)


def test_growth_up_to_a_day_is_from_the_look_before_it(land):
    said = ld.shown(land, "growth", NOV, {"a": FIELD})
    assert (said["legend"]["value"], said["legend"]["when"], said["fields"]) == ("+0.26", "23 Oct to 29 Nov", {"a": "+0.26"})
    assert said["legend"]["use"] == "The newest reads +0.27, 22 Dec."


def test_soil_moisture_is_the_file_of_those_ten_days_read_once(land, monkeypatch):
    asked = []
    monkeypatch.setattr(sv, "soil_on", lambda bbox, period, today: asked.append(period) or replace(_soil(period, 73.0), centre=None, year_low=None, year_high=None))
    for _ in range(2):
        said = ld.shown(land, "soil_moisture", date(2025, 12, 11), {"a": FIELD})
    assert (said["legend"]["value"], said["legend"]["when"], said["fields"]) == ("73%", "11-20 Dec 2025", {"a": "73%"})
    assert said["legend"]["use"] == "The newest reads 87%, 11-20 Dec." and "gauge" not in said["legend"] and asked == ["2025-12-D2"]


def test_leaf_water_is_read_from_that_days_own_pass_on_the_same_tile(land, monkeypatch):
    bands = {name: f"{name}.tif" for name in ("red", "nir", "blue", "scl", "nir08", "swir16")}
    tile = {"is": "35MQT"}
    monkeypatch.setattr(ss, "search", lambda bbox, since, until: [(since, until)])
    monkeypatch.setattr(sv, "passes_of", lambda items, skip, keep: [(items[0][0], tile["is"], bands)])
    monkeypatch.setattr(ss, "_read_all", lambda jobs: [("bands", (np.full(GRID.shape, 3000), np.full(GRID.shape, 2000)))])
    said = ld.shown(land, "leaf_water", OCT, {"a": FIELD})
    assert (said["legend"]["value"], said["legend"]["when"], said["fields"]) == ("0.20", "23 Oct", {})  # 20 m squares: for a whole farm
    tile["is"] = "36MTC"
    with pytest.raises(sv.NoPicture):
        ld.on(land, "leaf_water", AUG)
    assert ss.water_on(BOX, land.season, LAST) is land.season.water  # the one that is kept


def test_a_field_that_day_gave_no_figure_has_none_rather_than_its_newest(land):
    looks = land.season.ndvi.copy()
    looks[list(READS).index(OCT), 0, 0] = np.nan
    tiny = {"type": "Polygon", "coordinates": [[[BOX[0], BOX[1]], [BOX[0] + 2e-5, BOX[1]], [BOX[0] + 2e-5, BOX[1] + 2e-5], [BOX[0], BOX[1]]]]}
    there = ld.on(replace(land, season=replace(land.season, ndvi=looks)), "plants", OCT)
    assert ld.of_fields(there, "plants", {"a": FIELD, "tiny": tiny}) == {"a": "0.10"}
    assert satellite_layers.PLANTS_KIND in lm.BY_KIND


def test_an_earlier_time_is_told_beside_the_newest_reading_with_both_dates(land):
    """Roger, 2026-12-24: "NDVI of last three month to compare of things in Sage message"."""
    told = ld.compared(land, "plants", [ld.months_before(land, "plants", 3)])
    assert told["now"] == {"when": "22 Dec", "figure": "0.63"} and told["then"] == [{"day": "2026-08-31", "when": "31 Aug", "figure": "0.12"}]
    assert told["sentences"] == ["The whole farm read 0.12 on 31 Aug and reads 0.63 on 22 Dec: greener."]
    # 22 September was asked for, and the nearest clear day is three weeks from it
    assert told["care"] == ["The clear day nearest to 22 Sep is 31 Aug."]
    year = ld.compared(land, "plants", [ld.months_before(land, "plants", 12)])
    assert year["sentences"] == ["The whole farm read 0.53 on 24 Dec 2025 and reads 0.63 on 22 Dec: greener.",
                                 "In between it was lowest on 23 Oct: 0.10."]


def test_the_soil_is_compared_with_the_same_ten_days_of_the_month_and_year_before(land, monkeypatch):
    read = {"2026-11-D2": 90.0, "2025-12-D2": 73.0, "2025-12-D3": 88.0}
    monkeypatch.setattr(sv, "soil_on", lambda bbox, period, today: _soil(period, read[period]))
    told = ld.compared(land, "soil_moisture", [ld.months_before(land, "soil_moisture", months) for months in (1, 12)])
    assert told["sentences"] == ["The whole farm read 90% for 11-20 Nov and reads 87% for 11-20 Dec: perhaps drier.",
                                 "The whole farm read 73% for 11-20 Dec 2025 and reads 87% for 11-20 Dec: perhaps wetter."]
    assert told["care"] == ["The newest ten days are the FAO's first figure, which it often puts right later by up to 15 points."]
    # a day by its date is in the ten days that hold it
    assert ld.compared(land, "soil_moisture", [date(2025, 12, 24)])["then"][0]["when"] == "21-31 Dec 2025"
    assert ld.compared(land, "soil_moisture", [date(2025, 12, 24)])["sentences"][0].endswith("about as wet.")


def test_a_field_is_compared_by_its_own_figures(land, monkeypatch):
    key = lm.field_health.key_of(FIELD)
    monkeypatch.setattr(lm, "words_of_fields", lambda bbox, outlines: {key: sv.FieldWords(None, None, figure="0.63", on_map={satellite_layers.PLANTS_KIND: "0.63"})})
    told = ld.compared(land, "plants", [date(2026, 11, 22)], "Nursery", FIELD)
    assert told["sentences"] == ["Nursery read 0.36 on 29 Nov and reads 0.63 on 22 Dec: greener."] and told["care"] == []
    monkeypatch.setattr(lm, "words_of_fields", lambda bbox, outlines: {})
    assert ld.compared(land, "plants", [date(2026, 11, 22)], "Nursery", FIELD) is None  # never the farm's figure for a field's


def test_a_time_before_what_is_kept_is_said_and_never_answered_with_another(land):
    told = ld.compared(land, "plants", [date(2025, 6, 1)])
    assert told["then"] == [] and told["care"] == ["The satellite's readings kept for this land go back to 24 Dec 2025."]
    near = ld.compared(land, "plants", [date(2026, 12, 20)])
    assert near["then"] == [] and near["care"] == ["The reading nearest to 20 Dec is the newest one."]
    assert ld.compared(land, "slope", [OCT]) is None


def test_growth_is_told_for_both_of_its_spans(land):
    assert ld.compared(land, "growth", [date(2026, 11, 29)])["sentences"] == [
        "The whole farm changed by +0.26 from 23 Oct to 29 Nov, and by +0.27 from 29 Nov to 22 Dec."]


def test_a_field_hidden_on_the_farms_newest_day_is_told_with_its_own_day(land, monkeypatch):
    """Review, 2026-12-24: a field's figure of 16 Dec was said to be of 21 Dec, the day most of the farm was seen."""
    own = date(2026, 12, 16)
    corner = shapely.box(779999.9, 9775369.9, 780030.1, 9775400.1)  # nine of the farm's 36 squares
    field = shapely.geometry.mapping(shapely.ops.transform(sv.Transformer.from_crs(GRID.crs, "EPSG:4326", always_xy=True).transform, corner))
    under_cloud = np.zeros(GRID.shape, dtype=bool)
    under_cloud[:3, :3] = True
    plants = replace(land.view.plants, ndvi=np.where(under_cloud, 0.4, 0.63).astype(np.float32),
                     seen=np.where(under_cloud, own.toordinal(), LAST.toordinal()).astype(np.int32))
    looks = np.stack([np.full(GRID.shape, 0.1), np.full(GRID.shape, 0.4), np.where(under_cloud, np.nan, 0.63)]).astype(np.float32)
    season = ss.Season(GRID, (OCT, own, LAST), looks, LAST, None, "35MQT")
    seen = replace(land, season=season, view=replace(land.view, plants=plants))
    monkeypatch.setattr(ss, "ready", lambda _: season)
    monkeypatch.setattr(sv, "_ready", lambda _: (seen.view, 1.0))
    monkeypatch.setattr(lm.land_slope, "ready", lambda _: None)
    lm._said_on_fields.clear()
    sv._fields_said.clear()
    said = ld.compared(seen, "plants", [OCT], "Nursery", field)
    on_map = lm.words_of_fields(BOX, {"a": field})["a"].on_map["satellite_plants"]
    lm._said_on_fields.clear()
    sv._fields_said.clear()
    assert said is not None and said["now"] == {"when": "16 Dec", "figure": "0.40"}
    assert said["sentences"] == ["Nursery read 0.10 on 23 Oct and reads 0.40 on 16 Dec: greener."]
    assert on_map == "0.40"  # six days apart is the same moment on the map (OLDER_AFTER_DAYS)
    assert said["care"] == ["The newest clear look at Nursery is of 16 Dec; most of the farm was seen on 22 Dec."]


def test_a_day_asked_for_twice_at_once_is_read_once_and_apart_from_the_shared_threads(monkeypatch):
    """CODING_STANDARDS, 2026-12-19: slow outside reads never wait in the threads that sign-in checks use."""
    monkeypatch.setattr(ld, "_read", type(ld._read)(maxsize=8, ttl=60))
    where: list[str] = []

    def read() -> str:
        where.append(threading.current_thread().name)
        time.sleep(0.05)
        return "read"

    async def both() -> list[str]:
        return await asyncio.gather(*(ld.apart(ld._once, ("box", "soil_moisture", "2026-11-D2"), read) for _ in range(3)))

    assert asyncio.run(both()) == ["read"] * 3
    assert len(where) == 1 and where[0].startswith("land-day") and not ld._reading


def test_a_day_that_could_not_be_read_is_tried_again(monkeypatch):
    monkeypatch.setattr(ld, "_read", type(ld._read)(maxsize=8, ttl=60))

    def fails() -> str:
        raise sv.NoPicture("not now")

    with pytest.raises(sv.NoPicture):
        ld._once(("box", "leaf_water", OCT), fails)
    assert ld._once(("box", "leaf_water", OCT), lambda: "read") == "read"


def _place(by_month: bool, figures: dict[date, float], hidden: dict[date, int] = {}) -> tuple[lm.Land, dict]:
    """A place of 36 squares whose pictures read these; `hidden`: how many of its columns clouds hid."""
    from src.services import place_land as pl

    where = pl.Place("Kabuye", shapely.box(BOX[0], BOX[1], BOX[2], BOX[3]), GRID, np.ones(GRID.shape, dtype=bool), 990.0 if by_month else 6.0)

    def picture(day: date) -> pl.Picture:
        ndvi = np.full(GRID.shape, figures[day], dtype=np.float32)
        ndvi[:, :hidden.get(day, 0)] = np.nan
        return pl.Picture((day,), by_month, ndvi, float(np.isfinite(ndvi).mean()))

    there = tuple(sorted(figures, reverse=True))
    seen = pl.Seen(where, pl.Days(((there[-1], TODAY),), (), np.zeros((0, 5), dtype=np.uint8), ()), there, {"plants": picture(there[0])}, True)
    pl_picture = {day: picture(day) for day in there}
    land = _land(view=None, season=None, slope=None)
    return replace(land, ground=where.outline, place=seen.showing("plants", pl_picture[there[0]])), pl_picture


def test_a_district_is_told_and_compared_by_the_month(land, monkeypatch):
    """The size of the place decides: a district is seldom seen whole on one day, so its pictures are months."""
    months = {date(2026, 11, 1): 0.58, date(2026, 10, 1): 0.49, date(2025, 11, 1): 0.56}
    there, pictures = _place(True, months)
    monkeypatch.setattr(ld, "_read", type(ld._read)(maxsize=8, ttl=60))
    monkeypatch.setattr(ld.place_land, "picture", lambda place, days, day, measure: pictures[day])
    listed = ld.listed(there, "plants")
    assert listed["newest"] == "November 2026" and listed["days"][0] == {"day": "2026-10-01", "when": "October 2026"}
    assert [(one["says"], one["when"]) for one in listed["quick"]] == [("A month before", "October 2026"), ("A year before", "November 2025")]
    assert listed["note"] == "Each month is the middle of its clear days. Months that saw less than 70% are left out."
    # any day of a month is that month, and the month that is not over yet is said
    said = ld.compared(there, "plants", [date(2026, 10, 23), date(2026, 12, 15)], "Kabuye")
    assert said["sentences"] == ["Kabuye read 0.49 in October 2026 and reads 0.58 in November 2026: perhaps greener."]
    assert said["care"] == [ndvi_classes.MAY_BE_HAZE, "In December 2026 the satellite has not seen enough of it clearly yet.", "All its land is counted, forest and towns too."]
    shown = ld.shown(there, "plants", date(2026, 10, 1), {})
    assert (shown["legend"]["value"], shown["legend"]["when"], shown["fields"]) == ("0.49", "Oct 2026", {})
    assert shown["legend"]["use"] == "The newest reads 0.58, November 2026."
    name = there.place.place.name  # the key leads with the place: nothing else on the map says whose figure it is
    assert (shown["legend"]["land"], shown["legend"]["name"], shown["legend"]["title"]) == (name, "Plants · NDVI", f"Plants in {name}, Oct 2026")
    with pytest.raises(ld.NotThatDay):
        ld.on(there, "plants", date(2026, 9, 1))


def test_a_places_two_pictures_are_compared_on_the_ground_both_saw(land, monkeypatch):
    days = {date(2026, 12, 22): 0.6, date(2026, 11, 29): 0.4}
    there, pictures = _place(False, days, {date(2026, 11, 29): 2})
    green_hills = pictures[date(2026, 12, 22)].values
    green_hills[:, :2], green_hills[:, 2:] = 0.9, 0.42  # what clouds hid in November is what is greenest
    monkeypatch.setattr(ld, "_read", type(ld._read)(maxsize=8, ttl=60))
    monkeypatch.setattr(ld.place_land, "picture", lambda place, days, day, measure: pictures[day])
    green_hills[0, 2] = 0.9
    said = ld.compared(there, "plants", [date(2026, 11, 29)], "Kabuye")
    assert said["sentences"] == ["Kabuye read 0.40 on 29 Nov and reads 0.42 on 22 Dec: about as green."]
    green_hills[:, 2:4] = 0.9  # now half of the place and more is greener, but only a part of the ground that both saw
    said = ld.compared(there, "plants", [date(2026, 11, 29)], "Kabuye")
    assert said["sentences"][0].startswith("Kabuye read 0.40 on 29 Nov and reads 0.90 on 22 Dec")
    assert said["care"] == ["On the ground seen both times (67% of it) it went from 0.40 to 0.66.", "All its land is counted, forest and towns too."]


def test_last_month_of_a_district_is_the_month_before_this_one(land):
    """Asked on 5 January: December has a picture and is last month. It was read as the month before the newest picture: November."""
    there, _ = _place(True, {date(2026, 12, 1): 0.61, date(2026, 11, 1): 0.58})
    january = replace(there, today=date(2027, 1, 5))
    assert ld.months_before(january, "plants", 1) == date(2026, 12, 1)
    said = ld.compared(january, "plants", [date(2026, 12, 1)], "Kabuye")
    assert said["sentences"] == ["Kabuye reads 0.61 in December 2026."] and said["then"] == []
    # one day's picture keeps its own rule: a month before what it is compared with
    cell, _ = _place(False, {date(2026, 12, 22): 0.6, date(2026, 11, 20): 0.4})
    assert ld.months_before(cell, "plants", 1) == date(2026, 11, 22)


@pytest.mark.parametrize("last, today, months, itself", [
    (date(2026, 11, 29), date(2026, 12, 24), [1], "last month"),
    (date(2026, 12, 2), date(2026, 12, 24), [1], None),
    (date(2026, 11, 29), date(2026, 11, 30), [1], None),
    (date(2026, 12, 22), date(2027, 1, 1), [1], "last month"),
    (date(2026, 11, 29), date(2027, 2, 1), [2], "2 months ago"),
    (date(2026, 11, 29), date(2026, 12, 24), [12], None),
    (date(2026, 11, 29), date(2026, 12, 24), [12, 1], "last month"),
    (date(2026, 11, 29), date(2026, 12, 24), [], None)])
def test_a_newest_reading_from_the_time_asked_for_is_known_as_that(last, today, months, itself):
    assert ld._itself_from_then(last, today, months) == itself


def test_the_newest_figure_is_told_where_no_earlier_one_can_be(land):
    """"NDVI on 20 December" was answered with "The reading nearest to 20 Dec is the newest one." and no figure."""
    there, _ = _place(False, {date(2026, 12, 22): 0.6})
    said = ld.compared(there, "plants", [date(2026, 11, 22)], "Kabuye")
    assert said["sentences"] == ["Kabuye reads 0.60 on 22 Dec."] and said["care"][0] == "There is no earlier picture of it to compare with."
    two, _ = _place(False, {date(2026, 12, 22): 0.6, date(2026, 11, 1): 0.4})
    said = ld.compared(two, "plants", [date(2026, 12, 20)], "Kabuye")
    assert said["sentences"] == ["Kabuye reads 0.60 on 22 Dec."] and said["care"][0] == "The reading nearest to 20 Dec is the newest one."


def test_older_pictures_are_not_denied_before_they_were_looked_for(land, monkeypatch):
    there, pictures = _place(False, {date(2026, 12, 22): 0.6, date(2026, 6, 25): 0.4})
    monkeypatch.setattr(ld, "_read", type(ld._read)(maxsize=8, ttl=60))
    monkeypatch.setattr(ld.place_land, "picture", lambda place, days, day, measure: pictures[day])
    part = ld.compared(replace(there, place=replace(there.place, whole=False)), "plants", [date(2026, 6, 1)], "Kabuye")
    assert part["sentences"] == ["Kabuye read 0.40 on 25 Jun and reads 0.60 on 22 Dec: greener."]
    assert part["care"][0] == "The clear day nearest to 1 Jun is 25 Jun."
    whole = ld.compared(there, "plants", [date(2026, 6, 1)], "Kabuye")
    assert whole["care"][0] == "The satellite's readings kept for this land go back to 25 Jun." and whole["sentences"] == ["Kabuye reads 0.60 on 22 Dec."]


def test_the_growth_of_a_place_is_told_with_both_of_its_spans_and_its_slope_is_of_no_day(land, monkeypatch):
    """A parcel had plants, leaf water and soil moisture alone until 2027-01-02."""
    figures = {date(2026, 12, 22): 0.62, date(2026, 11, 29): 0.5, date(2026, 11, 20): 0.45, date(2026, 10, 30): 0.4}
    there, state = _place(False, figures)
    place = there.place.place

    def picture(day: date) -> place_land.Picture:
        return place_land.Picture((day,), False, np.full(GRID.shape, figures[day], dtype=np.float32), 1.0)

    monkeypatch.setattr(place_land, "picture", lambda place, days, day, *_: picture(day))
    monkeypatch.setattr(place_land, "days_of", lambda place, wanted, today, *_: there.place.days)
    monkeypatch.setattr(place_land, "offered", lambda place, days: list(figures))
    _, grown = place_land.growth(place, there.place.days, picture(date(2026, 12, 22)), TODAY)
    there = replace(there, place=there.place.showing("growth", grown))
    assert grown.before == (date(2026, 11, 29),)
    assert ld.earlier(there, "growth") == [date(2026, 11, 29), date(2026, 11, 20)]  # before 30 October nothing is known to measure from
    said = ld.compared(there, "growth", [date(2026, 11, 29)], "Parcel 12")
    assert said is not None and said["sentences"] == ["Parcel 12 changed by +0.10 from 30 Oct to 29 Nov, and by +0.12 from 29 Nov to 22 Dec."]
    shown = ld.shown(there, "growth", date(2026, 11, 20), {})
    assert (shown["legend"]["value"], shown["legend"]["when"], shown["legend"]["land"]) == ("+0.05", "30 Oct to 20 Nov", place.name)
    hill = replace(there, place=there.place.showing("slope", place_land.Picture((), False, np.full(GRID.shape, 12.0, dtype=np.float32), 1.0)))
    assert (ld.newest(hill, "slope"), ld.earlier(hill, "slope"), ld.compared(hill, "slope", [date(2026, 11, 1)])) == (None, [], None)
    assert ld.listed(hill, "slope")["note"] == "" and "reading" not in ld.listed(hill, "slope")

"""The maps of a photo's land: one table for the list, the route, Sage and the night, and words that say only what was measured."""

from __future__ import annotations

import asyncio
from datetime import date

import numpy as np
import pytest
from shapely.geometry import box

from src.services import land_maps as lm, land_slope, satellite_layers, satellite_season as ss, satellite_view as sv
from src.services.test_satellite_layers import _view

TODAY = date(2026, 12, 23)
GRID = sv.Grid("EPSG:32735", (10.0, 0.0, 780000.0, 0.0, -10.0, 9775400.0), (6, 6))
BOX = tuple(float(v) for v in sv.Transformer.from_crs(GRID.crs, "EPSG:4326", always_xy=True).transform_bounds(780000, 9775340, 780060, 9775400))


def _season(change: float = 0.25, days: tuple[date, ...] = (date(2026, 5, 21), date(2026, 11, 29), date(2026, 12, 22)),
            water: bool = True) -> ss.Season:
    looks = [np.full(GRID.shape, value, dtype=np.float32) for value in (0.6, 0.36, 0.36 + change)][-len(days):]
    return ss.Season(GRID, days, np.stack(looks), days[-1], ss.Water(days[-1], np.linspace(0.1, 0.4, 36).reshape(6, 6)) if water else None)


def _slope(percent: float = 18.0) -> land_slope.Slope:
    step = 1 / 3600
    return land_slope.Slope(sv.Grid("EPSG:4326", (step, 0.0, BOX[0] - step, 0.0, -step, BOX[3] + step), (5, 5)),
                            np.full((5, 5), percent, dtype=np.float32))


def _land(**parts) -> lm.Land:
    return lm.Land(**{"bbox": BOX, "today": TODAY, "view": None, "season": None, "slope": None, **parts})


def test_every_map_has_one_kind_of_layer_its_own_piece_of_work_and_the_colours_it_is_drawn_in():
    assert [one.key for one in lm.MAPS] == ["plants", "growth", "leaf_water", "soil_moisture", "slope"]
    assert {one.kind for one in lm.MAPS} == set(satellite_layers.KINDS) and set(lm.WORK_OF) == set(lm.BY_KEY) == set(lm._COLOURS)
    from typing import get_args

    from src.tools.satellite_view import _SOURCES, Shown
    assert set(get_args(Shown)) == set(lm.BY_KEY) == set(_SOURCES)  # Sage knows each of them


def test_the_list_says_what_each_map_shows_here_or_would_show():
    before = {row["key"]: row for row in lm.listed(_land())}
    assert not any(row["ready"] for row in before.values()) and not any("cannot" in row for row in before.values())
    assert before["growth"]["says"] == "How much greener the plants became"
    rows = {row["key"]: row for row in lm.listed(_land(view=_view(), season=_season(), slope=_slope()))}
    assert all(row["ready"] for row in rows.values())
    assert rows["growth"]["says"] == "How much greener it became, 29 November to 22 December"
    assert rows["leaf_water"]["says"] == "Water in the leaves on 22 December, for the whole farm"
    # read, but with one clear day there is no growth to show: said, and not asked for again and again
    alone = {row["key"]: row for row in lm.listed(_land(season=_season(days=(date(2026, 12, 22),), water=False)))}
    assert alone["growth"]["cannot"].startswith("The satellite needs two clear days") and "cannot" in alone["leaf_water"]
    assert "cannot" not in alone["plants"]


def test_the_words_give_the_measured_figures_and_what_they_do_not_say():
    land = _land(season=_season(), slope=_slope())
    growth, water, slope = (" ".join(lm.BY_KEY[key].told(land).facts) for key in ("growth", "leaf_water", "slope"))
    assert "greenness (NDVI) went up by 0.25 from 29 November to 22 December" in growth and "on 100% of the land and down by 0.10 or more on 0%" in growth
    assert "harvested or cut go down" in growth
    assert "reads 0.25 at a typical place on 22 December, from 0.13" in water and "not been checked against leaves" in water
    assert "18 m in every 100 m at a typical place: steep slope" in slope and "100% of it is steeper than 16%" in slope and "not one terrace's" in slope
    assert "(NDVI) went down by 0.20" in lm.BY_KEY["growth"].told(_land(season=_season(-0.2))).facts[0]
    assert "(NDVI) stayed the same" in lm.BY_KEY["growth"].told(_land(season=_season(0.0))).facts[0]


def test_the_figures_are_of_the_ground_the_photo_shows_not_of_the_box_around_it():
    season = _season()
    season.ndvi[-1][:, 3:] = 0.1  # the east half did badly
    west, south, east, north = BOX
    half = box(west, south, west + (east - west) * 0.49, north)
    assert "went up by 0.25" in lm.BY_KEY["growth"].told(_land(season=season, ground=half)).facts[0]
    assert "down by 0.10 or more on 50%" in lm.BY_KEY["growth"].told(_land(season=season)).facts[1]


@pytest.mark.parametrize("key, said, label", [("growth", "up 0.25", "NDVI"), ("leaf_water", None, "Leaf water (NDMI)"), ("slope", "18%", "Slope")])
def test_a_drawn_hexagon_carries_what_a_tap_on_it_says(key, said, label):
    plan = lm.BY_KEY[key].plan(_land(season=_season(), slope=_slope()), "Murambi")
    drawn = plan.draw()
    first = drawn["geojson"]["features"][0]["properties"]
    assert first["land_label"] == label and (said is None or first["land_said"] == said) and isinstance(first["land_value"], (int, float))
    assert plan.name.endswith("- Murambi") and plan.stamp.startswith(satellite_layers.DRAWING)
    legend = plan.legend(drawn["geojson"]["features"])
    assert legend["scale"]["colors"] == list(lm._COLOURS[key])
    # the key's figure is the map's own, with what it means and what to do with it; the hexagons say theirs the same way
    assert legend["value"] == {"growth": "+0.25", "leaf_water": "0.25", "slope": "18%"}[key] and legend["use"]
    assert (legend["scene"], legend["word"]) == (key, {"growth": "Greener", "leaf_water": "Some water", "slope": "Steep slope"}[key])
    assert "mark" in legend["scale"] and any(f["properties"].get("reading") for f in drawn["geojson"]["features"])


def test_only_maps_with_something_to_show_are_drawn_in_the_photos_own_shape(monkeypatch):
    put, shapes = [], []

    async def on_map(plans, **where):
        put.append(([plan.kind for plan in plans], where))
        return []

    monkeypatch.setattr(lm.layers, "put_on_map", on_map)
    monkeypatch.setattr(lm.photo_shape, "of_photo", lambda key, url: shapes.append((key, url)) or box(*BOX))
    asyncio.run(lm.put(["plants", "growth", "slope"], _land(season=_season()), photo_layer_id="L1", photo_name="Murambi", photo_key="p.tif",
                       photo_url="link", user_uuid="U", map_id="M", project_id="P", only_there=True))
    assert put == [([satellite_layers.GROWTH_KIND], {"photo_layer_id": "L1", "user_uuid": "U", "map_id": "M", "project_id": "P", "only_there": True})]
    assert shapes == [("p.tif", "link")]


def test_a_map_drawn_over_the_box_is_drawn_again_once_the_photos_shape_can_be_read(monkeypatch):
    """A slope never changes, so a drawing that did not say it was made without the photo's shape stood for good."""
    stamps = []

    async def on_map(plans, **_):
        stamps.append([plan.stamp for plan in plans])
        return []

    monkeypatch.setattr(lm.layers, "put_on_map", on_map)
    for of_photo in (None, box(*BOX)):
        monkeypatch.setattr(lm.photo_shape, "of_photo", lambda key, url, it=of_photo: it)
        asyncio.run(lm.put(["slope"], _land(slope=_slope(17.4)), photo_layer_id="L1", photo_name="Murambi", photo_key="p.tif",
                           photo_url="link", user_uuid="U", map_id="M", project_id="P"))
    assert stamps[0] != stamps[1] and stamps[0][0] == f"{stamps[1][0]}:box"


@pytest.fixture
def kept(monkeypatch):
    state = {"view": None, "season": None, "slope": None, "asked": []}
    monkeypatch.setattr(lm.satellite_view, "ready", lambda bbox: state["view"])
    monkeypatch.setattr(lm.satellite_season, "ready", lambda bbox: state["season"])
    monkeypatch.setattr(lm.land_slope, "ready", lambda bbox: state["slope"])
    monkeypatch.setattr(lm.satellite_view, "view", lambda bbox, today: state["asked"].append("view") or _view())
    monkeypatch.setattr(lm.satellite_season, "refresh", lambda bbox, today: state["asked"].append("season") or _season())
    monkeypatch.setattr(lm.land_slope, "view", lambda bbox: state["asked"].append("heights") or _slope())
    return state


@pytest.mark.parametrize("key", list(lm.WORK_OF))
def test_making_one_map_reads_only_what_that_map_is_made_from(kept, key):
    assert lm.BY_KEY[key].told(lm.make(BOX, TODAY, key)) is not None
    assert kept["asked"] == [lm.WORK_OF[key]]


def test_the_photos_shape_is_read_before_the_first_figure_is_said(kept, monkeypatch):
    """Else the answer counts the box around the photo, and the map drawn a moment later the photo."""
    shape_of, there = box(30.417, -1.694, 30.41749 + 0.00018, -1.692), {}  # over the west half of the view's 4 x 4 squares
    monkeypatch.setattr(lm.photo_shape, "of_photo", lambda key, url: kept["asked"].append("shape") or there.setdefault(key, shape_of))
    monkeypatch.setattr(lm.photo_shape, "kept", there.get)
    land = lm.make(BOX, TODAY, "plants", "p.tif", "link")
    assert kept["asked"] == ["shape", "view"] and land.ground is shape_of
    assert land.view is not None and land.view.plants is not None and land.view.plants.land is not None
    assert land.view.plants.land[:, -1].max() == 0 < land.view.plants.land[:, 0].max()
    kept["view"] = _view()
    again = lm.ready(BOX, TODAY, "p.tif").view  # and whoever reads what is kept counts the same ground
    assert again is not None and again.plants is not None and np.array_equal(again.plants.land, land.view.plants.land)


def test_the_night_adds_to_the_year_and_says_what_it_did(kept):
    assert lm.make_ahead(BOX, TODAY) == "new" and kept["asked"] == ["heights", "season"]
    kept["season"] = _season()
    assert lm.make_ahead(BOX, TODAY) == "nothing new"
    kept["season"] = _season(days=(date(2026, 11, 29), date(2026, 12, 14)))
    assert lm.make_ahead(BOX, TODAY) == "added"


def test_a_search_that_fails_is_a_failure_but_ground_no_satellite_saw_yet_is_not(kept, monkeypatch):
    def none(bbox, today):
        raise sv.NoPicture("No satellite pass saw this ground clearly in the last year.")

    monkeypatch.setattr(lm.satellite_season, "refresh", none)
    assert lm.make_ahead(BOX, TODAY) == "no clear day"
    kept["season"] = _season()
    with pytest.raises(sv.NoPicture):
        lm.make_ahead(BOX, TODAY)


FIELD = {"type": "Polygon", "coordinates": [[[BOX[0], BOX[1]], [BOX[2], BOX[1]], [BOX[2], BOX[3]], [BOX[0], BOX[3]], [BOX[0], BOX[1]]]]}


def test_one_field_gives_its_year_its_slope_and_how_it_changed(kept, monkeypatch):
    assert set(lm.of_field(BOX, FIELD).values()) == {None}  # nothing is kept yet: nothing is said
    kept.update(season=_season(), slope=_slope(17.4))
    told = lm.of_field(BOX, FIELD)
    assert [value for _, value in told["year"]] == [0.6, 0.36, 0.61] and told["slope_said"] == "17%"
    assert (told["growth_said"], told["growth_note"]) == ("+0.25", "In greenness (NDVI), 29 Nov to 22 Dec")
    monkeypatch.setattr(lm.satellite_view, "of_fields", lambda bbox, outlines, newest: {
        key: sv.FieldWords("thick plants on 22 Dec (satellite NDVI 0.61)", "74% for 1-10 Dec") for key in outlines})
    said = lm.field_told(BOX, FIELD, TODAY)
    assert said["now"].endswith("NDVI 0.61)") and said["soil"] == "74% for 1-10 Dec" and said["slope"] == "17%" and said["why_not"] is None
    assert said["sentences"] == ["Its greenness (NDVI) went up by 0.25 from 29 November (0.36) to 22 December (0.61).",
                                 "At its greenest before that it read 0.60, on 21 May."]  # 0.01 is no difference to speak of


def test_each_field_has_its_own_figure_on_every_map_that_can_give_it_one(kept, monkeypatch):
    monkeypatch.setattr(lm, "_said_on_fields", type(lm._said_on_fields)(maxsize=4, ttl=60))
    asked = []

    def of_fields(bbox, outlines, newest):
        asked.append(dict(newest))
        return {key: sv.FieldWords("…", "74% for 1-10 Dec", "NDVI 0.61, thick plants", "22 Dec", False, "0.61", "74%", labelled="0.61")
                if key == "a" else sv.FieldWords(None, None, note=sv.TOO_SMALL) for key in outlines}

    monkeypatch.setattr(lm.satellite_view, "of_fields", of_fields)
    assert lm.words_of_fields(BOX, {"a": FIELD})["a"].on_map == {satellite_layers.PLANTS_KIND: "0.61", satellite_layers.SOIL_KIND: "74%"}
    kept.update(season=_season(), slope=_slope(7.2))
    tiny = {"type": "Polygon", "coordinates": [[[BOX[0], BOX[1]], [BOX[0] + 2e-5, BOX[1]], [BOX[0] + 2e-5, BOX[1] + 2e-5], [BOX[0], BOX[1]]]]}
    said = lm.words_of_fields(BOX, {"a": FIELD, "tiny": tiny})
    assert said["a"].on_map == {satellite_layers.PLANTS_KIND: "0.61", satellite_layers.SOIL_KIND: "74%", satellite_layers.GROWTH_KIND: "+0.25",
                                satellite_layers.SLOPE_KIND: "7%"}
    assert said["tiny"].on_map == {satellite_layers.SLOPE_KIND: "7%"}  # too small for the satellite: no figure, not a zero
    # the card's NDVI is the newest of the field's year, so the two cannot differ
    assert asked == [{}, {"a": (date(2026, 12, 22), 0.61)}]
    monkeypatch.setattr(lm.satellite_season, "of_fields", lambda *_: pytest.fail("the same field is worked out once"))
    assert lm.words_of_fields(BOX, {"a": FIELD, "tiny": tiny}) == said


def test_one_field_whose_slope_cannot_be_worked_out_takes_no_figure_from_the_others(kept, monkeypatch):
    monkeypatch.setattr(lm, "_said_on_fields", type(lm._said_on_fields)(maxsize=4, ttl=60))
    kept.update(season=_season(), slope=_slope(7.2))
    monkeypatch.setattr(lm.satellite_view, "of_fields", lambda bbox, outlines, newest: {key: sv.FieldWords(None, None) for key in outlines})
    right, broken = lm.land_slope.of_outline, {"type": "Polygon", "coordinates": []}
    monkeypatch.setattr(lm.land_slope, "of_outline", lambda slope, one: 1 / 0 if one is broken else right(slope, one))
    said = lm.words_of_fields(BOX, {"bad": broken, "a": FIELD})
    assert said["a"].on_map[satellite_layers.SLOPE_KIND] == "7%" and satellite_layers.SLOPE_KIND not in said["bad"].on_map


@pytest.mark.parametrize("change, said", [(0.254, "+0.25"), (-0.08, "−0.08"), (0.002, "0.00"), (-0.004, "0.00")])
def test_a_change_is_written_with_its_sign(change, said):
    assert lm.signed(change) == said


def test_a_change_too_small_to_trust_is_said_to_be_none():
    assert lm._through([("2026-11-29", 0.50), ("2026-12-22", 0.52)], TODAY) == [
        "Its greenness (NDVI) stayed about the same (+0.02) from 29 November (0.50) to 22 December (0.52)."]
    # thin haze alone makes a step this large between two clear days in one case of ten
    assert lm._through([("2026-11-29", 0.60), ("2026-12-22", 0.52)], TODAY) == [
        "Its greenness (NDVI) went down by 0.08 from 29 November (0.60) to 22 December (0.52), a step that thin haze alone can make."]
    assert "went down by 0.10" in lm._through([("2026-11-29", 0.60), ("2026-12-22", 0.50)], TODAY)[0]
    assert lm._through([("2026-05-21", 0.50), ("2026-12-22", 0.72)], TODAY) == [
        "At its greenest before that it read 0.50, on 21 May. It is greener now."]

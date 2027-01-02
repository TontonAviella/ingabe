"""The satellite's maps of the land as layers of hexagons: their sizes by zoom, colours, legends and dates, and one
layer of each kind a photo."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import random
from dataclasses import replace
from datetime import date, timedelta
from typing import Any

import numpy as np
import pytest
from rasterio.warp import transform_bounds

from src.services import ndvi_classes, satellite_layers as sl, satellite_view as sv
from src.services.h3_layer_persistence import SavedLayer

TODAY = date(2026, 11, 23)
BOX = (30.41749, -1.7009, 30.43148, -1.69289)


def _plants(old_part: bool = True) -> sv.Plants:
    ndvi = np.full((4, 4), 0.55, dtype=np.float32)
    seen = np.full((4, 4), (TODAY - timedelta(days=4)).toordinal(), dtype=np.int32)
    if old_part:
        seen[:, 3] = (TODAY - timedelta(days=31)).toordinal()
    west, _, _, north = transform_bounds("EPSG:4326", "EPSG:32736", *BOX)
    return sv.Plants(sv.Grid("EPSG:32736", (10.0, 0.0, west, 0.0, -10.0, north), (4, 4)), ndvi, seen,
                     np.zeros((4, 4), bool), None, 3)


def _soil(first: bool = True) -> sv.Soil:
    return sv.Soil(period="2026-11-D1", percent=np.array([[62.0, 68.3]], dtype=np.float32), west=30.4169922,
                   north=-1.6923828, step=0.0009765625, first_estimate=first, centre=69.0, year_low=40.0, year_high=75.0)


def _view(plants: Any = "yes", soil: Any = "yes") -> sv.View:
    return sv.View(bbox=BOX, today=TODAY, plants=_plants() if plants == "yes" else plants, plants_missing=None,
                   soil=_soil() if soil == "yes" else soil, soil_missing=None)


PLANTS_BANDS = [{"h3_resolution": 10, "minzoom": 0.0, "maxzoom": 15.0}, {"h3_resolution": 11, "minzoom": 15.0, "maxzoom": 16.5},
                {"h3_resolution": 12, "minzoom": 16.5, "maxzoom": 24.0}]
SOIL_BANDS = [{"h3_resolution": 9, "minzoom": 0.0, "maxzoom": 16.5}, {"h3_resolution": 10, "minzoom": 16.5, "maxzoom": 24.0}]


def test_a_smaller_hexagon_takes_over_at_the_zoom_where_it_is_wide_enough_on_the_screen():
    # at 1.7 degrees south a 50 m hexagon is 20 pixels wide at zoom 14.9 and a 19 m one at zoom 16.4
    assert sl.zoom_bands([10, 11, 12], -1.7, sl.PLANTS_PIXELS_ACROSS) == PLANTS_BANDS
    # soil moisture switches later, so its hexagons are always the wider ones
    assert sl.zoom_bands([9, 10], -1.7, sl.SOIL_PIXELS_ACROSS) == SOIL_BANDS
    assert sl.zoom_bands([12], -1.7, 20) == [{"h3_resolution": 12, "minzoom": 0.0, "maxzoom": 24.0}]
    assert sl.zoom_bands([], -1.7, 20) == []
    # sizes that would switch at the same half zoom still get a band each
    starts = [band["minzoom"] for band in sl.zoom_bands([10, 11, 12], -1.7, 2000)]
    assert starts == sorted(set(starts))


def test_the_plants_layer_is_solid_hexagons_in_the_shared_shades_with_older_looks_in_grey_and_a_dated_legend():
    legend = sl.plants_legend(_plants())
    assert legend["title"] == "Plants from the satellite (NDVI), seen 19 Nov 2026"
    assert [item["label"] for item in legend["items"]] == [
        "Below 0.1: bare soil", "0.1-0.2: thin plants", "0.2-0.3", "0.3-0.4: green plants",
        "0.4-0.5", "0.5-0.6", "0.6-0.7: thick plants", "0.7 and above",
        "Grey: seen earlier, darker where greener (tap it for its day)"]
    assert [item["color"] for item in legend["items"][:8]] == [shade for _, shade in ndvi_classes.NDVI_SHADES]
    assert len(sl.plants_legend(_plants(old_part=False))["items"]) == 8  # no older look: no such line
    # the same shades as one strip from bare to dense, with the photo's own typical square marked on it
    assert (legend["name"], legend["when"]) == ("Plants · NDVI", "19 Nov 2026")
    scale = legend["scale"]
    assert scale["colors"] == [item["color"] for item in legend["items"][:8]]
    assert (scale["low"], scale["high"], scale["low_word"], scale["high_word"]) == (0.0, 0.8, "bare", "dense")
    assert scale["ticks"] == [{"at": 0.3, "label": "0.3"}, {"at": 0.6, "label": "0.6"}]  # where the classes' words change
    assert scale["mark"] == {"at": 0.55, "says": "A typical square of this photo reads 0.55."}
    # the figure in large, what it means and what to do with it (Roger, 2026-12-23: "know what's the purpose in few seconds")
    assert (legend["value"], legend["word"], legend["scene"]) == ("0.55", "Green plants", "plants")
    assert legend["use"] == "How green and thick the plants are." and legend["level"] == 2
    assert legend["levels"] == [
        {"name": "Bare", "word": "Bare soil", "to": 0.125}, {"name": "Thin", "word": "Thin plants", "to": 0.375},
        {"name": "Green", "word": "Green plants", "to": 0.75}, {"name": "Thick", "word": "Thick plants", "to": 1.0}]
    assert scale["mark"]["at"] == sv.plants_facts(_plants(), TODAY)["median"]  # the number the sentences say
    assert legend["notes"] == [{"label": "Grey: seen earlier", "color": sl.OLDER_IN_LEGEND}]
    assert "notes" not in sl.plants_legend(_plants(old_part=False))
    # the grey is named by which side of the main look it lies on (the day in the title is the one in colour)
    newer = _plants(old_part=False)
    newer.seen[:, 3] = (TODAY - timedelta(days=31)).toordinal()
    newer.seen[:, :3] = (TODAY - timedelta(days=60)).toordinal()  # most of it seen long before: that is the main look
    assert sl.plants_legend(newer)["title"] == "Plants from the satellite (NDVI), seen 24 Sep 2026"
    assert sl.plants_legend(newer)["notes"] == [{"label": "Grey: seen later", "color": sl.OLDER_IN_LEGEND}]
    assert sl.plants_legend(newer)["items"][-1]["label"] == "Grey: seen later, darker where greener (tap it for its day)"
    both = _plants(old_part=False)
    both.seen[:, 0] = (TODAY - timedelta(days=31)).toordinal()
    both.seen[:, 1:3] = (TODAY - timedelta(days=60)).toordinal()
    both.seen[0, 1] = (TODAY - timedelta(days=120)).toordinal()
    assert sl.plants_legend(both)["notes"] == [{"label": "Grey: seen on another day", "color": sl.OLDER_IN_LEGEND}]
    # the key names a grey only when a hexagon is drawn in it: a hexagon takes the day most of its squares share, so
    # one square of another day in each turns none grey
    drawn = [{"properties": {"older": False, "newer": False}}, {"properties": {"older": False, "newer": False}}]
    assert "notes" not in sl.plants_legend(both, drawn) and len(sl.plants_legend(both, drawn)["items"]) == 8
    drawn[1]["properties"]["newer"] = True
    assert sl.plants_legend(both, drawn)["notes"] == [{"label": "Grey: seen later", "color": sl.OLDER_IN_LEGEND}]
    layers = sl.plants_style("L1", legend, PLANTS_BANDS)
    assert [layer["id"] for layer in layers] == [
        "satellite-plants-L1-r10", "satellite-plants-edge-L1-r10", "satellite-plants-L1-r11", "satellite-plants-edge-L1-r11",
        "satellite-plants-L1-r12", "satellite-plants-edge-L1-r12", "satellite-plants-reading-L1"]
    wide, _, middle, _, small, _, _ = layers
    # one size is drawn at a time
    assert "minzoom" not in wide and wide["maxzoom"] == 15.0
    assert (middle["minzoom"], middle["maxzoom"]) == (15.0, 16.5)
    assert small["minzoom"] == 16.5 and "maxzoom" not in small
    assert small["filter"] == ["all", sl.h3_resolution_filter(12), ["!", ["has", "reading"]]]  # not the figures' points
    assert wide["source"] == "L1" and wide["metadata"]["mundi:legend"] == legend
    case, another_moment, grey, fresh = wide["paint"]["fill-color"]
    # one moment in colour: a look two weeks or more from the main one is grey, older or newer
    assert case == "case" and another_moment == ["any", ["==", ["get", "older"], True], ["==", ["get", "newer"], True]]
    assert grey[0] == "interpolate" and grey[-4:] == [0, "#f3f4f6", 0.8, "#4b5563"]
    assert fresh == ["step", ["coalesce", ["get", "ndvi"], -1], "#e8dfc8", 0.1, "#d9d0a6", 0.2, "#c5c78c", 0.3, "#a9b979",
                     0.4, "#8ca86a", 0.5, "#6c955b", 0.6, "#4a7f4d", 0.7, "#2c6540"]
    # strong while a whole farm is on the screen, so a colour on the map is a colour in the legend; in a field the photo shows
    assert wide["paint"]["fill-opacity"] == ["interpolate", ["linear"], ["zoom"], 18.5, 0.76, 20.5, 0.5]


def test_every_shade_sits_inside_one_class_so_the_finer_colours_never_contradict_the_words():
    lows = [low for low, _ in ndvi_classes.NDVI_SHADES]
    assert lows == sorted(lows) and {cls.min_ndvi for cls in ndvi_classes.NDVI_CLASSES} <= set(lows)
    for cls in ndvi_classes.NDVI_CLASSES:
        assert dict(ndvi_classes.NDVI_SHADES)[cls.min_ndvi]  # a class begins on a shade


def test_the_shades_run_one_way_from_light_to_dark_with_no_red():
    """Roger, 2026-12-23: red to green was too bright; bare soil in red read as damage. Each step is darker than the one
    before, so the map is also read by someone who cannot tell red from green, and a class has the colour of one of them."""
    def parts(colour: str) -> list[int]:
        return [int(colour[i:i + 2], 16) for i in (1, 3, 5)]

    colours = [parts(colour) for _, colour in ndvi_classes.NDVI_SHADES]
    light = [0.2126 * (r / 255) ** 2.2 + 0.7152 * (g / 255) ** 2.2 + 0.0722 * (b / 255) ** 2.2 for r, g, b in colours]
    assert all(before / after > 1.1 for before, after in zip(light, light[1:]))
    assert all(r - g < 20 for r, g, _ in colours)
    assert {cls.color for cls in ndvi_classes.NDVI_CLASSES} <= {colour for _, colour in ndvi_classes.NDVI_SHADES}


def test_the_soil_layer_runs_from_sand_to_slate_with_each_hexagons_figure_on_it():
    """One map of the land shows at a time since 2026-12-23, so soil moisture is filled; before, it was an outline over the plants."""
    legend = sl.soil_legend(_soil())
    assert legend["title"] == "Soil moisture, 1-10 Nov 2026 (FAO estimate from 100 m readings), first estimate"
    assert sl.soil_legend(_soil(first=False))["title"] == "Soil moisture, 1-10 Nov 2026 (FAO estimate from 100 m readings)"
    layers = sl.soil_style("L2", legend, SOIL_BANDS)
    assert [layer["type"] for layer in layers] == ["fill", "line", "symbol"] * 2
    fill, edge, reading = layers[:3]
    assert fill["paint"]["fill-color"] == ["step", ["coalesce", ["get", "moisture"], 0], "#dcc7a0", 20.0, "#bfa37a", 40.0, "#94785a",
                                           60.0, "#66594e", 80.0, "#3f4c58"]
    assert fill["metadata"]["mundi:legend"] == legend
    assert edge["paint"]["line-opacity"] <= 0.1  # barely there: brighter, it drew the eye before the colours did
    assert reading["layout"]["text-field"] == ["get", "reading"] and reading["paint"]["text-color"] == "#ffffff"
    assert reading["filter"] == ["all", sl.h3_resolution_filter(9), ["has", "reading"]]  # the points, not the hexagons
    assert fill["filter"] == ["all", sl.h3_resolution_filter(9), ["!", ["has", "reading"]]]
    assert fill["maxzoom"] == 16.5 and layers[3]["minzoom"] == 16.5
    assert {layer["source"] for layer in layers} == {"L2"}


@pytest.mark.parametrize("kind", [sl.GROWTH_KIND, sl.WATER_KIND, sl.SLOPE_KIND])
def test_every_colour_on_the_map_is_a_place_on_the_keys_strip(kind):
    shades = sl.MEASURES[kind].shades
    legend = sl.shades_legend(kind, "Growth", "29 Nov to 22 Dec", ["a note"])
    fill = sl.shades_style("L3", legend, PLANTS_BANDS, shades)[0]
    drawn = fill["paint"]["fill-color"]
    assert drawn[2::2] == list(shades.colours) == legend["scale"]["colors"] and drawn[3::2] == list(shades.cuts)
    assert len(shades.colours) == len(shades.cuts) + 1 == len(legend["items"])
    # the strip's places are equally wide, so each cut must fall where two colours meet
    # (growth's "about the same" is twice as wide a step as its others, and has the same room)
    scale = legend["scale"]
    assert (scale["low"], scale["high"]) == (0, len(shades.colours)) and "mark" not in scale and "value" not in legend
    assert [sl._along(shades, cut) for cut in shades.cuts] == list(range(1, len(shades.cuts) + 1))
    assert [tick["at"] for tick in scale["ticks"]] == list(range(2, len(shades.cuts)))  # the outer two would touch the words
    for i, (cut, after) in enumerate(zip(shades.cuts, shades.cuts[1:])):  # a mark lies on its own colour
        assert sl._along(shades, (cut + after) / 2) == pytest.approx(i + 1.5)
    assert sl._along(shades, -1000) == 0 and sl._along(shades, 1000) == len(shades.colours)
    assert legend["title"] == "Growth, 29 Nov to 22 Dec" and legend["notes"] == [{"label": "a note"}]


def test_each_of_the_smallest_hexagons_has_its_figure_written_on_it_once_there_is_room():
    """Roger, 2026-12-23, on the colours alone on a phone: "you can't see numbers"."""
    drawn = sv.plants_hexagons(_plants(), BOX)
    features = drawn["geojson"]["features"]
    points = [f["properties"] for f in features if f["geometry"]["type"] == "Point"]
    hexagons = [f["properties"] for f in features if f["geometry"]["type"] == "Polygon" and f["properties"]["h3_resolution"] == drawn["sizes"][-1]]
    assert 0 < len(points) <= len(hexagons) and {p["reading"] for p in points} == {"0.55"}
    assert {p["h3_resolution"] for p in points} == {drawn["sizes"][-1]} and not any("reading" in h or "figure" in h for h in hexagons)
    style = sl.plants_style("L", {}, PLANTS_BANDS)
    figures = [layer for layer in style if layer["type"] == "symbol"]
    assert [layer["id"] for layer in figures] == ["satellite-plants-reading-L"] and figures[0]["minzoom"] >= PLANTS_BANDS[-1]["minzoom"]
    assert figures[0]["filter"] == ["all", sl.h3_resolution_filter(12), ["has", "reading"]]
    assert all(["!", ["has", "reading"]] in layer["filter"] for layer in style if layer["type"] != "symbol")  # a point is no hexagon


def test_the_soils_key_says_its_figure_its_level_and_where_it_lies_in_its_year_in_the_sentences_own_numbers():
    legend = sl.soil_legend(_soil())
    facts = sv.soil_facts(_soil(), TODAY)
    assert (legend["name"], legend["when"], legend["scene"]) == ("Soil moisture", "1-10 Nov 2026", "soil_moisture")
    assert legend["value"] == f"{facts['median']:.0f}%" == "65%" and legend["word"] == "Moist soil"
    # the strip runs from dry to wet in steps of 20%, and the photo's typical place stands where it reads: a quarter into the fourth
    scale = legend["scale"]
    assert (scale["low"], scale["high"], scale["low_word"], scale["high_word"], scale["mark"]["at"]) == (0, 5, "dry", "wet", 3.25)
    assert scale["colors"] == [colour for _, colour in sv.SOIL_BANDS] == [item["color"] for item in legend["items"]]
    assert legend["use"] == "How wet the soil is around the roots." and legend["levels"][legend["level"]]["name"] == "Moist"
    assert "close to its wettest of the past year" in facts["parts"]["year"]
    assert [note["label"] for note in legend["notes"]] == [
        sl.SOIL_ENDS, "Close to its wettest of the past year.", "62-68% across the photo", "FAO's first estimate, 100 m squares"]
    assert f"from {facts['low']:.0f}% to {facts['high']:.0f}% across the photo" in facts["parts"]["reading"]
    assert sl.soil_legend(_soil(first=False))["notes"][-1] == {"label": "FAO estimate, 100 m squares"}
    # the year before not known: nothing is said of it
    unknown = sv.Soil(period="2026-11-D1", percent=np.array([[66.0, 66.2]], dtype=np.float32), west=30.4169922,
                      north=-1.6923828, step=0.0009765625, first_estimate=False, centre=None, year_low=None, year_high=None)
    plain = sl.soil_legend(unknown)
    assert plain["value"] == "66%" and [note["label"] for note in plain["notes"]] == [
        sl.SOIL_ENDS, "The same across the photo", "FAO estimate, 100 m squares"]
    json.dumps([legend, plain, sl.plants_legend(_plants())])  # saved in the layer's style: plain numbers only


@pytest.mark.parametrize("kind", sl.KINDS)
def test_the_levels_change_only_where_a_colour_does(kind):
    """The level is read before the figure: with a limit of its own it would call one colour of the map two things."""
    one = sl.MEASURES[kind]
    lows = [low for low, *_ in one.levels]
    assert set(lows[1:]) <= set(one.shades.cuts) and lows == sorted(lows)
    assert len({word for _, word, _ in one.levels}) == len({name for *_, name in one.levels}) == len(lows) >= 3
    begins = [low for low, _ in one.words]
    assert begins == sorted(begins) and set(lows) <= set(begins)  # a finer word never speaks for two levels
    size = 10.0 ** -one.digits
    for i, low in enumerate(begins[1:], 1):
        first = math.ceil(low / size - 1e-6) * size  # the lowest figure written in it
        assert sl.word_for(kind, first) == one.words[i][1] != sl.word_for(kind, first - size) == one.words[i - 1][1]
    assert sl.word_for(kind, -1e9) == one.levels[0][1]


def test_a_step_has_one_word_in_the_key_and_in_the_sentences_up_and_down_alike():
    """+0.07 was "greener" in an answer, "about the same" in the key; -0.10 "less green" in an answer and "about the same" in the key
    (2027-01-02)."""
    called = {(1, True): {"Greener", "Much greener"}, (1, False): {"Perhaps greener"}, (0, True): {"About the same"},
              (-1, False): {"Perhaps less green"}, (-1, True): {"Less green"}}
    for hundredths in range(-60, 61):
        assert sl.word_for(sl.GROWTH_KIND, hundredths / 100) in called[ndvi_classes.step(hundredths / 100)], hundredths


@pytest.mark.parametrize("kind", sl.KINDS)
def test_the_page_finds_the_same_word_for_one_field_as_the_server_for_the_land(kind):
    """The key of an open field: MapLegends.asRead takes the first word that ends after where the field's own reading stands."""
    one = sl.MEASURES[kind]
    legend = sl.shades_legend(kind, "A map", None, (), 0.0, "0")
    size = 10.0 ** -one.digits
    for step in range(round(-0.5 / size) if one.digits else 0, round(1 / size) + 1 if one.digits else 101):
        value = step * size
        at, word = sl.share_along(kind, value), sl.word_for(kind, value)
        assert next((part["word"] for part in legend.get("words", legend["levels"]) if at < part["to"]), one.words[-1][1]) == word, value


@pytest.mark.parametrize("kind", sl.KINDS)
def test_figure_word_level_mark_and_colour_say_one_thing(kind):
    """Until 2027-01-02 the word went by the exact value and the figure by the rounded one: a growth of 0.096 was written +0.10 and
    called "About the same", and a slope of 7.6% was "8%, gentle slope" on a strip where sloping land begins at 8%."""
    one, dice = sl.MEASURES[kind], random.Random(kind)
    lows, cuts = [low for low, *_ in one.levels], one.shades.cuts
    near = [cut + step for cut in cuts for step in (-0.6 * 10.0 ** -one.digits, -0.4 * 10.0 ** -one.digits, 0.0, 0.4 * 10.0 ** -one.digits)]
    for value in [*near, *(dice.uniform(cuts[0] * 1.5 - 1, cuts[-1] * 1.5) for _ in range(500))]:
        figure = f"{value:.{one.digits}f}"
        legend = sl.shades_legend(kind, "A map", None, (), value, figure)
        level = max((i for i, low in enumerate(lows) if float(figure) >= low), default=0)
        word = max((i for i, (low, _) in enumerate(one.words) if float(figure) >= low), default=0)
        assert (legend["level"], legend["word"]) == (level, one.words[word][1]) and legend["word"] == sl.word_for(kind, value)
        colour = sum(float(figure) >= cut for cut in cuts)  # as the map's own "step" colours a hexagon
        at = legend["scale"]["mark"]["at"]
        assert colour <= at <= colour + 1 and sl.share_along(kind, value) == pytest.approx(at / len(one.shades.colours), abs=0.002)


@pytest.mark.parametrize("kind, value, name, ends", [
    (sl.GROWTH_KIND, 0.24, "Greener", [1 / 6, 2 / 6, 4 / 6, 1]), (sl.WATER_KIND, 0.28, "Some", [0.2, 0.6, 1]),
    (sl.WATER_KIND, 0.3, "Much", [0.2, 0.6, 1]), (sl.SLOPE_KIND, 18, "Steep", [0.2, 0.4, 0.8, 1])])
def test_the_key_names_the_level_the_land_is_at_and_its_part_of_the_strip_holds_the_mark(kind, value, name, ends):
    """Roger, 2026-12-24: "emphasize the stage or level ... to user eyes to pick up on it very quickly"."""
    legend = sl.shades_legend(kind, "A map", None, (), value, "it")
    assert [level["to"] for level in legend["levels"]] == pytest.approx(ends, abs=0.001)
    assert legend["levels"][legend["level"]]["name"] == name
    at = legend["scale"]["mark"]["at"] / legend["scale"]["high"]
    begins = [0, *ends][legend["level"]]
    assert begins <= at < ends[legend["level"]]
    # what is measured, in a line: not where to look (Roger, the same day)
    assert legend["use"] == f"{sl.MEASURES[kind].about}." and legend["use"].startswith("How ")


def test_a_reading_stands_on_its_drawing_where_it_stands_on_the_strip():
    assert [sl.share_along(sl.SOIL_KIND, v) for v in (-5, 0, 50, 87, 100, 130)] == [0.0, 0.0, 0.5, 0.87, 1.0, 1.0]
    assert sl.share_along(sl.PLANTS_KIND, 0.4) == 0.5 and sl.share_along(sl.PLANTS_KIND, 0.79) < 1
    for kind, one in sl.MEASURES.items():  # on its own colour, never on a neighbour's
        shades = one.shades
        for i, (cut, after) in enumerate(zip(shades.cuts, shades.cuts[1:])):
            assert int(sl.share_along(kind, (cut + after) / 2) * len(shades.colours)) == i + 1


def test_the_stamps_change_when_the_satellites_have_something_newer_or_the_drawing_changes():
    assert sl.plants_stamp(_plants()) == "hexagons-7:2026-10-23,2026-11-19"
    assert sl.plants_stamp(_plants(old_part=False)) == "hexagons-7:2026-11-19"
    assert sl.soil_stamp(_soil()) == "hexagons-7:2026-11-D1:first" and sl.soil_stamp(_soil(first=False)) == "hexagons-7:2026-11-D1:final"


def test_words_and_colours_change_only_together_with_the_name_of_the_drawing():
    """A layer that is on a map is used again while its stamp is the same: when the words became plain ones and DRAWING stayed,
    every map that had the layer would have kept "Cropland or moderate vegetation" (found in review, 2026-12-22)."""
    plants, soil = _plants(), _soil()
    drawn = [
        sl.plants_legend(plants), sl.plants_style("L", {}, PLANTS_BANDS), sl.soil_legend(soil), sl.soil_style("L", {}, SOIL_BANDS),
        *([sl.shades_legend(kind, "A map", None, (), 0.2, "0.2"), sl.shades_style("L", {}, PLANTS_BANDS, one.shades)]
          for kind, one in sl.MEASURES.items()),
        [ndvi_classes.ground_label(cls) for cls in ndvi_classes.NDVI_CLASSES],
        sorted({name for made in (sv.plants_hexagons(plants, BOX), sv.soil_hexagons(soil, BOX))
                for feature in made["geojson"]["features"] for name in feature["properties"]})]
    now = hashlib.sha256(json.dumps(drawn, sort_keys=True).encode()).hexdigest()[:12]
    assert (sl.DRAWING, now) == ("hexagons-7", "46bcdcdb810d"), "drawn another way: give DRAWING its next name, and write both here"


@pytest.fixture
def saving(monkeypatch):
    """What is already on the map, and every layer saved."""
    there: dict[str, tuple[str, str, str, Any]] = {}
    saved: list[dict[str, Any]] = []

    async def already(map_id, photo_layer_id):
        return there

    async def save(**kwargs):
        saved.append(kwargs)
        return SavedLayer(layer_id=f"Lnew{len(saved)}", style_id="S1", pmtiles_key="k.pmtiles", geoparquet_key=None,
                          bounds=list(BOX), feature_count=len(kwargs["feature_collection"]["features"]), geometry_type="polygon")

    monkeypatch.setattr(sl, "_already_on_map", already)
    monkeypatch.setattr(sl, "save_analysis_layer", save)
    return there, saved


WHERE = {"photo_layer_id": "Lphoto", "user_uuid": "U1", "map_id": "M1", "project_id": "P1"}


def _plans(view: sv.View) -> list[sl.Plan]:
    return [*([sl.plants_plan(view.plants, BOX, "Cyampirita")] if view.plants else []),
            *([sl.soil_plan(view.soil, BOX, "Cyampirita")] if view.soil else [])]


async def _put(view: sv.View) -> list[sl.OnMap]:
    return await sl.put_on_map(_plans(view), **WHERE)


@pytest.mark.anyio
async def test_each_map_is_saved_as_a_layer_that_knows_its_photo_and_its_data(saving):
    _, saved = saving
    layers = await _put(_view())
    assert [(layer.name, layer.kind, layer.reused) for layer in layers] == [
        ("Plants (NDVI) - Cyampirita", sl.PLANTS_KIND, False), ("Soil moisture - Cyampirita", sl.SOIL_KIND, False)]
    plants, soil = saved
    assert soil["metadata"] == {
        "source": "satellite_view", "analysis_kind": sl.SOIL_KIND, "source_layer_id": "Lphoto",
        "data_stamp": "hexagons-7:2026-11-D1:first", "h3_resolutions": [10],
        "zoom_resolution_map": [{"h3_resolution": 10, "minzoom": 0.0, "maxzoom": 24.0}], "square_m": 100, "period": "2026-11-D1"}
    assert plants["metadata"]["analysis_kind"] == sl.PLANTS_KIND
    assert plants["metadata"]["data_stamp"] == "hexagons-7:2026-10-23,2026-11-19" and plants["metadata"]["h3_resolutions"] == [12]
    assert plants["maxzoom"] == sl.PLANTS_MAXZOOM and soil["maxzoom"] == sl.SOIL_MAXZOOM
    assert {f["geometry"]["type"] for f in plants["feature_collection"]["features"]} == {"Polygon", "Point"}
    assert {f["geometry"]["type"] for f in soil["feature_collection"]["features"]} == {"Polygon", "Point"}
    assert plants["replaces"] == () and soil["replaces"] == ()
    assert plants["style_for"]("Lx")[0]["id"] == "satellite-plants-Lx-r12" and len(soil["style_for"]("Ly")) == 3


@pytest.mark.anyio
async def test_asked_again_with_nothing_newer_the_layers_already_there_are_used(saving):
    there, saved = saving
    there[sl.PLANTS_KIND] = ("Lold1", "Plants (NDVI) - Cyampirita", "hexagons-7:2026-10-23,2026-11-19", list(BOX))
    there[sl.SOIL_KIND] = ("Lold2", "Soil moisture - Cyampirita", "hexagons-7:2026-11-D1:first", list(BOX))
    layers = await _put(_view())
    assert saved == [] and [(layer.layer_id, layer.reused) for layer in layers] == [("Lold1", True), ("Lold2", True)]


@pytest.mark.anyio
async def test_a_newer_picture_or_one_drawn_the_old_way_gives_its_place_on_the_map(saving):
    there, saved = saving
    there[sl.PLANTS_KIND] = ("Lold1", "Plants (NDVI) - Cyampirita", "hexagons-7:2026-10-23", list(BOX))
    there[sl.SOIL_KIND] = ("Lold2", "Soil moisture - Cyampirita", "2026-11-D1:first", list(BOX))  # squares, before hexagons
    layers = await _put(_view())
    assert [layer["replaces"] for layer in saved] == [("Lold1",), ("Lold2",)]
    assert [(layer.kind, layer.reused) for layer in layers] == [(sl.PLANTS_KIND, False), (sl.SOIL_KIND, False)]


@pytest.mark.anyio
async def test_two_presses_at_one_moment_make_one_layer(saving, monkeypatch):
    """Each looked whether the map had it, found nothing, and made it: two of the same lay on the map, and one could not be put away
    (2027-01-02)."""
    there, saved = saving

    async def slowly(**kwargs):
        saved.append(kwargs)
        await asyncio.sleep(0.02)
        facts = kwargs["metadata"]
        there[facts["analysis_kind"]] = (f"Lnew{len(saved)}", kwargs["layer_name"], facts["data_stamp"], list(BOX))
        return SavedLayer(layer_id=f"Lnew{len(saved)}", style_id="S1", pmtiles_key="k", geoparquet_key=None, bounds=list(BOX), feature_count=1,
                          geometry_type="polygon")

    monkeypatch.setattr(sl, "save_analysis_layer", slowly)
    first, second = await asyncio.gather(_put(_view(soil=None)), _put(_view(soil=None)))
    assert len(saved) == 1 and [one.layer_id for one in first] == [one.layer_id for one in second] == ["Lnew1"]
    assert sorted([first[0].reused, second[0].reused]) == [False, True]


@pytest.mark.anyio
async def test_a_part_the_view_lacks_gets_no_layer_and_a_layer_that_cannot_be_saved_is_left_out(saving, monkeypatch):
    _, saved = saving
    layers = await _put(_view(soil=None))
    assert [layer.kind for layer in layers] == [sl.PLANTS_KIND]

    async def broken(**kwargs):
        raise RuntimeError("tippecanoe failed")

    monkeypatch.setattr(sl, "save_analysis_layer", broken)
    assert await _put(_view()) == []


@pytest.mark.anyio
async def test_the_night_draws_again_only_what_the_map_has_and_says_when_it_could_not(saving, monkeypatch):
    there, saved = saving
    there[sl.PLANTS_KIND] = ("Lold1", "Plants (NDVI) - Cyampirita", "hexagons-7:2026-10-23", list(BOX))
    layers = await sl.put_on_map(_plans(_view()), **WHERE, only_there=True)
    assert [layer.kind for layer in layers] == [sl.PLANTS_KIND]  # soil moisture was taken off the map, or never asked for
    assert [layer["replaces"] for layer in saved] == [("Lold1",)]

    async def broken(**kwargs):
        raise RuntimeError("tippecanoe failed")

    monkeypatch.setattr(sl, "save_analysis_layer", broken)
    with pytest.raises(RuntimeError):
        await sl.put_on_map(_plans(_view()), **WHERE, only_there=True)


@pytest.mark.parametrize("percent", [86.46, 86.53, 85.5, 72.449])
def test_the_soil_figure_is_the_same_whole_number_on_the_map_in_the_sentence_and_in_the_facts(percent):
    """86.53% stood as 87% on the map and as 86% on the question card: the facts kept a tenth, and the card rounded again."""
    soil = replace(_soil(), percent=np.full((1, 2), percent, dtype=np.float32))
    facts, whole = sv.soil_facts(soil, date(2026, 11, 23)), sl.soil_legend(soil)["value"]
    assert f"{facts['median']}%" == whole and f" is {whole}," in facts["parts"]["reading"]
    readings = {x["properties"].get("reading", whole) for x in sv.soil_hexagons(soil, BOX)["geojson"]["features"]}
    kept = {f"{x['properties']['moisture']}%" for x in sv.soil_hexagons(soil, BOX)["geojson"]["features"]}
    assert readings == kept == {whole}


def test_homes_picture_shows_the_one_map_of_the_land_that_opens_first():
    def land(layer_id, kind, photo):
        return layer_id, {"analysis_kind": kind, "source_layer_id": photo}

    farm = [land("Lsoil", sl.SOIL_KIND, "Lphoto"), land("Lplants", sl.PLANTS_KIND, "Lphoto"), land("Lslope", sl.SLOPE_KIND, "Lphoto")]
    cell, sector = land("Lcell", sl.PLANTS_KIND, "cell:Karongi:Ruganda:Kivumu"), land("Lsector", sl.SOIL_KIND, "sector:Karongi:Ruganda")
    other = ("Lrings", {"analysis_kind": "plant_count", "source_layer_id": "Lphoto"})
    photo = {"Lphoto"}
    assert sl.not_seen_first([("Lphoto", {}), other, *farm], photo) == {"Lsoil", "Lslope"}
    assert sl.not_seen_first([("Lphoto", {}), cell, *farm], photo) == {"Lsoil", "Lslope", "Lcell"}  # a farm's before a place's
    assert sl.not_seen_first([cell, sector]) == {"Lcell"} and sl.not_seen_first([sector, cell]) == {"Lsector"}  # the one that came last
    water = land("Lwater", sl.WATER_KIND, "Lother")
    assert sl.not_seen_first([*farm, water], {"Lphoto", "Lother"}) == {"Lsoil", "Lslope"}  # two farms stand side by side
    assert sl.not_seen_first([("Lphoto", {})], photo) == set()
    # as the page opens it: with the farm's drone photo alone, and with the place whose layer came last, not the one that was new last
    assert sl.not_seen_first([("Lphoto", {}), cell], photo) == {"Lcell"}
    again = land("Lcellsoil", sl.SOIL_KIND, "cell:Karongi:Ruganda:Kivumu")
    assert sl.not_seen_first([cell, sector, again]) == {"Lsector", "Lcellsoil"}
    # the maps of a farm whose photo was taken off: behind any other land, and alone they are all there is
    assert sl.not_seen_first([("Lphoto", {}), *farm, water], photo) == {"Lsoil", "Lslope", "Lwater"}
    assert sl.not_seen_first([cell, *farm]) == {"Lplants", "Lsoil", "Lslope"}
    assert sl.not_seen_first([*farm, water]) == {"Lsoil", "Lslope"}

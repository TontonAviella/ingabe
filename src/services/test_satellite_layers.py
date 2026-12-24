"""The satellite's maps of the land as layers of hexagons: their sizes by zoom, colours, legends and dates, and one
layer of each kind a photo."""

from __future__ import annotations

import hashlib
import json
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
    assert (legend["value"], legend["value_note"]) == ("0.55", "green plants") and legend["use"].endswith("look there first.")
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


def test_the_soil_layer_is_calm_blues_with_each_hexagons_figure_on_it():
    """One map of the land shows at a time since 2026-12-23, so soil moisture is filled; before, it was an outline over the plants."""
    legend = sl.soil_legend(_soil())
    assert legend["title"] == "Soil moisture, 1-10 Nov 2026 (FAO estimate from 100 m readings), first estimate"
    assert sl.soil_legend(_soil(first=False))["title"] == "Soil moisture, 1-10 Nov 2026 (FAO estimate from 100 m readings)"
    layers = sl.soil_style("L2", legend, SOIL_BANDS)
    assert [layer["type"] for layer in layers] == ["fill", "line", "symbol"] * 2
    fill, edge, reading = layers[:3]
    assert fill["paint"]["fill-color"] == ["step", ["coalesce", ["get", "moisture"], 0], "#e0d8c2", 45.0, "#b7c9cf", 55.0, "#86aebf",
                                           65.0, "#4f8aa6", 75.0, "#265f80"]
    assert fill["metadata"]["mundi:legend"] == legend
    assert edge["paint"]["line-opacity"] <= 0.1  # barely there: brighter, it drew the eye before the colours did
    assert reading["layout"]["text-field"] == ["get", "reading"] and reading["paint"]["text-color"] == "#ffffff"
    assert reading["filter"] == ["all", sl.h3_resolution_filter(9), ["has", "reading"]]  # the points, not the hexagons
    assert fill["filter"] == ["all", sl.h3_resolution_filter(9), ["!", ["has", "reading"]]]
    assert fill["maxzoom"] == 16.5 and layers[3]["minzoom"] == 16.5
    assert {layer["source"] for layer in layers} == {"L2"}


@pytest.mark.parametrize("shades", [sl.GROWTH_SHADES, sl.WATER_SHADES, sl.SLOPE_SHADES])
def test_every_colour_on_the_map_is_a_place_on_the_keys_strip(shades):
    legend = sl.shades_legend("Growth", "29 Nov to 22 Dec", shades, ["a note"])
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


def test_the_soil_legend_is_one_figure_and_where_it_sits_in_its_year_in_the_sentences_own_numbers():
    legend = sl.soil_legend(_soil())
    facts = sv.soil_facts(_soil(), TODAY)
    assert (legend["name"], legend["when"]) == ("Soil moisture", "1-10 Nov 2026")
    assert legend["value"] == f"{facts['median']:.0f}%" == "65%"
    assert legend["value_note"] == "62-68% across the photo"
    assert f"from {facts['low']:.0f}% to {facts['high']:.0f}% across the photo" in facts["parts"]["reading"]
    # the gauge: the photo's readings now, on the range the centre ran over in the year before
    assert legend["gauge"] == {"low": 40.0, "high": 75.0, "from": 62.0, "to": 68.3, "low_label": "40%", "high_label": "75%",
                               "caption": "over the year before", "says": "Close to its wettest of the past year."}
    assert "close to its wettest of the past year" in facts["parts"]["year"] and "from 40% to 75%" in facts["parts"]["range"]
    assert legend["notes"] == [{"label": "FAO's first estimate, 100 m squares"}]
    assert sl.soil_legend(_soil(first=False))["notes"] == [{"label": "FAO estimate, 100 m squares"}]
    # one line in the ink the map draws it in, for a key that only lists colours
    assert legend["items"] == [{"label": "65%, 62-68% across the photo", "color": sl.SOIL_LINE}]
    # the year before not known: the figure alone, no gauge
    unknown = sv.Soil(period="2026-11-D1", percent=np.array([[66.0, 66.2]], dtype=np.float32), west=30.4169922,
                      north=-1.6923828, step=0.0009765625, first_estimate=False, centre=None, year_low=None, year_high=None)
    plain = sl.soil_legend(unknown)
    assert "gauge" not in plain and (plain["value"], plain["value_note"]) == ("66%", "the same across the photo")
    json.dumps([legend, plain, sl.plants_legend(_plants())])  # saved in the layer's style: plain numbers only


def test_the_stamps_change_when_the_satellites_have_something_newer_or_the_drawing_changes():
    assert sl.plants_stamp(_plants()) == "hexagons-5:2026-10-23,2026-11-19"
    assert sl.plants_stamp(_plants(old_part=False)) == "hexagons-5:2026-11-19"
    assert sl.soil_stamp(_soil()) == "hexagons-5:2026-11-D1:first" and sl.soil_stamp(_soil(first=False)) == "hexagons-5:2026-11-D1:final"


def test_words_and_colours_change_only_together_with_the_name_of_the_drawing():
    """A layer that is on a map is used again while its stamp is the same: when the words became plain ones and DRAWING stayed,
    every map that had the layer would have kept "Cropland or moderate vegetation" (found in review, 2026-12-22)."""
    plants, soil = _plants(), _soil()
    drawn = [
        sl.plants_legend(plants), sl.plants_style("L", {}, PLANTS_BANDS), sl.soil_legend(soil), sl.soil_style("L", {}, SOIL_BANDS),
        *([sl.shades_legend("A map", None, shades), sl.shades_style("L", {}, PLANTS_BANDS, shades)]
          for shades in (sl.GROWTH_SHADES, sl.WATER_SHADES, sl.SLOPE_SHADES)),
        [ndvi_classes.ground_label(cls) for cls in ndvi_classes.NDVI_CLASSES],
        sorted({name for made in (sv.plants_hexagons(plants, BOX), sv.soil_hexagons(soil, BOX))
                for feature in made["geojson"]["features"] for name in feature["properties"]})]
    now = hashlib.sha256(json.dumps(drawn, sort_keys=True).encode()).hexdigest()[:12]
    assert (sl.DRAWING, now) == ("hexagons-5", "9db5f6175e69"), "drawn another way: give DRAWING its next name, and write both here"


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
        "data_stamp": "hexagons-5:2026-11-D1:first", "h3_resolutions": [10],
        "zoom_resolution_map": [{"h3_resolution": 10, "minzoom": 0.0, "maxzoom": 24.0}], "square_m": 100, "period": "2026-11-D1"}
    assert plants["metadata"]["analysis_kind"] == sl.PLANTS_KIND
    assert plants["metadata"]["data_stamp"] == "hexagons-5:2026-10-23,2026-11-19" and plants["metadata"]["h3_resolutions"] == [12]
    assert plants["maxzoom"] == sl.PLANTS_MAXZOOM and soil["maxzoom"] == sl.SOIL_MAXZOOM
    assert {f["geometry"]["type"] for f in plants["feature_collection"]["features"]} == {"Polygon", "Point"}
    assert {f["geometry"]["type"] for f in soil["feature_collection"]["features"]} == {"Polygon", "Point"}
    assert plants["replaces"] == () and soil["replaces"] == ()
    assert plants["style_for"]("Lx")[0]["id"] == "satellite-plants-Lx-r12" and len(soil["style_for"]("Ly")) == 3


@pytest.mark.anyio
async def test_asked_again_with_nothing_newer_the_layers_already_there_are_used(saving):
    there, saved = saving
    there[sl.PLANTS_KIND] = ("Lold1", "Plants (NDVI) - Cyampirita", "hexagons-5:2026-10-23,2026-11-19", list(BOX))
    there[sl.SOIL_KIND] = ("Lold2", "Soil moisture - Cyampirita", "hexagons-5:2026-11-D1:first", list(BOX))
    layers = await _put(_view())
    assert saved == [] and [(layer.layer_id, layer.reused) for layer in layers] == [("Lold1", True), ("Lold2", True)]


@pytest.mark.anyio
async def test_a_newer_picture_or_one_drawn_the_old_way_gives_its_place_on_the_map(saving):
    there, saved = saving
    there[sl.PLANTS_KIND] = ("Lold1", "Plants (NDVI) - Cyampirita", "hexagons-5:2026-10-23", list(BOX))
    there[sl.SOIL_KIND] = ("Lold2", "Soil moisture - Cyampirita", "2026-11-D1:first", list(BOX))  # squares, before hexagons
    layers = await _put(_view())
    assert [layer["replaces"] for layer in saved] == [("Lold1",), ("Lold2",)]
    assert [(layer.kind, layer.reused) for layer in layers] == [(sl.PLANTS_KIND, False), (sl.SOIL_KIND, False)]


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
    there[sl.PLANTS_KIND] = ("Lold1", "Plants (NDVI) - Cyampirita", "hexagons-5:2026-10-23", list(BOX))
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

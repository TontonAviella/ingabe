"""Drone question cards on a synthetic photo: a green field with one bare square of known size."""

from __future__ import annotations

import dataclasses
import types
import json
import re
import time

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from src.services import (
    photo_bands,
    background_jobs,
    card_memory,
    close_look,
    drone_cards,
    drone_first_look,
    drone_plots,
    drone_vision,
    isdasoil_service,
    place_readings,
    wapor_service,
)

PIXEL_M = 0.5
SIZE = 600  # 300 m x 300 m = 9 ha
BARE_PX = 120  # 60 m x 60 m = 0.36 ha


@pytest.fixture(autouse=True)
def nothing_read_of_the_place(monkeypatch, tmp_path):
    """What an answer reads of the soil and the water is kept on disk: each test starts without it."""
    monkeypatch.setattr(place_readings, "_KEEP_DIR", tmp_path / "readings")


@pytest.fixture
def photo(tmp_path):
    """A 9 ha RGB photo in UTM 35S (Rwanda), green except one bare 0.36 ha square in the north-west."""
    red = np.full((SIZE, SIZE), 80, dtype="uint8")
    green = np.full((SIZE, SIZE), 150, dtype="uint8")
    blue = np.full((SIZE, SIZE), 60, dtype="uint8")
    red[60:60 + BARE_PX, 60:60 + BARE_PX] = 150
    green[60:60 + BARE_PX, 60:60 + BARE_PX] = 110
    path = tmp_path / "field.tif"
    with rasterio.open(path, "w", driver="GTiff", width=SIZE, height=SIZE, count=3, dtype="uint8",
                       crs="EPSG:32735", transform=from_origin(830000, 9810000, PIXEL_M, PIXEL_M)) as ds:
        ds.write(np.stack([red, green, blue]))
    return path


def _analysis(path, band_count=3):
    with rasterio.open(path) as ds:
        red = ds.read(1, masked=True)
        green = ds.read(2, masked=True)
        look = drone_first_look.FirstLook(layer_name="Test field", place="Test cell", area_ha=9.0,
                                          resolution_cm=PIXEL_M * 100,
                                          green=drone_first_look.measure_greenness(red, green))
        bare = drone_cards.measure_bare_ground(ds)
        zones = drone_cards.photo_zones(ds, look)
        bounds = list(rasterio.warp.transform_bounds(ds.crs, "EPSG:4326", *ds.bounds))
    return drone_cards.PhotoAnalysis(layer_id="Ltest", look=look, band_count=band_count, bounds=bounds,
                                     bare=bare, zones=zones)


def test_bare_square_is_one_patch_of_its_true_size(photo):
    bare = drone_cards.measure_bare_ground(rasterio.open(photo))
    assert bare.patches == 1
    assert bare.area_ha == pytest.approx(0.36, rel=0.25)
    feature = bare.geojson["features"][0]
    assert feature["properties"]["rank"] == 1
    lon, lat = feature["geometry"]["coordinates"][0][0]
    assert 29 < lon < 31 and -3 < lat < -1  # drawn in WGS84 over Rwanda


def test_a_field_without_bare_ground_has_no_patches(tmp_path):
    path = tmp_path / "green.tif"
    with rasterio.open(path, "w", driver="GTiff", width=200, height=200, count=3, dtype="uint8",
                       crs="EPSG:32735", transform=from_origin(830000, 9810000, PIXEL_M, PIXEL_M)) as ds:
        ds.write(np.stack([np.full((200, 200), v, dtype="uint8") for v in (80, 150, 60)]))
    bare = drone_cards.measure_bare_ground(rasterio.open(path))
    assert bare.patches == 0 and bare.area_ha == 0


def test_zones_follow_the_first_look_order(photo):
    analysis = _analysis(photo)
    names = [f["properties"]["name"] for f in analysis.zones["features"]]
    assert names == [zone.name for zone in analysis.look.green.zones]
    assert names[0] == "north-west"


def test_deck_shows_every_service_and_ends_with_a_lesson(photo):
    deck = drone_cards.build_deck(_analysis(photo), drone_cards.Here(photos=1))
    assert [s["service"] for s in deck["services"]] == list(range(1, 12))
    assert all(s["cards"] for s in deck["services"])
    assert len(deck["for_you"]) == drone_cards.FOR_YOU_COUNT
    assert deck["for_you"][-1]["status"] == drone_cards.LEARN
    assert deck["photo"]["camera"] == "colour"


def test_ready_answers_come_first(photo):
    deck = drone_cards.build_deck(_analysis(photo), drone_cards.Here(photos=1))
    statuses = [card["status"] for card in deck["for_you"][:-1]]
    assert statuses[:2] == [drone_cards.READY, drone_cards.READY]


def test_bare_ground_is_outlined_and_never_called_lost_or_unplanted(photo):
    """One photo cannot tell a field just harvested from one never planted: the answer says so to everyone (until
    2026-12-22 only to an insurer)."""
    answer = drone_cards.answer_card("bare_ground", _analysis(photo), drone_cards.Here(photos=1))
    assert answer["why"].startswith("Bare now can mean just harvested, ready to plant, or not planted this season.")
    assert "One photo cannot tell which" in answer["why"]
    assert answer["overlay"]["kind"] == "bare" and len(answer["overlay"]["geojson"]["features"]) == 1


def test_a_weak_part_is_said_in_shares_anyone_can_picture(photo):
    """It read "The north-west of the photo look less green than the rest (north-west 32% low green, against 4% across the
    photo)", and to an agronomist also "Mean GRVI 0.286"."""
    answer = drone_cards.answer_card("weak_spots", _analysis(photo), drone_cards.Here(photos=1))
    assert re.fullmatch(r"The north-west of the photo looks less green than the rest: \d+% of the north-west is pale or bare, "
                        r"against \d+% of the whole photo\.", answer["what"]), answer["what"]
    assert answer["preview"] == "The north-west looks less green than the rest."
    assert answer["todo"] == "Walk to the north-west part first and look at the leaves and the soil."


def test_fertilizer_asks_for_a_special_camera_on_a_colour_photo(photo):
    analysis = _analysis(photo)
    assert drone_cards.answer_card("fertilizer", analysis, drone_cards.Here(photos=1))["status"] == drone_cards.NEEDS_CAMERA
    multispectral = _analysis(photo, band_count=5)
    assert drone_cards.answer_card("fertilizer", multispectral, drone_cards.Here(photos=1))["status"] == drone_cards.TO_BUILD


def test_growth_needs_a_second_flight_until_there_is_one(photo):
    analysis = _analysis(photo)
    assert drone_cards.answer_card("growth", analysis, drone_cards.Here(photos=1))["status"] == drone_cards.NEEDS_FLIGHT
    assert drone_cards.answer_card("growth", analysis, drone_cards.Here(photos=2))["status"] == drone_cards.TO_BUILD


def test_missing_water_data_is_said_not_shown_as_zero(photo, monkeypatch):
    monkeypatch.setattr(wapor_service, "query_et", lambda *a, **k: {"status": "error", "error": "no data"})
    answer = drone_cards.answer_card("water", _analysis(photo), drone_cards.Here(photos=1))
    assert answer["facts"] == []
    assert "no satellite reading" in answer["what"]


def test_soil_values_show_the_likely_range(photo, monkeypatch):
    # The service's output at Cyampirita (see test_isdasoil_service.py).
    monkeypatch.setattr(isdasoil_service, "query_soil_point", lambda *a, **k: {"status": "success", "properties": {
        "nitrogen_total": {"value": 1.44, "likely_range": [1.15, 1.76], "unit": "g/kg", "label": "Total Nitrogen"},
        "phosphorous_extractable": {"value": 10.59, "likely_range": [9.27, 12.08], "unit": "ppm",
                                    "label": "Extractable Phosphorus"},
        "potassium_extractable": {"value": 166.67, "likely_range": [137.66, 201.76], "unit": "ppm",
                                  "label": "Extractable Potassium"},
        "ph": {"value": 5.81, "uncertainty": 0.1, "likely_range": [5.71, 5.92], "unit": "", "label": "Soil pH"},
    }})
    answer = drone_cards.answer_card("soil", _analysis(photo), drone_cards.Here(photos=1))
    assert answer["how_sure"]["because"][1:] == [
        "Nitrogen: 1.44 g/kg (likely 1.15-1.76)", "Phosphorus: 10.6 ppm (likely 9.3-12.1)",
        "Potassium: 167 ppm (likely 138-202)", "Acidity (pH): 5.81 (likely 5.71-5.92)",
        "Whether that is enough depends on the crop and on the lab's own scale, so it is not judged here"]
    # no table of figures without a word on what they mean, and no question the answer does not answer
    assert answer["facts"] == [] and answer["how_sure"]["level"] == "low"
    assert answer["question"] == "Is the soil here acid?" and answer["what"].startswith("The soil here is probably not acid: pH about 5.8.")


def test_soil_value_without_a_range_is_shown_alone(photo, monkeypatch):
    monkeypatch.setattr(isdasoil_service, "query_soil_point", lambda *a, **k: {"status": "success", "properties": {
        "nitrogen_total": {"value": 1.44, "unit": "g/kg", "label": "Total Nitrogen"},
    }})
    answer = drone_cards.answer_card("soil", _analysis(photo), drone_cards.Here(photos=1))
    assert "Nitrogen: 1.44 g/kg" in answer["how_sure"]["because"]


def test_unknown_card(photo):
    with pytest.raises(KeyError):
        drone_cards.answer_card("nonsense", _analysis(photo), drone_cards.Here(photos=1))


MONEY = re.compile(r"\b(RWF|FRW|USD|dollars?|francs?|money|price|cost|costs|profit|revenue|savings?)\b|\$", re.I)


def test_no_card_talks_about_money(photo, monkeypatch):
    monkeypatch.setattr(isdasoil_service, "query_soil_point", lambda *a, **k: {"status": "error", "error": "offline"})
    monkeypatch.setattr(wapor_service, "query_et", lambda *a, **k: {"status": "error", "error": "offline"})
    analysis = _analysis(photo)
    deck = drone_cards.build_deck(analysis, drone_cards.Here(photos=1))
    answers = [drone_cards.answer_card(card["id"], analysis, drone_cards.Here(photos=1))
               for service in deck["services"] for card in service["cards"]]
    text = json.dumps([deck["for_you"], [{k: a[k] for k in ("what", "why", "todo", "terms")} for a in answers]])
    assert not MONEY.search(text)


def _plot_set(n=10):
    """n square plots in rows of 5 on the test photo; plot 3 is the least green."""
    features = []
    for i in range(n):
        lon, lat = 29.9658 + (i % 5) * 0.0005, -1.7168 - (i // 5) * 0.0005
        greenness = 0.02 if i == 2 else 0.1 + i * 0.01
        features.append({"type": "Feature",
                         "geometry": {"type": "Polygon", "coordinates": [[[lon, lat], [lon + 0.0004, lat],
                                                                          [lon + 0.0004, lat - 0.0004], [lon, lat - 0.0004],
                                                                          [lon, lat]]]},
                         "properties": {"number": i + 1, "area_ha": 0.79, "greenness": greenness,
                                        "bare_share": 0.4 if i == 2 else 0.0, "confidence": 0.5,
                                        "lon": lon + 0.0002, "lat": lat - 0.0002}})
    groups = drone_plots.plot_groups([(f["properties"]["greenness"], f["properties"]["bare_share"]) for f in features])
    for f, group in zip(features, groups):
        f["properties"]["group"] = group
    return drone_plots.PlotSet(geojson={"type": "FeatureCollection", "features": features},
                               found_at="2026-10-06T12:00:00+00:00", seconds=1.0, source="found", read_m_per_px=0.5)


def test_plot_cards_wait_while_the_plots_are_found(photo):
    job = background_jobs.Job(state="running", parts_done=2, parts=8, started=0.0)
    here = drone_cards.Here(photos=1, plot_job=job)
    answer = drone_cards.answer_card("plots_green", _analysis(photo), here)
    assert answer["status"] == drone_cards.WORKING
    assert answer["progress"] == {"done": 2, "parts": 8, "minutes_left": job.minutes_left}
    assert answer["downloads"] == []


def test_least_green_plots_are_named_and_drawn(photo):
    here = drone_cards.Here(photos=1, plots=_plot_set())
    answer = drone_cards.answer_card("plots_green", _analysis(photo), here)
    assert answer["status"] == drone_cards.READY
    assert answer["items"][0]["title"] == "Plot 3"
    assert answer["what"].startswith("Of the 10 plots with a crop") and "plots 3 and 1" in answer["what"]
    assert answer["overlay"]["kind"] == "plot_groups"
    assert {d["label"] for d in answer["downloads"]} == {"Excel table", "Shapefile", "GeoJSON"}


def test_the_answers_carry_no_setting(photo):
    """Roger, 22 Dec 2026, of "Written for" and "Plots from" under the answers: "our goal was to make information easy to be
    understood and read by everyone", and whether Ingabe or a person drew a plot does not matter. Nobody had changed either
    in 14 days, and the second one changed the answers for everyone on the map."""
    here = drone_cards.Here(photos=1, plots=_plot_set(), look=_look(), readings=_readings())
    deck = drone_cards.build_deck(_analysis(photo), here)
    assert not {"choices", "audience", "audience_label"} & set(deck) and deck["audiences"] == []
    for card in drone_cards._CARD_BY_ID:
        assert "choices" not in drone_cards.answer_card(card, _analysis(photo), here), card


# What a reader would have to look up, or could only say of a farm of their own. An exact name may stand in brackets after
# the plain one: "the greenness number (NDVI)".
SPECIALIST = re.compile(
    r"\b(GRVI|NDVI|NDRE|FAO|WaPOR|Sentinel\S*|iSDA\w*|scout\w*|canopy|vigou?r|vegetation|index|indices|reflectance|orthophoto|raster|"
    r"chlorophyll|p10|p90|low.green|pixels?|satellite figure|median|thermal|extractable|turned off|" + re.escape(drone_plots.FIELD_MODEL_NAME)
    + r")\b", re.I)
SOMEONES = re.compile(r"\b(your|my|our) (crops?|farm|land|records?|reports?|lab|harvests?|agronomist|camera|photos?|flights?|plants|soil)\b",
                      re.I)


def _read_first(answer):
    """What a person reads of an answer before they ask for more: the question, the figures, what to do and the first reason.
    The exact name of a measure is under "More about this answer", where the hard words are explained."""
    labels = [f["properties"].get("label", "") for f in ((answer["overlay"] or {}).get("geojson") or {}).get("features", [])]
    figures = [f"{fact['label']}: {fact['value']}" for fact in answer["facts"]]
    first = [*(answer[k] for k in ("question", "preview", "what", "why", "todo")), answer["how_sure"]["because"][0],
             *figures, *(i["detail"] for i in answer["items"]), *labels, answer["overlay"]["legend"] if answer["overlay"] else ""]
    return [re.sub(r"\([^()]*\)", "", said) for said in first]


def _readings():
    """The soil and the water of the place, as they were read at Murambi on 22 Dec 2026."""
    from datetime import date

    soil = {"nitrogen_total": {"value": 1.44, "likely_range": (1.15, 1.76), "unit": "g/kg", "label": "Total Nitrogen"},
            "phosphorous_extractable": {"value": 10.6, "likely_range": (9.3, 12.1), "unit": "ppm", "label": "Extractable Phosphorus"},
            "potassium_extractable": {"value": 167.0, "likely_range": (138.0, 202.0), "unit": "ppm", "label": "Extractable Potassium"},
            "ph": {"value": 5.28, "likely_range": (5.11, 5.45), "unit": None, "label": "Soil pH"}}
    return place_readings.Readings(soil, place_readings.Water(1.23, date(2026, 11, 6), date(2026, 12, 16)))


@pytest.mark.parametrize("bands, documents, moved", [(3, False, 0.24), (3, True, -0.24), (3, False, None), (5, False, 0.0)])
def test_every_answer_is_in_words_anyone_can_read_and_say(photo, bands, documents, moved):
    """Until 2026-12-22 the wording depended on a role. Four people in five never chose one and read the agronomist's: "Mean
    GRVI 0.061", "Scout the north-east first", "Which of my fields are still empty?" on somebody else's land. Roger: "our goal
    was to make information easy to be understood and read by everyone"."""
    plots, analysis = _with_own_field(_plot_set()), _analysis(photo, band_count=bands)
    records = _records() if documents else ()
    seen = _satellite_view_over(analysis, moved=moved, centre=42.0 if documents else 57.0)
    for survey in (None, _survey(plots, ["maize"] * 6 + ["unsure"] * 4), _survey(plots, ["unsure"] * 10)):
        here = drone_cards.Here(plots=plots, survey=survey, vision_looks=survey is not None, records=records,
                                linked=_linked(records, plots), look=_look(), satellite=seen, readings=_readings())
        for card in drone_cards._CARD_BY_ID:
            for said in _read_first(drone_cards.answer_card(card, analysis, here)):
                assert not SPECIALIST.search(said) and not SOMEONES.search(said), (card, said)
        for group in drone_cards.build_deck(analysis, here)["later"]:
            assert not SPECIALIST.search(group["why"]), group
    for card in drone_cards._CARDS:
        for question in (*card.questions, *card.with_records, *card.with_change):
            assert not SPECIALIST.search(question) and not SOMEONES.search(question), question


def test_each_hard_word_is_explained_once_and_plainly():
    """Each had up to four explanations, one for each kind of reader."""
    for word, term in drone_cards.TERMS.items():
        assert set(term) == {"word", "simple", "why"}, word
        assert not SOMEONES.search(term["simple"] + term["why"]), word
    # the exact name stands in the explanation, for whoever wants to look it up
    assert "GRVI" in drone_cards.TERMS["greenness"]["simple"] and "WaPOR" in drone_cards.TERMS["water_use"]["simple"]


def test_field_outlines_count_and_measure_the_plots(photo):
    here = drone_cards.Here(photos=1, plots=_plot_set())
    answer = drone_cards.answer_card("field_outlines", _analysis(photo), here)
    # how much of the photo the plots cover is said with them: "10 plots" alone reads as every plot there is
    assert answer["what"].startswith("10 plots: 7.9 ha of the 9.0 ha in this photo.")
    assert answer["preview"] == "10 plots: 7.9 ha of the 9.0 ha in this photo."
    assert [row["value"] for row in answer["plot_list"]["rows"]] == ["0.79 ha"] * 10
    assert answer["facts"] == []  # the largest and the smallest are the two ends of that list
    assert answer["overlay"]["kind"] == "plots"
    assert answer["overlay"]["geojson"]["features"][0]["properties"]["label"] == "Plot 1 · 0.79 ha"


def _with_own_field(plots, greenness=0.01):
    """The test plots after a person outlined Field 1 (the palest of all) inside Plot 4, moved Plot 2's line and took
    Plot 9 off."""
    put_right = {2: {"line": "yours"}, 4: {"gave_to": ["Field 1"]}}
    features = [{**f, "properties": {**f["properties"], **put_right.get(f["properties"]["number"], {})}}
                for f in plots.geojson["features"] if f["properties"]["number"] != 9]
    own = {"number": drone_plots.FIELDS_FROM + 1, "field": 1, "kept_id": "f1", "line": "yours", "area_ha": 0.2,
           "greenness": greenness, "bare_share": 0.0, "group": drone_plots.LEAST_GREEN, "lon": 29.966, "lat": -1.7175}
    features.append({"type": "Feature", "geometry": features[0]["geometry"], "properties": own})
    return dataclasses.replace(plots, geojson={"type": "FeatureCollection", "features": features}, version="v1", taken_off=(9,))


def test_a_field_a_person_outlined_is_in_the_answers_under_its_own_name(photo):
    """Until 22 Dec 2026 Roger's own field was in its own list alone, and its land in no answer or in two."""
    here = drone_cards.Here(photos=1, plots=_with_own_field(_plot_set()))
    outlines = drone_cards.answer_card("field_outlines", _analysis(photo), here)
    # who drew a line is not what a reader asks: it is said once, with how sure the lines are
    assert outlines["what"].startswith("10 plots: ") and "Ingabe" not in outlines["what"]
    assert outlines["how_sure"]["because"][-1].endswith("; the lines a person drew or moved are theirs")
    rows = {row["name"]: row for row in outlines["plot_list"]["rows"]}
    assert rows["Field 1"]["field_id"] == "f1" and rows["Field 1"]["facts"]["area_said"] == "0.20 ha"
    assert rows["Plot 2"]["line_moved"] is True and rows["Plot 1"]["line_moved"] is False and "Plot 9" not in rows
    # a size that is not what Ingabe measured says why
    assert [rows[name]["size_note"] for name in ("Plot 1", "Plot 2", "Plot 4", "Field 1")] == [
        None, "Line drawn by hand", "Without the land in Field 1", None]
    # what a person can put right goes with the plots, and what they took off can be put back
    assert outlines["put_right"]["href"] == "/api/layer/Ltest/plots/{number}"
    assert outlines["put_right"]["taken_off"] == [{"number": 9, "name": "Plot 9"}]
    green = drone_cards.answer_card("plots_green", _analysis(photo), here)
    # a list with a field in it says each in full: "plots 1 and 3" and "Field 1" are different land
    assert "Least green first: Field 1, plot 3 and plot 1." in green["what"]
    assert green["items"][0]["title"] == "Field 1"
    ask = green["ask_sage"][0]
    assert ask["label"] == "Why are Field 1, plot 3 and plot 1 paler?"
    assert str(drone_plots.FIELDS_FROM + 1) not in json.dumps([green["what"], green["todo"], green["ask_sage"], outlines["what"]])


def test_plots_are_put_right_with_the_plots(photo):
    here = drone_cards.Here(plots=_plot_set())
    assert drone_cards.answer_card("field_outlines", _analysis(photo), here)["put_right"]["taken_off"] == []
    assert drone_cards.answer_card("water", _analysis(photo), here)["put_right"] is None


def test_sage_is_asked_about_a_persons_field_by_its_own_number(photo):
    """Field 1 and Plot 1 are different land: the question says whose number it is, and never the one inside Ingabe."""
    own = _with_own_field(_plot_set()).geojson["features"][-1]["properties"]
    assert drone_cards._sage_finds(own) == "a field I outlined, number 1"
    assert drone_cards._sage_finds({"number": 7}) == "plot number 7"
    assert drone_cards._plots_said([{"number": 7}]) == "plot 7"
    assert drone_cards._plots_said([{"number": 7}, {"number": 2, "field_name": "Kwa Mama"}]) == "plots 7 and Kwa Mama"
    assert drone_cards._plots_said([own]) == "Field 1"


def test_one_plot_is_one_plot_and_one_field_is_one_field():
    assert drone_cards._count(1, "plot") == "1 plot" and drone_cards._count(2, "plot") == "2 plots"
    assert drone_cards._count(1, "field") == "1 field" and drone_cards._count(0, "field") == "0 fields"


def test_no_plot_card_talks_about_money(photo):
    here = drone_cards.Here(photos=1, plots=_plot_set())
    analysis = _analysis(photo)
    answers = [drone_cards.answer_card(card_id, analysis, here) for card_id in ("plots_green", "field_outlines")]
    text = json.dumps([{k: a[k] for k in ("what", "why", "todo", "items", "facts")} for a in answers])
    assert not MONEY.search(text)


def _survey(plots, crops, overrides=None):
    """A vision survey of the test plots: crops[i] for plot i + 1, every plot young unless overridden."""
    looks = {}
    for i, crop in enumerate(crops):
        n = i + 1
        answer = {"main_crop": crop, "other_crops": [], "stage": "young", "crop_cover_percent": 40, "weeds": "few",
                  "problems": [], "note": f"Plot {n} note.", "confidence": "medium"} | (overrides or {}).get(n, {})
        looks[n] = drone_vision._look(n, answer)
    return drone_vision.Survey(looks=looks, plots=len(crops), model="openai/gpt-6-luna",
                               done_at="2026-10-06T17:00:00+00:00", cost_usd=0.002)


def test_vision_cards_wait_for_the_plots_and_the_looks(photo):
    job = background_jobs.Job(state="running", parts_done=3, parts=10, started=0.0)
    here = drone_cards.Here(plots=_plot_set(), survey_job=job)
    answer = drone_cards.answer_card("crop_types", _analysis(photo), here)
    assert answer["status"] == drone_cards.WORKING and answer["progress"]["done"] == 3
    assert "3 of 10 done" in answer["what"]


def test_crop_types_name_the_crops_and_count_what_is_not_sure(photo):
    plots = _plot_set()
    crops = ["maize"] * 5 + ["beans"] * 3 + ["unsure"] * 2
    here = drone_cards.Here(plots=plots, survey=_survey(plots, crops, {1: {"other_crops": ["beans"]}}))
    answer = drone_cards.answer_card("crop_types", _analysis(photo), here)
    assert answer["status"] == drone_cards.READY
    assert answer["what"].startswith("The crop is named in 8 of 10 plots: maize in 5 plots")
    assert "2 plots are 'not sure' rather than a guess" in answer["what"] and "1 plot looks intercropped" in answer["what"]
    assert [i["key"] for i in answer["overlay"]["legend_items"]] == ["maize", "beans", "unsure"]
    assert answer["how_sure"]["level"] == "low"


def test_plots_behind_their_crop_are_found(photo):
    plots = _plot_set()
    crops = ["maize"] * 6 + ["beans"] * 2 + ["unsure"] * 2
    overrides = {n: {"stage": "growing"} for n in range(1, 7)} | {4: {"stage": "just_planted"}}
    here = drone_cards.Here(plots=plots, survey=_survey(plots, crops, overrides))
    answer = drone_cards.answer_card("plot_stage", _analysis(photo), here)
    assert answer["what"].startswith("Of 6 plots compared within their crop, 1 look younger")
    assert answer["items"][0]["title"] == "Plot 4"
    flags = {f["properties"]["number"]: f["properties"]["flag"] for f in answer["overlay"]["geojson"]["features"]}
    assert flags[4] is True and flags[1] is False


def test_weedy_plots_are_listed_largest_first(photo):
    plots = _plot_set()
    here = drone_cards.Here(plots=plots, survey=_survey(plots, ["maize"] * 10, {2: {"weeds": "many"}, 7: {"weeds": "many"}}))
    answer = drone_cards.answer_card("weeds", _analysis(photo), here)
    assert answer["what"].startswith("2 of 10 plots with a crop look weedy")
    assert {i["title"] for i in answer["items"]} == {"Plot 2", "Plot 7"}


def test_problems_seen_from_the_air_are_ranked(photo):
    plots = _plot_set()
    overrides = {3: {"problems": ["gaps", "yellowing"]}, 5: {"problems": ["standing_water"]}}
    here = drone_cards.Here(plots=plots, survey=_survey(plots, ["maize"] * 10, overrides))
    answer = drone_cards.answer_card("plot_problems", _analysis(photo), here)
    assert "possible problems in 2 of 10 plots" in answer["what"]
    assert answer["items"][0]["title"] == "Plot 3"


def test_no_vision_card_talks_about_money(photo):
    plots = _plot_set()
    here = drone_cards.Here(plots=plots, survey=_survey(plots, ["maize"] * 10, {2: {"weeds": "many", "problems": ["gaps"]}}))
    answers = [drone_cards.answer_card(c, _analysis(photo), here)
               for c in ("crop_types", "plot_problems", "plot_stage", "weeds")]
    text = json.dumps([{k: a[k] for k in ("what", "why", "todo", "items", "facts")} for a in answers])
    assert not MONEY.search(text)


def test_weeding_leaves_out_fallow_plots(photo):
    plots = _plot_set()
    crops = ["maize"] * 8 + ["fallow_or_bare"] * 2
    overrides = {9: {"weeds": "many"}, 10: {"weeds": "many"}, 1: {"weeds": "many"}}
    here = drone_cards.Here(plots=plots, survey=_survey(plots, crops, overrides))
    answer = drone_cards.answer_card("weeds", _analysis(photo), here)
    assert answer["what"].startswith("1 of 8 plots with a crop look weedy")
    assert [i["title"] for i in answer["items"]] == ["Plot 1"]


def test_a_seed_changes_the_wording_and_the_mix_but_seed_0_is_fixed(photo):
    plots = _plot_set()
    analysis = _analysis(photo)
    fixed = drone_cards.build_deck(analysis, drone_cards.Here(plots=plots))
    assert fixed == drone_cards.build_deck(analysis, drone_cards.Here(plots=plots))
    decks = [drone_cards.build_deck(analysis, drone_cards.Here(plots=plots, seed=s)) for s in range(1, 30)]
    questions = {card["question"] for deck in decks for card in deck["for_you"]}
    mixes = {tuple(card["id"] for card in deck["for_you"]) for deck in decks}
    assert len(questions) > len(fixed["for_you"]) and len(mixes) > 1
    assert all(deck["for_you"][-1]["status"] == drone_cards.LEARN for deck in decks)
    # the answer uses the same words as the card the reader tapped
    card = decks[0]["for_you"][0]
    answer = drone_cards.answer_card(card["id"], analysis, drone_cards.Here(plots=plots, seed=1))
    assert answer["question"] == card["question"]


def test_answers_suggest_questions_for_sage_with_the_photo_named(photo):
    plots = _plot_set()
    here = drone_cards.Here(plots=plots, survey=_survey(plots, ["maize"] * 10, {3: {"problems": ["gaps"]}}))
    answer = drone_cards.answer_card("plot_problems", _analysis(photo), here)
    labels = [a["label"] for a in answer["ask_sage"]]
    assert labels[0] == "What could cause this in Plot 3?" and "maize" in labels[1]
    assert all(a["prompt"].startswith('On my drone photo "Test field" (Test cell)') for a in answer["ask_sage"])
    deck = drone_cards.build_deck(_analysis(photo), here)
    assert 1 <= len(deck["ask_sage"]) <= drone_cards.ASKS_PER_DECK


def test_flagged_plots_are_badged_and_the_rest_dimmed(photo):
    plots = _plot_set()
    here = drone_cards.Here(plots=plots, survey=_survey(plots, ["maize"] * 10, {2: {"weeds": "many"}}))
    overlay = drone_cards.answer_card("weeds", _analysis(photo), here)["overlay"]
    badges = {f["properties"]["number"]: f["properties"].get("badge") for f in overlay["geojson"]["features"]}
    assert badges[2] == "Weeds" and badges[1] is None
    dimmed = overlay["spotlight"]["features"][0]["geometry"]
    assert dimmed["type"] == "Polygon" and len(dimmed["coordinates"]) == 2  # the photo with one hole


def test_problem_answers_show_bare_spots_inside_plots_with_gaps(photo):
    plots = _plot_set()
    here = drone_cards.Here(plots=plots, survey=_survey(plots, ["maize"] * 10, {3: {"problems": ["gaps"]}, 5: {"problems": ["yellowing"]}}))
    assert [f["properties"]["number"] for f in drone_cards.plots_to_measure_spots("plot_problems", here)] == [3]
    assert drone_cards.plots_to_measure_spots("weeds", here) == []
    spots = {"type": "FeatureCollection", "measured_plots": [3],
             "features": [{"type": "Feature", "properties": {"number": 3, "area_m2": 900.0},
                           "geometry": plots.geojson["features"][2]["geometry"]}]}
    answer = drone_cards.answer_card("plot_problems", _analysis(photo), _replace(here, spots))
    assert answer["overlay"]["spots"]["features"] == spots["features"] and "1 spot of 1 m² or more" in answer["what"]
    assert "open soil covers 10% or more of 1 of them" in answer["what"]


def test_gaps_count_only_where_measured_open_soil_confirms_them(photo):
    """Seeing the photo at full detail, the model called the soil between young plants 'gaps'."""
    plots = _plot_set()
    gaps = {3: {"problems": ["gaps"]}, 4: {"problems": ["gaps"]}, 5: {"problems": ["yellowing"]}}
    here = drone_cards.Here(plots=plots, survey=_survey(plots, ["maize"] * 10, gaps))
    spots = {"type": "FeatureCollection", "measured_plots": [3, 4], "features": [
        {"type": "Feature", "properties": {"number": 3, "area_m2": 900.0}, "geometry": plots.geojson["features"][2]["geometry"]},
        {"type": "Feature", "properties": {"number": 4, "area_m2": 20.0}, "geometry": plots.geojson["features"][3]["geometry"]}]}
    answer = drone_cards.answer_card("plot_problems", _analysis(photo), _replace(here, spots))
    assert [i["title"] for i in answer["items"]] == ["Plot 3", "Plot 5"]  # plot 4: 20 m² of 7,900 is not a gap
    assert "flagged gaps in 2 plots; measured open soil covers 10% or more of 1 of them" in answer["what"]
    assert [f["properties"]["number"] for f in answer["overlay"]["spots"]["features"]] == [3]


def test_while_open_soil_is_measured_the_problems_answer_says_so(photo):
    plots = _plot_set()
    here = drone_cards.Here(plots=plots, survey=_survey(plots, ["maize"] * 10, {3: {"problems": ["gaps"]}}),
                            spots_job=background_jobs.Job(state="running", parts_done=40, parts=222, started=0.0))
    answer = drone_cards.answer_card("plot_problems", _analysis(photo), here)
    assert answer["progress"]["done"] == 40 and "being measured to confirm them" in answer["what"]


def _replace(here, spots):
    return dataclasses.replace(here, spots=spots)


def _records():
    from src.services import farm_records

    soil = farm_records.FarmDocument(
        id="s", filename="report.pdf", file_key="k", kind=farm_records.SOIL_REPORT, title="Soil report",
        source="Example Soil Laboratory; Client: Test cooperative", date="26/09/2026", added_at="2026-10-07T00:00:00+00:00",
        soil_samples=[farm_records.SoilSample("S1", "Plot 3", "0-20 cm", 4.9, 0.95, 0.08, 4.1, "Bray II", 0.12, "Sandy loam"),
                      farm_records.SoilSample("S2", "Plot 5", "0-20 cm", 6.1, 1.9, 0.16, 17.5, "Bray II", 0.42, "Clay loam")])
    harvest = farm_records.FarmDocument(
        id="h", filename="register.jpg", file_key="k2", kind=farm_records.HARVEST_RECORDS, title="Harvest register",
        source=None, date=None, added_at="2026-10-07T00:00:00+00:00",
        harvests=[farm_records.Harvest("3", "Test farmer 3", "maize", "2026A", None, 190, 0.10),
                  farm_records.Harvest("5", "Test farmer 5", "maize", "2026A", None, 640, 0.15)])
    return (soil, harvest)


def _linked(records, plots, links=None):
    from src.services import record_links

    return tuple(record_links.resolve(records, links or {}, plots.geojson["features"]))


def _spot_in(plots, number):
    """A point in the middle of a plot, as a document or a person's link would give it."""
    props = next(p for p in plots.plots() if p["number"] == number)
    return props["lon"], props["lat"]


def test_the_soil_card_answers_from_the_lab_report(photo):
    import dataclasses as dc

    plots, (soil, harvest) = _plot_set(), _records()
    # the lab calls its acidic sample "Plot 3", but printed where it was taken: in the middle of the photo's plot 5
    lon, lat = _spot_in(plots, 5)
    soil = dc.replace(soil, soil_samples=[dc.replace(soil.soil_samples[0], coordinates=f"{lat:.5f}, {lon:.5f}"),
                                          soil.soil_samples[1]])
    here = drone_cards.Here(plots=plots, records=(soil, harvest), linked=_linked((soil, harvest), plots))
    answer = drone_cards.answer_card("soil", _analysis(photo), here)
    assert answer["status"] == drone_cards.READY
    assert answer["what"].startswith("The lab report (Example Soil Laboratory, 26/09/2026) has 2 samples.")
    # it goes on the land it was taken from, not on the plot whose number matches
    assert 'lime "Plot 3" in the lab report (Plot 5 on the photo)' in answer["todo"]
    assert [i["title"] for i in answer["items"]] == ["Plot 5"]
    assert answer["ask_sage"][0]["label"] == "How much lime for pH 4.9 in Plot 5?"
    assert answer["facts"][0]["label"] == "S1 · Plot 3 · Plot 5"
    assert answer["facts"][1]["label"] == "S2 · Plot 5 · not linked to a field yet"
    assert "1 of the 2 samples is not linked to a field yet" in answer["what"]
    assert answer["facts"][0]["value"] == "pH 4.9 · N 0.08 % · P 4.1 mg/kg · K 0.12 cmol/kg"
    assert "1 low phosphorus" in answer["what"] and "low p," not in answer["what"]
    assert answer["how_sure"]["level"] == "medium"  # numbers copied by a model from a document


def test_one_of_a_thing_is_said_as_one(photo):
    """The photo has one bare square: "in 1 patches"."""
    analysis, (soil, harvest) = _analysis(photo), _records()
    records = (dataclasses.replace(soil, soil_samples=soil.soil_samples[:1]),
               dataclasses.replace(harvest, harvests=[dataclasses.replace(harvest.harvests[0], harvest_kg=None)]))
    here = drone_cards.Here(records=records)
    cards = _listed(drone_cards.build_deck(analysis, here))
    assert cards["bare_ground"]["preview"].endswith("is bare ground, in 1 patch.")
    assert "right now, in 1 patch, outlined on the photo." in drone_cards.answer_card("bare_ground", analysis, here)["what"]
    assert cards["soil"]["preview"] == "The lab report: 1 of 1 sample needs attention."
    assert "has 1 sample." in drone_cards.answer_card("soil", analysis, here)["what"]
    assert cards["history"]["preview"] == "1 harvest recorded for 2026A."


def test_the_history_card_answers_from_harvests_and_links_the_soil(photo):
    plots, records = _plot_set(), _records()
    # nothing linked: the harvest book's "3" and the lab's "Plot 3" are not joined to each other or to plot 3
    answer = drone_cards.answer_card("history", _analysis(photo), drone_cards.Here(
        plots=plots, records=records, linked=_linked(records, plots)))
    assert answer["status"] == drone_cards.READY
    assert 'Best: "5" in the harvest record (4.3 t/ha); lowest: "3" in the harvest record (1.9 t/ha)' in answer["what"]
    assert "also tested" not in answer["what"] and answer["items"] == []
    # Sage is not handed the record's "3" as if it were the photo's plot 3
    assert answer["ask_sage"][0]["label"] == 'Why did "3" in the harvest record harvest only 1.9 t/ha?'
    assert "not linked to a field on this photo" in answer["ask_sage"][0]["prompt"]
    assert "2 of the 2 harvests are not linked to a field yet" in answer["what"]
    # a person linked the low harvest and the acidic sample to the same land (the photo's plot 7)
    land = next(f["geometry"] for f in plots.geojson["features"] if f["properties"]["number"] == 7)
    links = {key: {"row": key, "outline": land, "linked": True} for key in ("h:harvest:0", "s:soil:0")}
    answer = drone_cards.answer_card("history", _analysis(photo), drone_cards.Here(
        plots=plots, records=records, linked=_linked(records, plots, links)))
    assert "Plot 7 also tested acidic, low phosphorus" in answer["what"]
    assert 'lowest: "3" in the harvest record (Plot 7 on the photo)' in answer["what"]
    assert [i["title"] for i in answer["items"]] == ["Plot 7"]
    assert answer["ask_sage"][0]["label"] == "Why did Plot 7 harvest only 1.9 t/ha?"
    assert any("0.10 ha" in line and "0.79 ha" in line for line in answer["how_sure"]["because"])  # sizes disagree
    assert answer["how_sure"]["level"] == "medium"
    assert answer["upload"]["href"] == "/api/layer/Ltest/records"


def test_without_records_the_soil_and_history_cards_offer_to_read_a_document(photo, monkeypatch):
    monkeypatch.setattr(isdasoil_service, "query_soil_point", lambda *a, **k: {"status": "error", "error": "offline"})
    for card in ("soil", "history"):
        answer = drone_cards.answer_card(card, _analysis(photo), drone_cards.Here())
        assert answer["upload"]["accept"].startswith(".pdf") and answer["upload"]["takes"] == "PDF, photo or spreadsheet"


def test_soil_and_history_only_promise_a_test_or_harvests_once_documents_are_added(photo):
    analysis = _analysis(photo)
    for seed in range(1, 9):
        bare = drone_cards.build_deck(analysis, drone_cards.Here(seed=seed))
        with_docs = drone_cards.build_deck(analysis, drone_cards.Here(seed=seed, records=_records()))
        wordings = {c["id"]: c["question"] for s in bare["services"] for c in s["cards"]}
        doc_wordings = {c["id"]: c["question"] for s in with_docs["services"] for c in s["cards"]}
        assert wordings["soil"] not in ("What does the soil test say?", "What does the lab report show?")
        assert "harvest" not in wordings["history"]
        assert doc_wordings["soil"] in ("What does the soil test say?", "What does the lab report show?")
        assert "harvest" in doc_wordings["history"]


def test_disputed_plots_are_offered_for_a_field_check_first(photo):
    plots = _plot_set()
    survey = _survey(plots, ["maize"] * 6 + ["beans"] * 2 + ["unsure"] * 2)
    disputed = dataclasses.replace(survey.looks[9], candidates=("cassava", "maize"))
    survey = dataclasses.replace(survey, looks={**survey.looks, 9: disputed})
    answer = drone_cards.answer_card("crop_types", _analysis(photo), drone_cards.Here(plots=plots, survey=survey))
    check = answer["field_check"]
    assert check["plots"][0]["number"] == 9 and check["plots"][0]["detail"].startswith("Cassava or maize?")
    assert {p["number"] for p in check["plots"][1:]} >= {1, 7}  # the largest plot of each named crop
    assert check["href"].endswith("/plots/{number}/check")
    assert "Not yet checked against what is really in the plots" in answer["how_sure"]["because"]


def test_field_checks_replace_the_model_and_say_how_often_it_was_right(photo):
    from src.services import field_checks

    plots = _plot_set()
    survey = _survey(plots, ["maize"] * 10)
    checks = {n: field_checks.Check(number=n, crop="maize" if n <= 9 else "cassava", at="2026-10-07") for n in range(1, 11)}
    here = drone_cards.Here(plots=plots, survey=field_checks.apply(survey, checks), checked=frozenset(checks),
                            record=field_checks.model_record(survey, checks))
    answer = drone_cards.answer_card("crop_types", _analysis(photo), here)
    assert "Checked on the ground: the model was right in 9 of 10 plots" in answer["how_sure"]["because"]
    assert answer["how_sure"]["level"] == "medium"  # 10 checks, 90% right
    badges = {f["properties"]["number"]: f["properties"].get("badge") for f in answer["overlay"]["geojson"]["features"]}
    assert badges[10] == "✓ Cassava" and badges[1] == "✓ Maize"
    assert answer["field_check"] is None  # every plot checked


def test_crop_names_from_checked_plots_say_so():
    """A crop named from the checked plots (crop_fingerprints) is explained that way, not as the vision looks."""
    look = drone_vision.PlotLook(number=1, main_crop="maize", other_crops=[], stage="young", crop_cover_percent=50,
                                 weeds="none", problems=[], note="", confidence="low", source="fingerprints")
    survey = drone_vision.Survey(looks={1: look, 2: dataclasses.replace(look, number=2, main_crop="unsure",
                                                                         candidates=("cassava",))},
                                 plots=2, model="claude-haiku-5-5", done_at="t", cost_usd=0.0)
    sure = drone_cards._vision_how_sure(survey, 1, [], drone_cards.Here(photos=1), crops=True)
    assert "compared with the plots people named" in sure["because"][0]
    assert "too few plots of their crop" in sure["because"][1]
    pictures = drone_cards.Here(photos=1, picture_record=drone_cards.field_checks.Record(right=22, named=26, unsure=8))
    because = drone_cards._vision_how_sure(survey, 1, [], pictures, crops=True)["because"]
    assert any("22 of 26" in b and "not a check in the field" in b for b in because)
    vision = dataclasses.replace(survey, looks={1: dataclasses.replace(look, source="vision")})
    assert "Two separate looks" in drone_cards._vision_how_sure(vision, 0, [], drone_cards.Here(photos=1),
                                                                crops=True)["because"][0]


def test_a_reader_is_not_told_which_model_looked(photo, monkeypatch):
    """The cards named the model behind each look. Ingabe has one helper, Sage (Roger, 2026-12-22)."""
    monkeypatch.setenv("DRONE_VISION_MODEL", "claude-haiku-5-5")
    plots = _plot_set()
    survey = _survey(plots, ["maize"] * 10)
    answer = drone_cards.answer_card("crop_types", _analysis(photo), drone_cards.Here(plots=plots, survey=survey))
    assert any(term["id"] == "vision_model" for term in answer["terms"])
    assert not re.search(r"claude|anthropic|gpt|luna|MODEL_NAME", json.dumps(answer), re.IGNORECASE)


# --- With the vision survey switched off (DRONE_VISION_SURVEY=0) -------------------------------------------------

LOOK_ONLY = ("plot_problems", "plot_stage", "weeds")


def _no_looks(plots, crops=None, checks=None, *, fingerprinted=None, job=None):
    """The looks with the survey off: crops named by fingerprint calls (crops[i] for plot i + 1; "unsure" for none;
    every plot then has a fingerprint) and then by ground checks, as photo_context.plot_looks makes them. Without
    calls, `fingerprinted` (plots with a kept fingerprint; None: none kept) and `job` (the fingerprint job) say
    where the fingerprints stand."""
    from src.services import crop_fingerprints, field_checks

    survey = drone_vision.no_looks(plots)
    if crops:
        calls = {i + 1: crop_fingerprints.CropCall(number=i + 1, crop=c, share=1.0 if c != "unsure" else 0.5,
                                                   candidates=() if c != "unsure" else ("cassava", "maize"),
                                                   neighbours=())
                 for i, c in enumerate(crops)}
        survey = crop_fingerprints.apply(survey, calls)
        fingerprinted = len(crops)
    checks = {n: field_checks.Check(number=n, crop=c, at="2026-10-11") for n, c in (checks or {}).items()}
    return drone_cards.Here(plots=plots, survey=field_checks.apply(survey, checks), vision_looks=False,
                            checked=frozenset(checks),
                            record=field_checks.model_record(survey, checks) if checks else None,
                            fingerprinted=fingerprinted, fingerprint_job=job)


def test_with_the_looks_off_crop_types_are_named_from_the_fingerprints(photo):
    plots = _plot_set()
    here = _no_looks(plots, ["maize"] * 5 + ["beans"] * 3 + ["unsure"] * 2)
    answer = drone_cards.answer_card("crop_types", _analysis(photo), here)
    assert answer["status"] == drone_cards.READY  # not "Partly ready" forever
    assert answer["what"].startswith("The crop is named in 8 of 10 plots: maize in 5 plots")
    assert "compared with the plots people named" in answer["how_sure"]["because"][0]
    assert [t["id"] for t in answer["terms"]] == []  # no vision model looked
    labels = [f["properties"]["label"] for f in answer["overlay"]["geojson"]["features"]]
    assert labels[0] == "Plot 1 · Maize · 0.79 ha"  # no stage: none was seen
    assert drone_cards.build_deck(_analysis(photo), here)["for_you"]


@pytest.mark.parametrize("plots_found", [True, False])
def test_with_the_looks_off_stage_weeds_and_problems_say_they_cannot_tell(photo, plots_found):
    plots = _plot_set()
    job = background_jobs.Job(state="running", parts_done=2, parts=8, started=0.0)
    here = _no_looks(plots, ["maize"] * 10) if plots_found else drone_cards.Here(plot_job=job, vision_looks=False)
    deck = drone_cards.build_deck(_analysis(photo), here)
    cards = {c["id"]: c for s in deck["services"] for c in s["cards"]}
    for card_id in LOOK_ONLY:
        assert cards[card_id]["status"] == drone_cards.CANT_TELL and cards[card_id]["status_label"] == "Can't tell yet"
        assert cards[card_id]["preview"] == "Can't tell yet from this photo."
        answer = drone_cards.answer_card(card_id, _analysis(photo), here)
        assert answer["status"] == drone_cards.CANT_TELL
        assert answer["what"].startswith("Can't tell yet from this photo: ")
        assert "Ingabe has no tested way to " in answer["what"] and "has not looked" not in answer["what"]
        # nor is the reader sent to an answer that cannot tell either: on Murambi both were held back by the warm light
        assert "question" not in answer["todo"]
        assert answer["how_sure"]["level"] == "low" and answer["items"] == [] and answer["progress"] is None
    if not plots_found:  # the crop card waits for the plots without promising a look
        crop = drone_cards.answer_card("crop_types", _analysis(photo), here)
        assert crop["status"] == drone_cards.WORKING and "looked at" not in crop["what"]
        assert crop["terms"] == []


@pytest.mark.parametrize("taken_off, why, todo", [
    ((1, 2), "Every plot was taken off this photo.", "In Fields you can put one back, or outline a field."),
    ((), "Ingabe found no plot on this photo.", "In Fields you can outline one.")])
def test_with_no_plot_left_every_question_about_plots_says_so_and_none_says_anything_else(photo, taken_off, why, todo):
    """A person may take every plot off (2026-12-22). Three answers then spoke of the plots all the same: "0 plots Ingabe
    found", "Say what grows in the plots listed below", "every plot on this photo is larger"."""
    analysis = _analysis(photo)
    analysis = dataclasses.replace(analysis, look=dataclasses.replace(analysis.look, resolution_cm=0.3))  # sharp: counted
    plots = dataclasses.replace(_plot_set(0), taken_off=taken_off)
    here = dataclasses.replace(_no_looks(plots, []), photos=1)
    deck = drone_cards.build_deck(analysis, here)
    cards = {c["id"]: c for s in deck["services"] for c in s["cards"]}
    later = {group["why"]: set(group["cards"]) for group in deck["later"]}
    waiting = {"field_outlines", "plots_green", "crop_types", "plant_count"}
    assert later[f"{why} {todo}"] == waiting  # said once, for all of them
    for card_id in waiting:
        assert cards[card_id]["status"] == drone_cards.CANT_TELL and cards[card_id]["preview"] == why
        answer = drone_cards.answer_card(card_id, analysis, here)
        assert (answer["what"], answer["todo"]) == (why, todo) and answer["how_sure"]["level"] == "low"
        assert answer["facts"] == answer["items"] == answer["downloads"] == [] and answer["field_check"] is None
    # in Fields the plots taken off are still there to put back
    right = drone_cards.answer_card("field_outlines", analysis, here)["put_right"]
    assert [plot["number"] for plot in right["taken_off"]] == list(taken_off)
    for card_id in LOOK_ONLY:  # held back by something else, which no plot would change
        assert "no tested way" in drone_cards.answer_card(card_id, analysis, here)["what"]
    assert drone_cards.answer_card("bare_ground", analysis, here)["status"] == drone_cards.READY


def _fingerprint_job(state, parts_done=3, parts=10):
    """The fingerprint job as background_jobs keeps it: running a minute so far, or failed as ensure_model fails."""
    return background_jobs.Job(state=state, parts_done=parts_done, parts=parts, started=time.time() - 60,
                               error=None if state == "running" else
                               "the fingerprint model in storage (models/x.pt) does not match its sha256")


def test_with_the_looks_off_while_the_fingerprints_are_made_only_checked_plots_are_named(photo):
    plots = _plot_set()
    for f in plots.geojson["features"]:
        p = f["properties"]
        if p["number"] == 3:  # the largest plot, but mostly soil showing
            p["group"], p["area_ha"] = drone_plots.MOSTLY_SOIL, 2.0
        if p["number"] == 10:
            p["area_ha"] = 1.5
    here = _no_looks(plots, checks={1: "maize", 2: "beans"}, job=_fingerprint_job("running"))
    answer = drone_cards.answer_card("crop_types", _analysis(photo), here)
    assert answer["status"] == drone_cards.WORKING
    assert answer["what"].startswith("The crop is named in 2 of 10 plots: maize in 1 plot")
    assert answer["how_sure"]["level"] == "high"
    assert answer["how_sure"]["because"][0] == "Named only in the 2 plots checked on the ground"
    check = answer["field_check"]  # the plots to name next: unchecked ones, plots with a crop first
    assert len(check["plots"]) == drone_cards.FIELD_CHECK_PLOTS and {1, 2}.isdisjoint(p["number"] for p in check["plots"])
    assert check["plots"][0]["number"] == 10 and check["plots"][-1]["number"] == 3  # mostly soil: offered last
    assert all(p["detail"] == "Not named yet." for p in check["plots"]) and "3 plots of a crop" in answer["todo"]


def test_with_the_looks_off_and_nothing_named_the_crop_card_asks_for_names(photo):
    plots = _plot_set()
    here = _no_looks(plots, fingerprinted=10)  # every plot fingerprinted, none checked: nothing to name them from
    answer = drone_cards.answer_card("crop_types", _analysis(photo), here)
    assert answer["status"] == drone_cards.PARTLY and answer["progress"] is None  # no crop named: not a whole answer
    assert answer["what"] == "No crop is named yet in the 10 plots: Ingabe names a crop only from what people find on the ground."
    assert answer["todo"] == ("Walk to the plots listed below and tap what you find. Once 3 plots of a crop are named, Ingabe names "
                              "the plots that look like them.")
    # "Not sure: 10 plots" said nothing the sentence had not, in the table and in the key to the map's one colour
    assert answer["facts"] == [] and answer["overlay"]["legend_items"] == []
    # nor is what comes of it promised twice, once in "What to do" and again in the box right under it
    assert answer["field_check"]["detail"] == "Tap the crops you find in each plot, the main one first, then Save."
    assert answer["how_sure"]["level"] == "low" and answer["how_sure"]["because"] == ["No plot is checked on the ground yet"]
    assert answer["field_check"]["plots"]
    deck = drone_cards.build_deck(_analysis(photo), here)
    preview = next(c for s in deck["services"] for c in s["cards"] if c["id"] == "crop_types")["preview"]
    assert preview == "No crop named yet: say what grows in a few plots."


def test_a_plot_that_could_not_be_measured_is_still_one_of_the_plots_with_no_crop(photo):
    """A field outlined while the photo could not be read has no greenness. The crop answer left it out: it spoke of fewer
    plots than every other answer about the same land."""
    plots = _with_own_field(_plot_set(), greenness=None)
    here = _no_looks(plots, fingerprinted=9)
    assert drone_cards.answer_card("field_outlines", _analysis(photo), here)["what"].startswith("10 plots: ")
    assert drone_cards.answer_card("crop_types", _analysis(photo), here)["what"].startswith("No crop is named yet in the 10 plots: ")


PROMISES = ("look like them", "look alike")  # the promise that plots like the named ones get named


def _crop_card(photo, here):
    answer = drone_cards.answer_card("crop_types", _analysis(photo), here)
    card = next(c for s in drone_cards.build_deck(_analysis(photo), here)["services"] for c in s["cards"]
                if c["id"] == "crop_types")
    promised = json.dumps([answer["what"], answer["todo"], answer["how_sure"], answer["field_check"]])
    return answer, card, any(words in promised for words in PROMISES)


def test_with_the_looks_off_the_crop_card_shows_the_fingerprints_being_made(photo):
    here = _no_looks(_plot_set(), checks={1: "maize", 2: "beans"}, job=_fingerprint_job("running"))
    answer, card, promised = _crop_card(photo, here)
    words = "Ingabe is comparing how each plot looks (3 of 10 plots done, about 2 minutes left)."
    assert answer["status"] == card["status"] == drone_cards.WORKING  # the deck and the answer refresh themselves
    assert card["preview"] == words and answer["what"].endswith(" " + words)
    assert answer["progress"] == {"done": 3, "parts": 10, "minutes_left": 2}
    assert promised and answer["how_sure"]["because"] == ["Named only in the 2 plots checked on the ground"]
    assert not answer["todo"].startswith("Open this question again")


def test_with_the_looks_off_the_crop_card_says_the_fingerprints_just_started(photo):
    here = _no_looks(_plot_set(), checks={1: "maize"}, job=_fingerprint_job("running", parts_done=0, parts=1))
    answer, card, promised = _crop_card(photo, here)
    assert card["preview"] == "Ingabe is comparing how each plot looks. It takes a few minutes."
    assert answer["status"] == drone_cards.WORKING and promised and "0 of 1" not in answer["what"]


def test_with_the_looks_off_a_failed_fingerprint_job_is_said_plainly_and_nothing_is_promised(photo):
    here = _no_looks(_plot_set(), checks={1: "maize", 2: "beans"}, job=_fingerprint_job("failed"))
    answer, card, promised = _crop_card(photo, here)
    failed = "Naming plots from their look did not work this time."
    assert answer["status"] == card["status"] == drone_cards.PARTLY  # never "Answer ready" with naming broken
    assert card["preview"] == failed and answer["what"].endswith(" " + failed)
    assert answer["what"].startswith("The crop is named in 2 of 10 plots")  # the checked plots still show
    assert not promised
    assert answer["how_sure"]["because"][:2] == ["Named only in the 2 plots checked on the ground", failed.rstrip(".")]
    assert answer["todo"] == "Open this question again to try once more. Walk to the plots listed below and tap what you find."
    assert answer["progress"] is None
    assert answer["field_check"]["detail"] == "Tap the crops you find in each plot, the main one first, then Save."
    assert answer["field_check"]["plots"]  # people can still name plots


def test_with_the_looks_off_and_nothing_named_a_failed_job_is_not_hidden(photo):
    here = _no_looks(_plot_set(), job=_fingerprint_job("failed"))
    answer, _, promised = _crop_card(photo, here)
    assert answer["what"] == ("No crop is named yet in the 10 plots: Ingabe names a crop only from what people find on the "
                              "ground. Naming plots from their look did not work this time.")
    assert not promised and answer["status"] == drone_cards.PARTLY


@pytest.mark.parametrize("fingerprinted, words", [
    (None, "Ingabe has not compared how the plots look yet."),  # Sage reads the cards without starting jobs
    (0, "No plot holds a whole 4.5 m square, so none can be compared by how it looks."),
])
def test_with_the_looks_off_and_no_fingerprints_to_come_nothing_is_promised(photo, fingerprinted, words):
    here = _no_looks(_plot_set(), checks={1: "maize", 2: "maize"}, fingerprinted=fingerprinted)
    answer, card, promised = _crop_card(photo, here)
    assert answer["status"] == card["status"] == drone_cards.PARTLY
    assert answer["what"].endswith(" " + words) and not promised and answer["progress"] is None
    assert card["preview"] == "Mostly maize (2 plots)."  # no job to report on: what is named
    assert not answer["todo"].startswith("Open this question again")


def test_with_the_looks_off_and_the_fingerprints_kept_the_card_is_ready_without_job_words(photo):
    here = _no_looks(_plot_set(), ["maize"] * 5 + ["unsure"] * 5, checks={1: "maize"})
    answer, card, _ = _crop_card(photo, here)
    assert answer["status"] == card["status"] == drone_cards.READY and answer["progress"] is None
    assert not any(w in answer["what"] for w in ("comparing", "did not work", "has not compared"))


def test_with_the_looks_on_the_fingerprint_job_changes_nothing(photo):
    plots = _plot_set()
    here = drone_cards.Here(plots=plots, survey=_survey(plots, ["maize"] * 6 + ["unsure"] * 4))
    analysis = _analysis(photo)
    for job in (_fingerprint_job("failed"), _fingerprint_job("running")):
        with_job = dataclasses.replace(here, fingerprint_job=job)
        for card_id in ("crop_types",) + LOOK_ONLY:
            assert drone_cards.answer_card(card_id, analysis, with_job) == \
                drone_cards.answer_card(card_id, analysis, here)
        assert drone_cards.build_deck(analysis, with_job) == drone_cards.build_deck(analysis, here)


def test_with_the_looks_on_nothing_changes_for_the_stage_weeds_and_problems_cards(photo):
    plots = _plot_set()
    here = drone_cards.Here(plots=plots, survey=_survey(plots, ["maize"] * 10, {2: {"weeds": "many"}}))
    assert here.vision_looks is True
    assert [drone_cards.answer_card(c, _analysis(photo), here)["status"] for c in LOOK_ONLY] == \
        [drone_cards.READY] * 3


def test_no_card_talks_about_money_with_the_looks_off(photo):
    plots = _plot_set()
    here = _no_looks(plots, ["maize"] * 6 + ["unsure"] * 4, checks={1: "maize"})
    answers = [drone_cards.answer_card(c, _analysis(photo), here) for c in ("crop_types",) + LOOK_ONLY]
    text = json.dumps([{k: a[k] for k in ("what", "why", "todo", "items", "facts")} for a in answers])
    assert not MONEY.search(text)


# --- The season, what changed and a new set each day (Roger, 2026-10-25) ------------------------------------------

def _for_you(photo, here=None):
    return drone_cards.build_deck(_analysis(photo), here or drone_cards.Here(photos=1))["for_you"]


def test_the_season_leads_with_what_matters_now(photo):
    planting = [c["id"] for c in _for_you(photo, drone_cards.Here(photos=1, moment="planting"))]
    growing = [c["id"] for c in _for_you(photo, drone_cards.Here(photos=1, moment="growing"))]
    assert planting != growing
    assert planting.index("bare_ground") < growing.index("bare_ground") if "bare_ground" in growing else True


def test_a_card_that_changed_comes_first_and_one_opened_today_gives_way(photo):
    usual = _for_you(photo)
    second = usual[1]["id"]
    fresh = _for_you(photo, drone_cards.Here(photos=1, changed=frozenset({second})))
    assert fresh[0]["id"] == second and fresh[0]["new"] is True
    opened = _for_you(photo, drone_cards.Here(photos=1, seen=frozenset({usual[0]["id"]})))
    assert opened[0]["id"] != usual[0]["id"]


def test_the_days_set_is_the_same_all_day_and_new_the_next():
    from datetime import date

    from src.services import card_memory

    monday, tuesday = date(2026, 10, 26), date(2026, 10, 27)
    assert card_memory.daily_seed("u1", "L1", monday) == card_memory.daily_seed("u1", "L1", monday)
    assert card_memory.daily_seed("u1", "L1", monday) != card_memory.daily_seed("u1", "L1", tuesday)
    assert card_memory.daily_seed("u1", "L1", monday) != card_memory.daily_seed("u2", "L1", monday)
    assert all(card_memory.daily_seed("u", f"L{i}", monday) > 0 for i in range(50))


def test_only_answers_that_became_ready_count_as_changed():
    from src.services import card_memory

    before = {"a": "working", "b": "ready", "c": "to_build", "d": "partly", "f": "ready", "g": "cant_tell"}
    now = {"a": "ready", "b": "ready", "c": "to_build", "d": "ready", "e": "ready", "f": "partly", "g": "working"}
    # "e" is new to the deck, not changed; "f" got worse; "g" improved but cannot be read yet
    assert card_memory.changed(before, now) == {"a", "d"}
    assert card_memory.changed({}, now) == frozenset()  # a first look marks nothing new


class _FakeRedis:
    def __init__(self):
        self.hash: dict[str, str] = {}

    async def hsetnx(self, key, field, value):
        self.hash.setdefault(field, value)

    async def hset(self, key, mapping):
        self.hash.update(mapping)

    async def expire(self, key, seconds):
        pass

    async def hgetall(self, key):
        return dict(self.hash)


def test_a_new_mark_stays_until_the_reader_opens_the_card():
    import asyncio

    from src.services import card_memory

    redis = _FakeRedis()
    asyncio.run(card_memory.remember_deck(redis, "u", "L", {"a": "working"}))
    asyncio.run(card_memory.remember_deck(redis, "u", "L", {"a": "ready"}))  # another look does not move the baseline
    _, before = asyncio.run(card_memory.recall(redis, "u", "L"))
    assert card_memory.changed(before, {"a": "ready"}) == {"a"}
    asyncio.run(card_memory.remember_opened(redis, "u", "L", "a", "ready"))
    seen, before = asyncio.run(card_memory.recall(redis, "u", "L"))
    assert "a" in seen and card_memory.changed(before, {"a": "ready"}) == frozenset()


def test_the_season_never_lifts_a_question_ingabe_cannot_answer_yet(photo):
    analysis = _analysis(photo)
    card = {"id": "yield", "status": drone_cards.TO_BUILD, "new": False}
    assert drone_cards._SEASON_BOOST["harvest"]["yield"]
    assert (drone_cards._score(card, analysis, drone_cards.Here(moment="harvest"))
            == drone_cards._score(card, analysis, drone_cards.Here()))
    ready = {**card, "status": drone_cards.READY}
    assert (drone_cards._score(ready, analysis, drone_cards.Here(moment="harvest"))
            > drone_cards._score(ready, analysis, drone_cards.Here()))


def test_with_nothing_to_choose_between_them_questions_keep_the_order_a_newcomer_would_ask_them(photo):
    """The land and its plots first, then how the crop is doing: not the order they happened to be built in."""
    deck = drone_cards.build_deck(_analysis(photo), drone_cards.Here(plots=_plot_set()))
    cards = {c["id"]: c for s in deck["services"] for c in s["cards"]}
    ready = [i for i in deck["order"] if cards[i]["status"] == drone_cards.READY]
    assert set(ready[:2]) == {"weak_spots", "bare_ground"}  # what stands out on this photo is said before
    asked = [c.id for c in drone_cards._CARDS]
    assert ready[2] == "field_outlines" and ready[2:] == sorted(ready[2:], key=asked.index)


def test_season_moments_follow_the_calendar():
    from datetime import datetime

    from src.services import crop_calendar

    moments = {d: crop_calendar.season_moment(datetime.fromisoformat(d)) for d in
               ("2026-09-20", "2026-10-25", "2027-01-05", "2027-02-20", "2027-07-25")}
    assert moments == {"2026-09-20": "planting", "2026-10-25": "growing", "2027-01-05": "harvest",
                       "2027-02-20": "planting", "2027-07-25": "between"}


def _plots(*areas):
    features = [{"type": "Feature", "geometry": None, "properties": {"number": n + 1, "area_ha": area}}
                for n, area in enumerate(areas)]
    return types.SimpleNamespace(count=len(features), source="found", by_parcel=False, plots=lambda: [f["properties"] for f in features],
                                 geojson={"type": "FeatureCollection", "features": features})


def test_stand_count_is_offered_only_where_a_count_can_be_given(photo):
    coarse = _analysis(photo)  # 50 cm pixels
    small = drone_cards.Here(plots=_plots(0.2, 0.9))
    assert drone_cards.statuses(coarse, small)["plant_count"] == drone_cards.CANT_TELL
    refused = drone_cards.answer_card("plant_count", coarse, small)
    assert "detail of 50.0 cm" in refused["what"] and "about 0.3 cm or about 3 cm" in refused["what"] and refused["ask_sage"] == []
    assert "once a counter is tested" in refused["todo"] and "photo of this place" not in refused["todo"]
    for edge in (2.9, 3.25, 3.6):  # the finder's own range, its ends included
        fine = dataclasses.replace(coarse, look=dataclasses.replace(coarse.look, resolution_cm=edge))
        assert drone_cards.statuses(fine, small)["plant_count"] == drone_cards.PARTLY
    answer = drone_cards.answer_card("plant_count", fine, small)
    # what exists is said as it is: on request, an estimate, for plots small enough, and the reader can check it
    assert "one field at a time" in answer["what"] and "1 of the 2 plots here are small enough" in answer["what"]
    assert "Check the count" in answer["todo"]
    assert answer["how_sure"]["level"] == "medium" and "within 18%" in answer["how_sure"]["because"][0]
    assert answer["ask_sage"] == [{"label": "How many plants are in Plot 1?",
                                   "prompt": answer["ask_sage"][0]["prompt"]}]
    # no plots yet, or none small enough: no count is promised, and Sage is not sent to fail
    for here in (drone_cards.Here(), drone_cards.Here(plots=_plots(0.9, 2.0))):
        assert drone_cards.statuses(fine, here)["plant_count"] == drone_cards.CANT_TELL
        waiting = drone_cards.answer_card("plant_count", fine, here)
        assert "Outline a field" in waiting["todo"] and waiting["ask_sage"] == []
    # more bands than colour: the finder was not measured on such a photo
    spectral = dataclasses.replace(fine, band_count=5)
    assert drone_cards.statuses(spectral, small)["plant_count"] == drone_cards.CANT_TELL


def test_a_sharp_photos_plots_are_counted_without_asking(photo):
    from src.services import background_jobs, field_facts

    sharp = dataclasses.replace(_analysis(photo), look=dataclasses.replace(_analysis(photo).look, resolution_cm=0.3))
    fields = (field_facts.FieldFacts(number=1, name="Plot 1", area_ha=0.2, area_said="0.20 ha", plants_said="about 3,400 plants",
                                     plants_about=3400, plants_per_m2=1.7),
              field_facts.FieldFacts(number=2, name="Plot 2", area_ha=0.4, area_said="0.40 ha"),
              field_facts.FieldFacts(number=3, name="Plot 3", area_ha=2.5, area_said="2.5 ha"))  # too large to count
    job = background_jobs.Job(state="running", parts_done=1, parts=2, started=0.0)
    counting = drone_cards.Here(plots=_plots(0.2, 0.4, 2.5), fields=fields, count_job=job)
    assert drone_cards.statuses(sharp, counting)["plant_count"] == drone_cards.WORKING
    answer = drone_cards.answer_card("plant_count", sharp, counting)
    assert answer["what"] == "Plot 1 holds about 3,400 plants: 1.7 a square metre. 1 plot is being counted now."
    assert answer["overlay"]["kind"] == "plant_density"
    assert [f["properties"]["said"] for f in answer["overlay"]["geojson"]["features"]] == ["3,400", "", ""]
    assert [(a["label"], [p["number"] for p in a["plots"]]) for a in answer["plot_list"]["apart"]] == [
        ("Being counted now", [2]), ("Larger than 0.5 ha, too large to count", [3])]
    assert answer["how_sure"]["because"][0].startswith("Counted from the photo.")
    assert "Check the count" not in str(answer)  # that check reads photos of about 3 cm only
    assert drone_cards._preview("plant_count", sharp, counting) == "Plot 1 holds about 3,400 plants: 1.7 a square metre."
    assert answer["ask_sage"][0]["label"] == "Show each plant counted in Plot 1"
    waiting = dataclasses.replace(counting, fields=(), count_job=None)
    assert drone_cards.statuses(sharp, waiting)["plant_count"] == drone_cards.PARTLY
    done = dataclasses.replace(counting, count_job=None, fields=(
        fields[0], dataclasses.replace(fields[1], plants_said="plants too small to count yet", no_number="too_small"), fields[2]))
    # a plot that has its reason instead of a number is done with: nothing is left to count
    assert drone_cards.statuses(sharp, done)["plant_count"] == drone_cards.READY
    assert drone_cards.answer_card("plant_count", sharp, done)["what"] == (
        "Plot 1 holds about 3,400 plants: 1.7 a square metre. 1 other plot has no number yet.")
    # Sage is asked about a plot it can answer with a number, and about none when there is no such plot
    none = dataclasses.replace(done, plots=_plots(0.4), fields=(dataclasses.replace(done.fields[1], number=1),))
    assert drone_cards.answer_card("plant_count", sharp, none)["ask_sage"] == []
    assert drone_cards._preview("plant_count", sharp, none) == "The plants are too small to count yet."


def test_the_cards_say_a_field_as_the_field_panel_and_sage_do(photo):
    from src.services import field_facts

    fine = dataclasses.replace(_analysis(photo), look=dataclasses.replace(_analysis(photo).look, resolution_cm=3.25))
    fields = (field_facts.FieldFacts(number=1, name="Field 1", area_ha=0.2, area_said="0.20 ha", kept_id="a",
                                     plants_about=700, plants_said="about 700 plants in the 86% of it that can be counted", counted_share=0.86,
                                     checked_said="In the 1 part of this field checked by hand, the app counted 38."),
              field_facts.FieldFacts(number=2, name="Field 2", area_ha=0.9, area_said="0.90 ha"))
    here = drone_cards.Here(plots=_plots(0.2, 0.9), fields=fields)
    assert drone_cards._preview("plant_count", fine, here).startswith("Field 1: about 700 plants")
    answer = drone_cards.answer_card("plant_count", fine, here)
    assert answer["facts"] == [
        {"label": "Field 1", "value": "about 700 plants in the 86% of it that can be counted"},
        {"label": "Field 1, checked by hand",
         "value": "In the 1 part of this field checked by hand, the app counted 38."}]


def test_the_soil_and_history_cards_list_their_documents_with_where_each_is_removed(photo, monkeypatch):
    monkeypatch.setattr(isdasoil_service, "query_soil_point", lambda *a, **k: {"status": "error", "error": "offline"})
    here = drone_cards.Here(plots=_plot_set(), records=_records())
    assert drone_cards.documents("soil", _analysis(photo), here) == [
        {"id": "s", "label": "report.pdf · Example Soil Laboratory · 26/09/2026",
         "detail": "2 soil samples · added 2026-10-07", "href": "/api/layer/Ltest/records/s"}]
    history = drone_cards.documents("history", _analysis(photo), here)
    assert [(d["id"], d["detail"]) for d in history] == [("h", "2 harvests · added 2026-10-07")]
    assert drone_cards.documents("plots_green", _analysis(photo), here) == []
    # the list is no part of a card's answer: the route adds it only for someone who may remove a document
    assert "documents" not in drone_cards.answer_card("soil", _analysis(photo), here)


def test_fertilizer_card_shows_zones_and_gives_no_rate(photo):
    analysis = _analysis(photo)
    look = dataclasses.replace(analysis.look, bands=photo_bands.Bands(kind=photo_bands.MULTISPECTRAL, red_edge=4, nir=5))
    analysis = dataclasses.replace(analysis, look=look, band_count=5)
    assert drone_cards.answer_card("fertilizer", analysis, drone_cards.Here(photos=1))["status"] == drone_cards.CANT_TELL
    square = {"type": "Polygon", "coordinates": [[[30.0, -2.0], [30.0005, -2.0], [30.0005, -1.9995], [30.0, -2.0]]]}
    zones = {"zoned": 1, "even": 2, "by": "ndre", "geojson": {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": square, "properties": {"number": 7, "field": "Field 7", "zone": zone,
                                                               "area_m2": 500, "group": "least_green"}}
        for zone in ("low", "middle", "high")]}}
    answer = drone_cards.answer_card("fertilizer", analysis, drone_cards.Here(photos=1, zones=zones))
    assert answer["status"] == drone_cards.PARTLY
    assert "1 field is split into three zones" in answer["what"] and "2 fields are too even to split" in answer["what"]
    assert "Ingabe gives no rate" in answer["todo"] and answer["overlay"]["kind"] == "plot_groups"
    assert answer["downloads"][0]["href"].endswith("/zones.geojson")
    assert "rate" not in " ".join(f["label"] + f["value"] for f in answer["facts"])


def test_a_plot_with_a_crop_never_reads_as_half_bare(photo):
    # 49.6% rounds to 50%, the share the same answer calls "mostly soil": the list would contradict its own rule
    plots = _plot_set()
    for f in plots.geojson["features"]:
        if f["properties"]["number"] == 3:
            f["properties"]["bare_share"] = 0.496
    assert plots.geojson["features"][2]["properties"]["group"] == drone_plots.LEAST_GREEN
    answer = drone_cards.answer_card("plots_green", _analysis(photo), drone_cards.Here(photos=1, plots=plots))
    assert answer["items"][0]["detail"].endswith("49% bare soil")
    # a trace of bare soil is not "0%"
    plots.geojson["features"][2]["properties"]["bare_share"] = 0.004
    answer = drone_cards.answer_card("plots_green", _analysis(photo), drone_cards.Here(photos=1, plots=plots))
    assert answer["items"][0]["detail"].endswith("under 1% bare soil")


def test_sage_questions_on_the_list_start_with_the_plots_and_change_with_the_day(photo):
    here = drone_cards.Here(photos=1, plots=_plot_set())
    first = drone_cards.build_deck(_analysis(photo), here)["ask_sage"]
    assert first[0]["label"] == "Why are plots 3 and 1 paler?" and len(first) == drone_cards.ASKS_PER_DECK
    seen = {ask["label"] for seed in range(8)
            for ask in drone_cards.build_deck(_analysis(photo), dataclasses.replace(here, seed=seed))["ask_sage"]}
    # whoever reads is offered each of them on some day: farming advice was kept from an insurer
    assert {"What fertilizer does this soil need?", "Was this land planted last season?"} <= seen


def test_sage_is_not_told_of_a_crop_nobody_named(photo):
    plots = _plot_set()
    unnamed = drone_cards.answer_card("crop_types", _analysis(photo), drone_cards.Here(plots=plots))
    assert unnamed["ask_sage"][0]["label"] == "How is the crop doing this season?"
    assert "most plots" not in unnamed["ask_sage"][0]["prompt"]
    named = drone_cards.answer_card("crop_types", _analysis(photo),
                                    drone_cards.Here(plots=plots, survey=_survey(plots, ["maize"] * 10, {})))
    assert "most plots the model could name grow maize" in named["ask_sage"][0]["prompt"]


# --- The satellite card: the same view Sage puts on the map, said in the same sentences -----------------------------


def _satellite_view_over(analysis, moved=0.24, centre=69.0):
    """A kept view over the test photo: 30 x 30 squares at NDVI 0.55 seen four days before, up from 0.31 six weeks
    earlier, and soil moisture in 100 m squares."""
    from datetime import date, timedelta

    from src.services import satellite_view as sv

    today = date(2026, 11, 23)
    west, south, east, north = rasterio.warp.transform_bounds("EPSG:4326", "EPSG:32735", *analysis.bounds)
    ndvi = np.full((30, 30), 0.55, dtype=np.float32)
    seen = np.full((30, 30), (today - timedelta(days=4)).toordinal(), dtype=np.int32)
    change = None if moved is None else sv.Change(today - timedelta(days=4), today - timedelta(days=46), moved, 900)
    plants = sv.Plants(sv.Grid("EPSG:32735", (10.0, 0.0, west, 0.0, -10.0, north), (30, 30)), ndvi, seen,
                       np.zeros((30, 30), bool), change, 3)
    soil = sv.Soil(period="2026-11-D1", percent=np.array([[62.0, 68.0], [70.0, 76.0]], dtype=np.float32),
                   west=analysis.bounds[0] - 0.0005, north=analysis.bounds[3] + 0.0005, step=0.002, first_estimate=True,
                   centre=centre, year_low=40.0, year_high=75.0)
    return sv.View(bbox=tuple(analysis.bounds), today=today, plants=plants, plants_missing=None, soil=soil,
                   soil_missing=None)


def test_the_satellite_card_says_it_is_being_read_until_a_view_is_kept(photo):
    analysis = _analysis(photo)
    here = drone_cards.Here(photos=1)
    assert drone_cards.statuses(analysis, here)["satellite"] == drone_cards.WORKING
    answer = drone_cards.answer_card("satellite", analysis, here)
    assert answer["status"] == drone_cards.WORKING and answer["progress"] is not None
    assert "reading the satellites over this photo" in answer["what"] and "fills in by itself" in answer["what"]
    assert "a few minutes" in answer["what"]  # 85 s to 4 min at 11 other places in the local container, 2026-11-23
    assert answer["preview"].startswith("Reading the satellites over this photo")
    assert answer["facts"] == [] and answer["how_sure"]["because"] == ["Not answered yet"]


def test_the_satellite_card_owns_up_when_the_satellites_could_not_be_read(photo):
    analysis = _analysis(photo)
    failed = background_jobs.Job(state="failed", parts_done=0, parts=1, started=time.time(), error="timed out")
    here = drone_cards.Here(photos=1, satellite_job=failed)
    answer = drone_cards.answer_card("satellite", analysis, here)
    assert answer["status"] == drone_cards.CANT_TELL and answer["progress"] is None  # nothing is polled for
    assert answer["what"] == "The satellites could not be read for this photo just now."
    assert answer["todo"] == "Open this question again to try once more."
    assert "timed out" not in json.dumps(answer)  # the cause stays in the log


def test_a_photo_wider_than_one_farm_gets_no_satellite_view_and_is_told_so(photo):
    analysis = dataclasses.replace(_analysis(photo), bounds=[29.0, -3.0, 31.0, -1.0])
    answer = drone_cards.answer_card("satellite", analysis, drone_cards.Here(photos=1))
    assert answer["status"] == drone_cards.CANT_TELL and answer["progress"] is None
    assert "too wide for a square-by-square satellite view" in answer["what"] and "smaller photo" in answer["todo"]
    # a photo whose place is no box at all (a side of no length) still gets its other cards: this one says why not
    nowhere = dataclasses.replace(_analysis(photo), bounds=[30.0, -2.0, 30.0, -2.0])
    assert drone_cards.statuses(nowhere, drone_cards.Here(photos=1))["satellite"] == drone_cards.CANT_TELL
    answer = drone_cards.answer_card("satellite", nowhere, drone_cards.Here(photos=1))
    assert answer["what"].startswith("This picture's place on the map could not be read") and "Check where this photo sits" in answer["todo"]


def test_the_satellite_card_says_the_views_own_sentences_and_links_to_the_layers(photo):
    from src.dependencies import sage_routing
    from src.services import satellite_view as sv

    analysis = _analysis(photo)
    seen = _satellite_view_over(analysis)
    here = drone_cards.Here(photos=1, satellite=seen)
    said = sv.words(seen)
    answer = drone_cards.answer_card("satellite", analysis, here)
    assert answer["status"] == drone_cards.READY and answer["progress"] is None
    # what is happening: how green, which way it is going, and what the two show together, word for word as Sage says them.
    # Until 2026-12-22 it went on "By greenness (NDVI): 100% cropland or moderate vegetation. The middle square reads 0.55."
    assert answer["what"] == (
        "Seen from the satellite, all of this land is green with crops or other plants. The land seen on 19 Nov is greener than on "
        "8 Oct. The plants are filling in and the soil is close to its wettest of the past year: the rains are carrying the crop.")
    assert said["plants"]["parts"]["change"] in answer["what"] and said["together"] in answer["what"]
    assert answer["preview"] == "100% of this land is green with plants, and rising; soil moisture 69% for 1-10 Nov."
    facts = {fact["label"]: fact["value"] for fact in answer["facts"]}
    assert facts == {"Plants seen": "19 Nov", "Soil moisture": "69% for 1-10 Nov", "Over the past year": "40% to 75%"}
    # how sure: what the satellite can see, the index itself, how far soil moisture can be trusted, and that nobody walked there
    assert answer["how_sure"]["level"] == "medium"
    assert [reason.split(":")[0].split(".")[0] for reason in answer["how_sure"]["because"]] == [
        "The satellite sees squares of 10 metres", "Greenness (NDVI) is 0", "Soil moisture is a satellite estimate by the FAO, in "
        "squares of 100 metres", "This is a first estimate", "Not checked on the ground"]
    assert "Greenness (NDVI) is 0.55 on a typical square; it rose by 0.24 since 8 Oct" in answer["how_sure"]["because"]
    assert any("not confirmed against the rain of each week" in reason for reason in answer["how_sure"]["because"])
    assert [term["id"] for term in answer["terms"]] == ["ndvi", "soil_moisture"]
    assert "money" not in json.dumps(answer).lower() and "RWF" not in json.dumps(answer)
    # where: the card's first question for Sage puts plants on the map, and Sage answers it with no model
    first = answer["ask_sage"][0]
    assert first["label"] == drone_cards.SATELLITE_ON_MAP and drone_cards.SATELLITE_ON_MAP in answer["todo"]
    fast = sage_routing.build_project_fast_tool_call(first["prompt"], "agriculture")
    assert fast is not None and fast.tool_name == sage_routing.SATELLITE_VIEW_TOOL
    assert sage_routing.build_project_fast_tool_call(first["prompt"], "telecom") is None or (
        sage_routing.build_project_fast_tool_call(first["prompt"], "telecom").tool_name != sage_routing.SATELLITE_VIEW_TOOL)


def test_the_satellite_card_says_an_older_look_and_no_direction_plainly(photo):
    from datetime import date, timedelta

    from src.services import satellite_view as sv

    analysis = _analysis(photo)
    seen = _satellite_view_over(analysis, moved=None)
    assert seen.plants is not None
    old = seen.plants.seen.copy()
    old[:, 20:] = (date(2026, 11, 23) - timedelta(days=31)).toordinal()
    plants = sv.Plants(seen.plants.grid, seen.plants.ndvi, old, seen.plants.hazy, None, 3)
    here = drone_cards.Here(photos=1, satellite=dataclasses.replace(seen, plants=plants))
    answer = drone_cards.answer_card("satellite", analysis, here)
    said = sv.words(here.satellite)
    assert said["together"] is None  # no direction: nothing is said of the two together
    assert answer["what"].endswith("other plants. The soil is close to its wettest of the past year.")
    # what must not be missed stands where it is read without asking for more
    assert "was last seen earlier and is drawn in grey" in answer["how_sure"]["because"][0]
    assert answer["preview"] == "100% of this land is green with plants; soil moisture 69% for 1-10 Nov."
    assert {f["label"]: f["value"] for f in answer["facts"]}["Plants seen"] == "67% on 19 Nov, 33% on 23 Oct"


def test_the_satellite_card_breaks_the_land_into_shares_and_says_which_part_is_missing(photo):
    """Murambi's read on 22 Dec 2026: "By greenness (NDVI): 10% dense vegetation, 58% cropland or moderate vegetation, 31%
    sparse vegetation and 1% bare soil. The middle square reads 0.37."."""
    from src.services import satellite_view as sv

    analysis = _analysis(photo)
    seen = _satellite_view_over(analysis, moved=None, centre=57.0)
    assert seen.plants is not None
    ndvi = np.full_like(seen.plants.ndvi, 0.37)
    ndvi[:3], ndvi[3:12], ndvi[12, :9] = 0.65, 0.2, 0.05  # 900 squares: 90 thick, 270 thin, 9 bare
    plants = sv.Plants(seen.plants.grid, ndvi, seen.plants.seen, seen.plants.hazy, None, 3)
    here = drone_cards.Here(photos=1, satellite=dataclasses.replace(seen, plants=plants))
    answer = drone_cards.answer_card("satellite", analysis, here)
    assert answer["what"] == (
        "Seen from the satellite, 69% of this land is green with crops or other plants. On the rest the plants are thin or the soil "
        "is bare. The soil is about halfway between its driest and its wettest of the past year.")
    assert [(f["label"], f["value"]) for f in answer["facts"]] == [
        ("Green with plants", "69%"), ("Thin plants", "30%"), ("Bare soil", "1%"), ("Plants seen", "19 Nov"),
        ("Soil moisture", "69% for 1-10 Nov"), ("Over the past year", "40% to 75%")]
    # clouds hid the rest: what it says is of what was seen
    hidden = seen.plants.seen.copy()
    hidden[15:] = -1
    part = sv.Plants(seen.plants.grid, np.full_like(ndvi, 0.55), hidden, seen.plants.hazy, None, 3)
    partly = drone_cards.answer_card("satellite", analysis, drone_cards.Here(photos=1, satellite=dataclasses.replace(seen, plants=part)))
    assert partly["what"].startswith("All of the land the satellite saw is green with crops or other plants. The soil")
    assert partly["preview"].startswith("100% of the land the satellite saw is green with plants")
    # thin all over: no share is called green
    dry = sv.Plants(seen.plants.grid, np.full_like(ndvi, 0.2), seen.plants.seen, seen.plants.hazy, None, 3)
    here = drone_cards.Here(photos=1, satellite=dataclasses.replace(seen, plants=dry))
    assert drone_cards.answer_card("satellite", analysis, here)["what"].startswith(
        "Seen from the satellite, none of this land is green with crops or other plants: the plants are thin.")
    # one of the two could not be read: the other is said, and so is that
    missing = "No satellite pass saw this ground clearly in the last 180 days."
    here = drone_cards.Here(photos=1, satellite=dataclasses.replace(seen, plants=None, plants_missing=missing))
    answer = drone_cards.answer_card("satellite", analysis, here)
    assert answer["what"] == f"The soil is about halfway between its driest and its wettest of the past year. {missing}"
    assert "least green" not in answer["todo"]


def test_the_satellite_card_counts_the_fields_with_a_figure_of_their_own_and_is_in_the_deck(photo):
    from src.services import field_facts

    analysis = _analysis(photo)
    fields = (field_facts.FieldFacts(1, "Field 1", 0.4, "0.40 ha", satellite_said="green plants on 19 Nov (satellite NDVI 0.55)"),
              field_facts.FieldFacts(2, "Field 2", 0.02, "200 m²"))
    here = drone_cards.Here(photos=1, satellite=_satellite_view_over(analysis), fields=fields)
    answer = drone_cards.answer_card("satellite", analysis, here)
    # the reason the other has none is said here, once, and not again on every small plot's card
    why = "1 of the 2 plots has a satellite figure of its own: it takes 4 whole squares inside the plot"
    assert why in answer["how_sure"]["because"]
    none = dataclasses.replace(here, fields=fields[1:] * 18)
    assert "None of the 18 plots has a satellite figure of its own: it takes 4 whole squares inside the plot" in (
        drone_cards._satellite(analysis, none)["how_sure"]["because"])
    # a smaller plot's figure is counted apart: some of it is its neighbours' land
    small = dataclasses.replace(fields[1], satellite_said="thick plants on 19 Nov (satellite NDVI 0.70, mixed with its neighbours)",
                                satellite_mixed=True)
    told = drone_cards._satellite(analysis, dataclasses.replace(here, fields=(fields[0], small, small)))["how_sure"]["because"]
    assert "1 of the 3 plots has a satellite figure of its own: it takes 4 whole squares inside the plot" in told
    assert "The figure of 2 smaller plots is mixed with its neighbours" in told
    every = dataclasses.replace(here, fields=fields[:1])
    assert not any("whole squares" in b for b in drone_cards._satellite(analysis, every)["how_sure"]["because"])
    assert field_facts.said(fields[0]) == "Field 1 · 0.40 ha · green plants on 19 Nov (satellite NDVI 0.55)"
    deck = drone_cards.build_deck(analysis, here)
    health = next(s for s in deck["services"] if s["service"] == 1)
    card = next(c for c in health["cards"] if c["id"] == "satellite")
    assert card["status"] == drone_cards.READY and card["question"] == "How are the plants and the soil doing, seen from the satellite?"


@pytest.mark.parametrize("card", ["bare_ground", "weak_spots", "plots_green"])
def test_colour_answers_are_withheld_in_golden_sun(photo, card):
    """The bare-ground rule painted a farm full of crops as soil (Murambi, 2026-12-16), and Sage repeated it."""
    analysis = _analysis(photo)
    warm = dataclasses.replace(analysis, look=dataclasses.replace(analysis.look, warm_light=True))
    answer = drone_cards.answer_card(card, warm, drone_cards.Here())
    assert "warm, low sun" in answer["what"] and answer["status"] == drone_cards.CANT_TELL and answer["overlay"] is None
    assert "warm, low sun" not in drone_cards.answer_card(card, analysis, drone_cards.Here())["what"]


def test_mixed_crops_a_person_named_are_on_the_map_and_in_the_answer(photo):
    from src.services import field_checks

    plots = _plot_set()
    checks = {n: field_checks.Check(number=n, crop="beans", at="t", also=("irish_potato",) if n <= 2 else ()) for n in (1, 2, 3)}
    survey = field_checks.apply(drone_vision.no_looks(plots), checks)
    here = drone_cards.Here(plots=plots, survey=survey, vision_looks=False, checked=frozenset(checks),
                            record=field_checks.model_record(survey, checks), fingerprinted=0)
    answer = drone_cards.answer_card("crop_types", _analysis(photo), here)
    assert "Mixed crops: beans and Irish potato in 2 plots." in answer["what"] and "intercropped" not in answer["what"]
    badges = {f["properties"]["number"]: f["properties"].get("badge") for f in answer["overlay"]["geojson"]["features"]}
    assert badges[1] == "✓ Beans + Irish potato" and badges[3] == "✓ Beans"
    assert answer["field_check"]["max_crops"] == field_checks.MAX_CROPS


def _warm(analysis):
    return dataclasses.replace(analysis, look=dataclasses.replace(analysis.look, warm_light=True))


def test_what_a_photo_cannot_tell_is_said_once_for_each_reason(photo):
    """On Murambi seven cards each read "Can't tell yet", and some sent the reader to others that could not tell either
    (Roger, 2026-12-21: how the app tells people things does not convince us)."""
    here = drone_cards.Here(plots=_plot_set(), photos=1, vision_looks=False)
    deck = drone_cards.build_deck(_warm(_analysis(photo)), here)
    later = {group["why"]: set(group["cards"]) for group in deck["later"]}
    assert later == {
        "Ingabe's plant counters have not been tested on photos like this one.": {"plant_count"},
        "The photo was taken in warm, low sun, so its colours cannot be judged.": {"plots_green", "weak_spots", "bare_ground"},
        "Ingabe has no tested way to tell these from a photo yet.": {"plot_problems", "plot_stage", "weeds"},
        "This is the only photo of this place, so there is nothing to compare it with.": {"growth", "history"},
        "This camera sees colour, not what is inside a leaf.": {"fertilizer", "learn_camera"},
    }
    # what Ingabe does not answer anywhere yet is not laid at the photo's door
    held = set().union(*later.values())
    assert held.isdisjoint({"pests", "yield", "spray"}) and set(deck["order"]) > held


def test_a_second_photo_or_a_harvest_record_answers_the_past(photo):
    analysis = _analysis(photo)
    assert "history" in {c for g in drone_cards.build_deck(analysis, drone_cards.Here(photos=1))["later"] for c in g["cards"]}
    for here in (drone_cards.Here(photos=2), drone_cards.Here(photos=1, records=_records())):
        later = {c for g in drone_cards.build_deck(analysis, here)["later"] for c in g["cards"]}
        assert "history" not in later


def test_the_list_of_questions_keeps_its_order_while_the_days_set_changes(photo):
    here = drone_cards.Here(plots=_plot_set())
    decks = [drone_cards.build_deck(_analysis(photo), dataclasses.replace(here, seed=s, seen=frozenset({"soil"})))
             for s in range(1, 12)]
    assert len({tuple(deck["order"]) for deck in decks}) == 1
    assert len({tuple(card["id"] for card in deck["for_you"]) for deck in decks}) > 1
    assert sorted(decks[0]["order"]) == sorted(card["id"] for s in decks[0]["services"] for card in s["cards"])


def test_no_question_about_water_or_seeds_promises_more_than_its_answer():
    """"Is water stress showing anywhere?" was answered with one figure for the whole area, and "Did enough seeds come up?"
    with plants a square metre: only the reader knows what was sown."""
    asked = [words for card in ("water", "plant_count") for words in drone_cards._CARD_BY_ID[card].questions]
    assert len(asked) >= 4
    assert all(words.startswith(("How much water", "How many plants")) for words in asked), asked


def test_the_soil_estimate_is_said_before_its_figures(photo):
    def estimate(ph, low, high):
        read = place_readings.Readings({"ph": {"label": "pH", "value": ph, "unit": None, "likely_range": (low, high)}})
        return drone_cards.answer_card("soil", _analysis(photo), drone_cards.Here(readings=read))["what"]

    # said to be acid only when the whole likely range lies below the guide
    assert estimate(5.28, 5.11, 5.45).startswith("The soil here is probably acid: pH about 5.3.")
    assert estimate(5.4, 5.1, 5.7).startswith("The soil here may be acid: pH about 5.4.")
    assert estimate(6.2, 5.9, 6.4).startswith("The soil here is probably not acid: pH about 6.2.")


def test_the_list_gives_the_figures_of_the_soil_and_the_water_themselves(photo, monkeypatch):
    """Until 2026-12-22 the list promised them ("The last six weeks, seen from the satellite") and never said one."""
    from datetime import date

    from src.services import background_jobs
    from src.services.place_readings import Readings, Water

    analysis, both = _analysis(photo), ("soil", "water")

    def said(here):
        status = drone_cards.statuses(analysis, here)
        return [(status[card], drone_cards._preview(card, analysis, here)) for card in both]

    ph = {"label": "Soil pH", "value": 5.28, "unit": "", "likely_range": [5.11, 5.45]}
    read = drone_cards.Here(readings=Readings({"ph": ph}, Water(1.23, date(2026, 11, 6), date(2026, 12, 16))))
    assert said(read) == [
        (drone_cards.PARTLY, "The soil here is probably acid: pH about 5.3. A first estimate."),
        (drone_cards.PARTLY, "About 1.2 litres of water a day on each square metre, over the last six weeks.")]
    # an answer that is opened gives what was read, and asks nobody again
    for service, ask in ((isdasoil_service, "query_soil_point"), (wapor_service, "query_et")):
        monkeypatch.setattr(service, ask, lambda *a, **k: pytest.fail("asked again"))
    soil, water = (drone_cards.answer_card(card, analysis, read) for card in both)
    assert soil["what"].startswith("The soil here is probably acid: pH about 5.3. This is a first estimate in the middle of this photo")
    assert water["what"].startswith("The crops and soil here used about 1.2 litres of water a day on each square metre, over the last six weeks.")
    assert [fact["value"] for fact in water["facts"]] == ["1.2 mm a day", "6 Nov to 16 Dec 2026"]
    assert "One millimetre is one litre on each square metre." in water["terms"][0]["why"]

    job = background_jobs.Job(state="running", parts_done=0, parts=1, started=0.0)
    assert said(drone_cards.Here(readings_job=job)) == [
        (drone_cards.WORKING, "Reading the soil estimate for this place."),
        (drone_cards.WORKING, "Reading the satellite's figure for this place.")]
    assert said(drone_cards.Here(readings_job=dataclasses.replace(job, state="failed"))) == [
        (drone_cards.PARTLY, "The soil estimate for this place could not be read just now. Open this to try again."),
        (drone_cards.PARTLY, "The satellite's figure for this place could not be read just now. Open this to try again.")]


def test_a_change_is_asked_about_only_while_there_is_an_earlier_look_to_compare_with(photo):
    analysis = _analysis(photo)

    def asked(seen):
        return {drone_cards._card("satellite", analysis, drone_cards.Here(satellite=seen, seed=day))["question"] for day in range(1, 13)}

    change = "Is the crop greener or thinner than a few weeks ago?"
    assert change in asked(_satellite_view_over(analysis))
    assert change not in asked(_satellite_view_over(analysis, moved=None)) | asked(None)


def test_each_plot_of_the_outlines_brings_what_else_is_known_of_it(photo):
    from src.services import field_facts

    plots = _plot_set()
    fields = tuple(field_facts.FieldFacts(n, f"Plot {n}", 0.05, "490 m²", plants_said=said)
                   for n, said in ((1, "about 3,500 plants"), (2, "plants too small to count yet")))
    rows = drone_cards.answer_card("field_outlines", _analysis(photo),
                                   drone_cards.Here(plots=plots, fields=fields))["plot_list"]["rows"]
    known = {row["number"]: (row["value"], row["more"]) for row in rows}
    assert known[1] == ("490 m²", "about 3,500 plants") and known[2] == ("490 m²", "plants too small to count yet")
    assert known[3][1] == ""  # nothing known of it but its size


def test_a_plot_whose_plants_are_being_counted_says_so_and_one_that_has_them_does_not(photo):
    """22 Dec 2026: a plot whose line was just moved stood in the list with a blank under its name."""
    from src.services import field_facts

    plots = _plot_set()
    for f in plots.geojson["features"]:  # the counter takes no plot as big as Plot 4: it waits for nothing
        f["properties"]["area_ha"] = drone_cards.plant_finder.MAX_PLOT_HA + 1 if f["properties"]["number"] == 4 else 0.2
    counted = (field_facts.FieldFacts(1, "Plot 1", 0.05, "490 m²", plants_said="about 3,500 plants"),)

    def rows(state):
        here = drone_cards.Here(photos=1, plots=plots, fields=counted, count_job=types.SimpleNamespace(state=state, parts_done=0, parts=1))
        listed = drone_cards.answer_card("field_outlines", _analysis(photo), here)["plot_list"]["rows"]
        return {row["number"]: (row["counting"], row["more"]) for row in listed}

    assert rows("running")[1] == (False, "about 3,500 plants")
    assert rows("running")[2] == (True, "plants being counted…")
    assert rows("running")[4] == (False, "")
    assert rows("failed")[2] == (False, "")


# --- The close look: one question among the others ---------------------------------------------------------------------

def _look(state="ready", checks=("Bare soil on the right may wash away; check it on the ground.", "The track is worn."), places=2):
    """What close_look keeps of a photo, or how a look at it stands."""
    square = {"cm_per_px": 0.3, "crops": [], "bare_or_gaps": "", "weeds": "", "stress_or_disease": "Leaves look green.", "odd": "",
              "cannot_tell": []}
    return close_look.FieldLook(state, None if state != "ready" else {
        "method": close_look.METHOD, "place": "Test field", "field": {
            "land_uses": [], "roads_buildings_water": "", "worth_a_look": [*checks, " "], "cannot_tell": ["How steep the land is."]},
        "squares": [{"n": n, "lon": round(29.96 + n / 1000, 3), "lat": -1.71, **square} for n in range(1, places + 1)]})


def _listed(deck):
    return {card["id"]: card for service in deck["services"] for card in service["cards"]}


def test_a_close_look_is_a_question_whose_answer_is_what_someone_should_check(photo):
    """Until 2026-12-22 a look at Murambi named six things to check and nobody ever saw them: the map had four numbered
    circles, without a word, beside the numbers of the plots."""
    analysis, here = _analysis(photo), drone_cards.Here(look=_look())
    answer = drone_cards.answer_card("close_look", analysis, here)
    assert (answer["status"], answer["question"]) == (drone_cards.READY, "What should someone check on the ground?")
    assert answer["preview"] == "2 things to check, and 2 places seen up close."
    assert answer["what"] == ("2 things to check on the ground. Sage, an AI, looked at the whole photo and, up close, at 2 "
                              "places of 40 by 40 metres.")
    look = answer["look"]
    assert look["state"] == "ready" and look["checks"] == ["Bare soil on the right may wash away; check it on the ground.",
                                                           "The track is worn."]
    # lettered: the plots on the same land are numbered
    assert [(p["mark"], p["name"], p["lon"], p["lat"], p["picture"]) for p in look["places"]] == [
        ("A", "Place A", 29.961, -1.71, "/api/layer/Ltest/close-look/squares/1.jpg"),
        ("B", "Place B", 29.962, -1.71, "/api/layer/Ltest/close-look/squares/2.jpg")]
    assert look["places"][0]["said"] == [{"label": "Health", "text": "Leaves look green."}]
    # a model's reading, said as one: nothing in it is measured or counted, nor checked by anyone
    assert answer["how_sure"]["level"] == "low" and "nothing here is measured or counted" in answer["how_sure"]["because"][0]
    assert "It could not tell: how steep the land is." in answer["how_sure"]["because"]
    assert answer["overlay"] is None and answer["items"] == [] and len(answer["ask_sage"]) == 1
    assert _listed(drone_cards.build_deck(analysis, here))["close_look"]["status"] == drone_cards.READY


def test_a_close_look_that_found_nothing_to_check_says_so(photo):
    answer = drone_cards.answer_card("close_look", _analysis(photo), drone_cards.Here(look=_look(checks=(), places=0)))
    assert answer["what"] == "Nothing stood out that someone should go and check. Sage, an AI, looked at the whole photo."
    assert answer["preview"] == "Nothing stood out."
    one = drone_cards.answer_card("close_look", _analysis(photo), drone_cards.Here(look=_look(checks=("A gate is open.",), places=1)))
    assert one["what"].startswith("1 thing to check on the ground.") and "at 1 place of 40 by 40 metres" in one["what"]
    assert one["preview"] == "1 thing to check, and 1 place seen up close."


@pytest.mark.parametrize("state, status, preview", [
    ("none", drone_cards.PARTLY, "Sage can look for it when someone asks."),
    ("working", drone_cards.WORKING, "Sage is looking at this photo. It takes a few minutes."),
    ("failed", drone_cards.PARTLY, "The close look did not work this time."),
    ("spent", drone_cards.PARTLY, "Ingabe has taken all the close looks it can for today."),
])
def test_a_close_look_without_an_answer_says_how_it_stands_and_waits_for_a_person_to_ask(photo, state, status, preview):
    """It sends pictures of the land to a model outside Ingabe: only a person starts it (Roger, 2026-12-16). The card says
    so to the browser, which leaves it out for someone who may only look at the map and could not ask. One that was asked
    for and gave no answer said "Nobody has asked for this yet"."""
    analysis, here = _analysis(photo), drone_cards.Here(look=_look(state))
    card = _listed(drone_cards.build_deck(analysis, here))["close_look"]
    assert (card["status"], card["preview"], card["must_ask"]) == (status, preview, state != "working")
    answer = drone_cards.answer_card("close_look", analysis, here)
    assert ("Nobody has asked for this yet" in answer["what"]) == (state == "none")
    assert state not in ("failed", "spent") or answer["what"].startswith(preview)
    assert answer["look"] == {"state": state, "href": "/api/layer/Ltest/close-look", "checks": [], "places": []}
    assert answer["ask_sage"] == []


@pytest.mark.parametrize("state, new", [("failed", False), ("spent", False), ("ready", True)])
def test_only_a_close_look_that_answers_is_announced_as_a_new_answer(photo, state, new):
    """The reader saw it being taken. One that then failed was "1 new answer on this photo", first in the list."""
    analysis, here = _analysis(photo), drone_cards.Here(look=_look(state))
    before = {**drone_cards.statuses(analysis, here), "close_look": drone_cards.WORKING}
    here = dataclasses.replace(here, changed=card_memory.changed(before, drone_cards.statuses(analysis, here)))
    deck = drone_cards.build_deck(analysis, here)
    assert _listed(deck)["close_look"]["new"] is new
    assert (deck["for_you"][0]["id"] == "close_look") is new


@pytest.mark.parametrize("look", [None, _look("off")])
def test_there_is_no_close_look_question_where_none_can_be_taken(photo, look):
    analysis, here = _analysis(photo), drone_cards.Here(look=look)
    assert "close_look" not in _listed(drone_cards.build_deck(analysis, here))
    assert "close_look" not in drone_cards.build_deck(analysis, here)["order"]
    assert "close_look" not in drone_cards.statuses(analysis, here)
    with pytest.raises(KeyError):
        drone_cards.answer_card("close_look", analysis, here)


def test_a_card_that_only_waits_or_tells_how_to_ask_has_no_result(photo, monkeypatch):
    """Sage would have said "Ingabe has not looked for the plots in this photo yet" as her answer (review, 2026-12-24)."""
    from src.services import card_questions

    monkeypatch.setattr(wapor_service, "query_et", lambda *a, **k: {"status": "error", "error": "no data"})
    monkeypatch.setattr(isdasoil_service, "query_soil_point", lambda *a, **k: {"status": "error", "error": "no data"})
    analysis, nothing = _analysis(photo), drone_cards.Here(photos=1)
    of_the_photo_alone = {"weak_spots", "bare_ground", "learn_camera"}
    for card_id in drone_cards.wordings():
        try:
            told = card_questions.told(drone_cards.answer_card(card_id, analysis, nothing))
        except KeyError:  # a question this photo has not
            told = None
        assert (told is not None) == (card_id in of_the_photo_alone), (card_id, told)

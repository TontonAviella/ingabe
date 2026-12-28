"""The registered parcels as a photo's plots, on the synthetic photo of test_drone_plots (six plots of 80 m by 80 m) with made-up
parcels over it. No question is sent to the real map."""

from __future__ import annotations

import asyncio
import io
import json
import types
from datetime import date

import openpyxl
import pytest
from pyproj import Geod
from shapely.geometry import mapping, shape

from src.services import card_questions, drone_cards, drone_plots, field_facts, field_health, field_taps, land_maps, photo_context, photo_parcels, photo_shape, plot_corrections, registered_parcels as rp, satellite_view
from src.services.test_drone_plots import photo  # noqa: F401  (a fixture)
from src.services.test_plot_corrections import KEY, LAYER, _Farm, _land

TODAY = date(2026, 12, 28)


def _parcel(upi: str, land, m2: float | None = None, use: str = "A1-Agriculture zone") -> dict:
    said = {"type": "Feature", "properties": {"upi": upi, "size": m2, "village": "Made up", "main_zoning": use}, "geometry": mapping(land)}
    parcel = rp._parcel(said)
    assert parcel is not None
    return parcel


def _metres(geometry: dict) -> float:
    """Its area on the ellipsoid, by another way than the app's own."""
    return abs(Geod(ellps="WGS84").geometry_area_perimeter(shape(geometry))[0])


# metres from the photo's north-west corner; the photo is 300 m wide
WHOLE = ("9/01/01/01/11", _land(10, 10, 80, 80), 6400.0)  # one of the photo's six plots
EMPTY = ("9/01/01/01/12", _land(110, 10, 80, 80), 6390.0)
CUT = ("9/01/01/01/13", _land(-40, 110, 100, 60), 6000.0)  # 60 m of its 100 m are on the photo
EDGE = ("9/01/01/01/14", _land(-70, 10, 100, 60), 6000.0)  # 30 m of its 100 m
TWIN = ("9/01/01/02/12", _land(110, 110, 80, 60), None)  # the parcel 12 of the next cell, without a size in the register
ROAD = ("9/01/01/01/15", _land(90, 0, 20, 180), 3600.0)


@pytest.fixture
def land(photo, monkeypatch):  # noqa: F811
    farm = _Farm(photo, monkeypatch)
    parcels = [_parcel(*one) for one in (WHOLE, EMPTY, CUT, EDGE, TWIN)] + [_parcel(*ROAD, use="Road")]
    state = types.SimpleNamespace(farm=farm, kept=rp.Parcels(TODAY, parcels))
    monkeypatch.setenv("REGISTERED_PARCELS", "1")
    monkeypatch.setattr(rp, "kept_within", lambda bounds: state.kept)
    monkeypatch.setattr(photo_shape, "of_photo", lambda key, url: _land(0, 0, 300, 200))
    monkeypatch.setattr(photo_parcels, "_in_use", {})
    state.of = lambda: asyncio.run(photo_parcels.land_of(farm.s3, "b", KEY, farm.url))
    state.left = lambda: asyncio.run(plot_corrections.as_left(farm.s3, "b", KEY, LAYER, state.of(), farm.url))
    return state


def test_a_parcel_at_least_half_on_the_photo_is_a_plot_with_the_registers_number_and_size(land):
    plots = land.of()
    assert plots.by_parcel and plots.source == drone_plots.PARCELS
    by_upi = {p["parcel"]: p for p in plots.plots()}
    assert set(by_upi) == {WHOLE[0], EMPTY[0], CUT[0], TWIN[0]} and plots.geojson["reaching"] == 1  # the edge one; a road is no land of anybody
    whole, cut, twin = by_upi[WHOLE[0]], by_upi[CUT[0]], by_upi[TWIN[0]]
    assert (whole["number"], field_facts.name_of(whole), field_facts.size_of(whole), whole.get("on_photo")) == (11, "Parcel 11", "0.64 ha", None)
    assert whole["area_ha"] == 0.64  # the register's own figure, not one measured on the line
    # measured where the photo shows it, said with all of its land
    assert cut["on_photo"] == pytest.approx(0.6, abs=0.01) and field_facts.size_of(cut) == "0.60 ha"
    geometry = {f["properties"]["number"]: f["geometry"] for f in plots.geojson["features"]}
    assert cut["area_ha"] * 10_000 == pytest.approx(_metres(geometry[13]), rel=0.01) == pytest.approx(3600, rel=0.02)
    # two parcels 12 of two cells on one photo go by their whole numbers, and one without a size is measured
    assert field_facts.name_of(by_upi[EMPTY[0]]) == "Parcel 9/01/01/01/12" and field_facts.name_of(twin) == "Parcel 9/01/01/02/12"
    assert twin.get("registered") is None and field_facts.size_of(twin) == "0.48 ha"


def test_the_photo_is_read_once_for_the_same_lines_and_again_when_the_register_moves_one(land):
    first = land.of()
    assert land.farm.measured == [4] and [p["number"] for p in land.of().plots()] == [p["number"] for p in first.plots()] and land.farm.measured == [4]
    land.kept = rp.Parcels(TODAY, [_parcel(WHOLE[0], _land(10, 10, 80, 70), 5600.0)])
    again = land.of()
    assert land.farm.measured == [4, 1] and [field_facts.size_of(p) for p in again.plots()] == ["0.56 ha"]


@pytest.mark.parametrize("why", ["not kept yet", "none here", "switched off", "cannot be measured"])
def test_without_parcels_the_plots_ingabe_found_still_answer(land, monkeypatch, why):
    if why == "not kept yet":
        land.kept = None
    if why == "none here":
        land.kept = rp.Parcels(TODAY, [])
    if why == "switched off":
        monkeypatch.setenv("REGISTERED_PARCELS", "0")
    if why == "cannot be measured":
        monkeypatch.setattr(drone_plots, "put_right", lambda *_: 1 / 0)
    plots = land.of()
    assert not plots.by_parcel and plots.count == land.farm.found.count == 6


def test_the_satellite_sees_a_parcel_whole_where_its_picture_holds_it(land, monkeypatch):
    # a corner of the photo is missing: the drone saw 29 of this parcel's 54 ares, the satellite's picture of the place holds all of it
    monkeypatch.setattr(photo_shape, "of_photo", lambda key, url: _land(0, 0, 300, 200).difference(_land(240, 140, 60, 60)))
    corner = ("9/01/01/01/16", _land(200, 130, 90, 60), 5400.0)
    land.kept = rp.Parcels(TODAY, [_parcel(*one) for one in (WHOLE, CUT, corner)])
    plots = {f["properties"]["number"]: f for f in land.of().geojson["features"]}
    assert _metres(plots[16]["geometry"]) == pytest.approx(2900, rel=0.02)
    assert _metres(field_facts.from_above(plots[16])) == pytest.approx(5400, rel=0.02)
    # one that goes on beyond the picture has a figure of what is in it, and says so
    assert field_facts.from_above(plots[13]) == plots[13]["geometry"] and field_facts.from_above(plots[11]) == plots[11]["geometry"]
    # a field a person outlined is a row without properties: it keeps its figure too, of its own line
    row = {"id": "f1", "number": 1, "geometry": mapping(_land(20, 20, 40, 40))}
    asked = {}
    monkeypatch.setattr(land_maps, "words_of_fields", lambda bounds, outlines: asked.update(outlines) or {})
    asyncio.run(photo_context.satellite_of_fields([29.0, -2.0, 30.0, -1.0], [row, plots[16]]))
    assert asked == {field_health.key_of(row["geometry"]): row["geometry"], field_health.key_of(plots[16]["geometry"]): plots[16]["properties"]["all_of_it"]}
    said = {field_health.key_of(f["geometry"]): satellite_view.FieldWords("green plants", None, value="NDVI 0.52, green plants", note="22 Dec")
            for f in plots.values()}
    facts = asyncio.run(field_facts.of_plots(land.farm.s3, "b", KEY, LAYER, land.of(), satellite=said))
    assert {f.number: f.satellite_note for f in facts} == {11: "22 Dec", 13: "22 Dec, the part on the photo", 16: "22 Dec"}


def test_a_person_names_a_parcel_or_takes_it_off_but_its_line_is_the_registers(land):
    farm = land.farm
    assert farm.say(11, name="Block A") and farm.say(13, off=True) and not farm.say(3, name="No parcel")
    left = land.left()
    assert [field_facts.name_of(p) for p in left.plots() if p["number"] == 11] == ["Block A · parcel 11"]
    assert left.taken_off == (13,) and 13 not in {p["number"] for p in left.plots()}
    with pytest.raises(field_taps.TapError, match="line is the land register's"):
        farm.say(11, line=[(29.5, -2.1), (29.501, -2.1), (29.501, -2.101)])
    # the register moves its line a little: what the person said is of the parcel, and stays
    land.kept = rp.Parcels(TODAY, [_parcel(WHOLE[0], _land(11, 10, 80, 80), 6400.0)])
    assert [field_facts.name_of(p) for p in land.left().plots()] == ["Block A · parcel 11"]


def test_a_field_outlined_on_a_parcel_takes_no_land_from_it(land):
    land.farm.outline(_land(20, 20, 30, 30))
    left = land.left()
    assert not left.yours and {p["number"]: p["area_ha"] for p in left.plots()}[11] == 0.64


def _here(land) -> drone_cards.Here:
    plots = land.left()
    facts = asyncio.run(field_facts.of_plots(land.farm.s3, "b", KEY, LAYER, plots))
    return drone_cards.Here(plots=plots, fields=tuple(facts))


def test_every_answer_says_parcel_and_the_sizes_are_the_registers(land, photo):  # noqa: F811
    from src.services.test_drone_cards import _analysis

    analysis, here = _analysis(photo), _here(land)
    said = drone_cards.answer_card("field_outlines", analysis, here)
    assert said["what"].startswith("4 registered parcels: ") and "1 more reaches onto its edge by less than half and is left out." in said["what"]
    rows = {row["upi"]: row for row in said["plot_list"]["rows"]}
    assert (rows[WHOLE[0]]["called"], rows[WHOLE[0]]["value"], rows[WHOLE[0]]["size_note"]) == ("Parcel 11", "0.64 ha", None)
    assert (rows[CUT[0]]["value"], rows[CUT[0]]["size_note"]) == ("0.60 ha", "About 60% of it is on the photo")
    assert said["put_right"]["lines"] is False
    assert drone_cards.PARCEL_IS_LAND in said["how_sure"]["because"]

    def sentences(value, key=""):
        if isinstance(value, str):
            yield key, value
        for k, v in value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, (list, tuple)) else ():
            yield from sentences(v, k if isinstance(k, str) else key)

    machine = {"id", "kind", "href", "layer_id", "group", "order", "opens", "service"}
    deck = drone_cards.build_deck(analysis, here)
    everything = [deck, *(drone_cards.answer_card(card_id, analysis, here) for card_id in deck["order"])]
    left_over = {text for answer in everything for key, text in sentences(answer) if key not in machine and "plot" in text.lower() and " " in text}
    assert left_over == set()


def test_a_question_finds_the_parcel_by_its_own_number_and_by_its_whole_one(land):
    fields = _here(land).fields
    known = card_questions.land_of(fields, "Parcel 11")
    assert known is card_questions.land_of(fields, f"Parcel {WHOLE[0]}") and known is not None
    assert (known.parcel, known.area_said, known.land_said) == (WHOLE[0], "0.64 ha", f"{WHOLE[0]}, 0.64 ha (6,400 m²) in the land register")
    assert card_questions.land_of(fields, "Parcel 9/02/01/01/11") is None  # another cell's parcel 11 is other land
    assert card_questions.land_of(fields, "Plot 11") is None


def test_the_table_begins_with_the_whole_number_and_says_whose_lines_they_are(land):
    book = openpyxl.load_workbook(io.BytesIO(drone_plots.to_xlsx(land.left(), "Hill")))
    head, *rows = book["Parcels"].iter_rows(values_only=True)
    table = {row[0]: dict(zip(head, row)) for row in rows}
    assert head[:3] == ("Parcel", "In the land register", "On the photo (share)") and "Outline" not in head
    assert table[WHOLE[0]]["In the land register"] == "0.64 ha (6,400 m²)" and table[CUT[0]]["On the photo (share)"] == pytest.approx(0.6, abs=0.01)
    made = {str(row[0]): str(row[1]) for row in book.worksheets[1].iter_rows(values_only=True)}
    assert "National Land Authority" in made["Parcels"] and "2 m" in made["Outlines"]
    drawn = json.loads(drone_plots.to_geojson(land.left()))
    assert {f["properties"]["parcel"] for f in drawn["features"]} == {WHOLE[0], EMPTY[0], CUT[0], TWIN[0]}


def test_the_register_is_asked_beside_the_answer_and_never_twice_at_once(land, monkeypatch):
    asked = []

    async def of_square(square, districts, today):
        asked.append(square)
        raise rp.NotRead("away")

    monkeypatch.setattr(rp, "of_square", of_square)
    asyncio.run(photo_parcels.read_soon([29.5, -2.1, 29.501, -2.099]))  # kept: nothing to ask
    assert asked == []
    land.kept = None
    asyncio.run(photo_parcels.read_soon([29.5, -2.1, 29.501, -2.099], wait_s=2))  # away: said in the log, and no answer waits for it
    assert len(asked) >= 1

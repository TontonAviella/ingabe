"""The registered parcels: made-up ones only, and no question sent to the real map."""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

import httpx
import pytest
from shapely.geometry import Point, shape

from src.services import industry, registered_parcels as rp
from src.services.admin_boundaries import RWANDA_DISTRICTS

TODAY = date(2026, 12, 28)
SQUARE = (2950, -210)  # from 29.50 E, 2.10 S
STEP = 0.001  # about 111 m


def _square(west: float, south: float, wide: float = STEP, high: float = STEP) -> dict[str, Any]:
    east, north = west + wide, south + high
    return {"type": "Polygon", "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]]}


def _row(upi: Any, west: float = 29.5, size: Any = 2725.4, **change: Any) -> dict[str, Any]:
    return {"type": "Feature", "properties": {"upi": upi, "size": size, "village": "Made up", "main_zoning": "A1-Agriculture zone"}, "geometry": _square(west, -2.1), **change}


def _parcels(*rows: dict[str, Any]) -> rp.Parcels:
    return rp.Parcels(TODAY, [p for p in map(rp._parcel, rows) if p])


@pytest.fixture
def world(monkeypatch, tmp_path):
    """The parcel map as a stand-in that answers what `answer` says, and an empty folder to keep it in."""
    state: dict[str, Any] = {"asked": [], "answer": lambda request: {"features": [_row("9/01/01/01/1")]}}
    real = httpx.Client

    def handle(request: httpx.Request) -> httpx.Response:
        state["asked"].append(request)
        said = state["answer"](request)
        return said if isinstance(said, httpx.Response) else httpx.Response(200, json=said)

    monkeypatch.setattr(rp.httpx, "Client", lambda **k: real(transport=httpx.MockTransport(handle), **k))
    monkeypatch.setattr(rp, "_KEEP_DIR", tmp_path / "parcels")
    monkeypatch.setattr(rp, "_away_until", 0.0)
    return state


def test_a_place_is_read_once_and_kept_with_the_day(world):
    first = rp.refresh(SQUARE, ["Karongi"], TODAY)
    assert [p["properties"] for p in first.features] == [{"upi": "9/01/01/01/1", "number": "1", "village": "Made up", "cell": None, "sector": None,
                                                          "district": None, "use": "Agriculture zone", "farm": True, "area_m2": 2725.4,
                                                          "size": "0.27 ha (2,725 m²)", "at": [29.5005, -2.0995]}]
    assert rp.kept(SQUARE) == first and rp.kept((1, 2)) is None
    asked = world["asked"][0].url
    assert asked.path.endswith("/Karongi_Parcels_Zoning/FeatureServer/0/query") and asked.params["geometry"].startswith("29.5000000,-2.1000000")
    assert rp.fresh(first, TODAY + timedelta(days=rp.KEPT_DAYS - 1)) and not rp.fresh(first, TODAY + timedelta(days=rp.KEPT_DAYS))
    assert not rp.fresh(None, TODAY)


def test_a_square_on_a_border_asks_every_district_and_kigalis_three_are_one_map(world):
    rp.read(SQUARE, ["Rutsiro", "Gasabo", "Kicukiro"])
    assert sorted(r.url.path.split("/LAISData/")[1] for r in world["asked"]) == [
        "Kigali_Parcels/FeatureServer/11/query", "Rutsiro_Parcels_Zoning/FeatureServer/0/query"]


def test_a_second_page_is_read_and_a_square_with_no_end_of_parcels_is_refused(world):
    def pages(request):
        offset = int(request.url.params["resultOffset"])
        return {"features": [_row(f"9/1/{offset}")], "exceededTransferLimit": offset == 0}

    world["answer"] = pages
    assert [p["properties"]["upi"] for p in rp.read(SQUARE, ["Huye"])] == ["9/1/0", f"9/1/{rp.PAGE}"]
    world["answer"] = lambda request: {"features": [_row("9/1/1")], "exceededTransferLimit": True}
    with pytest.raises(rp.NotRead):
        rp.read(SQUARE, ["Huye"])


@pytest.mark.parametrize("answer", [
    lambda r: {"error": {"code": 400, "message": "Unable to complete operation."}},  # as the service refuses: with status 200
    lambda r: httpx.Response(502), lambda r: httpx.Response(200, text="<html>"), lambda r: httpx.Response(200, json=[1]),
], ids=["refused", "away", "a-page", "a-list"])
def test_a_map_that_cannot_be_read_is_said_to_be_so_and_what_was_kept_holds(world, answer):
    good = world["answer"]
    world["answer"] = answer
    with pytest.raises(rp.NotRead):
        rp.refresh(SQUARE, ["Karongi"], TODAY)
    assert rp.kept(SQUARE) is None  # never "no parcels here"
    world["answer"] = good
    assert len(world["asked"]) == 1
    with pytest.raises(rp.NotRead):  # a public service that has just failed is left alone for a minute, whoever asks
        rp.refresh(SQUARE, ["Karongi"], TODAY)
    assert len(world["asked"]) == 1
    rp._away_until = 0.0
    before = rp.refresh(SQUARE, ["Karongi"], TODAY)
    world["answer"] = answer
    assert rp.refresh(SQUARE, ["Karongi"], TODAY + timedelta(days=60)) == before


def test_without_a_district_nothing_is_asked_or_kept(world):
    assert rp.refresh(SQUARE, [], TODAY).features == [] and world["asked"] == [] and rp.kept(SQUARE) is None


def test_a_broken_kept_file_is_read_again(world):
    rp.refresh(SQUARE, ["Karongi"], TODAY)
    rp._path(rp._name(SQUARE)).write_text("{")
    assert rp.kept(SQUARE) is None


def test_rows_without_a_number_or_an_outline_are_left_out_and_a_missing_size_is_not_zero():
    rows = [_row(None), _row("9/2", geometry=None), _row(" 9/3 ", size=None)]
    kept = _parcels(*rows)
    assert [p["properties"]["upi"] for p in kept.features] == ["9/3"] and kept.features[0]["properties"]["area_m2"] is None
    assert rp.of_field(kept, _square(29.5, -2.1))["note"] == "No size in the land register"


def test_a_field_inside_one_parcel_is_told_its_number_and_the_registers_size():
    told = rp.of_field(_parcels(_row("9/01/01/01/1"), _row("9/01/01/01/2", west=29.501)), _square(29.5002, -2.0998, 0.0005, 0.0005))
    assert told["said"] == "9/01/01/01/1" and told["note"] == "0.27 ha (2,725 m²) in the land register"
    assert told["parcels"] == [{"upi": "9/01/01/01/1", "number": "1", "size": "0.27 ha (2,725 m²)", "part": "nearly all of the field",
                                "share": 1.0, "at": [29.5005, -2.0995], "geometry": _square(29.5, -2.1)}]


def test_a_field_over_two_parcels_is_told_both_with_the_larger_part_first():
    told = rp.of_field(_parcels(_row("9/1"), _row("9/2", west=29.501, size=400)), _square(29.5008, -2.1, 0.001, 0.001))
    assert [(p["number"], p["share"], p["size"], p["part"]) for p in told["parcels"]] == [
        ("2", 0.8, "400 m²", "about 80% of the field"), ("1", 0.2, "0.27 ha (2,725 m²)", "about 20% of the field")]
    assert told["said"] == "On 2 parcels" and told["note"] is None


def test_a_strip_under_a_twentieth_is_the_two_maps_lines_not_a_second_parcel():
    told = rp.of_field(_parcels(_row("9/1"), _row("9/2", west=29.501)), _square(29.50004, -2.1))  # 4% over the line
    assert told["said"] == "9/1" and told["note"] == "0.27 ha (2,725 m²) in the land register"


@pytest.mark.parametrize("over_m, said, note", [
    (2.5, "9/1", "0.27 ha (2,725 m²) in the land register. Close to the line with 2"),  # 2.5 m of 20: gone when the photo is 2 m off
    (3.2, "On 2 parcels", None),  # 1.2 m of 20 stay whatever the photo does
])
def test_a_strip_that_two_metres_can_take_away_is_a_line_that_is_close_not_a_parcel(over_m, said, note):
    metre = 1 / 111_250  # of longitude, here
    field = _square(29.501 - (20 - over_m) * metre, -2.0998, 20 * metre, 0.0005)
    told = rp.of_field(_parcels(_row("9/1"), _row("9/2", west=29.501)), field)
    assert (told["said"], told["note"]) == (said, note)


def test_a_field_smaller_than_the_doubt_keeps_its_parcel_and_says_so():
    metre = 1 / 111_250
    told = rp.of_field(_parcels(_row("9/1")), _square(29.5, -2.0995, 1.5 * metre, 1.5 * metre))
    assert told["said"] == "9/1" and told["note"].endswith(". Too close to its line to be sure")


def test_a_field_partly_on_registered_land_says_how_much():
    told = rp.of_field(_parcels(_row("9/1")), _square(29.5005, -2.1))
    assert told["said"] == "9/1" and told["note"] == "0.27 ha (2,725 m²) in the land register. About half of the field is on it"


def test_a_field_on_no_parcel_and_a_line_that_crosses_itself():
    assert rp.of_field(_parcels(_row("9/1")), _square(29.6, -2.1)) == {"parcels": [], "said": None, "note": None}
    assert rp.of_field(rp.Parcels(TODAY, []), _square(29.5, -2.1))["parcels"] == []
    bow = {"type": "Polygon", "coordinates": [[[29.5, -2.1], [29.501, -2.099], [29.501, -2.1], [29.5, -2.099], [29.5, -2.1]]]}
    assert rp.of_field(_parcels(_row("9/1")), bow)["said"] == "9/1"


def test_a_number_is_written_on_its_own_parcel_also_where_the_middle_is_outside_it():
    bent = {"type": "Polygon", "coordinates": [[[29.5, -2.1], [29.501, -2.1], [29.501, -2.0999], [29.5001, -2.0999], [29.5001, -2.099],
                                                [29.5, -2.099], [29.5, -2.1]]]}
    kept = _parcels(_row("9/1", geometry=bent)).features[0]
    assert shape(bent).contains(Point(kept["properties"]["at"])) and not shape(bent).contains(shape(bent).centroid)


def test_the_fields_are_listed_by_the_land_they_lie_on():
    parcels = _parcels(_row("9/1"), _row("9/2", west=29.501), _row("9/3", west=29.502))
    fields = [({"called": "Field 1"}, _square(29.5002, -2.0998, 0.0004, 0.0004)), ({"called": "Plot 7"}, _square(29.5008, -2.1)),
              ({"called": "Plot 8"}, _square(29.6, -2.1))]
    listed = rp.by_parcel(parcels, fields)
    assert [(p["upi"], p["number"], [(f["called"], f["part"], f["most"]) for f in p["fields"]]) for p in listed] == [
        ("9/1", "1", [("Field 1", "nearly all of the field", True), ("Plot 7", "about 20% of the field", False)]),
        ("9/2", "2", [("Plot 7", "about 80% of the field", True)]), (None, None, [("Plot 8", None, True)])]  # 9/3 has no field
    assert [(p["size"], p["covered"]) for p in listed] == [("0.27 ha (2,725 m²)", "0.44 ha"), ("0.27 ha (2,725 m²)", "0.98 ha"), (None, None)]
    assert rp.by_parcel(parcels, []) == []


@pytest.mark.parametrize("text, numbers", [
    ("Show parcel 3/01/11/04/1554", ["3/01/11/04/1554"]),
    ("UPI: 3/1/11/4/1554, and 3/01/11/04/1554.", ["3/01/11/04/1554"]),  # the same one, typed without its zeros
    ("5 / 07 / 10 / 01 / 0023 or 1/02/13/03/7", ["5/07/10/01/23", "1/02/13/03/7"]),
    ("on 28/12/2026", []), ("6/01/11/04/1554", []), ("13/01/11/04/1554", []), ("3/01/11/04/1554/2", []), ("", []),
])
def test_a_parcel_number_is_read_as_the_register_writes_it(text, numbers):
    assert rp.numbers_in(text) == numbers


def test_a_number_names_its_district_and_every_district_has_one():
    assert sorted(name for names in rp._DISTRICTS.values() for name in names) == sorted(RWANDA_DISTRICTS)
    assert [rp.district_of(upi) for upi in ("3/01/11/04/1", "1/02/13/03/7", "5/07/1/1/1", "3/08/1/1/1", "9/01/1/1/1", "3/00/1/1/1")] == [
        "Karongi", "Gasabo", "Bugesera", None, None, None]


def test_a_parcel_is_found_by_its_number_without_asking_where_its_square_is_kept(world):
    world["answer"] = lambda request: {"features": [_row("3/01/11/04/1"), _row("3/01/11/04/2", west=29.501)]}
    rp.refresh(SQUARE, ["Karongi"], TODAY)
    found = rp.find("3/01/11/04/2", TODAY + timedelta(days=90))
    assert found and found.read_on == TODAY and [p["properties"]["number"] for p in found.features] == ["2"] and len(world["asked"]) == 1


def test_a_parcel_nobody_looked_at_is_asked_for_once_by_its_number_alone(world):
    world["answer"] = lambda request: {"features": [_row("3/02/11/04/9")] if "3/02/11/04/9" in request.url.params["where"] else []}
    assert [rp.find("3/02/11/04/9", TODAY) for _ in range(2)][1].features[0]["properties"]["upi"] == "3/02/11/04/9"
    [asked] = world["asked"]
    assert asked.url.path.endswith("/Rutsiro_Parcels_Zoning/FeatureServer/0/query") and asked.url.params["where"] == "upi='3/02/11/04/9'"
    assert "geometry" not in asked.url.params
    assert rp.find("3/02/11/04/8", TODAY) is None and rp.find("3/09/11/04/8", TODAY) is None and len(world["asked"]) == 2


def test_squares_lie_side_by_side_and_a_parcel_across_a_side_is_there_once():
    assert rp.squares([29.501, -2.105, 29.512, -2.099]) == [(2950, -211), (2950, -210), (2951, -211), (2951, -210)]
    assert rp.bounds_of(SQUARE) == (29.5, -2.1, 29.51, -2.09)
    older = rp.Parcels(TODAY - timedelta(days=3), _parcels(_row("9/1")).features)
    both = rp.joined([_parcels(_row("9/1"), _row("9/2")), older])
    assert [p["properties"]["upi"] for p in both.features] == ["9/1", "9/2"] and both.read_on == older.read_on


@pytest.mark.parametrize("zone, use, farm", [
    ("A1-Agriculture zone", "Agriculture zone", True), ("W1B-Wetland - Unprotected zone", "Wetland - Unprotected zone", False),
    ("WB-Waterbody zone", "Waterbody zone", False), ("PF3-Religious facilities", "Religious facilities", False), (None, None, None)])
def test_the_land_use_is_said_in_words_and_farm_land_is_known(zone, use, farm):
    row = _row("9/1")
    row["properties"]["main_zoning"] = zone
    said = _parcels(row).features[0]["properties"]
    assert (said["use"], said["farm"]) == (use, farm)


def test_the_switch_is_off_until_it_is_set_and_the_parcels_are_for_farms(monkeypatch):
    monkeypatch.delenv("REGISTERED_PARCELS", raising=False)
    assert not industry.available("registered_parcels", "agriculture")
    monkeypatch.setenv("REGISTERED_PARCELS", "1")
    assert industry.available("registered_parcels", "agriculture") and not industry.available("registered_parcels", "telecom")


def test_what_is_kept_holds_no_more_than_the_public_map(world):
    rp.refresh(SQUARE, ["Karongi"], TODAY)
    kept = json.loads(rp._path(rp._name(SQUARE)).read_text())
    assert set(kept) == {"read_on", "features"} and set(kept["features"][0]["properties"]) == {
        "upi", "number", "village", "cell", "sector", "district", "use", "farm", "area_m2", "size", "at"}

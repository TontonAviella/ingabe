"""The plots Ingabe found, put right by the people who know the land, on the synthetic photo of test_drone_plots: six plots
of 80 m by 80 m (0.64 ha) in two rows of three, 20 m apart."""

from __future__ import annotations

import asyncio
import dataclasses
import io
import json
import logging

import geopandas
import openpyxl
import pytest
from pyproj import Transformer
from shapely.geometry import box, mapping, shape
from shapely.ops import transform as reproject

from src.services import drone_cards, drone_plots, field_facts, field_taps, ground_area, plot_corrections
from src.services.test_drone_plots import X0, Y0, _outlines_wgs84, photo  # noqa: F401  (photo is a fixture)
from src.services.test_farm_records import _FakeS3

_TO_WGS84 = Transformer.from_crs("EPSG:32735", "EPSG:4326", always_xy=True).transform
KEY, LAYER = "photo.tif", "L1"


def _land(east: float, south: float, wide: float, high: float):
    """A rectangle in metres from the photo's north-west corner."""
    return reproject(_TO_WGS84, box(X0 + east, Y0 - south - high, X0 + east + wide, Y0 - south))


def _ring(land) -> list[tuple[float, float]]:
    return [(x, y) for x, y in land.exterior.coords]


class _Farm:
    """One photo layer with its plots found, and what people did to them."""

    def __init__(self, photo, monkeypatch, layer: str = LAYER):  # noqa: F811
        self.s3, self.url, self.layer = _FakeS3(), str(photo), layer
        self.found = drone_plots.measure_drawn(self.url, [drone_plots.Drawn(g) for g in _outlines_wgs84()], "found")
        self.s3.objects[drone_plots._store_key(KEY)] = drone_plots._to_json(self.found)
        self.measured: list[int] = []  # how many outlines each reading of the photo measured
        measure = drone_plots._measure
        monkeypatch.setattr(drone_plots, "_measure", lambda ds, outlines: (self.measured.append(len(outlines)), measure(ds, outlines))[1])
        monkeypatch.setattr(drone_plots, "_results", {})
        monkeypatch.setattr(plot_corrections, "_in_use", {})
        monkeypatch.setattr(field_taps, "enabled", lambda: True)

    def say(self, number: int, of_parcel: bool = False, **said) -> bool:
        return asyncio.run(plot_corrections.put_right(self.s3, "b", KEY, self.layer, self.url, number, said, "roger", of_parcel))

    def outline(self, *lands, names=()) -> None:
        rows = [{"id": f"f{n}", "number": n, "geometry": mapping(land), "area_ha": 0.1,
                 **({"name": names[n - 1]} if n <= len(names) else {})} for n, land in enumerate(lands, start=1)]
        asyncio.run(field_taps._store_kept(self.s3, "b", KEY, self.layer, rows, len(rows) + 1))

    def plots(self, url: str | None = None) -> drone_plots.PlotSet:
        return asyncio.run(plot_corrections.as_left(self.s3, "b", KEY, self.layer, self.found, url or self.url))

    def by_name(self) -> dict[str, dict]:
        return {field_facts.name_of(p): p for p in self.plots().plots()}


@pytest.fixture
def farm(photo, monkeypatch):  # noqa: F811
    return _Farm(photo, monkeypatch)


def test_plots_nobody_touched_are_the_ones_ingabe_found(farm):
    kept = dict(farm.s3.objects)
    assert farm.plots() is farm.found and farm.s3.objects == kept and farm.measured == []


def test_a_moved_line_is_the_plots_line_and_only_that_plot_is_measured_again(farm):
    before = {p["number"]: p for p in farm.found.plots()}
    assert farm.say(3, line=_ring(_land(210, 10, 40, 80)))  # the west half of Plot 3, which is bare
    after = {p["number"]: p for p in farm.plots().plots()}
    assert after[3]["area_ha"] == pytest.approx(0.32, rel=0.02) and after[3]["line"] == "yours" and after[3]["tag"] == "3"
    assert after[3]["bare_share"] > 0.9 and after[3]["group"] == drone_plots.MOSTLY_SOIL  # measured inside the new line
    assert {n: after[n] for n in (1, 2, 4, 5, 6)} == {n: before[n] for n in (1, 2, 4, 5, 6)}
    assert farm.measured == [1] and farm.plots() and farm.measured == [1]  # one outline, once; then it is kept
    assert {p["number"]: p for p in farm.found.plots()} == before  # what Ingabe found is as it was

    assert farm.say(3, line=None)  # and the person can take their line back
    assert farm.plots() is farm.found


def test_a_plot_that_is_no_field_is_taken_off_and_can_be_put_back(farm):
    assert farm.say(2, off=True)
    left = farm.plots()
    assert [p["number"] for p in left.plots()] == [1, 3, 4, 5, 6] and left.taken_off == (2,)
    assert farm.say(2, off=False)
    assert farm.plots() is farm.found


def test_a_field_a_person_outlined_joins_the_plots_and_takes_its_land_from_them(farm):
    farm.outline(_land(30, 30, 40, 40))  # inside Plot 1, touching none of its edges
    plots = farm.by_name()
    assert list(plots) == ["Plot 1", "Plot 2", "Plot 3", "Plot 4", "Plot 5", "Plot 6", "Field 1"]
    assert plots["Field 1"]["area_ha"] == pytest.approx(0.16, rel=0.02) and plots["Field 1"]["tag"] == "Field 1"
    assert plots["Plot 1"]["area_ha"] == pytest.approx(0.64 - 0.16, rel=0.02)  # no square metre is in both
    assert plots["Plot 1"]["gave_to"] == ["Field 1"] and "gave_to" not in plots["Plot 2"]
    assert farm.plots().total_ha == pytest.approx(farm.found.total_ha, rel=0.001)
    outlines = {p["number"]: shape(f["geometry"]) for f, p in zip(farm.plots().geojson["features"], farm.plots().plots())}
    assert ground_area.area_ha(outlines[1].intersection(outlines[drone_plots.FIELDS_FROM + 1])) < 1e-6
    # the groups compare the plots of the photo with each other, the field among them
    assert plots["Field 1"]["group"] == plots["Plot 1"]["group"] == drone_plots.LEAST_GREEN


def test_a_field_drawn_over_a_whole_plot_stands_for_it(farm):
    farm.outline(_land(8, 8, 84, 84))  # Plot 1, drawn a little outside its line
    left = farm.plots()
    assert [field_facts.name_of(p) for p in left.plots()] == ["Plot 2", "Plot 3", "Plot 4", "Plot 5", "Plot 6", "Field 1"]
    assert left.taken_off == ()  # nobody said Plot 1 is no field, so nothing asks to be put back


def test_a_thin_strip_beside_a_persons_line_is_not_kept_as_land_of_the_plot(farm):
    """Murambi: Plot 13 kept a strip under 2 m wide around the end of Field 1, which was drawn inside its edge."""
    farm.outline(_land(11.5, 8, 38, 72))  # in Plot 1, 1.5 m from its west edge
    strip_gone = farm.by_name()["Plot 1"]["area_ha"]
    assert strip_gone == pytest.approx(0.64 - 0.266 - 0.0105, abs=0.0015)
    farm.outline(_land(13, 8, 37, 72))  # 3 m from it: a terrace can be that narrow, so it stays
    assert farm.by_name()["Plot 1"]["area_ha"] == pytest.approx(0.64 - 0.259, abs=0.0015)


def test_a_field_drawn_across_a_plot_leaves_both_its_ends(farm):
    farm.outline(_land(30, 0, 20, 100))  # across the middle of Plot 1: 20 m of it to the west, 40 m to the east
    plots = farm.by_name()
    left = plots["Plot 1"]
    assert left["area_ha"] == pytest.approx(0.16 + 0.32, rel=0.02) and left["pieces"] == 2 and left["gave_to"] == ["Field 1"]
    assert drone_cards._size_note(left) == "In 2 pieces, without the land in Field 1"
    assert left["bare_share"] is not None  # both are measured
    whole = next(f for f in farm.plots().geojson["features"] if f["properties"]["number"] == 1)
    assert [round(ground_area.area_ha(piece), 2) for piece in shape(whole["geometry"]).geoms] == [0.32, 0.16]  # largest first

    farm.say(1, line=_ring(_land(50, 10, 40, 60)))  # the line of its largest piece is moved: the other one stays as it is
    left = farm.by_name()["Plot 1"]
    assert left["area_ha"] == pytest.approx(0.16 + 0.24, rel=0.02) and left["pieces"] == 2 and left["line"] == "yours"

    farm.outline(_land(30, 0, 20, 100), _land(8, 8, 22, 84))  # and then that one is outlined too
    left = farm.by_name()["Plot 1"]
    assert left["area_ha"] == pytest.approx(0.24, rel=0.02) and "pieces" not in left and left["gave_to"] == ["Field 2"]


def test_the_line_a_person_moved_is_the_one_they_can_move_again(farm):
    """The largest piece comes first, and the first is the one the screen lets a person move. Putting pieces together
    gives them in an order of its own."""
    def served() -> list:
        plot = next(f for f in farm.plots().geojson["features"] if f["properties"]["number"] == 1)
        return [round(ground_area.area_ha(piece), 2) for piece in shape(plot["geometry"]).geoms]

    for field, line in ((_land(30, 0, 20, 100), _land(50, 10, 40, 60)),  # the largest piece lies east of the other, ...
                        (_land(50, 0, 20, 100), _land(10, 10, 40, 60)),  # ... west of it, ...
                        (_land(0, 30, 100, 20), _land(10, 50, 60, 40)),  # ... south of it, ...
                        (_land(0, 50, 100, 20), _land(10, 10, 60, 40))):  # ... and north of it
        farm.say(1, line=None)
        farm.outline(field)
        farm.say(1, line=_ring(line))
        assert served() == [0.24, 0.16]
        farm.outline()  # with nothing left to cut the plot it is served as it was kept
        assert served() == [0.24, 0.16]


def test_a_field_that_is_removed_gives_its_land_back_but_a_line_a_person_drew_stays(farm):
    field = _land(30, 0, 20, 100)
    farm.outline(field)
    assert farm.by_name()["Plot 1"]["area_ha"] == pytest.approx(0.48, rel=0.02)
    farm.outline()
    assert farm.by_name()["Plot 1"]["area_ha"] == farm.found.plots()[0]["area_ha"]
    farm.outline(field)
    farm.say(1, line=_ring(_land(50, 10, 40, 60)))
    farm.outline()
    assert farm.by_name()["Plot 1"]["area_ha"] == pytest.approx(0.16 + 0.24, rel=0.02)  # as they left it, ...
    farm.say(1, line=None)
    assert farm.by_name()["Plot 1"]["area_ha"] == farm.found.plots()[0]["area_ha"]  # ... until they take it back


def test_of_two_lines_moved_over_the_same_land_the_later_one_has_it(farm):
    for first, then in ((1, 2), (2, 1)):
        lines = {1: _land(10, 10, 110, 80), 2: _land(80, 10, 110, 80)}  # 40 m of it in both
        for number in (1, 2):
            farm.say(number, line=None)
        farm.say(first, line=_ring(lines[first]))
        farm.say(then, line=_ring(lines[then]))
        plots = farm.by_name()
        assert plots[f"Plot {then}"]["area_ha"] == pytest.approx(0.88, rel=0.02) and "gave_to" not in plots[f"Plot {then}"]
        assert plots[f"Plot {first}"]["area_ha"] == pytest.approx(0.56, rel=0.02)
        assert plots[f"Plot {first}"]["gave_to"] == [f"Plot {then}"] and plots[f"Plot {first}"]["line"] == "yours"


def test_two_lines_along_one_edge_leave_both_plots_as_they_are(farm):
    farm.outline(_land(10, 189, 80, 40))  # south of Plot 4, drawn 1 m over its edge
    plots = farm.by_name()
    assert plots["Plot 4"]["area_ha"] == farm.found.plots()[3]["area_ha"] and "gave_to" not in plots["Plot 4"]
    assert plots["Field 1"]["area_ha"] == pytest.approx(0.32, rel=0.02)


def test_a_moved_line_takes_land_from_a_plot_nobody_touched_but_never_from_a_persons_field(farm):
    farm.say(1, line=_ring(_land(10, 10, 140, 80)))  # over the gap and the west half of Plot 2
    plots = farm.by_name()
    assert plots["Plot 1"]["area_ha"] == pytest.approx(1.12, rel=0.02)
    assert plots["Plot 2"]["area_ha"] == pytest.approx(0.32, rel=0.02) and plots["Plot 2"]["gave_to"] == ["Plot 1"]
    farm.outline(_land(95, 10, 55, 80))
    plots = farm.by_name()
    assert plots["Field 1"]["area_ha"] == pytest.approx(0.44, rel=0.02)
    assert plots["Plot 1"]["area_ha"] == pytest.approx(0.68, rel=0.02) and plots["Plot 1"]["line"] == "yours"


def test_a_correction_elsewhere_leaves_a_cut_plots_outline_as_it_was_to_the_last_digit(farm):
    """Its plants are kept under its outline: moved by a hair, they would be counted again."""
    def cut() -> dict:
        return next(f for f in farm.plots().geojson["features"] if f["properties"]["number"] == 1)["geometry"]

    farm.outline(_land(30, 40, 20, 20))  # takes land from Plot 1
    was = cut()
    farm.say(6, line=_ring(_land(210, 110, 60, 80)))  # a line far to the south
    assert cut() == was
    farm.say(5, line=_ring(_land(110, 130, 80, 60)))
    farm.say(6, line=None)
    assert cut() == was


def test_two_people_cannot_give_one_name_to_two_pieces_of_land_at_the_same_moment(farm):
    farm.outline(_land(92, 10, 16, 40))  # between Plot 1 and Plot 2

    async def at_once():
        plot = lambda number: plot_corrections.put_right(farm.s3, "b", KEY, LAYER, farm.url, number, {"name": "Block A"}, "roger")  # noqa: E731
        return await asyncio.gather(plot(1), plot(2), plot_corrections.name_field(farm.s3, "b", KEY, LAYER, farm.url, "f1", "block a"),
                                    return_exceptions=True)

    said = asyncio.run(at_once())
    assert sorted(isinstance(answer, field_taps.TapError) for answer in said) == [False, True, True]
    assert sum("block a" in name.lower() for name in farm.by_name()) == 1


def test_a_name_is_said_everywhere_and_measures_nothing_again(farm):
    assert farm.say(4, name="  Kwa Mama ")
    farm.outline(_land(230, 130, 40, 40), names=("Nursery",))
    named = farm.plots()
    assert {field_facts.name_of(p) for p in named.plots()} >= {"Kwa Mama · plot 4", "Nursery · field 1"}
    assert farm.measured == [2]  # the field, and the plot it took its land from
    farm.say(5, name="Hilltop")
    assert farm.plots().version == named.version and farm.measured == [2]
    with pytest.raises(field_taps.TapError, match="Plot 4 already has this name"):
        farm.say(6, name="kwa mama")
    with pytest.raises(field_taps.TapError, match="Field 1 already has this name"):
        farm.say(6, name="Nursery")
    assert farm.say(4, name="")
    assert "Plot 4" in farm.by_name()


def test_no_two_pieces_of_land_have_one_name(farm):
    farm.outline(_land(230, 130, 40, 40))
    farm.say(4, name="Kwa Mama")

    def name_field(name: str):
        return asyncio.run(plot_corrections.name_field(farm.s3, "b", KEY, LAYER, farm.url, "f1", name))

    with pytest.raises(field_taps.TapError, match="Plot 4 already has this name"):
        name_field("kwa mama")
    assert name_field("Nursery")["name"] == "Nursery" and name_field("nursery")["name"] == "nursery"  # its own, said anew
    with pytest.raises(field_taps.TapError, match="Field 1 already has this name"):
        farm.say(5, name="Nursery")

    farm.say(4, off=True)  # off the map, so its name is free, and goes to the land that is there
    farm.say(5, name="Kwa Mama")
    farm.say(4, off=False)
    assert {"Kwa Mama · plot 5", "Plot 4"} <= set(farm.by_name())
    farm.say(5, name="")
    assert {"Kwa Mama · plot 4", "Plot 5"} <= set(farm.by_name())  # its name was only waiting

    farm.outline(_land(8, 108, 84, 84), names=("Kwa Mama",))  # a field drawn over all of Plot 4 has its name too
    assert "Kwa Mama · field 1" in farm.by_name() and not any("plot 4" in name.lower() for name in farm.by_name())
    farm.outline(_land(8, 108, 30, 84), names=("Kwa Mama",))  # drawn in to a part of it, Plot 4 is back beside it
    assert {"Kwa Mama · field 1", "Plot 4"} <= set(farm.by_name())


def test_a_plot_keeps_what_was_said_of_it_when_another_thing_is_said(farm):
    farm.say(6, name="Kwa Mama", line=_ring(_land(210, 110, 40, 80)))
    farm.say(6, off=True)
    assert "Kwa Mama · plot 6" not in farm.by_name()
    farm.say(6, off=False)
    assert farm.by_name()["Kwa Mama · plot 6"]["area_ha"] == pytest.approx(0.32, rel=0.02)
    record = json.loads(farm.s3.objects[plot_corrections._key(KEY, LAYER, farm.found.found_at)])
    assert record["6"]["line"]["by"] == "roger" and record["6"]["line"]["at"] and "off" not in record["6"]


def test_what_cannot_be_a_correction_is_refused_and_changes_nothing(farm):
    assert farm.say(40, off=True) is False
    with pytest.raises(field_taps.TapError, match="no longer touches"):
        farm.say(1, line=_ring(_land(200, 200, 30, 30)))
    with pytest.raises(field_taps.TapError, match="field's number"):
        farm.say(1, name="Plot 9")
    assert farm.plots() is farm.found


def test_corrections_stay_with_their_layer_and_their_search(farm, photo, monkeypatch):  # noqa: F811
    farm.say(1, off=True)
    other = _Farm(photo, monkeypatch, layer="L2")  # a copy of the photo in another project
    other.s3 = farm.s3
    assert other.plots() is other.found
    farm.found = dataclasses.replace(farm.found, found_at="2026-12-23T08:00:00+00:00")  # searched again: other outlines
    assert farm.plots() is farm.found


def test_when_the_photo_cannot_be_read_the_persons_line_holds_and_is_measured_later(farm):
    farm.say(1, line=_ring(_land(10, 10, 40, 80)))
    unread = {p["number"]: p for p in farm.plots(url="/nowhere.tif").plots()}
    assert unread[1]["area_ha"] == pytest.approx(0.32, rel=0.02) and unread[1]["greenness"] is None
    assert unread[1]["group"] == drone_plots.UNKNOWN and unread[2]["group"] != drone_plots.UNKNOWN
    assert farm.by_name()["Plot 1"]["greenness"] is not None  # the next reading finds the photo


def test_the_log_never_holds_the_signed_link_of_a_photo_that_could_not_be_read(farm, monkeypatch):
    written, log = io.StringIO(), logging.Logger("as written")
    log.addHandler(logging.StreamHandler(written))  # with the traceback, when there is one
    monkeypatch.setattr(plot_corrections, "logger", log)
    farm.outline(_land(30, 30, 40, 40))
    farm.plots(url="/nowhere.tif?X-Amz-Signature=secret")
    assert "could not be measured again" in written.getvalue() and "secret" not in written.getvalue()


def test_a_version_nobody_reads_any_more_is_not_kept(farm):
    farm.say(1, off=True)
    farm.plots()
    first = {k for k in farm.s3.objects if k.startswith(drone_plots._STORE_PREFIX)}
    farm.say(2, off=True)
    farm.plots()
    assert len({k for k in farm.s3.objects if k.startswith(drone_plots._STORE_PREFIX)}) == len(first) == 2  # found, and as left


def test_the_downloads_say_whose_each_outline_is_and_use_the_numbers_people_use(farm, tmp_path):
    farm.outline(_land(30, 30, 40, 40), names=("Nursery",))  # takes land from Plot 1
    farm.say(2, line=_ring(_land(110, 10, 40, 80)))
    plots = farm.plots()
    rows = list(openpyxl.load_workbook(io.BytesIO(drone_plots.to_xlsx(plots, "Test photo")))["Plots"].values)
    outline = rows[0].index("Outline")
    assert [(row[0], row[1], row[outline]) for row in rows[1:]] == [
        (1, None, "Ingabe's, beside one by hand"), (2, None, "By hand"), (3, None, "Ingabe's"), (4, None, "Ingabe's"),
        (5, None, "Ingabe's"), (6, None, "Ingabe's"), ("Field 1", "Nursery", "By hand")]

    path = tmp_path / "plots.zip"
    path.write_bytes(drone_plots.to_shapefile_zip(plots, "plots"))
    assert list(geopandas.read_file(f"zip://{path}")["plot"]) == ["1", "2", "3", "4", "5", "6", "Field 1"]

    field = json.loads(drone_plots.to_geojson(plots))["features"][-1]["properties"]
    assert field["field"] == 1 and field["field_name"] == "Nursery" and "number" not in field and "kept_id" not in field

"""One field, one set of facts (src/services/field_facts.py): the same name, size and count on every surface, and a
kept field's cover and checks carried by the plot that is that field."""

from __future__ import annotations

import types

import pytest

from src.services import count_check, drone_plots, field_facts, field_taps, plant_finder


def _square(west, size=0.001):
    return {"type": "Polygon", "coordinates": [[[west, -2], [west + size, -2], [west + size, -2 + size],
                                                [west, -2 + size], [west, -2]]]}


def _plots(source, *features):
    return types.SimpleNamespace(source=source, geojson={"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": geometry, "properties": {"number": number, "area_ha": area, **extra}}
        for number, geometry, area, extra in features]})


def test_a_field_is_named_and_sized_one_way():
    assert field_facts.name(7, True) == "Field 7" and field_facts.name(7, False) == "Plot 7"
    assert field_facts.name(3, False, "Maize A") == "Maize A · plot 3"  # the reader's own name, with the number to ask by
    said = {area: field_facts.area_said(area) for area in (132.4, 2.34, 0.184, 0.05, 0.039, 0.0052, 0.0004)}
    assert said == {132.4: "132 ha", 2.34: "2.3 ha", 0.184: "0.18 ha", 0.05: "0.05 ha", 0.039: "390 m²", 0.0052: "52 m²",
                    0.0004: "under 10 m²"}
    assert [field_facts.about(n) for n in (0, 95, 163, 702, 4987)] == [0, 95, 160, 700, 5000]
    assert field_facts.plants_said(702) == "about 700 plants" and field_facts.plants_said(1) == "about 1 plant"
    # a count of part of a field never goes without that part, on any surface
    assert field_facts.plants_said(280, 0.4) == "about 280 plants in the 40% of it that can be counted"
    assert field_facts.plants_said(280, 0.999) == "about 280 plants"


def test_two_outlines_are_one_field_when_they_differ_only_in_the_last_decimals():
    a = _square(30.0)
    nudged = {"type": "Polygon", "coordinates": [[[x + 1e-10, y - 1e-10] for x, y in a["coordinates"][0]]]}
    assert field_facts.same_field(a, nudged)  # a trip to the photo's coordinates and back
    assert not field_facts.same_field(a, _square(30.0005))  # half of it elsewhere
    assert not field_facts.same_field(a, _square(31.0))
    bowtie = {"type": "Polygon", "coordinates": [[[30, -2], [30.001, -1.999], [30.001, -2], [30, -1.999], [30, -2]]]}
    assert not field_facts.same_field(a, bowtie)  # a line that crosses itself is compared, not a crash
    assert not field_facts.same_field(a, {"type": "Polygon"})  # nor is a broken record


@pytest.mark.anyio
async def test_a_plot_carries_the_kept_fields_cover_count_and_check(monkeypatch):
    rows = [{"id": "a", "number": 3, "geometry": _square(30.0), "green_cover": {"share": 0.624, "threshold": field_taps.GREEN_THRESHOLD}},
            {"id": "b", "number": 4, "geometry": _square(30.01), "green_cover": {"share": 0.5, "threshold": 0.05}}]
    counts = {"k3": {"number": 3, "plants": 702, "squares_counted": 5, "counted_share": 0.86, "geometry": _square(30.0)},
              "own3": {"number": 3, "plants": 95, "squares_counted": 5, "counted_share": 1.0, "geometry": _square(31.0)},
              "k5": {"number": 5, "plants": 0, "squares_counted": 0, "counted_share": 0.0, "geometry": _square(30.02)}}
    reads: list[str] = []

    async def kept(s3, bucket, key, layer_id):
        return rows

    async def cover_checked(s3, bucket, key):
        return checked["on"]

    async def counted(s3, bucket, key):
        reads.append("counts")
        return counts

    async def summary(s3, bucket, key, layer_id, row):
        return {"said": "In the 1 part of this field checked by hand, the app counted 38 plants."} if row["id"] == "a" else None

    checked = {"on": True}
    monkeypatch.setattr(field_taps, "enabled", lambda: True)
    monkeypatch.setattr(field_taps, "kept", kept)
    monkeypatch.setattr(field_taps, "cover_checked", cover_checked)
    monkeypatch.setattr(plant_finder, "counted", counted)
    monkeypatch.setattr(count_check, "summary", summary)
    plots = _plots(drone_plots.OUTLINED_FIELDS_NAME, (3, _square(30.0), 0.184, {}), (4, _square(30.01), 0.02, {}),
                   (5, _square(30.02), 0.3, {}))
    three, four, five = await field_facts.of_plots(None, "b", "photo", "L1", plots)
    assert reads == ["counts"]  # one read for all the counts, whatever the number of plots
    assert field_facts.said(three) == "Field 3 · 1,840 m² · green cover 62% · about 700 plants in the 86% of it that can be counted"
    assert three.kept_id == "a" and three.counted_share == 0.86 and "checked by hand" in three.checked_said
    # a figure from another rule than today's is not a figure; a field nobody counted has no count
    assert field_facts.said(four) == "Field 4 · 200 m²" and four.kept_id == "b" and four.checked_said is None
    # a plot where nothing could be counted has no count, and a plot that is no kept field has no cover
    assert field_facts.said(five) == "Field 5 · 3,000 m²" and five.kept_id is None
    # on a photo the green rule was not checked on, no cover is said anywhere
    checked["on"] = False
    assert (await field_facts.of_plots(None, "b", "photo", "L1", plots))[0].cover_said is None
    # Ingabe's own plots with the same numbers are not the reader's fields: no cover, no check, and "Plot"
    own = _plots("found", (3, _square(31.0), 0.184, {}), (9, _square(32.0), 1.2, {"field_name": "Block A"}))
    checked["on"] = True
    plot, named = await field_facts.of_plots(None, "b", "photo", "L1", own)
    assert plot.name == "Plot 3" and plot.kept_id is None and plot.cover_said is None and plot.checked_said is None
    assert plot.plants_said == "about 95 plants"  # Plot 3's own count, never that of the reader's Field 3
    assert named.name == "Block A · plot 9" and named.area_said == "1.2 ha"
    # the field panel reads the same facts from the kept fields themselves: no plot set is built for it
    kept_facts = await field_facts.of_kept(None, "b", "photo", "L1")
    assert field_facts.said(kept_facts["a"]) == ("Field 3 · under 10 m² · green cover 62% · about 700 plants in the 86% of it that can be counted")
    assert kept_facts["a"].checked_said and kept_facts["b"].plants_said is None

    # what the photo's kept satellite view says of an outline reaches the plot and the kept field with that outline
    from src.services import field_health, satellite_view
    satellite = {field_health.key_of(_square(30.0)): satellite_view.FieldWords("green plants on 19 Nov (satellite NDVI 0.52)", "74% for 1-10 Dec",
                                                                                   "NDVI 0.52, green plants", "19 Nov"),
                 field_health.key_of(_square(30.01)): satellite_view.FieldWords(None, "71% for 1-10 Dec", None, satellite_view.TOO_SMALL)}
    with_view = await field_facts.of_plots(None, "b", "photo", "L1", plots, satellite=satellite)
    assert field_facts.said(with_view[0]).endswith(" · green plants on 19 Nov (satellite NDVI 0.52)")
    card = field_facts.for_card(with_view[0])
    assert card["on_map"] == {}  # what each map writes on the field, when the satellites' readings are kept (land_maps.words_of_fields)
    assert card["more"].endswith("NDVI 0.52, green plants")  # a row of the list: the figure first, its day on the card
    assert (card["satellite_said"], card["satellite_note"], card["soil_said"], card["soil_note"]) == (
        "NDVI 0.52, green plants", "19 Nov", "74% for 1-10 Dec", satellite_view.SOIL_AROUND)
    # too small for a figure: the card says so, and still says how wet the soil around it is
    small = field_facts.for_card(with_view[1])
    assert (small["satellite_said"], small["satellite_note"], small["soil_said"]) == (None, satellite_view.TOO_SMALL, "71% for 1-10 Dec")
    unseen = field_facts.for_card(with_view[2])  # no view said anything of it
    assert (unseen["satellite_said"], unseen["soil_said"], unseen["soil_note"]) == (None, None, None)
    kept_with_view = await field_facts.of_kept(None, "b", "photo", "L1", satellite=satellite)
    assert kept_with_view["a"].satellite_said == "green plants on 19 Nov (satellite NDVI 0.52)" and kept_with_view["b"].satellite_said is None
    assert kept_facts["a"].satellite_said is None  # and with no view kept, nothing is said

    # the field among the plots Ingabe found is the same field: its name, cover, check and count, whichever of its two
    # numbers it was counted under, and the field panel finds a count made under the other one too
    inner = drone_plots.FIELDS_FROM + 3
    joined = _plots("found", (3, _square(31.0), 0.184, {}), (inner, _square(30.0), 0.184, {"field": 3, "field_name": "Block A"}))
    for number in (3, inner):
        counts["k3"]["number"] = number
        plot, own_field = await field_facts.of_plots(None, "b", "photo", "L1", joined)
        assert plot.name == "Plot 3" and plot.plants_said == "about 95 plants" and plot.kept_id is None
        assert own_field.name == "Block A · field 3" and own_field.number == inner and own_field.kept_id == "a"
        assert own_field.plants_about == 700 and own_field.cover_said == "green cover 62%" and own_field.checked_said
        assert (await field_facts.of_kept(None, "b", "photo", "L1"))["a"].plants_about == 700
    counts["k3"]["number"] = 3

    # one check that cannot be read loses that check, not the field; a counts record that cannot be read, the counts
    async def broken(*_):
        raise RuntimeError("storage is down")

    monkeypatch.setattr(count_check, "summary", broken)
    assert (await field_facts.of_plots(None, "b", "photo", "L1", plots))[0].plants_said.startswith("about 700 plants")
    monkeypatch.setattr(plant_finder, "counted", broken)
    assert field_facts.said((await field_facts.of_plots(None, "b", "photo", "L1", plots))[0]) == "Field 3 · 1,840 m² · green cover 62%"


def test_a_field_the_reader_named_is_said_with_its_name_and_its_number():
    assert field_facts.name(7, True, "Block A") == "Block A · field 7"
    # a name a person gave a field or a plot is laid over it as field_name
    assert field_facts.own_name({"number": 7, "field_name": "Block A"}) == "Block A"
    assert field_facts.own_name({"number": 1}) is None


@pytest.mark.anyio
async def test_a_fields_crops_are_said_the_same_to_sage_the_cards_and_the_panel(monkeypatch):
    async def none(*args):
        return [] if len(args) == 4 else {}

    monkeypatch.setattr(field_taps, "enabled", lambda: False)
    monkeypatch.setattr(plant_finder, "counted", none)
    monkeypatch.setattr(plant_finder, "answer_key", lambda key, feature: "k")
    plots = _plots(drone_plots.OUTLINED_FIELDS_NAME, (3, _square(30.0), 0.184, {}), (4, _square(30.01), 0.2, {}))
    three, four = await field_facts.of_plots(None, "b", "photo", "L1", plots, crops={3: "beans and Irish potato"})
    assert field_facts.said(three) == "Field 3 · 0.18 ha · beans and Irish potato" and four.crops_said is None


def test_the_plots_of_one_photo_are_all_said_in_one_unit():
    """One list read "0.05 ha" beside "490 m²" on Murambi (2026-12-21): square metres when some plot is said so and none
    reaches a hectare, else as each is."""
    def said(*areas):
        facts = [field_facts.FieldFacts(n, f"Plot {n}", a, field_facts.area_said(a)) for n, a in enumerate(areas, 1)]
        return [f.area_said for f in field_facts._in_one_unit(facts)]

    assert said(0.05, 0.049, 0.184) == ["500 m²", "490 m²", "1,840 m²"]
    assert said(0.12, 0.35) == ["0.12 ha", "0.35 ha"]  # none is small enough for square metres
    assert said(0.03, 1.6) == ["300 m²", "1.6 ha"]  # a plot of hectares is not turned into tens of thousands
    assert said() == []

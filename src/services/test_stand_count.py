"""When a plot of a sharp photo gets a number of plants, and how the counts of a photo are said (sharp_plants.no_number,
field_facts, stand_count). The figures are what the counter saw on the 17 plots of the Murambi photo, 21 Dec 2026."""

from __future__ import annotations

import types

import pytest

from src.services import drone_plots, field_facts, field_taps, plant_finder, sharp_plants, stand_count

# plot: (crop plants seen, other green things, plants said to stand there, square metres, bare soil)
MURAMBI = {
    1: (1078, 2911, 1294, 451.1, 0.955), 2: (2847, 4198, 3416, 1038.7, 0.803), 3: (28, 2623, 34, 320.4, 0.759),
    4: (5722, 1696, 6866, 810.7, 0.606), 5: (2842, 2064, 3410, 621.1, 0.757), 6: (184, 3284, 221, 332.0, 0.982),
    7: (11, 4443, 13, 308.0, 0.966), 8: (2928, 2617, 3514, 490.9, 0.555), 9: (4603, 1041, 5524, 631.0, 0.68),
    10: (2879, 924, 3455, 425.6, 0.657), 11: (229, 6606, 275, 417.7, 0.984), 12: (4349, 907, 5219, 669.3, 0.754),
    13: (3269, 1173, 3923, 504.1, 0.947), 14: (1211, 3843, 1453, 440.8, 0.929), 15: (1878, 490, 2254, 285.9, 0.814),
    16: (4591, 380, 5509, 543.1, 0.916), 17: (2236, 1063, 2683, 396.9, 0.838),
}


def _square(number):
    west = 29.0 + number / 1000
    return {"type": "Polygon", "coordinates": [[[west, -2], [west + 5e-4, -2], [west + 5e-4, -1.9995], [west, -1.9995], [west, -2]]]}


def _photo(monkeypatch, *, bare_from_counter=False, plots=MURAMBI):
    """The plots of a sharp photo with their counts kept: (the plot set, what field_facts says of each)."""
    counts = {f"k{n}": {"number": n, "geometry": _square(n), "plants": plants, "seen": seen, "other_green": other,
                        "counted_share": 1.0, "squares_counted": 9, "per_ha": round(plants / m2 * 10_000, -1),
                        "bare_share": bare if bare_from_counter else None, "method": sharp_plants.METHOD}
              for n, (seen, other, plants, m2, bare) in plots.items()}

    async def counted(*_):
        return counts

    monkeypatch.setattr(field_taps, "enabled", lambda: False)
    monkeypatch.setattr(plant_finder, "counted", counted)
    features = [{"type": "Feature", "geometry": _square(n), "properties": {
        "number": n, "area_ha": round(m2 / 10_000, 3), "bare_share": None if bare_from_counter else bare}}
        for n, (_, _, _, m2, bare) in plots.items()]
    return types.SimpleNamespace(source="found", geojson={"type": "FeatureCollection", "features": features})


def test_a_plot_gets_a_number_only_when_most_of_its_green_is_known_to_be_crop():
    why = {n: sharp_plants.no_number(seen, other, bare) for n, (seen, other, _, _, bare) in MURAMBI.items()}
    assert [n for n, reason in why.items() if reason == sharp_plants.TOO_SMALL] == [1, 6, 7, 11, 14]  # seedlings
    assert [n for n, reason in why.items() if reason == sharp_plants.OTHER_GREEN] == [2, 3]
    assert sharp_plants.no_number(1651, 258, 0.922) is None  # the field that was checked by hand first
    assert sharp_plants.no_number(50, 50, 0.99) is None and sharp_plants.no_number(49, 51, 0.99) == sharp_plants.TOO_SMALL
    assert sharp_plants.no_number(0, 0, 1.0) is None  # nothing green at all: no plants, and that is a number
    assert sharp_plants.no_number(10, 90, None) == sharp_plants.OTHER_GREEN  # bareness not known: only what is known


@pytest.mark.anyio
@pytest.mark.parametrize("bare_from_counter", [False, True])
async def test_every_surface_says_why_a_plot_has_no_number_and_never_the_number(monkeypatch, bare_from_counter):
    plots = _photo(monkeypatch, bare_from_counter=bare_from_counter)
    facts = {f.number: f for f in await field_facts.of_plots(None, "b", "photo", "L1", plots)}
    assert field_facts.said(facts[4]) == "Plot 4 · 810 m² · about 6,900 plants"
    assert field_facts.said(facts[6]) == "Plot 6 · 330 m² · plants too small to count yet"
    assert field_facts.said(facts[3]) == "Plot 3 · 320 m² · too much other green to count"
    for n in (1, 2, 3, 6, 7, 11, 14):
        assert facts[n].plants_about is None and facts[n].plants_per_m2 is None and facts[n].counted_share is None
        assert not any(c.isdigit() for c in facts[n].plants_said)
    assert facts[16].plants_per_m2 == pytest.approx(10.14, abs=0.01) and facts[16].no_number is None


@pytest.mark.anyio
async def test_the_counts_of_a_photo_are_said_in_one_sentence_with_a_list_that_is_the_legend(monkeypatch):
    plots = _photo(monkeypatch)
    facts = await field_facts.of_plots(None, "b", "photo", "L1", plots)
    stand = stand_count.of(facts)
    assert stand_count.sentence(stand, "plot") == (
        "The 10 plots counted hold about 2,300 to 6,900 plants each: 7 to 9 a square metre in most of them.")
    assert [f.number for f in stand_count.fewest(stand)] == [5]
    shown = stand_count.plot_list(stand)
    assert [(r["number"], r["rate"], r["value"]) for r in shown["rows"]][:3] == [(16, "10", "5,500"), (9, "9", "5,500"), (4, "8", "6,900")]
    assert [r["share"] for r in shown["rows"]] == sorted((r["share"] for r in shown["rows"]), reverse=True)
    assert shown["rows"][0]["share"] == 1.0 and shown["rows"][-1]["number"] == 5
    assert [(a["label"], [p["number"] for p in a["plots"]]) for a in shown["apart"]] == [
        ("Plants too small to count yet", [1, 6, 7, 11, 14]), ("Too much other green to count", [2, 3])]
    # on the land: the plants of a counted plot and the colour of its row; else why not, with no colour
    drawn = {f["properties"]["number"]: f["properties"] for f in
             stand_count.on_the_photo(stand, plots.geojson["features"], {4: "Plot 4 · 0.08 ha"})["features"]}
    assert drawn[4]["said"] == "6,900" and drawn[4]["label"] == "Plot 4 · 0.08 ha"
    assert drawn[4]["share"] == next(r["share"] for r in shown["rows"] if r["number"] == 4)
    assert drawn[7]["said"] == "too small" and drawn[2]["said"] == "other green" and "share" not in drawn[7]
    assert "share" not in plots.geojson["features"][0]["properties"]  # the photo's own plots are not changed


def test_few_plots_are_all_said_and_none_counted_says_why():
    def plot(number, rate=None, why=None):
        return field_facts.FieldFacts(number=number, name=f"Field {number}", area_ha=0.02, area_said="200 m²",
                                      plants_about=field_facts.about(round(rate * 200)) if rate else None, plants_per_m2=rate, no_number=why)

    said = lambda *plots: stand_count.sentence(stand_count.of(plots), "field")  # noqa: E731
    assert said(plot(1, 9.2)) == "Field 1 holds about 1,800 plants: 9 a square metre."
    assert said(plot(1, 9.2), plot(2, 5.4), plot(3, 2.44)) == (
        "The 3 fields counted hold about 490 to 1,800 plants each: 2.4 to 9 a square metre.")
    assert said(plot(1, 0.005)) == "Field 1 holds about 1 plant: 0 a square metre."
    assert said(plot(1, why="too_small")) == "The plants are too small to count yet."
    assert said(plot(1, why="other_green")) == "There is too much other green to count the plants."
    assert said(plot(1, why="too_small"), plot(2, why="other_green")) == "No field can be counted yet."
    assert said(plot(1)) is None and stand_count.fewest(stand_count.of([plot(1, 9.0), plot(2, 1.0)])) == []


def test_a_photo_with_no_plant_on_it_is_said_and_does_not_fail():
    empty = field_facts.FieldFacts(number=1, name="Plot 1", area_ha=0.02, area_said="200 m²", plants_about=0,
                                   plants_said="about 0 plants", plants_per_m2=0.0)
    stand = stand_count.of([empty])
    assert stand_count.sentence(stand, "plot") == "Plot 1 holds about 0 plants: 0 a square metre."
    assert stand_count.plot_list(stand)["rows"][0]["share"] == 0.0


def test_the_bare_soil_the_counter_keeps_is_the_plots_own(tmp_path):
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin
    from shapely.geometry import box, mapping, shape
    from shapely.ops import transform as reproject
    from pyproj import Transformer

    path, side = tmp_path / "photo.tif", 200
    rgb = np.empty((3, side, side), "uint8")
    rgb[:] = np.array((196, 158, 118), "uint8")[:, None, None]  # soil
    rgb[:, :50] = np.array((70, 150, 55), "uint8")[:, None, None]  # a green quarter
    with rasterio.open(path, "w", driver="GTiff", width=side, height=side, count=3, dtype="uint8", crs="EPSG:32735",
                       transform=from_origin(830000, 9810000, 0.5, 0.5)) as ds:
        ds.write(rgb)
    outline = box(830000, 9810000 - 100, 830100, 9810000)
    wgs84 = reproject(Transformer.from_crs("EPSG:32735", "EPSG:4326", always_xy=True).transform, outline)
    with rasterio.open(path) as ds:
        own = drone_plots.bare_share(ds, shape(mapping(wgs84)))
        assert own == pytest.approx(0.75, abs=0.02)
        assert drone_plots.bare_share(ds, box(31, -1, 31.001, -0.999)) is None  # off the photo

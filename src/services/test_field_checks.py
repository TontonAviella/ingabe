"""Field checks: the crop people found in a plot replaces the model's and scores it."""

from __future__ import annotations

import asyncio

import pytest

from src.services import drone_plots, drone_vision, field_checks
from src.services.test_farm_records import _FakeS3


def _survey(crops):
    looks = {n: drone_vision._look(n, {"main_crop": c, "other_crops": [], "stage": "young", "crop_cover_percent": 50,
                                       "weeds": "few", "problems": [], "note": "", "confidence": "medium"})
             for n, c in crops.items()}
    return drone_vision.Survey(looks=looks, plots=len(looks), model="m", done_at="t", cost_usd=0.0)


class _Plots:
    def __init__(self, source="found", found_at="2026-10-01T00:00:00"):
        self.source, self.found_at = source, found_at


def test_checks_are_kept_per_project_and_plot_set_and_a_later_check_replaces_an_earlier_one():
    s3 = _FakeS3()
    found = field_checks.plot_set_id("cog/a.tif", _Plots())
    asyncio.run(field_checks.add_check(s3, "b", "PfarmA", found, 3, "maize"))
    checks = asyncio.run(field_checks.add_check(s3, "b", "PfarmA", found, 3, "cassava"))
    assert {n: c.crop for n, c in checks.items()} == {3: "cassava"}
    with pytest.raises(ValueError):
        asyncio.run(field_checks.add_check(s3, "b", "PfarmA", found, 4, "unsure"))


def test_checks_never_cross_projects_partners_or_plot_sets():
    """Identical photos share one optimised file across partners; their checks must not follow it (audit R1-7),
    and a check must not land on a different polygon with the same number (R1-24)."""
    s3 = _FakeS3()
    found = field_checks.plot_set_id("cog/shared.tif", _Plots())
    asyncio.run(field_checks.add_check(s3, "b", "PpartnerA", found, 7, "maize"))
    assert asyncio.run(field_checks.load_checks(s3, "b", "PpartnerB", found)) == {}  # same photo, other project
    own_map = field_checks.plot_set_id("cog/shared.tif", _Plots(source="map:Lfields@3"))
    assert asyncio.run(field_checks.load_checks(s3, "b", "PpartnerA", own_map)) == {}  # same project, other plots
    assert asyncio.run(field_checks.load_checks(s3, "b", None, found)) == {}  # no project, no checks
    with pytest.raises(ValueError):
        asyncio.run(field_checks.add_check(s3, "b", "", found, 1, "maize"))


def test_a_persons_field_keeps_its_crop_among_the_plots_it_joined():
    """Field 1 joined the plots Ingabe found (plot_corrections): what grows there is read and kept where the field panel
    keeps it, so both always say the same, and Plot 1 is other land."""
    s3 = _FakeS3()
    plots = drone_plots.PlotSet(geojson={"features": [{"properties": {"number": 1}},
                                                      {"properties": {"number": drone_plots.FIELDS_FROM + 1, "field": 1}}]},
                                found_at="t", seconds=0, source="found", read_m_per_px=0.5)
    own, found = field_checks.outlined_set_id("cog/a.tif", "L1"), field_checks.plot_set_id("cog/a.tif", plots)
    asyncio.run(field_checks.add_check(s3, "b", "P", own, 1, "beans"))  # as the field panel keeps it
    asyncio.run(field_checks.add_check(s3, "b", "P", found, 1, "maize"))
    read = asyncio.run(field_checks.of_plots(s3, "b", "P", "cog/a.tif", plots, "L1"))
    assert field_checks.said_of(read) == {1: "maize", drone_plots.FIELDS_FROM + 1: "beans"}
    assert read[drone_plots.FIELDS_FROM + 1].number == drone_plots.FIELDS_FROM + 1
    plot, field = plots.plots()
    assert field_checks.kept_under("cog/a.tif", plots, "L1", plot) == (found, 1)
    assert field_checks.kept_under("cog/a.tif", plots, "L1", field) == (own, 1)


def test_what_was_said_of_a_plot_taken_off_counts_for_nothing_until_it_is_back():
    s3, (one, two) = _FakeS3(), ({"properties": {"number": 1}}, {"properties": {"number": 2}})

    def read(*on_map) -> dict[int, str]:
        plots = drone_plots.PlotSet(geojson={"features": list(on_map)}, found_at="t", seconds=0, source="found", read_m_per_px=0.5)
        return field_checks.said_of(asyncio.run(field_checks.of_plots(s3, "b", "P", "cog/a.tif", plots, "L1")))

    found = field_checks.plot_set_id("cog/a.tif", _Plots(found_at="t"))
    for number, crop in ((1, "maize"), (2, "beans")):
        asyncio.run(field_checks.add_check(s3, "b", "P", found, number, crop))
    assert read(one, two) == {1: "maize", 2: "beans"}
    assert read(one) == {1: "maize"}  # "2 plots checked on the ground" was said of one plot
    assert read(one, two) == {1: "maize", 2: "beans"}


def test_a_persons_word_counts_for_a_plot_nobody_looked_at():
    survey = field_checks.apply(_survey({1: "maize"}), {2: field_checks.Check(2, "beans", "t", also=("maize",))})
    assert (survey.looks[2].main_crop, survey.looks[2].other_crops, survey.looks[2].stage) == ("beans", ["maize"], None)
    assert survey.looks[1].main_crop == "maize" and field_checks.apply(None, {}) is None


def test_the_model_is_scored_only_where_it_named_a_crop():
    survey = _survey({1: "maize", 2: "cassava", 3: "unsure"})
    checks = {n: field_checks.Check(n, "maize", "t") for n in (1, 2, 3)}
    record = field_checks.model_record(survey, checks)
    assert (record.right, record.named, record.unsure) == (1, 2, 1) and record.share == 0.5
    applied = field_checks.apply(survey, checks)
    assert {n: look.main_crop for n, look in applied.looks.items()} == {1: "maize", 2: "maize", 3: "maize"}


def test_a_mixed_plot_keeps_its_crops_and_teaches_and_scores_nothing():
    s3 = _FakeS3()
    found = field_checks.plot_set_id("cog/a.tif", _Plots())
    asyncio.run(field_checks.add_check(s3, "b", "P", found, 3, "beans", ["irish_potato", "beans"]))
    asyncio.run(field_checks.add_check(s3, "b", "P", found, 4, "maize"))
    checks = asyncio.run(field_checks.load_checks(s3, "b", "P", found))
    assert checks[3].crops == ("beans", "irish_potato") and checks[4].crops == ("maize",)
    assert field_checks.examples(checks) == {4: "maize"}  # a mixture is never an example of beans
    survey = _survey({3: "beans", 4: "maize"})
    record = field_checks.model_record(survey, checks)
    assert (record.right, record.named, record.unsure) == (1, 1, 0)  # naming one crop of two is no right answer
    assert field_checks.apply(survey, checks).looks[3].other_crops == ["irish_potato"]
    assert asyncio.run(field_checks.said_by_plot(s3, "b", "P", found)) == {3: "beans and Irish potato", 4: "maize"}
    assert asyncio.run(field_checks.remove_check(s3, "b", "P", found, 3)) == {4: checks[4]}


def test_what_cannot_be_said_of_a_plot_is_refused():
    s3 = _FakeS3()
    for main, also in (("fallow_or_bare", ["maize"]), ("maize", ["woodlot"]), ("maize", ["unsure"]),
                       ("maize", ["beans", "cassava", "banana", "sorghum"])):
        with pytest.raises(ValueError):
            asyncio.run(field_checks.add_check(s3, "b", "P", "set", 1, main, also))


def test_a_check_kept_before_crops_could_be_mixed_still_reads_and_replaces_the_looks_guess():
    import json
    s3 = _FakeS3()
    key = field_checks._key("P", "set")
    asyncio.run(s3.put_object(Bucket="b", Key=key, Body=json.dumps({"checks": [{"number": 1, "crop": "maize", "at": "t"}]}).encode(),
                              ContentType="application/json"))
    checks = asyncio.run(field_checks.load_checks(s3, "b", "P", "set"))
    assert checks[1].crops == ("maize",)
    look = drone_vision._look(1, {"main_crop": "beans", "other_crops": ["maize", "cassava"], "stage": "young", "crop_cover_percent": 50,
                                  "weeds": "few", "problems": [], "note": "", "confidence": "medium"})
    survey = drone_vision.Survey(looks={1: look}, plots=1, model="m", done_at="t", cost_usd=0.0)
    assert field_checks.apply(survey, checks).looks[1].other_crops == []


def test_a_square_is_a_reference_only_from_a_plot_of_one_crop(monkeypatch):
    kept = []

    async def add_reference(s3, bucket, scope, crop, picture, source):
        kept.append(crop)

    monkeypatch.setattr(drone_vision, "closeup_of_plot", lambda url, feature: b"jpg")
    monkeypatch.setattr(drone_vision, "add_reference", add_reference)
    s3 = _FakeS3()

    def keep(number, crops):
        return asyncio.run(field_checks.keep(s3, "b", "P", "set", {"properties": {"number": number}}, crops, "scope", "url"))

    keep(1, ["beans", "irish_potato"])
    keep(2, ["fallow_or_bare"])
    keep(3, ["beans"])
    assert kept == ["beans"]

    def broken(url, feature):
        raise IndexError("no whole square in this field")

    monkeypatch.setattr(drone_vision, "closeup_of_plot", broken)
    assert keep(4, ["maize"])[4].crop == "maize"  # a field too small for a square keeps the person's answer

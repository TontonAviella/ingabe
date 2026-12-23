"""One set of plots for a photo, whoever drew each of them."""

import json

import pytest

from src.services import photo_plots


def _square(west: float, south: float) -> dict:
    return {"type": "Polygon", "coordinates": [[[west, south], [west + 0.001, south], [west + 0.001, south + 0.001],
                                                [west, south + 0.001], [west, south]]]}


@pytest.mark.anyio
async def test_a_persons_fields_alone_are_read_for_a_question_about_one_of_them_only(monkeypatch):
    """"Field 7" is found by its own number, for Sage. The answers are never about a person's fields alone: since 22 Dec
    2026 those are among the plots of the photo, and the choice that left every other plot out is gone."""
    from src.services import drone_plots, field_taps
    from src.services.test_farm_records import _FakeS3

    s3, metadata, asked = _FakeS3(), {"cog_key": "photo.tif"}, []

    async def measured(_s3, _bucket, key, version, url, drawn, name):
        asked.append((key, version, name, [one.number for one in drawn]))
        return drone_plots.PlotSet(geojson={"type": "FeatureCollection", "features": []}, found_at="t", seconds=1.0,
                                   source=name, read_m_per_px=0.1)

    async def forgotten(*_):
        return None

    monkeypatch.setattr(drone_plots, "load_drawn", measured)
    monkeypatch.setattr(drone_plots, "forget_version", forgotten)
    monkeypatch.setenv("FIELD_TAPS", "1")
    fields = lambda: photo_plots.outlined_plots(s3, "b", "layer-1", metadata, "cog")  # noqa: E731
    assert await fields() is None and asked == []  # no field outlined

    rows = [{"id": "a", "number": 3, "geometry": _square(30.42, -1.70)}, {"id": "b", "number": 7, "geometry": _square(30.43, -1.69)}]
    keep = lambda: s3.objects.__setitem__(  # noqa: E731
        field_taps._kept_key("photo.tif", "layer-1"), json.dumps({"outlines": rows, "next_number": 8}).encode())
    keep()
    assert (await fields()).source == drone_plots.OUTLINED_FIELDS_NAME
    assert asked[-1][0] == "photo.tif" and asked[-1][3] == [3, 7]  # each under its own field number

    rows[1]["geometry"] = _square(30.431, -1.69)  # a moved line makes a new set of plots
    keep()
    await fields()
    assert asked[-1][1] != asked[-2][1]

    monkeypatch.delenv("FIELD_TAPS")
    assert await fields() is None  # the switch is off


@pytest.mark.anyio
@pytest.mark.parametrize("stored", [None, "found", "outlined-fields", "Lcooperative"])
async def test_a_photo_has_one_set_of_plots_whatever_was_chosen_for_it_once(monkeypatch, stored):
    """Until 22 Dec 2026 a person could make the photo's plots their own map, or their own fields alone, for everyone who
    opens it. A photo's record can still say so: nothing reads it."""
    from src.services import drone_plots, plot_corrections

    found, metadata = object(), {"cog_key": "photo.tif", **({"plot_map_layer_id": stored} if stored else {})}
    asked = []

    async def load_plots(_s3, _bucket, key):
        asked.append(key)
        return found if len(asked) == 1 else None

    async def as_left(_s3, _bucket, key, layer_id, plots, url):
        return (key, layer_id, plots, url)

    monkeypatch.setattr(drone_plots, "load_plots", load_plots)
    monkeypatch.setattr(plot_corrections, "as_left", as_left)
    current = lambda: photo_plots.current_plots(None, "b", "layer-1", metadata, "cog")  # noqa: E731
    assert await current() == ("photo.tif", "layer-1", found, "cog")
    assert await current() is None  # none looked for yet


def test_checks_stay_with_outlined_fields_but_not_with_plots_found_again():
    import dataclasses

    from src.services import drone_plots, field_checks

    found = drone_plots.PlotSet(geojson={"type": "FeatureCollection", "features": []}, found_at="2026-11-13T08:00:00+00:00",
                                seconds=1.0, source="found", read_m_per_px=0.1)
    later = dataclasses.replace(found, found_at="2026-11-13T09:00:00+00:00")
    # plots Ingabe found again are new polygons under old numbers: their checks must not carry over
    assert field_checks.checks_set_id("photo.tif", found) != field_checks.checks_set_id("photo.tif", later)
    assert field_checks.checks_set_id("photo.tif", found) == field_checks.plot_set_id("photo.tif", found)
    # a kept field's number is never reused: its checks stay when other fields come and go
    fields = dataclasses.replace(found, source=drone_plots.OUTLINED_FIELDS_NAME)
    fields_later = dataclasses.replace(later, source=drone_plots.OUTLINED_FIELDS_NAME)
    assert (field_checks.checks_set_id("photo.tif", fields, "layer-1")
            == field_checks.checks_set_id("photo.tif", fields_later, "layer-1"))
    assert field_checks.checks_set_id("photo.tif", fields, "layer-1") != field_checks.checks_set_id("other.tif", fields, "layer-1")
    # the fields belong to one photo layer: a copy of the photo has other fields under the same numbers
    assert field_checks.checks_set_id("photo.tif", fields, "layer-1") != field_checks.checks_set_id("photo.tif", fields, "layer-2")
    with pytest.raises(ValueError, match="belong to a photo layer"):
        field_checks.checks_set_id("photo.tif", fields)
    # everything measured from pixels (bare spots, fingerprints) still follows the exact version of the plots
    assert field_checks.plot_set_id("photo.tif", fields) != field_checks.plot_set_id("photo.tif", fields_later)


def _set(*rows: tuple[int, str | None], source: str = "found", taken_off: tuple[int, ...] = ()):
    from src.services import drone_plots

    return drone_plots.PlotSet(
        geojson={"type": "FeatureCollection", "features": [
            {"type": "Feature", "geometry": _square(30.42 + n / 100, -1.70),
             "properties": {"number": n, "area_ha": 0.1, **({"field_name": name} if name else {})}} for n, name in rows]},
        found_at="t", seconds=1.0, source=source, read_m_per_px=0.1, taken_off=taken_off)


@pytest.fixture
def land(monkeypatch):
    """Plots 1 to 3 of a photo, one of them named, and two fields a person outlined."""
    from src.services import drone_plots

    state = {"plots": _set((1, None), (2, "Terrace"), (3, None), taken_off=(4,)),
             "own": _set((1, None), (2, "Nursery"), source=drone_plots.OUTLINED_FIELDS_NAME)}

    async def plots(*_, **__):
        return state["plots"]

    async def own(*_, **__):
        return state["own"]

    monkeypatch.setattr(photo_plots, "current_plots", plots)
    monkeypatch.setattr(photo_plots, "outlined_plots", own)
    return state


@pytest.mark.anyio
async def test_a_number_is_a_plot_or_a_persons_field_as_asked_and_a_wrong_one_says_which_there_are(land):
    ask = lambda number, mine: photo_plots.asked_for("s3", "b", "L1", {}, "cog", number, mine)  # noqa: E731
    plot, field = await ask(2, False), await ask(2, True)
    assert plot.feature is land["plots"].geojson["features"][1] and field.feature is land["own"].geojson["features"][1]
    assert "Terrace" in plot.name and "Nursery" in field.name
    assert (await ask(9, True)).why_not == "The person outlined no Field 9 on this photo (their fields: 1, 2)."
    assert (await ask(4, False)).why_not.startswith("Plot 4 is taken off") and "(plots 1-3)" in (await ask(9, False)).why_not
    land["own"] = None
    assert "outlined no field" in (await ask(1, True)).why_not


@pytest.mark.anyio
@pytest.mark.parametrize("text, found", [
    ("is the soil wet in Nursery on this photo?", (2, True)), ("is the soil wet in the terrace?", (2, False)),
    ("is the soil wet here?", None), ("are the nurserymen happy?", None)])
async def test_the_farms_own_name_for_a_field_says_which_one_a_question_is_about(land, text, found):
    assert await photo_plots.named_in(text, "s3", "b", "L1", {}, "cog") == found


@pytest.mark.anyio
@pytest.mark.parametrize("text, found", [
    ("How healthy is the maize on this photo?", None), ("how healthy is the maize field?", (1, True)),
    ("is field Maize wet?", (1, True)), ("which plants near the house are weak?", None)])
async def test_a_field_named_after_its_crop_is_not_meant_by_every_question_about_that_crop(land, text, found):
    land["own"] = _set((1, "Maize"), (2, "House"))
    assert await photo_plots.named_in(text, "s3", "b", "L1", {}, "cog") == found


@pytest.mark.anyio
async def test_a_name_two_fields_share_names_neither(land):
    land["own"] = _set((1, "Nursery"), (2, "Nursery"))
    assert await photo_plots.named_in("how is Nursery?", "s3", "b", "L1", {}, "cog") is None

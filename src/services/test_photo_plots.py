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

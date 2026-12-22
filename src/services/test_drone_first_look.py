"""Drone first look: where the field is weak, said in words anyone can read."""

from __future__ import annotations

import dataclasses
import numpy as np
import pytest

from src.services import drone_first_look as fl
from src.services.grvi import warm_light


def _field(weak_rows=slice(0, 30), weak_cols=slice(60, 90), size=90):
    """Green everywhere (G > R), red-dominant (low green) in one block; north is row 0."""
    red = np.full((size, size), 60.0)
    green = np.full((size, size), 110.0)
    red[weak_rows, weak_cols] = 120.0
    green[weak_rows, weak_cols] = 100.0
    return np.ma.masked_array(red), np.ma.masked_array(green)


def test_a_weak_north_east_corner_is_found():
    g = fl.measure_greenness(*_field())
    assert g is not None
    assert [z.name for z in g.hotspots] == ["north-east"]
    assert g.low_share == pytest.approx(1 / 9, abs=0.01)


def test_an_even_field_has_no_weak_part():
    red, green = _field(weak_rows=slice(0, 0))
    g = fl.measure_greenness(red, green)
    assert g.hotspots == [] and g.uniform and g.low_share == 0


def test_nodata_is_not_counted_as_bare():
    red, green = _field(weak_rows=slice(0, 0))
    mask = np.zeros(red.shape, bool)
    mask[:, :45] = True  # left half outside the photo
    g = fl.measure_greenness(np.ma.masked_array(red, mask), np.ma.masked_array(green, mask))
    assert g.low_share == 0 and g.valid_pct == pytest.approx(50, abs=1)
    assert g.hotspots == []


def test_an_empty_image_gives_nothing():
    red = np.ma.masked_all((10, 10))
    assert fl.measure_greenness(red, red) is None


def test_place_names_take_the_largest_unit_per_level():
    units = {"cell": [{"name": "Kabarama"}], "sector": [{"name": "Ruhango"}, {"name": "Kinazi"}],
             "district": [{"name": "Ruhango"}], "village": [{"name": "X"}]}
    assert fl.place_name(units) == "Kabarama cell, Ruhango sector, Ruhango district"
    assert fl.place_name({}) is None


def _look():
    return fl.FirstLook(layer_name="Cyampirita", place="Kabarama cell, Ruhango sector, Ruhango district",
                        area_ha=4.2, resolution_cm=3.0, green=fl.measure_greenness(*_field()))


def test_the_first_message_says_where_to_walk_in_plain_words():
    text = fl.compose(_look())
    assert "Kabarama cell" in text and "4.2 ha" in text and "**north-east** part looks less green" in text
    assert "Most of the field" in text  # 4.2 ha is a field
    # until 2026-12-22 an agronomist, and whoever never chose a role, got "mean 0.244, p10 to p90 0.091 to 0.294" instead
    assert "GRVI" not in text and "p10" not in text and "Method" not in text


class _Conn:
    def __init__(self, owned=None, latest=None):
        self.owned, self.latest, self.created = owned, latest, []

    async def fetchval(self, sql, *args):
        if sql.startswith("SELECT id FROM conversations WHERE id"):
            return self.owned
        if sql.startswith("SELECT id FROM conversations"):
            return self.latest
        self.created.append(args)
        return 99


@pytest.mark.anyio
async def test_the_first_look_goes_to_the_open_chat_else_the_latest_else_a_new_one():
    assert await fl.conversation_for_upload(_Conn(owned=5, latest=7), "P1", "u", 5, "t") == 5
    assert await fl.conversation_for_upload(_Conn(owned=None, latest=7), "P1", "u", 5, "t") == 7  # not theirs
    conn = _Conn()
    assert await fl.conversation_for_upload(conn, "P1", "u", None, "Drone image: Cyampirita") == 99
    assert conn.created == [("P1", "u", "Drone image: Cyampirita")]


def test_a_big_patchy_photo_is_an_area_with_mixed_patches_and_a_greenest_part():
    size = 90
    rng = np.random.default_rng(0)
    red = np.full((size, size), 60.0)
    green = np.full((size, size), 110.0)
    speckle = rng.random((size, size)) < 0.45
    speckle[30:60, 60:90] = rng.random((30, 30)) < 0.1  # east: far fewer low-green pixels
    red[speckle], green[speckle] = 120.0, 100.0
    look = fl.FirstLook(layer_name="x", place=None, area_ha=124.0, resolution_cm=3.0,
                        green=fl.measure_greenness(np.ma.masked_array(red), np.ma.masked_array(green)))
    text = fl.compose(look)
    assert "Most of the area" in text and "mixed all over the area" in text and "**east** part is the greenest" in text


def test_in_golden_sun_the_first_look_says_so_and_judges_no_green():
    """Murambi, 2026-12-16: a farm full of crops was called mostly bare, because warm light reddens leaves."""
    look = dataclasses.replace(_look(), warm_light=True)
    text = fl.compose(look)
    assert "warm, low sun" in text and "Kabarama cell" in text
    assert not any(word in text for word in ("bare or dry", "less green", "GRVI", "%"))


def test_warm_light_is_read_off_the_brightest_surfaces_not_off_the_soil():
    rng = np.random.default_rng(0)
    ground = np.stack([rng.uniform(90, 130, (100, 100)), rng.uniform(80, 120, (100, 100)), rng.uniform(40, 60, (100, 100))])
    ground[:, :5] = np.array([235, 233, 228])[:, None, None]  # pale roofs and paths: 5% of the photo
    assert not warm_light(*ground)  # red soil in white light
    sunset = ground * np.array([1.0, 0.85, 0.6])[:, None, None]
    assert warm_light(*sunset)
    filled = sunset.copy()
    filled[:, 60:] = 255  # white filling round the same map hides nothing
    assert warm_light(*filled)
    hidden = np.ma.masked_all((10, 10))
    assert not warm_light(hidden, hidden, hidden)
    edge = np.ma.array(sunset[0], mask=np.zeros((100, 100), bool))
    edge[:50] = np.ma.masked  # the empty part of a photo counts for nothing
    assert warm_light(edge, np.ma.array(sunset[1], mask=edge.mask), np.ma.array(sunset[2], mask=edge.mask)) == \
        warm_light(*sunset[:, 50:])


def test_a_point_is_named_by_its_hexagons_admin_units_or_not_at_all(monkeypatch):
    asked = []

    async def units(conn, cell):
        asked.append(cell)
        return {"units": {"cell": [{"name": "Kabarama"}], "sector": [{"name": "Ruhango"}],
                          "district": [{"name": "Ruhango"}]}}

    monkeypatch.setattr(fl, "admin_units_for_hexagon", units)
    import asyncio
    assert asyncio.run(fl.place_at(None, -2.22, 29.78)) == "Kabarama cell, Ruhango sector, Ruhango district"
    assert len(asked) == 1 and asked[0] == fl.h3.latlng_to_cell(-2.22, 29.78, 9)

    async def outside(conn, cell):
        raise LookupError("no admin unit here")

    monkeypatch.setattr(fl, "admin_units_for_hexagon", outside)
    assert asyncio.run(fl.place_at(None, 0.35, 32.58)) is None  # outside Rwanda: the caller says where another way

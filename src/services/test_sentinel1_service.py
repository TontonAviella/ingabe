"""Radar passes over a field (src/services/sentinel1_service.py), read from small files made here."""

from __future__ import annotations

import math
from datetime import date

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from src.services import planetary_store, sentinel1_service as s1

ZONE = "EPSG:32735"


def test_the_radars_light_is_averaged_before_it_is_said_in_decibels(tmp_path, monkeypatch):
    monkeypatch.setattr(planetary_store, "signed", lambda href: href)
    monkeypatch.setattr(s1.raster_process, "run", lambda work, *args: work(*args))
    rows = np.full((40, 40), .01, np.float32)  # every second row is ten times as bright, and one corner was not seen (0)
    rows[::2] = .1
    rows[:4, :4] = 0
    path = str(tmp_path / "vv.tif")
    with rasterio.open(path, "w", driver="GTiff", width=40, height=40, count=1, dtype="float32", crs=ZONE,
                       transform=from_origin(800_000, 9_780_000, 10, 10)) as out:
        out.write(rows, 1)
    seen = s1.Pass(date(2026, 1, 1), "ascending 1", (str(tmp_path / "none.tif"), path)).vv_db(
        s1.Frame(ZONE, from_origin(800_000, 9_780_000, 20, 20), 20, 20))
    assert seen[10, 10] == pytest.approx(10 * math.log10(.055), abs=.01)  # the mean of the decibels would say -15
    assert np.isnan(seen[0, 0]) and np.isfinite(seen).sum() == 20 * 20 - 4


def test_two_pictures_of_one_pass_are_one_and_an_archive_that_is_away_is_not_no_pass(monkeypatch):
    def item(when, orbit, href):
        return {"properties": {"datetime": when, "sat:orbit_state": "ascending", "sat:relative_orbit": orbit}, "assets": {"vv": {"href": href}}}

    found = [item("2026-01-13T16:10:00Z", 21, "b"), item("2026-01-13T16:09:35Z", 21, "a"), item("2026-01-01T03:40:00Z", 7, "c")]
    monkeypatch.setattr(s1, "_search_items", lambda *args, **kwargs: found)
    place, days = (30, -2, 30.1, -1.9), (date(2026, 1, 1), date(2026, 1, 20))
    assert [(one[0], one[2]) for one in map(tuple, s1.passes(place, *days))] == [(date(2026, 1, 1), ("c",)), (date(2026, 1, 13), ("a", "b"))]
    monkeypatch.setattr(s1, "_search_items", lambda *args, **kwargs: None)
    assert s1.passes(place, *days) is None

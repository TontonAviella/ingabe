"""The night's run over the drone photos of farm projects: which photos, and what one night does."""

from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any

from src.services import satellite_ahead as ahead
from src.services import satellite_view as sv

TODAY = date(2026, 11, 23)
BOX = [30.41749, -1.7009, 30.43148, -1.69289]
READY = {"cog_status": "ready", "cog_key": "cog/x.tif"}


def test_only_finished_photos_with_a_place_on_the_map_are_taken_and_a_shared_box_once():
    rows: list[tuple[Any, ...]] = [
        ("Lphoto000001", BOX, READY),
        ("Lphoto000002", BOX, json.dumps(READY)),  # the same photo on another map; psycopg2 may hand metadata as text
        ("Lphoto000003", [30.5, -1.8, 30.51, -1.79], READY),
        ("Lmaking00001", [30.6, -1.8, 30.61, -1.79], {"cog_status": "processing"}),
        ("Lmast0000001", [0, 0, 4000, 3000], {**READY, "crs_missing": True}),  # a phone picture: no place on the map
        ("Lnobounds001", None, READY),
        ("Lnometa00001", [30.7, -1.8, 30.71, -1.79], None),
    ]
    assert ahead.photo_boxes(rows) == [("Lphoto000001", BOX), ("Lphoto000003", [30.5, -1.8, 30.51, -1.79])]


def test_the_photos_come_from_maps_of_farm_projects_that_are_not_deleted():
    sql = " ".join(ahead.PHOTOS_SQL.split())
    assert "l.type = 'raster'" in sql and "l.layer_id = ANY(m.layers)" in sql
    assert "m.soft_deleted_at IS NULL" in sql and "p.soft_deleted_at IS NULL" in sql
    assert "p.industry = ANY(%s)" in sql and ahead.FARM_INDUSTRIES == ["agriculture"]
    assert "m.id = p.maps[array_upper(p.maps, 1)]" in sql  # the project's newest map, not its older versions


def test_a_night_refreshes_each_photo_counts_what_happened_and_goes_on_past_a_failure():
    photos = [("L1", [30.0, -2.0, 30.01, -1.99]), ("L2", [30.1, -2.0, 30.11, -1.99]),
              ("L3", [30.2, -2.0, 30.21, -1.99]), ("L4", [30.3, -2.0, 30.31, -1.99])]
    asked = []

    def refresh(box, today):
        asked.append((box, today))
        if box[0] == 30.1:
            raise OSError("cache volume full")
        return sv.MADE if box[0] == 30.0 else sv.NOTHING_NEW

    night = ahead.make_ahead(photos, TODAY, refresh=refresh, clock=lambda: 0.0)
    assert [box for box, _ in asked] == [box for _, box in photos] and {day for _, day in asked} == {TODAY}
    assert night == {"photos": 4, "fresh": 3, "done": {"made": 1, "nothing new": 2}, "failed": ["L2"], "not_reached": 0,
                     "seconds": 0.0}


def test_a_night_stops_at_its_time_budget_and_says_how_many_photos_it_did_not_reach():
    photos = [(f"L{i}", [30.0 + i / 10, -2.0, 30.01 + i / 10, -1.99]) for i in range(5)]
    ticks = iter(range(0, 10_000, 40))  # each look at the clock is 40 seconds on

    night = ahead.make_ahead(photos, TODAY, refresh=lambda box, today: sv.MADE, clock=lambda: float(next(ticks)), budget_s=100)
    # the clock reads 0 at the start, then 40, 80, 120 before each photo: two photos are made, three are left
    assert night["done"] == {"made": 2} and night["not_reached"] == 3 and night["photos"] == 5 and night["fresh"] == 2


def test_no_photos_is_a_quiet_night():
    assert ahead.make_ahead([], TODAY, refresh=lambda box, today: sv.MADE, clock=lambda: 0.0) == {
        "photos": 0, "fresh": 0, "done": {}, "failed": [], "not_reached": 0, "seconds": 0.0}


def test_a_night_that_left_no_photo_fresh_says_so_even_when_nothing_raised():
    photos = [("L1", [30.0, -2.0, 30.01, -1.99]), ("L2", [30.1, -2.0, 30.11, -1.99])]
    # the search is down, or the cache volume cannot be written: refresh raises nothing, and nothing is fresh
    for outcome in (sv.NOT_CHECKED, sv.NOT_KEPT, sv.NOT_WHOLE, sv.TOO_WIDE):
        night = ahead.make_ahead(photos, TODAY, refresh=lambda box, today, o=outcome: o, clock=lambda: 0.0)
        assert night["fresh"] == 0 and night["failed"] == [] and night["done"] == {outcome: 2}
    # a new pass that could not be read leaves the older view fresh: that photo is served
    kept = ahead.make_ahead(photos, TODAY, refresh=lambda box, today: sv.KEPT_OLDER, clock=lambda: 0.0)
    assert kept["fresh"] == 2


def test_the_layers_already_on_a_map_are_drawn_again_from_the_fresh_view_and_one_failure_does_not_stop_the_rest(monkeypatch):
    """A map said 29 November beside field cards that said 22 December (2026-12-23): the night kept the views fresh and
    drew nothing."""
    asked = []

    async def put(keys, land, **where):
        asked.append((keys, land, where))
        if where["map_id"] == "M2":
            raise RuntimeError("tippecanoe failed")
        return [ahead.satellite_layers.OnMap("Lnew", "Plants", "satellite_plants", False, None),
                ahead.satellite_layers.OnMap("Lold", "Soil", "satellite_soil_moisture", True, None)]

    async def s3():
        return "s3"

    async def stored(_s3, _bucket, metadata):
        return metadata["cog_key"], f"link to {metadata['cog_key']}"

    monkeypatch.setattr(ahead, "get_async_s3_client", s3)
    monkeypatch.setattr(ahead, "get_bucket_name", lambda: "bucket")
    monkeypatch.setattr(ahead.photo_context, "stored_photo", stored)
    monkeypatch.setattr(ahead.land_maps, "ready", lambda bounds, today, key: f"what is kept of {key} on {today}")
    monkeypatch.setattr(ahead.land_maps, "put", put)
    rows = [(f"M{n}", f"P{n}", f"U{n}", f"Lphoto{n}", name, BOX, {"cog_key": f"{name}.tif"})
            for n, name in ((1, "North"), (2, "South"), (3, "East"))]
    assert asyncio.run(ahead.draw_again(rows, TODAY)) == {"maps": 3, "drawn": 2, "failed": ["M2"]}
    # every map of the land that is there, and only what is there; drawn in the photo's own shape
    assert asked[0] == (["plants", "growth", "leaf_water", "soil_moisture", "slope"], f"what is kept of North.tif on {TODAY}", {
        "photo_layer_id": "Lphoto1", "photo_name": "North", "photo_key": "North.tif", "photo_url": "link to North.tif", "user_uuid": "U1",
        "map_id": "M1", "project_id": "P1", "only_there": True})
    assert [where["map_id"] for *_, where in asked] == ["M1", "M2", "M3"]
    assert set(ahead.DRAWN_KINDS) == {one.kind for one in ahead.land_maps.MAPS}
    sql = " ".join(ahead.DRAWN_SQL.split())
    assert "photo.layer_id = ANY(m.layers)" in sql and "m.id = p.maps[array_upper(p.maps, 1)]" in sql
    assert "m.soft_deleted_at IS NULL" in sql and "p.soft_deleted_at IS NULL" in sql


def test_a_place_on_a_map_moves_on_with_the_satellite_too(monkeypatch):
    """Farms were drawn again each night and places were not: a cell's map would have stayed on the day it was first asked for."""
    read, put_with, unread = [], [], []

    async def unit(**names):
        return {"status": "not_found"} if names["cell"] == "Gone" else {
            "status": "success", "admin_level": "cell", "admin_name": names["cell"], "within": {"sector": names["sector"], "district": names["district"]}}

    class Place:
        def __init__(self, unit):
            self.full_name = f"{unit['admin_name']} cell in {unit['within']['sector']}, {unit['within']['district']}"

    def newest(place, today, measures):
        read.append((place.full_name, measures))
        return place, unread

    async def put(keys, land, **where):
        put_with.append((keys, land, where))
        return [ahead.satellite_layers.OnMap("Lnew", "Plants", "satellite_plants", where["map_id"] == "M2", None)]

    monkeypatch.setattr(ahead.admin_boundaries, "resolve_admin_geometry", unit)
    monkeypatch.setattr(ahead.place_land, "of_unit", Place)
    monkeypatch.setattr(ahead.place_land, "newest", newest)
    monkeypatch.setattr(ahead.land_maps, "of_place", lambda seen, today: seen.full_name)
    monkeypatch.setattr(ahead.land_maps, "put", put)
    cell = "cell:Karongi:Ruganda:"
    plants, soil = "satellite_plants", "satellite_soil_moisture"
    rows = [(cell + "Gone", "M0", "P0", "U0", [plants]), (cell + "Kivumu", "M1", "P1", "U1", [plants]), (cell + "Kivumu", "M2", "P2", "U2", [soil, plants])]
    assert asyncio.run(ahead.draw_places_again(rows, TODAY)) == {"places": 2, "drawn": 1, "failed": [cell + "Gone"], "not_reached": 0}
    assert read == [("Kivumu cell in Ruganda, Karongi", ["plants", "soil_moisture"])]  # read once, what either map shows of it
    assert put_with[1][0] == ["soil_moisture", "plants"]  # and each map gets the ones that are on it
    assert put_with[0] == (["plants"], "Kivumu cell in Ruganda, Karongi", {
        "photo_layer_id": cell + "Kivumu", "photo_name": "Kivumu cell in Ruganda, Karongi", "photo_key": None, "photo_url": None, "user_uuid": "U1",
        "map_id": "M1", "project_id": "P1", "only_there": True})
    unread.append("soil_moisture")  # the plants are drawn all the same, and the night says what it could not read
    put_with.clear()
    assert asyncio.run(ahead.draw_places_again(rows[1:], TODAY)) == {"places": 1, "drawn": 1, "failed": [cell + "Kivumu"], "not_reached": 0}
    assert len(put_with) == 2
    unread.clear()
    late = iter((0.0, 0.0, 99.0, 99.0))
    assert asyncio.run(ahead.draw_places_again(rows[1:], TODAY, clock=lambda: next(late), budget_s=10))["not_reached"] == 0
    late = iter((0.0, 99.0))
    assert asyncio.run(ahead.draw_places_again(rows[1:], TODAY, clock=lambda: next(late), budget_s=10))["not_reached"] == 1
    sql = " ".join(ahead.PLACES_SQL.split())
    assert "m.id = p.maps[array_upper(p.maps, 1)]" in sql and "m.soft_deleted_at IS NULL" in sql and "p.soft_deleted_at IS NULL" in sql


def test_nights_that_have_no_time_for_every_place_reach_each_of_them_in_turn(monkeypatch):
    """By the alphabet a night that ran out of time never came to a village: its map stayed on the day it was made (2027-01-02)."""
    reached: list[str] = []

    async def nowhere(**names):
        reached.append(names["cell"])
        return {"status": "not_found"}

    monkeypatch.setattr(ahead.admin_boundaries, "resolve_admin_geometry", nowhere)
    rows = [(f"cell:Karongi:Ruganda:C{n}", "M", "P", "U", ["satellite_plants"]) for n in range(12)]
    nights = []
    for day in range(14):
        reached.clear()
        clock = iter(range(100))
        night = asyncio.run(ahead.draw_places_again(rows, TODAY + timedelta(days=day), clock=lambda: float(next(clock)), budget_s=4))
        assert night["not_reached"] == 8
        nights.append(list(reached))
    assert {name for night in nights for name in night} == {f"C{n}" for n in range(12)} and len(set(map(tuple, nights))) == 14


def test_an_archive_that_has_stopped_is_told_and_a_cloudy_fortnight_is_not(monkeypatch):
    """Every map goes on saying its day, so nobody would see that no new pass comes in any more."""
    passes = {1.0: date(2026, 12, 1), 2.0: date(2026, 12, 8), 3.0: None}

    def ready(box):
        return SimpleNamespace(plants=SimpleNamespace(newest_pass=passes[box[0]])) if box[0] in passes else None

    monkeypatch.setattr(ahead.satellite_view, "ready", ready)
    photos = [(f"L{n}", [float(n), 0.0, 0.0, 0.0]) for n in (1, 2, 3, 4)]
    assert ahead.quiet_since(photos, date(2026, 12, 20)) is None
    assert ahead.quiet_since(photos, date(2026, 12, 21)) == date(2026, 12, 8)
    assert ahead.quiet_since(photos[2:], date(2026, 12, 21)) is None and ahead.quiet_since([], TODAY) is None

"""The satellite's maps of a photo's land, as the app asks for them: what is missing is read once beside the request, a failure
is said and not tried again at every look, and a map goes only on a map the photo is on."""

from __future__ import annotations

import asyncio
import inspect
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date

from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from fastapi import HTTPException

from src.dependencies.dag import edit_map, get_layer
from src.routes import land_map_routes as routes
from src.services import background_jobs, land_days, land_maps, satellite_layers, satellite_view
from src.services.test_land_maps import BOX, FIELD, _land, _season, _slope

SESSION: Any = SimpleNamespace(get_user_id=lambda: "user-1")


def _photo(**change: Any) -> Any:
    return SimpleNamespace(**{"layer_id": "Lphoto", "name": "Murambi", "type": "raster", "bounds": list(BOX),
                              "metadata_dict": {"cog_status": "ready", "cog_key": "photo.tif"}, **change})


@pytest.fixture
def world(monkeypatch):
    """A farm photo and what is kept of its land; `make` finishes what it is asked for, or fails."""
    state: dict[str, Any] = {"industry": "agriculture", "kept": {}, "made": [], "fails": set(), "put": []}

    @asynccontextmanager
    async def read_conn(name, **_):
        yield None

    async def industry_of_layer(conn, layer_id):
        return state["industry"]

    def make(bounds, today, key, photo_key, photo_url):
        state["made"].append(key)
        state["outline_of"] = (photo_key, photo_url)
        work = land_maps.WORK_OF[key]
        if work not in state["fails"]:
            state["kept"].update({"season": {"season": _season()}, "heights": {"slope": _slope()}, "view": {}}[work])

    async def put(keys, land, **where):
        state["put"].append((keys, where))
        return [satellite_layers.OnMap("Lnew", "Growth", satellite_layers.GROWTH_KIND, False, None)]

    async def s3():
        return "s3"

    async def stored(_s3, _bucket, metadata):
        return metadata["cog_key"], "link"

    monkeypatch.setattr(routes, "async_read_conn", read_conn)
    monkeypatch.setattr(routes.industry, "industry_of_layer", industry_of_layer)
    monkeypatch.setattr(routes.land_maps, "ready", lambda bounds, today, key: _land(**state["kept"]))
    monkeypatch.setattr(routes.land_maps, "make", make)
    monkeypatch.setattr(routes.land_maps, "put", put)
    monkeypatch.setattr(routes, "get_async_s3_client", s3)
    monkeypatch.setattr(routes, "get_bucket_name", lambda: "bucket")
    monkeypatch.setattr(routes.photo_context, "stored_photo", stored)
    yield state
    for key in [k for k in background_jobs._jobs if "Lphoto" in k]:
        background_jobs._jobs.pop(key)


async def _list(settle: bool = True) -> dict[str, dict[str, Any]]:
    rows = (await routes.land_maps_of_photo(_photo(), SESSION))["maps"]
    if settle:
        for _ in range(50):
            await asyncio.sleep(0.01)
            if not any(job.state == "running" for key, job in background_jobs._jobs.items() if "Lphoto" in key):
                break
    return {row["key"]: row for row in rows}


@pytest.mark.anyio
async def test_asking_for_the_list_reads_what_is_missing_once_and_then_says_it_is_there(world):
    world["fails"] = {"view"}
    first = await _list()
    assert all(row["making"] for row in first.values())
    assert sorted(land_maps.WORK_OF[key] for key in world["made"]) == ["heights", "season", "view"]  # five maps, three readings
    assert world["outline_of"] == ("photo.tif", "link")  # of the photo's own ground from the first figure on: on 2 January 2027 a new one said 0.64, then 0.63
    again = await _list()
    assert again["growth"]["ready"] and again["slope"]["ready"] and "making" not in again["growth"]
    # what could not be read says so, and is not started again at every look of an open list
    assert again["plants"]["cannot"] == land_maps.BY_KEY["plants"].missing and again["plants"]["making"] is False
    assert len(world["made"]) == 3
    key = routes._job("Lphoto", "plants")
    background_jobs._jobs[key] = replace(background_jobs._jobs[key], started=time.time() - routes.RETRY_MINUTES * 60 - 1)
    await _list()
    assert len(world["made"]) == 4  # a quarter of an hour later it is


@pytest.mark.anyio
@pytest.mark.parametrize("change, industry", [({}, "telecom"), ({"type": "vector"}, "agriculture"), ({"bounds": None}, "agriculture"),
                                              ({"metadata_dict": {"cog_status": "processing"}}, "agriculture"),
                                              ({"bounds": [29.0, -3.0, 31.0, -1.0]}, "agriculture")])
async def test_only_a_drone_photo_of_a_farm_has_these_maps(world, change, industry):
    world["industry"] = industry
    with pytest.raises(HTTPException) as refused:
        await routes.land_maps_of_photo(_photo(**change), SESSION)
    assert refused.value.status_code == 404 and world["made"] == []


@pytest.mark.anyio
async def test_a_map_goes_on_the_map_the_photo_is_on_and_only_once_it_is_made(world, monkeypatch):
    async def layer(layer_id, session):
        return _photo()

    monkeypatch.setattr(routes, "get_layer", layer)
    here: Any = SimpleNamespace(id="M1", project_id="P1", layers=["Lphoto"])
    ask = lambda key, map_=here: routes.put_land_map_on_map(routes.ShowIn(layer_id="Lphoto", key=key), map_, SESSION)  # noqa: E731
    for key, map_, code in (("growth", here, 409), ("rain", here, 404), ("growth", SimpleNamespace(id="M2", project_id="P1", layers=["Lx"]), 404)):
        with pytest.raises(HTTPException) as refused:
            await ask(key, map_)
        assert refused.value.status_code == code
    world["kept"] = {"season": _season()}
    assert await ask("growth") == {"layer_id": "Lnew", "kind": satellite_layers.GROWTH_KIND}
    assert world["put"] == [(["growth"], {"photo_layer_id": "Lphoto", "photo_name": "Murambi", "photo_key": "photo.tif", "photo_url": "link",
                                          "user_uuid": "user-1", "map_id": "M1", "project_id": "P1"})]


@pytest.mark.anyio
async def test_one_fields_year_comes_from_what_is_kept(world, monkeypatch):
    monkeypatch.setattr(routes.land_maps.satellite_season, "ready", lambda bbox: _season())
    monkeypatch.setattr(routes.land_maps.land_slope, "ready", lambda bbox: _slope())
    told = await routes.field_through_the_year(routes.OutlineIn(**FIELD), _photo(), SESSION)
    assert len(told["year"]) == 3 and told["slope_said"] == "18%" and world["made"] == []


def test_reading_asks_for_the_photos_rights_and_putting_on_the_map_for_an_editors():
    def needs(route):
        return [p.default.dependency for p in inspect.signature(route).parameters.values() if hasattr(p.default, "dependency")]

    for looks in (routes.land_maps_of_photo, routes.field_through_the_year, routes.days_of_land_map, routes.land_map_on_a_day):
        assert get_layer in needs(looks)
    assert edit_map in needs(routes.put_land_map_on_map)


@pytest.fixture
def through_time(world, monkeypatch):
    """The same photo, its days and one of them as land_days gives them."""
    state: dict[str, Any] = {"shown": [], "fails": None}

    async def outlines(s3, bucket, layer_id, metadata, url):
        if state["fails"] == "outlines":
            raise RuntimeError("the store is away")
        return {"a": FIELD}

    def shown(land, key, day, fields):
        state["shown"].append((key, day, fields))
        if isinstance(state["fails"], Exception):
            raise state["fails"]
        return {"day": day.isoformat(), "fields": {}}

    monkeypatch.setattr(routes.photo_plots, "outlines", outlines)
    monkeypatch.setattr(routes.land_days, "shown", shown)
    monkeypatch.setattr(routes.land_days, "listed", lambda land, key: {"newest": "22 Dec", "of": key})
    return state


async def test_the_days_and_one_of_them_come_by_the_maps_own_kind(through_time):
    assert await routes.days_of_land_map(satellite_layers.PLANTS_KIND, _photo(), SESSION) == {"newest": "22 Dec", "of": "plants"}
    day = date(2026, 10, 23)
    assert (await routes.land_map_on_a_day(satellite_layers.SOIL_KIND, day, _photo(), SESSION))["day"] == "2026-10-23"
    assert through_time["shown"] == [("soil_moisture", day, {"a": FIELD})]
    through_time["fails"] = "outlines"  # the fields cannot be read: the farm's map of that day still comes
    await routes.land_map_on_a_day(satellite_layers.SOIL_KIND, day, _photo(), SESSION)
    assert through_time["shown"][-1][2] == {}


@pytest.mark.parametrize("fails, status, says", [
    (land_days.NotThatDay("x"), 404, "The satellite has no clear picture of this farm on that day."),
    (satellite_view.NoPicture("FAO's soil moisture file could not be read just now."), 503, "FAO's soil moisture file could not be read just now."),
])
async def test_a_day_that_cannot_be_shown_says_why_in_plain_words(through_time, fails, status, says):
    through_time["fails"] = fails
    with pytest.raises(HTTPException) as refused:
        await routes.land_map_on_a_day(satellite_layers.PLANTS_KIND, date(2026, 9, 18), _photo(), SESSION)
    assert (refused.value.status_code, refused.value.detail) == (status, says)


async def test_an_unknown_map_and_a_photo_of_no_farm_have_no_days(through_time, world):
    with pytest.raises(HTTPException) as unknown:
        await routes.days_of_land_map("rain", _photo(), SESSION)
    assert unknown.value.status_code == 404
    world["industry"] = "telecom"
    for ask in (routes.days_of_land_map(satellite_layers.PLANTS_KIND, _photo(), SESSION),
                routes.land_map_on_a_day(satellite_layers.PLANTS_KIND, date(2026, 10, 23), _photo(), SESSION)):
        with pytest.raises(HTTPException) as refused:
            await ask
        assert refused.value.status_code == 404


def _map_of_a_cell(**more: Any) -> Any:
    return _photo(layer_id="Lcell", type="vector", metadata_dict={
        "analysis_kind": "satellite_plants", "source_layer_id": "cell:Karongi:Ruganda:Kivumu", "place_days": ["2026-12-22"], **more})


class _ThatDay(date):
    """The days a key says carry their year once another year has begun: these tests speak of 24 December 2026."""

    @classmethod
    def today(cls):
        return date(2026, 12, 24)


@pytest.fixture
def cell(world, monkeypatch):
    """A cell whose map was drawn on 22 December and whose earlier days were not all looked at yet."""
    from src.services import place_land as pl

    async def geometry(**names):
        world["names"] = names
        return {"status": "success", "admin_level": "cell", "admin_name": "Kivumu",
                "within": {"sector": "Ruganda", "district": "Karongi"}, "geometry": {"type": "Polygon", "coordinates": [[[29.52, -2.03], [29.54, -2.03], [29.54, -2.01], [29.52, -2.01], [29.52, -2.03]]]}}

    def ready(place, today, key, drawn, before=()):
        world["drawn"], world["before"] = list(drawn), list(before)
        return pl.Seen(place, pl.Days((), (), np.zeros((0, 1), dtype=np.uint8), ()), (date(2026, 12, 22), date(2026, 11, 29)),
                       {key: picture(place, None, drawn[0], key)} if drawn else {}, False, (key, tuple(drawn), tuple(before)))

    def picture(place, days, day, measure="plants", drawn=()):
        return pl.Picture((day,), False, np.where(place.land, 0.62 if day.month == 12 else 0.52, np.nan).astype(np.float32), 1.0)

    monkeypatch.setattr(routes.admin_boundaries, "resolve_admin_geometry", geometry)
    monkeypatch.setattr(pl, "open_water", lambda outline, grid: np.zeros(grid.shape, dtype=bool))
    monkeypatch.setattr(pl, "ready", ready)
    monkeypatch.setattr(pl, "picture", picture)
    monkeypatch.setattr(routes, "date", _ThatDay)
    monkeypatch.setattr(routes, "_looked_for", {})
    monkeypatch.setattr(routes, "_known", {})
    monkeypatch.setattr(routes, "_away", {})
    monkeypatch.setattr(pl, "start_reading_ground", lambda place, today: world.setdefault("ground", []).append(place.name) or True)
    world["start_reading_others"] = pl.start_reading_others
    monkeypatch.setattr(pl, "start_reading_others", lambda seen, today: world.setdefault("rest", []).append(seen.place.name) or world.get("making", True))
    monkeypatch.setattr(pl, "start_reading_months", lambda place, today: world.setdefault("months", []).append(place.name) or True)
    monkeypatch.setattr(land_days, "_read", type(land_days._read)(maxsize=8, ttl=60))
    return world


@pytest.mark.anyio
async def test_a_places_map_offers_its_days_from_the_one_it_was_drawn_on(cell):
    listed = await routes.days_of_land_map("satellite_plants", _map_of_a_cell(), SESSION)
    assert (listed["newest"], [one["day"] for one in listed["days"]], listed["reading"]) == ("22 Dec", ["2026-11-29"], True)
    assert cell["drawn"] == [date(2026, 12, 22)] and cell["months"] == ["Kivumu cell"]
    assert cell["names"] == {"district": "Karongi", "sector": "Ruganda", "cell": "Kivumu"}


@pytest.mark.anyio
async def test_a_place_on_an_earlier_day_carries_that_days_figure_and_says_the_newest(cell):
    shown = await routes.land_map_on_a_day("satellite_plants", date(2026, 11, 29), _map_of_a_cell(), SESSION)
    assert (shown["day"], shown["legend"]["value"], shown["legend"]["when"], shown["fields"]) == ("2026-11-29", "0.52", "29 Nov", {})
    assert shown["legend"]["use"] == "The newest reads 0.62, 22 Dec."
    with pytest.raises(HTTPException, match="this place"):
        await routes.land_map_on_a_day("satellite_plants", date(2026, 11, 30), _map_of_a_cell(), SESSION)


@pytest.mark.anyio
async def test_a_places_slope_has_no_days_and_outside_agriculture_it_has_no_map(cell):
    slope = await routes.days_of_land_map("land_slope", _map_of_a_cell(analysis_kind="land_slope", place_days=[]), SESSION)
    assert (slope["newest"], slope["days"], slope.get("reading")) == (None, [], None) and cell["drawn"] == []
    await routes.days_of_land_map("satellite_growth", _map_of_a_cell(analysis_kind="satellite_growth", place_before=["2026-11-29"]), SESSION)
    assert cell["before"] == [date(2026, 11, 29)]
    cell["industry"] = "telecom"
    with pytest.raises(HTTPException):
        await routes.days_of_land_map("satellite_plants", _map_of_a_cell(), SESSION)


@pytest.mark.anyio
async def test_a_places_other_maps_are_listed_by_its_own_layer_and_read_behind_the_list(cell):
    """Until 2026-12-24 a place had its plants alone."""
    rows = (await routes.land_maps_of_photo(_map_of_a_cell(), SESSION))["maps"]
    assert [(row["key"], row["ready"], row.get("making")) for row in rows] == [
        ("plants", True, None), ("growth", False, True), ("leaf_water", False, True), ("soil_moisture", False, True), ("slope", False, True)]
    assert rows[0]["word"] == "Thick plants" and cell["rest"] == ["Kivumu cell"]
    cell["making"] = False  # the reading failed a moment ago and is not begun again yet
    rows = (await routes.land_maps_of_photo(_map_of_a_cell(), SESSION))["maps"]
    assert [bool(row.get("cannot")) for row in rows] == [False, True, True, True, True]


@pytest.mark.anyio
async def test_the_list_of_a_place_really_begins_the_reading(cell, monkeypatch):
    """With the reading replaced by a stand-in nobody saw that the list asked for it from a thread, where nothing can begin (2026-12-24)."""
    from src.services import place_land as pl

    begun = []
    monkeypatch.setattr(pl, "start_reading_others", cell["start_reading_others"])
    monkeypatch.setattr(pl, "_read_others", lambda seen, today: begun.append(seen.place.name))
    rows = (await routes.land_maps_of_photo(_map_of_a_cell(), SESSION))["maps"]
    assert [row.get("making") for row in rows] == [None, True, True, True, True]
    for _ in range(100):
        if begun and not [name for name in background_jobs._jobs if name.startswith("place-maps:")]:
            break
        await asyncio.sleep(0.01)
    assert begun == ["Kivumu cell"]


@pytest.mark.anyio
async def test_a_places_other_map_is_read_when_it_is_asked_for_and_put_beside_its_first(cell, monkeypatch):
    from src.services import place_land as pl

    async def layer(layer_id, session):
        return _map_of_a_cell()

    monkeypatch.setattr(routes, "get_layer", layer)
    map_ = SimpleNamespace(id="M1", project_id="P1", layers=["Lcell"])
    asked = []

    def with_measure(seen, key, today):
        asked.append(key)
        if key == "soil_moisture":
            raise satellite_view.NoPicture("FAO's soil moisture could not be read just now.")
        return seen.showing(key, seen.pictures["plants"])

    monkeypatch.setattr(pl, "with_measure", with_measure)
    put = await routes.put_land_map_on_map(routes.ShowIn(layer_id="Lcell", key="leaf_water"), map_, SESSION)
    assert put["layer_id"] == "Lnew" and asked == ["leaf_water"]
    keys, where = cell["put"][-1]
    assert keys == ["leaf_water"] and (where["photo_layer_id"], where["photo_name"]) == ("cell:Karongi:Ruganda:Kivumu", "Kivumu cell in Ruganda, Karongi")
    with pytest.raises(HTTPException, match="FAO's soil moisture") as refused:
        await routes.put_land_map_on_map(routes.ShowIn(layer_id="Lcell", key="soil_moisture"), map_, SESSION)
    assert refused.value.status_code == 503
    with pytest.raises(HTTPException, match="No such map"):
        await routes.put_land_map_on_map(routes.ShowIn(layer_id="Lcell", key="rain"), map_, SESSION)


@pytest.mark.anyio
async def test_a_parcel_without_a_map_gets_one_at_a_tap(cell, monkeypatch):
    """Roger, 2027-01-02, on the farm's card beside a parcel: each piece of land has its own."""
    from src.services import place_land as pl

    asked: list[str] = []

    async def industry_of_map(conn, map_id):
        return cell.get("industry", "agriculture")

    def for_question(place, today, days=(), key="plants"):
        asked.append(key)
        if cell.get("fails"):
            raise cell["fails"]
        there = () if cell.get("clouds") else (date(2026, 12, 22),)
        return pl.Seen(place, pl.Days((), (), np.zeros((0, 1), dtype=np.uint8), ()), there,
                       {key: pl.picture(place, None, there[0], key)} if there else {}, False)

    monkeypatch.setattr(routes.industry, "industry_of_map", industry_of_map)
    monkeypatch.setattr(pl, "for_question", for_question)
    map_ = SimpleNamespace(id="M1", project_id="P1", layers=[])
    want = routes.ShowIn(place="cell:Karongi:Ruganda:Kivumu", key="plants")
    assert (await routes.put_land_map_on_map(want, map_, SESSION))["layer_id"] == "Lnew"
    keys, where = cell["put"][-1]
    assert (keys, where["photo_layer_id"], asked, cell["rest"]) == (["plants"], "cell:Karongi:Ruganda:Kivumu", ["plants"], ["Kivumu cell"])
    routes._looked_for.clear()
    for more, status, says in (({"fails": pl.NothingToShow("Parcel 12 is too small for the satellite.")}, 422, "too small"),
                               ({"fails": satellite_view.NoPicture("The archive is away.")}, 503, "archive"),
                               ({"fails": None, "clouds": True}, 422, "without clouds"), ({"industry": "telecom"}, 404, "No such map")):
        cell.update(more)
        with pytest.raises(HTTPException, match=says) as refused:
            await routes.put_land_map_on_map(want, map_, SESSION)
        assert refused.value.status_code == status
    cell["industry"] = "agriculture"
    for bad in (routes.ShowIn(place="photo:1", key="plants"), routes.ShowIn(key="plants")):
        with pytest.raises(HTTPException) as refused:
            await routes.put_land_map_on_map(bad, map_, SESSION)
        assert refused.value.status_code == 404


@pytest.mark.anyio
async def test_beside_a_places_slope_stand_its_newest_plants_not_the_last_somebody_asked_for(cell, monkeypatch):
    """On a map opened by its slope "Plants" was whatever picture was kept last, up to 45 days old: 0.35 where the newest read 0.60
    (2027-01-02). A slope is of no day, so nothing said how old it was."""
    from src.services import place_land as pl

    as_drawn, searched, go_on = pl.ready, [], asyncio.Event()

    def ready(place, today, key, drawn, before=()):
        if key != "slope":
            return as_drawn(place, today, key, drawn, before)
        kept = {"plants": pl.picture(place, None, date(2026, 11, 20)), "slope": pl.picture(place, None, date(2026, 12, 22), "slope")}
        return pl.Seen(place, pl.NO_DAYS, (date(2026, 11, 20),), kept, False, ("slope", (), ()))

    def for_question(place, today, days=(), key="plants"):
        searched.append(key)
        if cell.get("fails"):
            raise cell["fails"]
        return pl.Seen(place, pl.NO_DAYS, (date(2026, 12, 22),), {key: pl.picture(place, None, date(2026, 12, 22), key)}, False)

    async def apart(work, *args):
        await go_on.wait()
        return work(*args)

    async def layer(layer_id, session):
        return slope_layer

    slope_layer = _map_of_a_cell(analysis_kind="land_slope", place_days=[])
    monkeypatch.setattr(pl, "ready", ready)
    monkeypatch.setattr(pl, "for_question", for_question)
    monkeypatch.setattr(routes.land_days, "apart", apart)
    monkeypatch.setattr(routes, "get_layer", layer)
    monkeypatch.setattr(routes, "LIST_WAIT_S", 0.05)

    async def listed():
        return {row["key"]: (row.get("figure"), row.get("when")) if row["ready"] else "making" if row.get("making") else row.get("cannot")
                for row in (await routes.land_maps_of_photo(slope_layer, SESSION))["maps"]}

    while_it_is_looked_for = await listed()
    assert while_it_is_looked_for["plants"] == "making" and while_it_is_looked_for["slope"][0].endswith("%")
    go_on.set()
    there = await listed()
    assert there["plants"] == ("0.62", "22 Dec") and there["slope"] == while_it_is_looked_for["slope"] and searched == ["plants"]
    map_ = SimpleNamespace(id="M1", project_id="P1", layers=["Lcell"])
    put = await routes.put_land_map_on_map(routes.ShowIn(layer_id="Lcell", key="plants"), map_, SESSION)
    assert put["layer_id"] == "Lnew" and cell["put"][-1][0] == ["plants"] and searched == ["plants"]
    routes._looked_for.clear()
    cell["fails"] = satellite_view.NoPicture("The archive is away.")
    assert (await listed())["plants"] == ("0.52", "20 Nov")  # what is kept says its day


@pytest.mark.anyio
async def test_a_parcels_five_maps_are_listed_before_any_is_on_the_map(cell, monkeypatch):
    """Roger, 2027-01-02: "that button should be right there in Sage Panel so that it would be easy to spot for users"."""
    from src.services import place_land as pl

    searched, outlined, go_on = [], asyncio.Event(), asyncio.Event()

    async def industry_of_map(conn, map_id):
        return cell.get("industry", "agriculture")

    def for_question(place, today, days=(), key="plants"):
        if key == "plants":
            searched.append(place.name)
            if cell.get("fails"):
                raise cell["fails"]
        return pl.Seen(place, pl.NO_DAYS, (date(2026, 12, 22),), {key: pl.picture(place, None, date(2026, 12, 22), key)}, False)

    async def apart(work, *args):
        await (go_on if work is for_question and len(args) == 2 else outlined).wait()
        return work(*args)

    def slope_alone(place, today):
        return pl.Seen(place, pl.NO_DAYS, (), {"slope": pl.picture(place, None, date(2026, 12, 22), "slope")}, False)

    monkeypatch.setattr(routes.industry, "industry_of_map", industry_of_map)
    monkeypatch.setattr(pl, "for_question", for_question)
    monkeypatch.setattr(pl, "without_plants", slope_alone)
    monkeypatch.setattr(routes.land_days, "apart", apart)
    monkeypatch.setattr(routes, "LIST_WAIT_S", 0.05)
    code, map_ = "cell:Karongi:Ruganda:Kivumu", SimpleNamespace(id="M1", project_id="P1", layers=[])

    async def listed():
        return {row["key"]: row.get("figure") or ("making" if row.get("making") else row.get("cannot")) for row in
                (await routes.land_maps_of_a_place(code, map_, SESSION))["maps"]}

    nothing_yet = dict.fromkeys(("plants", "growth", "leaf_water", "soil_moisture", "slope"), "making")
    assert await listed() == nothing_yet  # at once, by name, while its land is looked up
    outlined.set()
    slope = (await listed())["slope"]
    assert slope.endswith("%") and await listed() == {**nothing_yet, "slope": slope}  # it waits for no clear day
    assert cell["ground"] == ["Kivumu cell"] and "rest" not in cell
    go_on.set()
    assert await listed() == {**nothing_yet, "plants": "0.62"} and cell["rest"] == ["Kivumu cell"]
    assert await listed() == {**nothing_yet, "plants": "0.62"} and searched == ["Kivumu cell"]  # an open list searches once
    assert (await routes.put_land_map_on_map(routes.ShowIn(place=code, key="plants"), map_, SESSION))["layer_id"] == "Lnew"
    assert searched == ["Kivumu cell"]  # nor does the button that follows it

    # the archive of the plants is away: what comes from others is shown and can be put on the map all the same
    routes._looked_for.clear()
    cell["fails"] = satellite_view.NoPicture("The archive is away.")
    assert await listed() == {**nothing_yet, "slope": slope}
    assert (await routes.put_land_map_on_map(routes.ShowIn(place=code, key="slope"), map_, SESSION))["layer_id"] == "Lnew"
    with pytest.raises(HTTPException, match="archive") as refused:
        await routes.put_land_map_on_map(routes.ShowIn(place=code, key="plants"), map_, SESSION)
    assert refused.value.status_code == 503


@pytest.mark.anyio
async def test_an_open_list_leaves_an_archive_that_is_away_alone_for_a_minute_and_a_press_asks_it_again(cell, monkeypatch):
    """An open list asks every two seconds, and had the archives searched each time; a press that got the list's old answer would seem dead
    (2027-01-02)."""
    from src.services import place_land as pl

    searched = []

    async def industry_of_map(conn, map_id):
        return "agriculture"

    def for_question(place, today, days=(), key="plants"):
        searched.append(key)
        raise satellite_view.NoPicture("The archive is away.")

    def nothing_kept(place, today):
        return pl.Seen(place, pl.NO_DAYS, (), {}, False)

    monkeypatch.setattr(routes.industry, "industry_of_map", industry_of_map)
    monkeypatch.setattr(pl, "for_question", for_question)
    monkeypatch.setattr(pl, "without_plants", nothing_kept)
    monkeypatch.setattr(pl, "why_not", lambda seen, key: "The archive is away.")
    code, map_ = "cell:Karongi:Ruganda:Kivumu", SimpleNamespace(id="M1", project_id="P1", layers=[])
    for _ in range(3):
        rows = (await routes.land_maps_of_a_place(code, map_, SESSION))["maps"]
        assert {row["cannot"] for row in rows} == {"The archive is away."}
    assert searched == ["plants"]
    for tries in (2, 3):
        with pytest.raises(HTTPException, match="archive") as refused:
            await routes.put_land_map_on_map(routes.ShowIn(place=code, key="plants"), map_, SESSION)
        assert refused.value.status_code == 503 and len(searched) == tries


@pytest.mark.anyio
async def test_a_place_without_a_clear_day_still_has_its_slope_and_its_soil(cell, monkeypatch):
    """In the rains a village can be without one: its list was empty, though neither waits for clear sky (2027-01-02)."""
    from src.services import place_land as pl

    async def industry_of_map(conn, map_id):
        return "agriculture"

    def ground(place, today):
        return pl.Seen(place, pl.NO_DAYS, (), {"slope": pl.picture(place, None, date(2026, 12, 22), "slope")}, False)

    monkeypatch.setattr(routes.industry, "industry_of_map", industry_of_map)
    monkeypatch.setattr(pl, "for_question", lambda place, today, days=(), key="plants": pl.Seen(place, pl.NO_DAYS, (), {}, False))
    monkeypatch.setattr(pl, "without_plants", ground)
    monkeypatch.setattr(pl, "why_not", lambda seen, key: pl.NOT_SEEN if key in ("plants", "leaf_water") else None)
    rows = (await routes.land_maps_of_a_place("cell:Karongi:Ruganda:Kivumu", SimpleNamespace(id="M1", project_id="P1", layers=[]), SESSION))["maps"]
    said = {row["key"]: row.get("figure") or row.get("cannot") or ("making" if row.get("making") else None) for row in rows}
    assert said["slope"].endswith("%") and said["plants"] == said["leaf_water"] == pl.NOT_SEEN and said["soil_moisture"] == "making"


@pytest.mark.anyio
async def test_a_place_has_one_code_however_it_is_written_and_every_place_at_once_has_none(cell, monkeypatch):
    """Names are found whatever their capitals: the same cell typed twice was read twice and lay twice on the map (2027-01-02)."""
    async def industry_of_map(conn, map_id):
        return "agriculture"

    monkeypatch.setattr(routes.industry, "industry_of_map", industry_of_map)
    map_: Any = SimpleNamespace(id="M1")
    for written in ("cell:Karongi:Ruganda:Kivumu", "cell:karongi:RUGANDA:kivumu"):
        code, unit = await routes._unit_of(written, map_)
        assert code == "cell:Karongi:Ruganda:Kivumu" and unit["admin_name"] == "Kivumu"
    for bad in ("cell:Karongi:Ruganda:all", "cell:Karongi:*:Kivumu", "cell:Karongi", "farm:1", "cell:::"):
        with pytest.raises(HTTPException) as refused:
            await routes._unit_of(bad, map_)
        assert refused.value.status_code == 404

    async def parcel(**names):
        assert names == {"parcel": "3/01/11/04/1554"}
        return {"status": "success", "admin_level": "parcel", "admin_name": "3/01/11/04/1554", "within": {"cell": "Kivumu", "sector": "Ruganda", "district": "Karongi"}}

    monkeypatch.setattr(routes.admin_boundaries, "resolve_admin_geometry", parcel)
    assert (await routes._unit_of("parcel:3/01/11/04/1554", map_))[0] == "parcel:3/01/11/04/1554"


@pytest.mark.anyio
async def test_the_list_of_a_place_without_maps_says_why(cell, monkeypatch):
    from src.services import place_land as pl

    async def industry_of_map(conn, map_id):
        return cell.get("industry", "agriculture")

    def of_unit(unit):
        raise cell["fails"]

    monkeypatch.setattr(routes.industry, "industry_of_map", industry_of_map)
    monkeypatch.setattr(pl, "of_unit", of_unit)
    map_ = SimpleNamespace(id="M1", project_id="P1", layers=[])
    for more, status, says in (({"fails": pl.NothingToShow("Parcel 12 is too small for the satellite.")}, 422, "too small"),
                               ({"fails": satellite_view.NoPicture("Where the lakes are could not be read.")}, 503, "lakes"),
                               ({"industry": "telecom"}, 404, "No such map")):
        cell.update(more)
        with pytest.raises(HTTPException, match=says) as refused:
            await routes.land_maps_of_a_place("cell:Karongi:Ruganda:Kivumu", map_, SESSION)
        assert refused.value.status_code == status


@pytest.mark.anyio
async def test_a_map_a_small_parcel_cannot_have_keeps_its_reason_and_starts_no_reading(cell, monkeypatch):
    """An open list asks every few seconds: what can never come would have the satellites asked each time."""
    rows = [{"key": "plants", "ready": True}, {"key": "leaf_water", "ready": False, "cannot": "Squares of 20 m."}]
    monkeypatch.setattr(routes.land_maps, "listed", lambda land: [dict(row) for row in rows])
    here = SimpleNamespace(place=SimpleNamespace(place=SimpleNamespace(name="Parcel 12", key="k12"), layer=()), today=date(2026, 12, 24))
    assert await routes._listed_of_place(here) == rows and "rest" not in cell
    rows.append({"key": "slope", "ready": False})
    assert await routes._listed_of_place(here) == [*rows[:2], {"key": "slope", "ready": False, "making": True}] and cell["rest"] == ["Parcel 12"]

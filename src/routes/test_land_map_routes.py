"""The satellite's maps of a photo's land, as the app asks for them: what is missing is read once beside the request, a failure
is said and not tried again at every look, and a map goes only on a map the photo is on."""

from __future__ import annotations

import asyncio
import inspect
import time
from contextlib import asynccontextmanager
from dataclasses import replace

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from src.dependencies.dag import edit_map, get_layer
from src.routes import land_map_routes as routes
from src.services import background_jobs, land_maps, satellite_layers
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

    def make(bounds, today, key, photo_key):
        state["made"].append(key)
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

    assert get_layer in needs(routes.land_maps_of_photo) and get_layer in needs(routes.field_through_the_year)
    assert edit_map in needs(routes.put_land_map_on_map)

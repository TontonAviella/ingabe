"""The registered parcels as the app asks for them: read once for everyone, said plainly when the map is away, and not there at
all while the switch is off."""

from __future__ import annotations

import asyncio
import inspect
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException, Response
from fastapi.testclient import TestClient

from src.dependencies.dag import get_layer
from src.dependencies.session import verify_session_required
from src.routes import land_map_routes, parcel_routes as routes
from src.services import drone_plots, photo_parcels, registered_parcels as rp
from src.services.test_registered_parcels import SQUARE, _parcels, _row, _square

BOX = [29.5, -2.1, 29.509, -2.091]  # inside that square


def _photo(**change: Any) -> Any:
    return SimpleNamespace(**{"layer_id": "Lparcels", "name": "Made up", "type": "raster", "bounds": list(BOX),
                              "metadata_dict": {"cog_status": "ready", "cog_key": "photo.tif"}, **change})


@pytest.fixture
def world(monkeypatch):
    state: dict[str, Any] = {"industry": "agriculture", "kept": None, "read": [], "fails": False}

    @asynccontextmanager
    async def read_conn(name, **_):
        yield None

    async def industry_of_layer(conn, layer_id):
        return state["industry"]

    async def districts_in(conn, bbox):
        return ["Karongi"]

    def read_and_keep(square, districts, today):
        state["read"].append((square, districts))
        if state["fails"]:
            raise rp.NotRead("away")
        state["kept"] = _parcels(_row("9/1"))
        return state["kept"]

    monkeypatch.setenv("REGISTERED_PARCELS", "1")
    monkeypatch.setattr(land_map_routes, "async_read_conn", read_conn)
    monkeypatch.setattr(land_map_routes.industry, "industry_of_layer", industry_of_layer)
    monkeypatch.setattr(photo_parcels, "async_read_conn", read_conn)
    monkeypatch.setattr(photo_parcels.admin_boundaries, "districts_in", districts_in)
    monkeypatch.setattr(rp, "kept", lambda square: state["kept"])
    monkeypatch.setattr(rp, "fresh", lambda parcels, today: parcels is not None)
    monkeypatch.setattr(rp, "_read_and_keep", read_and_keep)
    return state


@pytest.mark.anyio
async def test_two_who_ask_at_once_make_one_question_and_later_ones_none(world):
    first, second = await asyncio.gather(*(routes.of_square(*SQUARE, Response()) for _ in range(2)))
    assert first == second and [f["properties"]["upi"] for f in first["features"]] == ["9/1"] and (first["read_on"], first["source"]) == ("2026-12-28", rp.SOURCE)
    told = await routes.parcels_of_field(routes.OutlineIn(**_square(29.5, -2.1)), _photo())
    assert told["said"] == "9/1" and world["read"] == [(SQUARE, ["Karongi"])]


@pytest.mark.anyio
async def test_a_plot_in_pieces_has_its_parcel_too(world):
    pieces = {"type": "MultiPolygon", "coordinates": [_square(29.5, -2.1, 0.0004)["coordinates"], _square(29.5006, -2.1, 0.0004)["coordinates"]]}
    assert (await routes.parcels_of_field(routes.PiecesIn(**pieces), _photo()))["said"] == "9/1"


@pytest.mark.anyio
@pytest.mark.parametrize("goes_by", ["plots", "drawn", "parcels"])
async def test_a_parcel_is_told_the_fields_on_it_by_the_names_they_have_everywhere(world, monkeypatch, goes_by):
    def plots(source, *props):
        features = [{"type": "Feature", "geometry": _square(29.5002, -2.0998, 0.0004), "properties": p} for p in props]
        return drone_plots.PlotSet({"type": "FeatureCollection", "features": features}, "2026-12-28T00:00:00+00:00", 0.0, source, 0.5)

    async def current(*_):
        if goes_by == "parcels":
            return plots(drone_plots.PARCELS, {"number": 1, "parcel": "9/1", "parcel_name": "1", "field_name": "Hill"})
        return plots("found", {"number": 3}, {"number": 10_001, "field": 1, "field_name": "Block A"}) if goes_by == "plots" else None

    async def drawn(*_):
        return plots(drone_plots.OUTLINED_FIELDS_NAME, {"number": 4})

    async def nothing(*_):
        return None

    monkeypatch.setattr(routes, "get_async_s3_client", nothing)
    monkeypatch.setattr(routes, "get_bucket_name", lambda: "test")
    monkeypatch.setattr(routes.photo_context, "cog_url", nothing)
    monkeypatch.setattr(routes.photo_plots, "current_plots", current)
    monkeypatch.setattr(routes.photo_plots, "outlined_plots", drawn)
    [parcel] = (await routes.fields_by_parcel(_photo()))["parcels"]
    assert parcel["upi"] == "9/1" and [(f["called"], f["name"], f.get("itself")) for f in parcel["fields"]] == {
        "plots": [("Field 1", "Block A · field 1", None), ("Plot 3", "Plot 3", None)],
        "drawn": [("Field 4", "Field 4", None)],
        # the parcel is a row itself, with the field a person outlined on it: only that covers a part of it
        "parcels": [("Parcel 1", "Hill · parcel 1", "9/1"), ("Field 4", "Field 4", None)]}[goes_by]
    assert parcel["covered"] is not None


@pytest.mark.anyio
async def test_a_map_that_is_away_is_said_in_a_plain_line(world):
    world["fails"] = True
    with pytest.raises(HTTPException) as refused:
        await routes.of_square(*SQUARE, Response())
    assert (refused.value.status_code, refused.value.detail) == (503, rp.NOT_NOW)


@pytest.mark.anyio
@pytest.mark.parametrize("change, industry", [({}, "telecom"), ({"type": "vector"}, "agriculture"), ({"bounds": None}, "agriculture")],
                         ids=["towers", "points", "no-place"])
async def test_only_a_drone_photo_of_a_farm_has_parcels(world, change, industry):
    world["industry"] = industry
    with pytest.raises(HTTPException) as refused:
        await routes.fields_by_parcel(_photo(**change))
    assert refused.value.status_code == 404 and "parcels" in refused.value.detail and world["read"] == []


@pytest.mark.anyio
async def test_a_photo_as_wide_as_a_district_does_not_ask_for_a_district(world):
    wide = {"type": "Polygon", "coordinates": [[[29.5, -2.1], [29.6, -2.1], [29.6, -2.0], [29.5, -2.0], [29.5, -2.1]]]}
    with pytest.raises(HTTPException) as refused:
        await routes.parcels_of_field(routes.OutlineIn(**wide), _photo())
    assert refused.value.status_code == 404 and world["read"] == []


@pytest.mark.anyio
async def test_an_outline_as_wide_as_the_earth_is_refused_at_once(world):
    earth = {"type": "Polygon", "coordinates": [[[-180, -90], [180, -90], [180, 90], [-180, 90], [-180, -90]]]}
    begun = time.monotonic()
    with pytest.raises(HTTPException) as refused:
        await routes.parcels_of_field(routes.OutlineIn(**earth), _photo())
    assert refused.value.status_code == 404 and time.monotonic() - begun < 1


def _client(monkeypatch) -> TestClient:
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    app.dependency_overrides[get_layer] = lambda: _photo()
    app.dependency_overrides[verify_session_required] = lambda: None
    return TestClient(app)


def test_a_parcel_is_asked_for_by_its_number(world, monkeypatch):
    parcels = {"3/01/11/04/1": _parcels(_row("3/01/11/04/1"))}

    async def find(upi, today):
        return parcels.get(upi)

    monkeypatch.setattr(rp, "find", find)
    client = _client(monkeypatch)
    ask = lambda upi: client.get("/api/rwanda/parcels/by-number", params={"upi": upi})  # noqa: E731
    assert [f["properties"]["number"] for f in ask(" 3/1/11/4/1 ").json()["features"]] == ["1"]
    assert ask("1554").status_code == 422 and "3/01/11/04/1554" in ask("1554").json()["detail"]
    assert ask("3/01/11/04/2").status_code == 404 and "3/01/11/04/2" in ask("3/01/11/04/2").json()["detail"]

    async def away(upi, today):
        raise rp.NotRead("away")

    monkeypatch.setattr(rp, "find", away)
    assert (ask("3/01/11/04/1").status_code, ask("3/01/11/04/1").json()["detail"]) == (503, rp.NOT_NOW)


def test_every_route_asks_for_a_sign_in_or_the_photos_rights():
    for route in routes.router.routes:
        asks = [getattr(p.default, "dependency", None) for p in inspect.signature(route.endpoint).parameters.values()]
        assert (get_layer if "{layer_id}" in route.path else verify_session_required) in asks, route.path


def test_switched_off_there_is_no_such_route_whatever_is_sent(world, monkeypatch):
    client = _client(monkeypatch)
    assert client.get("/api/rwanda/parcels").json()["squares_a_degree"] == 100
    square = client.get("/api/rwanda/parcels/2950/-210")
    assert square.status_code == 200 and square.headers["cache-control"].startswith("private")
    assert client.get("/api/rwanda/parcels/99999/-210").status_code == 404
    assert client.get(f"/api/rwanda/parcels/{'9' * 401}/-210").status_code == 404
    assert client.post("/api/layer/Lparcels/field-parcels", json=_square(29.5, -2.1)).json()["said"] == "9/1"
    assert client.post("/api/layer/Lparcels/field-parcels", json={"type": "Point"}).status_code == 422
    monkeypatch.setenv("REGISTERED_PARCELS", "0")
    for path in ("rwanda/parcels", "rwanda/parcels/2950/-210", "rwanda/parcels/by-number?upi=3/01/11/04/1", "layer/Lparcels/parcels/fields"):
        assert client.get(f"/api/{path}").status_code == 404
    assert client.post("/api/layer/Lparcels/field-parcels", content=b"{").status_code == 404

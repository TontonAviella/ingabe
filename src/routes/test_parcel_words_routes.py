"""What a person says of a plot and of a registered parcel comes in by two addresses: Plot 3 and Parcel 3 are two pieces of land."""

from __future__ import annotations

import types

import pytest
from fastapi import HTTPException, Request

from src.routes import drone_card_routes as routes
from src.services import plot_corrections


def _asked(path: str) -> bool:
    return routes._of_parcel(Request({"type": "http", "method": "PATCH", "path": path, "headers": [], "query_string": b"", "server": ("test", 80)}))


def test_each_kind_of_land_has_its_own_address():
    addresses = {(route.path, method) for route in routes.router.routes for method in getattr(route, "methods", ())}  # type: ignore[attr-defined]
    for kind in ("plots", "parcels"):
        assert (f"/layer/{{layer_id}}/{kind}/{{number}}", "PATCH") in addresses
        assert (f"/layer/{{layer_id}}/{kind}/{{number}}/check", "POST") in addresses
    assert _asked("/api/layer/Lparcels/parcels/3") and _asked("/api/layer/L1/parcels/3/check") and not _asked("/api/layer/Lparcels/plots/3/check")


@pytest.mark.anyio
@pytest.mark.parametrize("by_parcel", [True, False])
async def test_a_crop_named_on_a_list_of_the_other_kind_is_refused_and_kept_nowhere(monkeypatch, by_parcel):
    async def current(*_):
        return types.SimpleNamespace(by_parcel=by_parcel, geojson={"features": [{"properties": {"number": 3}}]})

    async def nothing(*_):
        return None

    monkeypatch.setattr(routes, "_photo_ready", lambda layer: {})
    monkeypatch.setattr(routes, "get_async_s3_client", nothing)
    monkeypatch.setattr(routes, "get_bucket_name", lambda: "test")
    monkeypatch.setattr(routes, "_cog_url", nothing)
    monkeypatch.setattr(routes.photo_plots, "current_plots", current)
    layer, person = types.SimpleNamespace(layer_id="L1"), types.SimpleNamespace()
    with pytest.raises(HTTPException) as refused:
        await routes.check_drone_plot(3, routes.FieldCheck(crop="beans"), not by_parcel, layer, person)  # type: ignore[arg-type]
    assert (refused.value.status_code, refused.value.detail) == (409, plot_corrections.NOW_BY[by_parcel])

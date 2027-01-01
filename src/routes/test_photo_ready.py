"""A drone photo whose map file is ready (postgres_routes._optimised_photo_ready), on the real table."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from src.routes import postgres_routes
from src.routes.test_field_tap_routes import _admin, photo  # noqa: F401  (photo is a fixture)


@pytest.mark.anyio
async def test_a_photo_prepared_at_last_loses_its_old_error_and_its_old_pieces_and_keeps_the_rest(photo, monkeypatch):  # noqa: F811
    ids, thrown_away = await photo(prepared=False), []

    async def invalidate_layer(layer_id):
        thrown_away.append(layer_id)

    monkeypatch.setattr(postgres_routes, "tile_cache", SimpleNamespace(invalidate_layer=invalidate_layer))
    conn = await _admin()
    try:
        await conn.execute("UPDATE map_layers SET metadata = '{\"cog_error\": \"no room\", \"said\": 1}' WHERE layer_id = $1", ids["layer"])
        await postgres_routes._optimised_photo_ready(ids["layer"], "cog/made-up.tif", "EPSG:32735", source="gdal", band_count=3)
        facts = json.loads(await conn.fetchval("SELECT metadata::text FROM map_layers WHERE layer_id = $1", ids["layer"]))
    finally:
        await conn.close()
    assert (facts["cog_key"], facts["cog_status"], facts["band_count"], facts["said"]) == ("cog/made-up.tif", "ready", 3, 1)
    assert "cog_error" not in facts and thrown_away == [ids["layer"]]
    assert await postgres_routes._optimised_photo_ready("no such layer", "cog/made-up.tif", None) is None  # taken away meanwhile

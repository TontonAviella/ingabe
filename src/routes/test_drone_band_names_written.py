"""The reader says which band is which (PUT /api/layer/{id}/bands): the copy of the photo written beside the request, in real object
storage."""

from __future__ import annotations

import asyncio
import json
import time

import numpy as np
import pytest
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from src.dependencies.session import verify_session_required
from src.routes.test_field_tap_routes import _admin, _as, photo  # noqa: F401  (photo is a fixture)
from src.services import band_names, photo_bands
from src.utils import get_bucket_name, get_s3_client
from src.wsgi import app

ORDER = ["green", "red", "red_edge", "nir"]


@pytest.fixture
async def unnamed(photo):  # noqa: F811
    """A photo of four bands whose file does not say which is which: its layer, and its pixels."""
    ids, pixels = await photo(prepared=False), np.stack([np.full((64, 64), v, np.uint16) for v in (400, 300, 900, 2500)])
    with MemoryFile() as memory:
        with memory.open(driver="GTiff", width=64, height=64, count=4, dtype="uint16", crs="EPSG:32735", nodata=0,
                         transform=from_origin(800_000, 9_780_000, 0.05, 0.05)) as ds:
            ds.write(pixels)
        get_s3_client().put_object(Bucket=get_bucket_name(), Key=ids["key"], Body=memory.read())
    _as(ids["owner"])
    yield ids, pixels
    app.dependency_overrides.pop(verify_session_required, None)


async def _named(client, ids) -> tuple[dict, dict]:
    """(the page's answer once the writing ended, the layer's facts)"""
    url, deadline = f"/api/layer/{ids['layer']}/bands", time.monotonic() + 20
    answer = await client.put(url, json={"order": ORDER})
    assert answer.status_code == 202, answer.text
    while (state := (await client.get(url)).json())["working"] and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    conn = await _admin()
    facts = json.loads(await conn.fetchval("SELECT metadata::text FROM map_layers WHERE layer_id = $1", ids["layer"]))
    await conn.close()
    return state, facts


@pytest.mark.anyio
async def test_the_named_copy_has_the_same_pixels_and_the_photo_as_uploaded_stays(client, unnamed):
    ids, pixels = unnamed
    state, facts = await _named(client, ids)
    assert state["said"]["order"] == ORDER and not state["failed"] and state["can_change"]
    assert facts["cog_key"] != ids["key"] == facts["cog_key_before_names"]
    store, bucket = get_s3_client(), get_bucket_name()
    try:
        with MemoryFile(store.get_object(Bucket=bucket, Key=facts["cog_key"])["Body"].read()) as held, held.open() as ds:
            assert (ds.read() == pixels).all() and ds.transform.a == 0.05
            bands = photo_bands.of(ds)
            assert (bands.red, bands.nir) == (2, 4)
        with MemoryFile(store.get_object(Bucket=bucket, Key=ids["key"])["Body"].read()) as held, held.open() as ds:
            assert not any(ds.descriptions)
    finally:
        store.delete_object(Bucket=bucket, Key=facts["cog_key"])


@pytest.mark.anyio
async def test_a_copy_that_could_not_be_written_is_said_and_the_photo_goes_on_as_it_was(client, unnamed, monkeypatch):
    def refuse(*args):
        raise OSError("the photo could not be written again with its bands named")

    monkeypatch.setattr(band_names, "rewrite", refuse)
    ids, _ = unnamed
    state, facts = await _named(client, ids)
    assert state["failed"] and state["said"] is None and facts["cog_key"] == ids["key"] and "bands_naming" not in facts

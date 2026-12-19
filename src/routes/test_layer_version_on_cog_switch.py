"""A photo switched to its optimised copy moves its layer's version, so tiles drawn before from the raw upload (black
where the photo has no picture: the tile engine takes the transparency band from the optimised copy only) are no
longer read from the tile cache, and browsers, whose ETag and tile address carry the version, fetch them again.

Value: protects=making a photo's optimised copy on demand, or linking one already stored, moves the layer's version;
fails_when=either save stops moving last_edited; why_new=no test reached these two saves; seam=none;
no_claim=how a raw-drawn tile looks, only that the version moves (needs the stack's database and object storage).
"""
import uuid
from pathlib import Path

import pytest

from src.structures import get_async_db_connection
from src.tile_cache import layer_version
from src.utils import get_async_s3_client, get_bucket_name

RUN_TAG = uuid.uuid4().hex[:8]
PHOTO = Path(__file__).parent.parent.parent / "test_fixtures" / "waterboard.tif"


async def _raw_photo(auth_client) -> tuple[str, str]:
    """A photo uploaded directly, which makes no optimised copy (the browser's upload starts one itself):
    (the map it is on, its layer id)."""
    created = await auth_client.post("/api/maps/create", json={"title": f"COG switch {RUN_TAG}", "description": ""})
    assert created.status_code == 200, created.text
    with open(PHOTO, "rb") as f:
        uploaded = await auth_client.post(f"/api/maps/{created.json()['id']}/layers",
                                          files={"file": (f"switch-{RUN_TAG}.tif", f, "image/tiff")},
                                          data={"layer_name": f"Switch {RUN_TAG}"})
    assert uploaded.status_code == 200, uploaded.text
    return uploaded.json()["dag_child_map_id"], uploaded.json()["id"]


async def _version_and_copy(layer_id: str) -> tuple[str, str | None]:
    async with get_async_db_connection() as conn:
        row = await conn.fetchrow("SELECT last_edited, metadata->>'cog_key' AS cog_key FROM map_layers "
                                  "WHERE layer_id = $1", layer_id)
    assert row is not None
    return layer_version(row["last_edited"]), row["cog_key"]


@pytest.mark.anyio
async def test_making_the_optimised_copy_on_demand_moves_the_layer_version(auth_client):
    _, layer_id = await _raw_photo(auth_client)
    before, no_copy = await _version_and_copy(layer_id)
    assert no_copy is None

    opened = await auth_client.get(f"/api/layer/{layer_id}.cog.tif")

    assert opened.status_code == 200, opened.text
    after, copy = await _version_and_copy(layer_id)
    assert copy == f"cog/layer/{layer_id}.cog.tif"
    assert after != before


@pytest.mark.anyio
async def test_linking_an_optimised_copy_already_stored_moves_the_layer_version(auth_client):
    map_id, layer_id = await _raw_photo(auth_client)
    before, no_copy = await _version_and_copy(layer_id)
    assert no_copy is None
    s3, bucket, key = await get_async_s3_client(), get_bucket_name(), f"cog/layer/{layer_id}.cog.tif"
    await s3.put_object(Bucket=bucket, Key=key, Body=PHOTO.read_bytes())
    try:
        linked = await auth_client.post(f"/api/maps/{map_id}/layers/{layer_id}/generate-cog")

        assert linked.status_code == 200, linked.text
        assert linked.json()["status"] == "linked_existing"
        after, copy = await _version_and_copy(layer_id)
        assert copy == key
        assert after != before
    finally:
        await s3.delete_object(Bucket=bucket, Key=key)

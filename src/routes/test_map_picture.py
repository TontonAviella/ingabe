"""The picture of a map on its card on Home (GET /api/projects/{project_id}/social.webp), end to end with a real style and
real object storage. Only the drawing itself is replaced: it needs a graphics library this suite does not always have
(tests/test_project_social_preview.py draws for real)."""

from __future__ import annotations

import io
import json
import uuid

import pytest
from fastapi.responses import Response
from PIL import Image

from src.dependencies.base_map import get_base_map_provider
from src.dependencies.session import verify_session_required
from src.routes.test_field_tap_routes import _admin, _as
from src.services import map_service
from src.utils import get_bucket_name, get_s3_client
from src.wsgi import app

RUN_TAG = uuid.uuid4().hex[:6]


@pytest.fixture
async def farm(monkeypatch):
    """A project whose map shows a drone photo and, over it, the places its single photos were taken from; `drawn` has the
    style of every picture drawn, each in a colour of its own."""
    owner, drawn = str(uuid.uuid4()), []
    ids = {"owner": owner, "project": f"PP{RUN_TAG}", "map": f"MP{RUN_TAG}", "photo": f"LP{RUN_TAG}", "spots": f"LS{RUN_TAG}",
           "red": f"SR{RUN_TAG}", "blue": f"SB{RUN_TAG}", "drawn": drawn}
    layers = [
        (ids["photo"], "raster", {"cog_key": "test/picture.cog.tif", "cog_status": "ready", "band_count": 3}, None),
        (ids["spots"], "vector", {"pmtiles_key": "test/picture.pmtiles",
                                  "photo_inspection": {"storage_prefix": f"inspections/layers/{ids['spots']}/"}}, "point"),
    ]
    conn = await _admin()
    try:
        await conn.execute("INSERT INTO user_mundiai_projects (id, owner_uuid, title, maps) VALUES ($1, $2::uuid, 'picture test', "
                           "ARRAY[$3])", ids["project"], owner, ids["map"])
        await conn.execute("INSERT INTO user_mundiai_maps (id, project_id, owner_uuid, title, layers) VALUES ($1, $2, $3::uuid, "
                           "'picture test', $4)", ids["map"], ids["project"], owner, [layer for layer, *_ in layers])
        for layer, kind, metadata, shape in layers:
            await conn.execute("INSERT INTO map_layers (layer_id, owner_uuid, name, type, metadata, geometry_type, bounds, source_map_id) "
                               "VALUES ($1, $2::uuid, 'picture test', $3, $4::jsonb, $5, ARRAY[30.1, -1.95, 30.11, -1.94], $6)",
                               layer, owner, kind, json.dumps(metadata), shape, ids["map"])
        for look in ("red", "blue"):
            await conn.execute("INSERT INTO layer_styles (style_id, layer_id, style_json, created_by) VALUES ($1, $2, $3::jsonb, $4::uuid)",
                               ids[look], ids["spots"], json.dumps([{"id": f"{ids['spots']}-circle", "type": "circle", "source": ids["spots"],
                                                                     "source-layer": "reprojectedfgb", "paint": {"circle-color": look}}]), owner)
        await conn.execute("INSERT INTO map_layer_styles (map_id, layer_id, style_id) VALUES ($1, $2, $3)",
                           ids["map"], ids["spots"], ids["red"])
    finally:
        await conn.close()

    async def draw(map_id, bbox, width, height, renderer, bgcolor, style_json, frame_on_drone=False):
        drawn.append(style_json)
        png = io.BytesIO()
        Image.new("RGB", (width, height), (len(drawn) * 40, 90, 60)).save(png, "PNG")
        return Response(content=png.getvalue(), media_type="image/png"), {"zoom": 17.0}

    monkeypatch.setattr(map_service, "render_map_internal", draw)
    _as(owner)
    yield ids
    app.dependency_overrides.pop(verify_session_required, None)
    store, bucket = get_s3_client(), get_bucket_name()
    for item in store.list_objects_v2(Bucket=bucket, Prefix=_kept_under(ids)).get("Contents", []):
        store.delete_object(Bucket=bucket, Key=item["Key"])
    conn = await _admin()
    try:
        await conn.execute("DELETE FROM map_layer_styles WHERE map_id = $1", ids["map"])
        await conn.execute("DELETE FROM layer_styles WHERE layer_id = $1", ids["spots"])
        await conn.execute("DELETE FROM map_layers WHERE source_map_id = $1", ids["map"])
        await conn.execute("DELETE FROM user_mundiai_maps WHERE id = $1", ids["map"])
        await conn.execute("DELETE FROM user_mundiai_projects WHERE id = $1", ids["project"])
    finally:
        await conn.close()


def _kept_under(ids) -> str:
    return f"social_previews/map_{ids['map']}"


async def _change(sql: str, *values) -> None:
    conn = await _admin()
    try:
        await conn.execute(sql, *values)
    finally:
        await conn.close()


async def _picture(client, ids) -> bytes:
    reply = await client.get(f"/api/projects/{ids['project']}/social.webp")
    assert reply.status_code == 200 and reply.headers["content-type"] == "image/webp", reply.text
    return reply.content


def _layers_from(style) -> set[str]:
    return {layer.get("source") for layer in style["layers"]}


@pytest.mark.anyio
async def test_a_map_is_drawn_once_and_again_only_when_what_it_shows_has_changed(client, farm):
    """Until 2026-12-22 a map's first picture was kept for good: a card showed a photo that had been replaced days before."""
    first = await _picture(client, farm)
    assert await _picture(client, farm) == first and len(farm["drawn"]) == 1

    await _change("UPDATE map_layers SET last_edited = last_edited + interval '1 second' WHERE layer_id = $1", farm["photo"])
    second = await _picture(client, farm)
    assert second != first
    assert await _picture(client, farm) == second and len(farm["drawn"]) == 2

    await _change("UPDATE map_layer_styles SET style_id = $2 WHERE map_id = $1", farm["map"], farm["blue"])
    await _picture(client, farm)
    assert len(farm["drawn"]) == 3
    await _change("UPDATE user_mundiai_maps SET basemap = 'openstreetmap' WHERE id = $1", farm["map"])
    await _picture(client, farm)
    await _picture(client, farm)
    assert len(farm["drawn"]) == 4
    # the old ones are not left behind
    kept = get_s3_client().list_objects_v2(Bucket=get_bucket_name(), Prefix=_kept_under(farm))
    assert len(kept["Contents"]) == 1


@pytest.mark.anyio
async def test_a_picture_kept_before_it_said_what_it_shows_is_drawn_again(client, farm):
    get_s3_client().put_object(Bucket=get_bucket_name(), Key=f"{_kept_under(farm)}.webp", Body=b"the picture of last week",
                               ContentType="image/webp")
    assert await _picture(client, farm) != b"the picture of last week"
    assert len(farm["drawn"]) == 1


@pytest.mark.anyio
async def test_the_places_single_photos_were_taken_from_do_not_hide_the_land(client, farm):
    """172 red dots lay over a farm's picture. Where the dots are all there is, they are the picture."""
    await _picture(client, farm)
    photo, spots = map_service.inline_raster_source_id(farm["photo"]), farm["spots"]
    [style] = farm["drawn"]
    assert photo in _layers_from(style) and spots not in _layers_from(style)
    assert photo in style["sources"] and spots not in style["sources"]

    await _change("UPDATE user_mundiai_maps SET layers = ARRAY[$2] WHERE id = $1", farm["map"], spots)
    await _picture(client, farm)
    assert spots in _layers_from(farm["drawn"][1])


@pytest.mark.anyio
async def test_a_picture_is_for_the_people_of_its_project(client, farm):
    address = f"/api/projects/{farm['project']}/social.webp"
    _as(str(uuid.uuid4()))
    assert (await client.get(address)).status_code == 404
    _as(farm["owner"])
    reply = await client.get(address)
    assert (reply.status_code, reply.headers["cache-control"]) == (200, "private, max-age=300")


def _stand_in() -> bytes:
    with open(get_base_map_provider().get_default_preview_path(), "rb") as picture:
        return picture.read()


@pytest.mark.anyio
async def test_a_map_with_nothing_on_it_has_the_stand_in(client, farm):
    await _change("UPDATE user_mundiai_maps SET layers = ARRAY[]::varchar[] WHERE id = $1", farm["map"])
    assert await _picture(client, farm) == _stand_in()
    assert farm["drawn"] == []


@pytest.mark.anyio
async def test_what_is_no_picture_is_not_kept_as_one(client, farm, monkeypatch):
    async def fail(*args, **kwargs):
        return Response(content=b"not an image", media_type="application/json"), {}

    monkeypatch.setattr(map_service, "render_map_internal", fail)
    assert await _picture(client, farm) == _stand_in()
    assert "Contents" not in get_s3_client().list_objects_v2(Bucket=get_bucket_name(), Prefix=_kept_under(farm))

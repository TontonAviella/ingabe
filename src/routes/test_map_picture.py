"""The picture of a map on its card on Home (GET /api/projects/{project_id}/social.webp), end to end with a real style and
real object storage. Only the drawing itself is replaced: it needs a graphics library this suite does not always have
(tests/test_project_social_preview.py draws for real)."""

from __future__ import annotations

import asyncio
import io
import json
import os
import uuid
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest
from fastapi import HTTPException
from fastapi.responses import Response
from PIL import Image

from src.dependencies.base_map import get_base_map_provider
from src.dependencies.session import verify_session_required
from src.routes import postgres_routes
from src.routes.test_field_tap_routes import _admin, _as
from src.services import map_service
from src.upload import pmtiles
from src.utils import get_bucket_name, get_s3_client
from src.wsgi import app

RUN_TAG = uuid.uuid4().hex[:6]


@pytest.fixture
async def farm(monkeypatch):
    """A project whose map shows a drone photo and, over it, the places its single photos were taken from; `drawn` has the
    style of every picture drawn, each in a colour of its own, and `unread` what cannot be read while one is drawn."""
    owner, drawn, unread = str(uuid.uuid4()), [], []
    ids = {"owner": owner, "project": f"PP{RUN_TAG}", "map": f"MP{RUN_TAG}", "photo": f"LP{RUN_TAG}", "spots": f"LS{RUN_TAG}",
           "red": f"SR{RUN_TAG}", "blue": f"SB{RUN_TAG}", "drawn": drawn, "unread": unread}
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

    async def draw(map_id, bbox, width, height, renderer, bgcolor, style_json, frame_on_drone=False, not_drawn=frozenset()):
        drawn.append(style_json)
        png = io.BytesIO()
        Image.new("RGB", (width, height), (len(drawn) * 40, 90, 60)).save(png, "PNG")
        return Response(content=png.getvalue(), media_type="image/png"), list(unread)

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
    for colour in ("#00aa00", "#aa0000"):  # a colour a person gave the layer on this map
        await _change("INSERT INTO layer_paint_overrides (map_id, layer_id, overrides_json) VALUES ($1, $2, $3::jsonb) "
                      "ON CONFLICT (map_id, layer_id) DO UPDATE SET overrides_json = EXCLUDED.overrides_json",
                      farm["map"], farm["spots"], json.dumps({"color": colour}))
        await _picture(client, farm)
        await _picture(client, farm)
    assert len(farm["drawn"]) == 6
    await _change("UPDATE map_layers SET bounds = ARRAY[30.1, -1.96, 30.12, -1.94] WHERE layer_id = $1", farm["photo"])
    await _picture(client, farm)  # where the land lies is filled in later for some layers: the picture frames it
    assert len(farm["drawn"]) == 7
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
        return Response(content=b"not an image", media_type="application/json"), []

    monkeypatch.setattr(map_service, "render_map_internal", fail)
    assert await _picture(client, farm) == _stand_in()
    assert "Contents" not in get_s3_client().list_objects_v2(Bucket=get_bucket_name(), Prefix=_kept_under(farm))


@pytest.mark.anyio
async def test_a_picture_without_a_photo_that_could_not_be_read_is_drawn_again_after_a_while(client, farm, monkeypatch):
    """A photo that did not answer in time leaves an empty piece of background: kept like any other, a card showed that until
    somebody changed the map."""
    farm["unread"].append(farm["photo"])
    without = await _picture(client, farm)
    assert await _picture(client, farm) == without and len(farm["drawn"]) == 1  # not again at every look
    farm["unread"].clear()
    monkeypatch.setattr(map_service, "UNREAD_PICTURE_FOR", timedelta(0))
    whole = await _picture(client, farm)
    assert whole != without
    assert await _picture(client, farm) == whole and len(farm["drawn"]) == 2


@pytest.mark.anyio
async def test_a_picture_asked_for_by_its_address_names_the_layers_it_lacks(client, farm, monkeypatch):
    monkeypatch.setattr(postgres_routes, "render_map_internal", map_service.render_map_internal)  # what `farm` put there
    address = f"/api/maps/{farm['map']}/render.png"
    whole = await client.get(address)
    assert whole.status_code == 200 and "x-layers-not-read" not in whole.headers
    farm["unread"].append(farm["photo"])
    assert (await client.get(address)).headers["x-layers-not-read"] == farm["photo"]


@pytest.mark.anyio
async def test_a_map_two_people_open_at_once_is_drawn_once(client, farm):
    first, second = await asyncio.gather(_picture(client, farm), _picture(client, farm))
    assert first == second and len(farm["drawn"]) == 1


@pytest.mark.anyio
async def test_a_photo_that_cannot_be_read_now_is_told_from_one_still_being_prepared(farm, monkeypatch, tmp_path):
    async def no_answer(*args, **kwargs):
        return None

    monkeypatch.setattr(map_service.raster_display, "preview_png", no_answer)
    source = map_service.inline_raster_source_id(farm["photo"])
    style = {"sources": {source: {"type": "raster", "tiles": ["/api/layer/x/{z}/{x}/{y}.png"]}},
             "layers": [{"id": "photo", "type": "raster", "source": source}]}
    drawable = await map_service.style_for_native_render(style, str(tmp_path))
    assert (drawable.left_out, drawable.unread) == ([source], [farm["photo"]]) and drawable.style["layers"] == []
    # its picture is drawn again when its file is there: the layer has changed then
    await _change("UPDATE map_layers SET metadata = '{}'::jsonb WHERE layer_id = $1", farm["photo"])
    drawable = await map_service.style_for_native_render(style, str(tmp_path))
    assert (drawable.left_out, drawable.unread) == ([source], [])


@pytest.mark.anyio
async def test_a_database_that_does_not_answer_holds_up_no_picture(farm, monkeypatch, tmp_path):
    """A layer from somebody's own database is drawn from a copy, made at its first use. A database that did not answer kept a
    drawing waiting for good, and with it one of the two places in which every map's picture is drawn."""
    asked, answers = [], asyncio.Event()

    async def copy(layer_id):
        asked.append(layer_id)
        await answers.wait()
        return "test/picture.pmtiles"

    monkeypatch.setattr(map_service, "postgis_layer_pmtiles_key", copy)
    monkeypatch.setattr(map_service, "COPY_WAIT_SECONDS", 0.05)
    layer = farm["spots"]
    await _change("UPDATE map_layers SET type = 'postgis' WHERE layer_id = $1", layer)
    style = {"sources": {layer: {"type": "vector", "tiles": [f"/api/layer/{layer}/{{z}}/{{x}}/{{y}}.mvt"]}},
             "layers": [{"id": "roads", "type": "line", "source": layer, "source-layer": "reprojectedfgb"}]}

    async def drawable():
        return await asyncio.wait_for(map_service.style_for_native_render(style, str(tmp_path)), 5)

    for _ in range(2):
        assert (await drawable())[1:3] == ([layer], [layer])  # left out, and to be tried again
    assert asked == [layer]  # the second picture waited for the same copy
    answers.set()
    assert (await drawable())[1:3] == ([], [])


@pytest.mark.anyio
async def test_a_map_that_cannot_be_drawn_is_tried_once_for_everybody_who_asks_meanwhile(client, farm, monkeypatch):
    looked, tries, look = [], [], map_service._kept_picture

    async def looks(*args):
        kept = await look(*args)
        looked.append(1)
        return kept

    async def takes_too_long(*args, **kwargs):
        tries.append(1)
        while len(looked) < 3:  # until all three have asked
            await asyncio.sleep(0.01)
        raise HTTPException(504, "The map took too long to draw. Try again.")

    monkeypatch.setattr(map_service, "_kept_picture", looks)
    monkeypatch.setattr(map_service, "render_map_internal", takes_too_long)
    replies = await asyncio.gather(*(client.get(f"/api/projects/{farm['project']}/social.webp") for _ in range(3)))
    assert [reply.status_code for reply in replies] == [200] * 3  # each has the stand-in
    assert len(tries) == 1


def _instead_of(program: str, does: str, folder, monkeypatch) -> None:
    """Puts a script in the place of a program: it writes its own number into `folder`/pid and does this."""
    (folder / program).write_text(f"#!/bin/sh\necho $$ > {folder}/pid\n{does}\n")
    (folder / program).chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")


@pytest.mark.anyio
async def test_a_copy_that_never_comes_is_given_up_so_that_the_next_picture_can_ask_again(farm, monkeypatch, tmp_path):
    """Every picture waits for the copy that is being made: while a database that never answered was still being read, no other
    was tried, even once the database worked again."""
    _instead_of("ogr2ogr", "exec sleep 600", tmp_path, monkeypatch)
    monkeypatch.setattr(pmtiles, "EXPORT_SECONDS", 1.0)
    connection = f"CP{RUN_TAG}"
    await _change("INSERT INTO project_postgres_connections (id, project_id, user_id, connection_uri) "
                  "VALUES ($1, $2, $3::uuid, 'postgresql://example.invalid/db')", connection, farm["project"], farm["owner"])
    try:
        with pytest.raises(RuntimeError, match="did not give"):
            await asyncio.wait_for(pmtiles.generate_pmtiles_for_postgis_layer(
                farm["spots"], connection, "SELECT 1", 1, farm["owner"], farm["project"]), 5)
    finally:
        await _change("DELETE FROM project_postgres_connections WHERE id = $1", connection)
    with pytest.raises(ProcessLookupError):
        os.kill(int((tmp_path / "pid").read_text()), 0)


@pytest.mark.anyio
async def test_homes_picture_is_framed_on_the_land_it_shows_not_on_the_land_that_gave_way(monkeypatch, tmp_path):
    """A parcel asked about after its district was a dot in a frame as wide as the district (2027-01-02)."""
    boxes = {"Ldistrict": [29.25, -2.35, 29.55, -1.9], "Lparcel": [29.351, -2.0705, 29.3515, -2.0701]}
    Image.new("RGB", (8, 4)).save(tmp_path / "drawn.png")
    _instead_of("xvfb-run", f'cat > {tmp_path}/asked\ncp {tmp_path}/drawn.png "$4"', tmp_path, monkeypatch)

    class Layers:
        async def fetch(self, *_):
            return [{"layer_id": layer, "bounds": box} for layer, box in boxes.items()]

    @asynccontextmanager
    async def connection(*_, **__):
        yield Layers()

    async def style(*_, **__):
        nothing = {"type": "geojson", "data": {"type": "FeatureCollection", "features": []}}
        return {"version": 8, "sources": dict.fromkeys(boxes, nothing), "layers": [{"id": one, "type": "fill", "source": one} for one in boxes]}

    monkeypatch.setattr(map_service, "get_async_db_connection", connection)
    monkeypatch.setattr(map_service, "get_map_style_internal", style)
    await map_service._draw_picture("M1", None, frozenset({"Ldistrict"}))  # type: ignore[arg-type]
    asked = json.loads((tmp_path / "asked").read_text())
    assert [layer["id"] for layer in asked["style"]["layers"]] == ["Lparcel"]
    assert [float(edge) for edge in asked["bounds"].split(",")] == boxes["Lparcel"]


@pytest.mark.anyio
async def test_a_drawing_that_never_ends_is_stopped_with_all_it_started(monkeypatch, tmp_path):
    """Two are drawn at once: two that never ended would leave every other map without a picture until a restart. What was
    started is asked by what it does, not by its number: in a container nothing takes an ended one off the list."""
    beats = tmp_path / "beats"
    _instead_of("xvfb-run", f"(while :; do echo . >> {beats}; sleep 0.02; done) &\nwait", tmp_path, monkeypatch)
    monkeypatch.setattr(map_service, "DRAWING_SECONDS", 1.0)
    drawing = map_service.render_map_internal("M", "30.1,-1.95,30.11,-1.94", 64, 64, "mbgl", "#ffffff",
                                              {"version": 8, "sources": {}, "layers": []})
    with pytest.raises(HTTPException) as stopped:
        await asyncio.wait_for(drawing, 10)
    assert stopped.value.status_code == 504
    await asyncio.sleep(0.1)
    last = beats.stat().st_size
    await asyncio.sleep(0.5)
    assert last and beats.stat().st_size == last, "what it started is still running"

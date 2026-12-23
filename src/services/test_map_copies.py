"""A map given to somebody is theirs: the drone maps, photos and files on this one map go along, the giver's chats, words
and drawings do not, no file is stored twice, and what one of the two deletes never touches the other's."""

import contextlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.database.pool import get_async_db_connection
from src.services import map_copies, photo_inspections
from src.services.test_farm_records import _FakeS3
from src.tools import create_point

RUN_TAG = uuid.uuid4().hex[:7]


def test_uploads_go_along_and_what_was_drawn_from_them_does_not():
    goes = map_copies.goes_along
    assert goes("raster", "originals/a.tif", {"cog_key": "cog/a"})  # a drone map
    assert goes("vector", "uploads/u/P/L.zip", {"source": "upload", "photo_inspection": {}})  # phone or drone photos
    assert goes("point_cloud", "uploads/u/P/L.laz", {})
    assert not goes("vector", "layers/x.geojson", {"source": "sage_raster_h3_context", "analysis_kind": "raster_h3_context"})
    assert not goes("vector", "layers/x.geojson", {"source": "satellite_view", "analysis_kind": "ndvi"})
    assert not goes("vector", "uploads/u/P/L.geojson", {"original_filename": "point.geojson", "analysis_kind": "point"})
    assert not goes("raster", None, {"remote_cog": True})  # a public picture Sage put on the map
    assert not goes("vector", None, {"source": "remote"})  # read from the giver's own link, which can hold a password
    assert not goes("postgis", None, {})  # read through the giver's own connection


@pytest.mark.anyio
async def test_a_point_sage_puts_on_a_map_is_marked_as_drawn(farm, monkeypatch):
    kept = {}

    async def upload(**given):
        kept.update(given)
        return SimpleNamespace(id="Lpoint")

    monkeypatch.setattr(create_point, "internal_upload_layer", upload)
    who = SimpleNamespace(get_user_id=lambda: farm["who"]["giver"])
    meta = SimpleNamespace(session=who, map_id=farm["at"]["map_new"], conversation_id=0)
    args = create_point.CreatePointLayerArgs(longitude=30.0, latitude=-2.0, label="Well")
    monkeypatch.setattr(create_point, "kue_ephemeral_action", lambda *_: contextlib.nullcontext())
    assert (await create_point.create_point_layer(args, meta))["status"] == "success"
    assert not map_copies.goes_along("vector", "uploads/u/P/Lpoint.geojson", {"analysis_kind": kept["analysis_kind"]})


def test_a_map_waits_only_while_a_drone_map_on_it_is_really_being_made_ready():
    now = datetime.now(timezone.utc)
    ago = lambda **t: now - timedelta(**t)  # noqa: E731
    waits = map_copies.still_prepared
    assert waits("raster", {}, ago(minutes=1)) and not waits("raster", {}, ago(hours=1))  # nobody set to work on it
    working = {"cog_status": "generating", "cog_status_updated_at": ago(hours=1).isoformat()}
    assert waits("raster", working, ago(hours=2))
    assert not waits("raster", {**working, "cog_status_updated_at": ago(hours=7).isoformat()}, ago(hours=8))  # it died
    assert not waits("raster", {"cog_status": "failed"}, now) and not waits("raster", {"cog_key": "cog/a"}, now)
    assert not waits("vector", {}, now)


def test_the_copy_knows_its_file_but_nothing_of_the_givers_other_layers_or_running_work():
    facts = {"cog_key": "cog/a", "flown_on": "2026-12-01", "plot_map_layer_id": "Lplots", "reused_cog_from_layer_id": "Lold",
             "bands_naming": {"at": "now", "by": "giver"}, "photo_inspection": {"photos": 3, "storage_prefix": "inspections/P1/L1/"}}
    copied = map_copies.facts_of_copy("L1", facts)
    assert copied == {"cog_key": "cog/a", "flown_on": "2026-12-01", "given": True,
                      "photo_inspection": {"photos": 3, "storage_prefix": "inspections/P1/L1/", "photos_of": "L1"}}
    assert photo_inspections.stored_prefix(copied, "L2") == "inspections/P1/L1/"  # the photos are read where they are
    again = map_copies.facts_of_copy("L2", copied)  # given on: still the first layer's photos
    assert photo_inspections.stored_prefix(again, "L3") == "inspections/P1/L1/"
    assert photo_inspections.taken_for(again, "L3") == "L1"


class _Store(_FakeS3):
    async def list_objects_v2(self, Bucket, Prefix, **_):
        return {"Contents": [{"Key": k} for k in sorted(self.objects) if k.startswith(Prefix)]}


@pytest.fixture
async def farm(monkeypatch):
    """Two people; the first has two maps. "Hill farm": an older version, a drone map, phone photos, a layer Sage drew and one
    from a connected database, and a chat. "Valley farm": another drone map."""
    who = {k: str(uuid.uuid4()) for k in ("giver", "friend")}
    at = {k: f"{k[0].upper()}{i}{RUN_TAG}" for i, k in enumerate(
        ("project", "other_project", "map_old", "map_new", "map_other", "layer_drone", "layer_phone", "layer_sage",
         "layer_database", "layer_other", "style_drone", "connection"))}
    files = {"drone": f"cog/{RUN_TAG}/drone.tif", "phone": f"inspections/{at['project']}/{at['layer_phone']}/",
             "tiles": f"tiles/{RUN_TAG}/phone.pmtiles", "original": f"originals/{RUN_TAG}.tif"}
    facts = {
        "layer_drone": ("raster", files["original"], {"cog_key": files["drone"], "cog_status": "ready"}),
        "layer_phone": ("vector", "uploads/phone.zip", {"source": "upload", "pmtiles_key": files["tiles"],
                                                        "photo_inspection": {"photos": 1, "storage_prefix": files["phone"]}}),
        "layer_sage": ("vector", "layers/sage.geojson", {"source": "sage_x", "analysis_kind": "x"}),
        "layer_database": ("postgis", None, {}),
        "layer_other": ("raster", "originals/other.tif", {"cog_key": f"cog/{RUN_TAG}/other.tif"}),
    }
    on_hill_farm = [at[k] for k in ("layer_sage", "layer_drone", "layer_phone", "layer_database")]
    store = _Store()
    for key in (files["drone"], files["tiles"], files["original"], f"{files['phone']}{'a' * 64}.jpg"):
        store.objects[key] = b"bytes"

    async def client(*_a, **_k):
        return store

    monkeypatch.setattr(map_copies, "get_async_s3_client", client)
    async with get_async_db_connection() as conn:
        for name, user in who.items():
            await conn.execute("INSERT INTO users (internal_uuid, email) VALUES ($1, $2)", user, f"{name}-{RUN_TAG}@example.test")
        for project, title, maps in ((at["project"], "Hill farm", [at["map_old"], at["map_new"]]),
                                     (at["other_project"], "Valley farm", [at["map_other"]])):
            await conn.execute("INSERT INTO user_mundiai_projects (id, owner_uuid, maps, title, industry) "
                               "VALUES ($1, $2::uuid, $3::text[], $4, 'agriculture')", project, who["giver"], maps, title)
        for map_id, project, layers in ((at["map_old"], at["project"], [at["layer_drone"]]),
                                        (at["map_new"], at["project"], on_hill_farm),
                                        (at["map_other"], at["other_project"], [at["layer_other"]])):
            await conn.execute("INSERT INTO user_mundiai_maps (id, project_id, owner_uuid, title, layers, basemap) "
                               "VALUES ($1, $2, $3::uuid, 'a map', $4::text[], 'esri_satellite')", map_id, project, who["giver"], layers)
        for name, (kind, s3_key, metadata) in facts.items():
            await conn.execute("INSERT INTO map_layers (layer_id, owner_uuid, name, type, s3_key, metadata, bounds) "
                               "VALUES ($1, $2::uuid, $3, $4, $5, $6::jsonb, ARRAY[29.0, -2.0, 29.1, -1.9])",
                               at[name], who["giver"], name, kind, s3_key, json.dumps(metadata))
        await conn.execute("INSERT INTO layer_styles (style_id, layer_id, style_json, created_by) VALUES ($1, $2, $3::jsonb, $4::uuid)",
                           at["style_drone"], at["layer_drone"],
                           json.dumps([{"id": f"{at['layer_drone']}-raster", "source": at["layer_drone"], "type": "raster"}]), who["giver"])
        await conn.execute("INSERT INTO map_layer_styles (map_id, layer_id, style_id) VALUES ($1, $2, $3)",
                           at["map_new"], at["layer_drone"], at["style_drone"])
        chat = await conn.fetchval("INSERT INTO conversations (project_id, owner_uuid, title) VALUES ($1, $2::uuid, 'mine') RETURNING id",
                                   at["project"], who["giver"])
    yield {"who": who, "at": at, "files": files, "store": store, "on_hill_farm": on_hill_farm, "chat": chat}
    async with get_async_db_connection() as conn:
        people = list(who.values())
        await conn.execute("DELETE FROM conversations WHERE owner_uuid::text = ANY($1::text[])", people)
        layers = [r["layer_id"] for r in await conn.fetch("SELECT layer_id FROM map_layers WHERE owner_uuid::text = ANY($1::text[])", people)]
        for table in ("map_layer_styles", "layer_styles", "map_layers"):
            await conn.execute(f"DELETE FROM {table} WHERE layer_id = ANY($1::text[])", layers)
        await conn.execute("DELETE FROM user_mundiai_maps WHERE owner_uuid::text = ANY($1::text[])", people)
        await conn.execute("DELETE FROM user_mundiai_projects WHERE owner_uuid::text = ANY($1::text[])", people)
        await conn.execute("DELETE FROM users WHERE internal_uuid = ANY($1::text[])", people)


async def _give(farm) -> str:
    async with get_async_db_connection() as conn, conn.transaction():
        return await map_copies.make_own(conn, farm["at"]["project"], farm["who"]["friend"])


async def _layers_of(project: str) -> list[dict]:
    async with get_async_db_connection() as conn:
        rows = await conn.fetch(
            "SELECT l.*, m.id AS map_id, m.basemap FROM user_mundiai_projects p JOIN user_mundiai_maps m ON m.id = p.maps[1] "
            "JOIN LATERAL unnest(m.layers) WITH ORDINALITY AS u(id, place) ON true JOIN map_layers l ON l.layer_id = u.id "
            "WHERE p.id = $1 ORDER BY u.place", project)
    return [{**dict(r), "metadata": map_copies._facts(r["metadata"])} for r in rows]


@pytest.mark.anyio
async def test_the_friend_gets_this_one_map_with_its_drone_map_and_phone_photos_and_nothing_else(farm):
    at, who, files = farm["at"], farm["who"], farm["files"]
    own = await _give(farm)
    async with get_async_db_connection(user_id=who["friend"]) as conn:  # as the friend may see it
        seen = await conn.fetch("SELECT id, owner_uuid::text AS owner, title FROM user_mundiai_projects")
        assert [(r["id"], r["owner"], r["title"]) for r in seen] == [(own, who["friend"], "Hill farm")]  # not Valley farm
        assert await conn.fetchval("SELECT count(*) FROM conversations") == 0  # nor the giver's chat
    layers = await _layers_of(own)
    assert [layer["name"] for layer in layers] == ["layer_drone", "layer_phone"]  # in their order; Sage's drawing stays
    assert {str(layer["owner_uuid"]) for layer in layers} == {who["friend"]}
    assert not {layer["layer_id"] for layer in layers} & set(farm["on_hill_farm"])  # ids of their own: names, counts start clean
    drone, phone = layers
    assert (drone["s3_key"], drone["metadata"]["cog_key"]) == (files["original"], files["drone"])  # the same stored file
    assert photo_inspections.stored_prefix(phone["metadata"], phone["layer_id"]) == files["phone"]
    assert drone["basemap"] == "esri_satellite"
    async with get_async_db_connection() as conn:
        style = await conn.fetchval("SELECT s.style_json::text FROM map_layer_styles m JOIN layer_styles s USING (style_id) "
                                    "WHERE m.map_id = $1", drone["map_id"])
        assert drone["layer_id"] in style and at["layer_drone"] not in style
        assert await conn.fetchval("SELECT layers FROM user_mundiai_maps WHERE id = $1", at["map_new"]) == farm["on_hill_farm"]


@pytest.mark.anyio
async def test_a_file_goes_only_with_the_last_layer_that_uses_it_whoever_deletes_first(farm):
    at, files, stored = farm["at"], farm["files"], farm["store"].objects
    own = await _give(farm)
    copies = {layer["name"]: layer for layer in await _layers_of(own)}

    async def delete(layer_id: str) -> None:
        async with get_async_db_connection() as conn:
            facts = map_copies._facts(await conn.fetchval("SELECT metadata FROM map_layers WHERE layer_id = $1", layer_id))
            for table in ("map_layer_styles", "layer_styles", "map_layers"):
                await conn.execute(f"DELETE FROM {table} WHERE layer_id = $1", layer_id)
            await map_copies.forget_files(conn, layer_id, facts)

    shared = {files["drone"], files["tiles"], f"{files['phone']}{'a' * 64}.jpg"}
    await delete(at["layer_drone"])  # the giver's drone map, and the friend's photos
    await delete(copies["layer_phone"]["layer_id"])
    assert shared <= set(stored)  # each still used by the other person
    await delete(copies["layer_drone"]["layer_id"])
    await delete(at["layer_phone"])
    assert not shared & set(stored)


@pytest.mark.anyio
async def test_nothing_half_made_is_given(farm):
    at = farm["at"]
    async with get_async_db_connection() as conn:
        await conn.execute("UPDATE map_layers SET metadata = '{\"cog_status\": \"generating\"}' WHERE layer_id = $1", at["layer_drone"])
    with pytest.raises(map_copies.NotReadyYet):
        await _give(farm)
    async with get_async_db_connection() as conn:
        await conn.execute("UPDATE user_mundiai_maps SET layers = $2::text[] WHERE id = $1", at["map_new"], [at["layer_sage"]])
    with pytest.raises(map_copies.NothingToGive):
        await _give(farm)
    async with get_async_db_connection() as conn:
        await conn.execute("UPDATE user_mundiai_projects SET soft_deleted_at = now() WHERE id = $1", at["project"])
    with pytest.raises(LookupError):
        await _give(farm)

"""Claude's close look at a photo taken on the ground, end to end (src/routes/drone_card_routes.py): the switch, the
rights (get_layer to read a look, edit_layer to ask for one), the farm-project gate, a drone still refused, the day's
spending, and what is shown. The model is replaced by a canned look, so nothing leaves the test."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import io
import json
import uuid

import asyncpg
import pytest
from PIL import Image

from src.database.pool import _build_postgres_url
from src.dependencies.redis_client import get_async_redis
from src.dependencies.session import ServiceUserContext, verify_session_required
from src.services import close_look, photo_inspections
from src.utils import get_bucket_name, get_s3_client
from src.wsgi import app

RUN_TAG = uuid.uuid4().hex[:6]
_RUN_IN_BACKGROUND = close_look.run_once  # the real one: looks_on runs the look in the request
EDITOR, VIEWER = str(uuid.uuid4()), str(uuid.uuid4())
_LOOK = {
    "what_is_shown": "A bean leaf held in a hand.",
    "crops": [{"crop": "Common bean", "where": "the leaf", "stage": "vegetative", "confidence": "high"}],
    "problems": [{"sign": "Small brown spots", "where": "the leaf", "likely_cause": "Angular leaf spot",
                  "confidence": "medium"}],
    "weeds": "None seen.", "damage": "None seen.",
    "cannot_tell": ["Whether it is angular leaf spot."], "check": ["Look under the leaf for grey growth."],
}


def _jpeg(colour: tuple[int, int, int]) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 48), colour).save(out, "JPEG")
    return out.getvalue()


def _facts(data: bytes, name: str, *, drone: bool) -> photo_inspections.PhotoFacts:
    return photo_inspections.PhotoFacts(
        sha256=hashlib.sha256(data).hexdigest(), filename=name, width=64, height=48, taken_at="2026-12-19T09:14:05",
        lat=-1.95, lon=30.06, altitude_m=None, relative_altitude_m=60.0 if drone else None,
        gimbal_pitch=-90.0 if drone else None, gimbal_yaw=None, flight_yaw=None, make=None, model=None, orientation=1)


async def _admin():
    conn = await asyncpg.connect(_build_postgres_url())
    await conn.execute("SELECT set_config('app.user_id', '', false)")  # seeding: the admin branch of RLS
    return conn


@pytest.fixture
async def inspection():
    """A project (owner, one editor, one viewer) whose map shows a photo inspection of two photos: one from a phone,
    one from a drone, both stored with their facts under the layer's own prefix."""
    made = []

    async def make(industry="agriculture"):
        owner, tag = str(uuid.uuid4()), f"{RUN_TAG}{len(made)}"
        ids = {"owner": owner, "project": f"PG{tag}"[:12], "map": f"MG{tag}"[:12], "layer": f"LG{tag}"[:12]}
        prefix = photo_inspections.storage_prefix(ids["project"], ids["layer"])
        phone, drone = _jpeg((40, 120, 40)), _jpeg((120, 90, 60))
        facts = [_facts(phone, "leaf.jpg", drone=False), _facts(drone, "DJI_0001.jpg", drone=True)]
        ids.update(prefix=prefix, phone=facts[0].sha256, drone=facts[1].sha256)
        conn = await _admin()
        try:
            await conn.execute(
                "INSERT INTO user_mundiai_projects (id, owner_uuid, editor_uuids, viewer_uuids, title, industry) "
                "VALUES ($1, $2::uuid, ARRAY[$3::uuid], ARRAY[$4::uuid], 'ground look test', $5)",
                ids["project"], owner, EDITOR, VIEWER, industry)
            await conn.execute(
                "INSERT INTO user_mundiai_maps (id, project_id, owner_uuid, title, layers) "
                "VALUES ($1, $2, $3::uuid, 'ground look test', ARRAY[$4])", ids["map"], ids["project"], owner,
                ids["layer"])
            await conn.execute(
                "INSERT INTO map_layers (layer_id, owner_uuid, name, type, metadata, source_map_id) "
                "VALUES ($1, $2::uuid, 'field photos', 'vector', $3::jsonb, $4)",
                ids["layer"], owner, json.dumps({"original_format": "photo_zip",
                                                 "photo_inspection": photo_inspections.summary(facts, prefix)}),
                ids["map"])
        finally:
            await conn.close()
        store, bucket = get_s3_client(), get_bucket_name()
        for data, f in ((phone, facts[0]), (drone, facts[1])):
            store.put_object(Bucket=bucket, Key=photo_inspections.photo_key(prefix, f), Body=data)
        store.put_object(Bucket=bucket, Key=photo_inspections.facts_key(prefix),
                         Body=json.dumps({"version": 1, "photos": [dataclasses.asdict(f) for f in facts]}).encode())
        made.append(ids)
        return ids

    yield make
    conn = await _admin()
    store, bucket = get_s3_client(), get_bucket_name()
    try:
        for ids in made:
            await conn.execute("DELETE FROM map_layers WHERE layer_id = $1", ids["layer"])
            await conn.execute("DELETE FROM user_mundiai_maps WHERE id = $1", ids["map"])
            await conn.execute("DELETE FROM user_mundiai_projects WHERE id = $1", ids["project"])
            for prefix in (ids["prefix"], f"{close_look.STORE_PREFIX}/ground/{ids['layer']}/"):
                for item in store.list_objects_v2(Bucket=bucket, Prefix=prefix).get("Contents", []):
                    store.delete_object(Bucket=bucket, Key=item["Key"])
    finally:
        await conn.close()
        app.dependency_overrides.pop(verify_session_required, None)


@pytest.fixture
def looks_on(monkeypatch):
    """The switches on, a canned look instead of Claude, and the background run awaited in the request."""
    monkeypatch.setenv("PHOTO_INSPECTIONS", "1")
    monkeypatch.setenv("GROUND_LOOK", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("CLOSE_LOOK_DAILY_USD", "5")
    asked = []

    async def look(_redis, picture, facts, place):
        asked.append({"size": picture.size, "facts": facts, "place": place})
        return {"method": close_look.GROUND_METHOD, "place": place, **_LOOK}

    async def inline(_redis, _lock_name, work):
        await work()
        return True

    monkeypatch.setattr(close_look, "look_at_ground_photo", look)
    monkeypatch.setattr(close_look, "run_once", inline)
    return asked


def _as(user: str) -> None:
    app.dependency_overrides[verify_session_required] = lambda: ServiceUserContext(user)


def _url(ids: dict, sha: str) -> str:
    return f"/api/layer/{ids['layer']}/photos/{sha}/close-look"


@pytest.mark.anyio
async def test_with_the_switch_off_no_look_is_offered(client, inspection, looks_on, monkeypatch):
    ids = await inspection()
    monkeypatch.delenv("GROUND_LOOK")
    _as(ids["owner"])
    assert [(await client.get(_url(ids, ids["phone"]))).status_code,
            (await client.post(_url(ids, ids["phone"]))).status_code] == [404, 404]
    assert looks_on == []


@pytest.mark.anyio
async def test_a_person_asks_for_a_look_at_one_phone_photo_and_sees_what_claude_thinks(client, inspection, looks_on):
    ids = await inspection()
    _as(VIEWER)
    assert (await client.get(_url(ids, ids["phone"]))).json() == {"state": "none", "note": None}
    refused = await client.post(_url(ids, ids["phone"]))
    assert refused.status_code == 403 and looks_on == []  # a viewer cannot send a client's photo out

    _as(EDITOR)
    started = await client.post(_url(ids, ids["phone"]))
    assert started.status_code == 200, started.text
    (asked,) = looks_on
    assert asked["size"] == (64, 48) and asked["facts"] == "taken 2026-12-19 09:14 local time"
    assert asked["place"].endswith(", Rwanda") or asked["place"] == "the area at latitude -1.95, longitude 30.06"
    shown = started.json()
    assert shown["state"] == "ready"
    assert shown["note"] == {"said": [{"label": "Looks like", "text": "Common bean. Vegetative."},
                                      {"label": "Claude thinks", "text": "Angular leaf spot."},
                                      {"label": "Weeds", "text": "None seen."}, {"label": "Damage", "text": "None seen."}],
                             "signs": ["Small brown spots (the leaf)"]}
    assert "grey growth" not in json.dumps(shown)  # what it would check and what it doubts are kept, not shown

    _as(VIEWER)
    assert (await client.get(_url(ids, ids["phone"]))).json() == shown
    _as(EDITOR)
    assert (await client.post(_url(ids, ids["phone"]))).json() == shown and len(looks_on) == 1  # kept: not asked again


@pytest.mark.anyio
async def test_a_drone_still_a_telecom_project_and_a_wrong_name_get_no_look(client, inspection, looks_on):
    ids = await inspection()
    _as(ids["owner"])
    assert (await client.post(_url(ids, ids["drone"]))).status_code == 404  # a drone photo's look is the field's
    assert (await client.post(_url(ids, "ab" * 32))).status_code == 404  # not in this inspection
    assert (await client.get(_url(ids, "not-a-sha"))).status_code == 400
    towers = await inspection(industry="telecom")
    _as(towers["owner"])
    assert (await client.post(_url(towers, towers["phone"]))).status_code == 404
    assert looks_on == []


@pytest.mark.anyio
async def test_when_the_days_close_looks_are_spent_none_is_asked(client, inspection, looks_on, monkeypatch):
    ids = await inspection()

    async def all_of_it(_redis):
        return 5.0

    monkeypatch.setattr(close_look, "spent_today", all_of_it)
    _as(ids["owner"])
    answer = await client.post(_url(ids, ids["phone"]))
    assert answer.status_code == 200 and answer.json() == {"state": "spent", "note": None}
    assert looks_on == []


@pytest.mark.anyio
async def test_a_look_that_did_not_come_back_is_said(client, inspection, looks_on, monkeypatch):
    # The look runs in the background, as on the server; when it fails the panel is told so, not left with "none".
    ids = await inspection()

    async def fails(_redis, picture, facts, place):
        raise RuntimeError("Claude did not answer")

    monkeypatch.setattr(close_look, "look_at_ground_photo", fails)
    monkeypatch.setattr(close_look, "run_once", _RUN_IN_BACKGROUND)
    _as(EDITOR)
    shown = (await client.post(_url(ids, ids["phone"]))).json()
    for _ in range(100):
        if shown["state"] != "working":
            break
        await asyncio.sleep(0.05)
        shown = (await client.get(_url(ids, ids["phone"]))).json()
    assert shown == {"state": "failed", "note": None}


@pytest.mark.anyio
async def test_while_a_look_runs_it_is_said_and_no_second_one_starts(client, inspection, looks_on, monkeypatch):
    # The lock decides, as on the server: a tap while this photo's look runs answers "working" and asks Claude nothing.
    ids = await inspection()
    monkeypatch.setattr(close_look, "run_once", _RUN_IN_BACKGROUND)
    lock_name = close_look.ground_lock(ids["layer"], ids["phone"])
    held = get_async_redis().lock(f"close_look:{lock_name}", timeout=60, thread_local=False)  # run_once's lock
    assert await held.acquire(blocking=False)
    try:
        _as(EDITOR)
        working = {"state": "working", "note": None}
        assert (await client.post(_url(ids, ids["phone"]))).json() == working
        assert (await client.get(_url(ids, ids["phone"]))).json() == working
        assert looks_on == []
    finally:
        await held.release()

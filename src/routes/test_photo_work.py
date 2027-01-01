"""A drone map whose preparation was cut off by a restart is taken up again (src/services/photo_work.py)."""

import asyncio
import json
import uuid
from datetime import datetime, timezone

import pytest
from redis.exceptions import ConnectionError as RedisAway

from src.database.pool import async_conn
from src.routes import postgres_routes
from src.services import photo_work


class Lock:
    def __init__(self, kept, name, timeout):
        self.kept, self.name = kept, name

    async def acquire(self, blocking=False):
        if self.name in self.kept:
            return False
        self.kept.add(self.name)
        return True

    async def reacquire(self):
        return True

    async def release(self):
        self.kept.discard(self.name)


class Redis:
    def __init__(self):
        self.kept = set()

    def lock(self, name, timeout):
        return Lock(self.kept, name, timeout)


class NoRedis:
    def lock(self, name, timeout):
        class Away:
            async def acquire(self, blocking=False):
                raise RedisAway("away")
        return Away()


@pytest.fixture
async def photos():
    """Drone maps in every state, on one live map; and one that lies on no map any more."""
    owner, project, shown, gone = str(uuid.uuid4()), "Pphotowork1", "Mphotowork1", "Mphotowork2"
    states = {
        "Lwcutoff01": ({"cog_status": "generating"}, "1 hour", shown),
        "Lwcutoff02": ({"cog_status": "generating", "cog_tries": 1}, "3 days", shown),
        "Lwtoooft01": ({"cog_status": "generating", "cog_tries": 3}, "1 hour", shown),
        "Lwnostart1": ({}, "1 hour", shown),
        "Lwjustnow1": ({}, "1 minute", shown),
        "Lwready001": ({"cog_status": "ready", "cog_key": "cog/x"}, "1 hour", shown),
        "Lwfailed01": ({"cog_status": "failed"}, "1 hour", shown),
        "Lwdrawn001": ({"analysis_kind": "slope"}, "1 hour", shown),
        "Lwold00001": ({}, "90 days", shown),
        "Lwdeleted1": ({"cog_status": "generating"}, "1 hour", gone),
    }
    async with async_conn("test") as conn:
        await conn.execute("DELETE FROM user_mundiai_maps WHERE project_id = $1", project)
        await conn.execute("DELETE FROM user_mundiai_projects WHERE id = $1", project)
        await conn.execute("INSERT INTO user_mundiai_projects (id, owner_uuid, maps, title) VALUES ($1, $2, $3, 'photo work')",
                           project, uuid.UUID(owner), [shown, gone])
        for map_id, deleted in ((shown, None), (gone, datetime.now(timezone.utc))):
            await conn.execute(
                "INSERT INTO user_mundiai_maps (id, project_id, owner_uuid, layers, title, soft_deleted_at) "
                "VALUES ($1, $2, $3, $4, 'm', $5::timestamptz)", map_id, project, uuid.UUID(owner),
                [layer for layer, (_, _, where) in states.items() if where == map_id],
                deleted)
        for layer, (facts, age, where) in states.items():
            await conn.execute(
                "INSERT INTO map_layers (layer_id, owner_uuid, name, type, s3_key, metadata, source_map_id, created_on) "
                f"VALUES ($1::varchar, $2, $1::varchar, 'raster', 'uploads/' || $1::varchar, $3::jsonb, $4, now() - interval '{age}')",
                layer, uuid.UUID(owner), json.dumps(facts), where)
    yield states
    async with async_conn("test") as conn:
        await conn.execute("DELETE FROM map_layers WHERE owner_uuid = $1", uuid.UUID(owner))
        await conn.execute("DELETE FROM user_mundiai_maps WHERE owner_uuid = $1", uuid.UUID(owner))
        await conn.execute("DELETE FROM user_mundiai_projects WHERE owner_uuid = $1", uuid.UUID(owner))


async def _facts(layer):
    async with async_conn("test") as conn:
        return json.loads(await conn.fetchval("SELECT metadata::text FROM map_layers WHERE layer_id = $1", layer))


@pytest.mark.anyio
async def test_only_what_was_cut_off_is_taken_up_and_each_once(photos):
    asked = []

    async def prepare(layer, stored):
        asked.append((layer, stored))

    done = await photo_work.take_up(Redis(), prepare)
    assert sorted(done) == ["Lwcutoff01", "Lwcutoff02", "Lwnostart1"]
    assert sorted(asked) == [(layer, f"uploads/{layer}") for layer in sorted(done)]
    assert (await _facts("Lwcutoff01"))["cog_tries"] == 1 and (await _facts("Lwcutoff02"))["cog_tries"] == 2


@pytest.mark.anyio
async def test_a_file_that_stops_the_app_each_time_is_given_up_in_plain_words(photos):
    async def prepare(layer, stored):
        assert layer != "Lwtoooft01"

    await photo_work.take_up(Redis(), prepare)
    facts = await _facts("Lwtoooft01")
    assert facts["cog_status"] == "failed" and facts["cog_status_detail"] == photo_work.GIVEN_UP


@pytest.mark.anyio
async def test_a_map_somebody_is_preparing_is_left_alone(photos):
    redis, asked = Redis(), []

    async def prepare(layer, stored):
        asked.append(layer)

    async with photo_work.holding(redis, "Lwcutoff01") as mine:
        assert mine
        async with photo_work.holding(redis, "Lwcutoff01") as second:
            assert not second
        await photo_work.take_up(redis, prepare)
    assert "Lwcutoff01" not in asked and "Lwcutoff02" in asked
    await photo_work.take_up(redis, prepare)
    assert "Lwcutoff01" in asked


@pytest.mark.anyio
@pytest.mark.parametrize("redis", [None, NoRedis()])
async def test_without_redis_a_map_is_prepared_all_the_same(redis):
    async with photo_work.holding(redis, "Lwany") as mine:
        assert mine


@pytest.mark.anyio
async def test_a_map_its_own_upload_finished_meanwhile_is_left_as_it_is(photos):
    """The maps are prepared one after the other, minutes each: the second was finished while the first was made, and its file moved."""
    asked = []

    async def prepare(layer, stored):
        asked.append(layer)
        async with async_conn("test") as conn:
            await conn.execute("UPDATE map_layers SET s3_key = 'originals/x', metadata = metadata || "
                               """'{"cog_status": "ready", "cog_key": "cog/y"}' WHERE layer_id LIKE 'Lwcutoff0%'""")

    await photo_work.take_up(Redis(), prepare)
    assert len([layer for layer in asked if layer.startswith("Lwcutoff0")]) == 1
    assert (await _facts("Lwcutoff01"))["cog_status"] == (await _facts("Lwcutoff02"))["cog_status"] == "ready"


@pytest.mark.anyio
async def test_a_try_that_our_own_restart_ends_does_not_count(photos):
    async def prepare(layer, stored):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await photo_work.take_up(Redis(), prepare)
    assert {(await _facts("Lwcutoff01")).get("cog_tries", 0), (await _facts("Lwcutoff02"))["cog_tries"]} == {0, 1}


@pytest.mark.anyio
@pytest.mark.parametrize("says", ["generating", "failed"])
async def test_a_ready_map_stays_ready_while_it_is_made_anew_and_when_that_fails(photos, says):
    """Cut off in the middle it said "being prepared" for ever, and was left out of the flights of its place."""
    for layer, stays in (("Lwready001", "ready"), ("Lwcutoff01", says)):
        now = await postgres_routes._set_layer_cog_status(layer, says, error="no such file" if says == "failed" else None)
        assert now["cog_status"] == stays == (await _facts(layer))["cog_status"]
        assert says != "failed" or now["cog_error"] == "no such file"

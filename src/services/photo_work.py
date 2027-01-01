"""A drone map whose preparation was cut off is taken up again.

Making a drone map ready to look at takes minutes, in the background of the app (postgres_routes._background_generate_cog). When the
app restarted in the middle, nobody went on with it: the map said "Optimizing" for ever (found 2027-01-01). Whoever prepares a map
now holds it in Redis while the work goes on; one that says it is being prepared and that nobody holds was cut off.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import timedelta
from typing import Any, AsyncIterator, Awaitable, Callable, NamedTuple

import asyncpg
from redis.exceptions import RedisError

from src.database.pool import async_conn
from src.services import background_jobs, layer_facts

logger = logging.getLogger(__name__)

HELD_S = 60.0  # a hold ends this long after its app stopped
FIRST_LOOK_S = HELD_S + 15
LOOK_EVERY_S = 300.0
TRIES = 3  # a file that stops the app each time is not tried for ever
NOT_STARTED_AFTER = timedelta(minutes=15)  # an upload's own work starts right after its answer
GIVEN_UP = "This drone map could not be prepared after several tries. Please upload it again, or send a smaller file."

Prepare = Callable[[str, str], Awaitable[None]]  # (layer, its stored file)


class CutOff(NamedTuple):
    layer_id: str
    stored_key: str
    tries: int


@contextlib.asynccontextmanager
async def holding(redis: Any, layer_id: str) -> AsyncIterator[bool]:
    """True while this is the only one preparing the map; False when another is at it. Without Redis it is prepared all the same."""
    if redis is None:
        yield True
        return
    lock = redis.lock(f"photo-work:{layer_id}", timeout=HELD_S)
    try:
        mine = await lock.acquire(blocking=False)
    except RedisError as error:
        logger.warning("photo work: %s is prepared without a hold: %s", layer_id, error)
        yield True
        return
    if not mine:
        yield False
        return
    async with background_jobs.holding(lock, HELD_S, f"photo work {layer_id}"):
        yield True


async def cut_off(conn: asyncpg.Connection) -> list[CutOff]:
    """The uploaded drone maps that still wait to be prepared, oldest first. Some may be in somebody's hands just now (`holding`)."""
    rows = await conn.fetch(
        """
        SELECT l.layer_id, l.s3_key, COALESCE((l.metadata->>'cog_tries')::int, 0) AS tries
          FROM map_layers l
         WHERE l.type = 'raster' AND COALESCE(l.s3_key, '') <> ''
           AND NOT COALESCE(l.metadata, '{}'::jsonb) ?| ARRAY['cog_key', 'analysis_kind']
           AND (l.metadata->>'cog_status' = 'generating'
                OR (l.metadata->>'cog_status' IS NULL AND l.created_on BETWEEN now() - interval '2 days' AND now() - $1::interval))
           AND EXISTS (SELECT 1 FROM user_mundiai_maps m WHERE l.layer_id = ANY(m.layers) AND m.soft_deleted_at IS NULL)
         ORDER BY l.created_on
        """, NOT_STARTED_AFTER)
    return [CutOff(r["layer_id"], r["s3_key"], r["tries"]) for r in rows]


async def take_up(redis: Any, prepare: Prepare) -> list[str]:
    """Prepares every drone map that was cut off, one after the other. Returns those it went on with."""
    async with async_conn("photo_work.cut_off") as conn:  # no user: background work, on every upload
        waiting = await cut_off(conn)
    done = []
    for photo in waiting:
        async with holding(redis, photo.layer_id) as free:
            if not free:
                continue
            async with async_conn("photo_work.try") as conn:  # no user: background work, on every upload
                # The maps before this one took minutes: its own upload may have finished it, and taken its file away.
                if photo not in await cut_off(conn):
                    continue
                if photo.tries >= TRIES:
                    logger.error("photo work: %s was tried %d times and is given up", photo.layer_id, photo.tries)
                    await layer_facts.change(conn, photo.layer_id, {"cog_status": "failed", "cog_status_detail": GIVEN_UP, "cog_error": GIVEN_UP})
                    continue
                await layer_facts.change(conn, photo.layer_id, {"cog_tries": photo.tries + 1}, new_version=False)
        logger.info("photo work: %s was cut off and is taken up again", photo.layer_id)
        try:
            await prepare(photo.layer_id, photo.stored_key)
        except asyncio.CancelledError:  # the app stops, which is not the file's fault: this try does not count
            async with async_conn("photo_work.try") as conn:  # no user: background work, on every upload
                await layer_facts.change(conn, photo.layer_id, {"cog_tries": photo.tries}, new_version=False)
            raise
        done.append(photo.layer_id)
    return done


async def watch(redis: Any, prepare: Prepare) -> None:
    """For the life of the app."""
    await asyncio.sleep(FIRST_LOOK_S)
    while True:
        try:
            await take_up(redis, prepare)
        except Exception:  # noqa: BLE001 - the loop must survive; the next round looks again
            logger.warning("photo work: looking for drone maps that were cut off failed", exc_info=True)
        await asyncio.sleep(LOOK_EVERY_S)

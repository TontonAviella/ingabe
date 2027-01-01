"""A map of one's own: what a person gets when a map is shared with them (Roger, 2026-12-23).

The other person gets a project of their own, with a map that holds the same drone maps and uploaded files. From then on
the two are separate: what one changes, asks or deletes never touches the other's. Until then an editor worked on the
owner's own map, and changed it for both.

What goes along is the map as it stands: each file somebody uploaded, with its look, its day and its band names.
What stays with the giver is what they did with it: chats and notes, field names, outlines and corrections, counts they
checked, farm records, and every layer Ingabe or Sage drew for them (`analysis_kind`). All of those are kept by project
or by layer, and the copy has ids of its own. A layer read from a connected database or from a link stays too: opening it
takes the giver's own connection or link, and either can hold a password.

No file is stored twice. The new layers point at the files the first ones point at, and a file is deleted only once no
layer points at it (`forget_files`), so either person can delete theirs in any order.

The rules on who may give live in project_people.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import asyncpg

from src.services import photo_content, photo_inspections, stored_files
from src.utils import generate_id, get_async_s3_client, get_bucket_name

logger = logging.getLogger(__name__)

# A job still running on the giver's layer. It writes its result there only.
_RUNNING = ("bands_naming", "bands_naming_failed")
_WORK_TAKES = timedelta(hours=6)  # making a drone map of 12 GB ready takes over an hour
_WORK_STARTS = timedelta(minutes=10)  # from the upload until that work says it runs


class NothingToGive(ValueError):
    """The map holds no drone map and no uploaded file yet."""


class NotReadyYet(ValueError):
    """A drone map on it is still being prepared: a copy made now would stay half made."""


def _facts(metadata: Any) -> dict[str, Any]:
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
    return dict(metadata) if isinstance(metadata, dict) else {}


def goes_along(layer_type: str, s3_key: Optional[str], facts: dict[str, Any]) -> bool:
    """Whether a layer is part of the map itself: a file somebody uploaded, not something drawn or read from elsewhere."""
    return layer_type != "postgis" and bool(s3_key) and "analysis_kind" not in facts


def still_prepared(layer_type: str, facts: dict[str, Any], added: datetime) -> bool:
    """Whether a drone map is still being made ready to look at. Not for ever: one whose work died, or that nobody set to
    work on, is shown from its original, for the giver and for a copy."""
    if layer_type != "raster" or facts.get("cog_key") or facts.get("cog_status") == "failed":
        return False
    working = facts.get("cog_status") == "generating"
    since = datetime.fromisoformat(facts["cog_status_updated_at"]) if working and facts.get("cog_status_updated_at") else added
    return datetime.now(timezone.utc) - since < (_WORK_TAKES if working else _WORK_STARTS)


def facts_of_copy(layer_id: str, facts: dict[str, Any]) -> dict[str, Any]:
    """What the copy of layer `layer_id` is told of its file: the same, without what points at other layers of the giver's
    map (`…_layer_id`) or at a job that runs on theirs. `given`: its file takes no room of who gets it (allowances)."""
    kept = {key: value for key, value in facts.items() if key not in _RUNNING and not key.endswith("_layer_id")}
    inspection = kept.get("photo_inspection")
    if isinstance(inspection, dict):
        kept["photo_inspection"] = photo_inspections.for_copy(inspection, layer_id)
    return {**kept, "given": True}


async def what_goes(conn: asyncpg.Connection, project_id: str) -> tuple[asyncpg.Record, dict[str, dict[str, Any]]]:
    """(the project with its newest map, that map's layers that go along with what is known of each, in their order).
    LookupError when the project is gone; NothingToGive; NotReadyYet."""
    source = await conn.fetchrow(
        """
        SELECT p.title, p.industry, p.partner_id, m.id AS map_id, m.title AS map_title, m.layers, m.basemap
          FROM user_mundiai_projects p
          JOIN user_mundiai_maps m ON m.id = p.maps[array_upper(p.maps, 1)] AND m.soft_deleted_at IS NULL
         WHERE p.id = $1 AND p.soft_deleted_at IS NULL
        """,
        project_id,
    )
    if source is None:
        raise LookupError(project_id)
    on_map = list(source["layers"] or [])
    # locked until the copy is there: whoever deletes a layer or moves its file then finds the copy too
    rows = {r["layer_id"]: r for r in await conn.fetch(
        "SELECT layer_id, type, s3_key, metadata, created_on FROM map_layers WHERE layer_id = ANY($1::text[]) FOR SHARE", on_map)}
    given: dict[str, dict[str, Any]] = {}
    for layer_id in on_map:
        row = rows.get(layer_id)
        facts = _facts(row["metadata"]) if row is not None else {}
        if row is None or not goes_along(row["type"], row["s3_key"], facts):
            continue
        if still_prepared(row["type"], facts, row["created_on"]):
            raise NotReadyYet(layer_id)
        given[layer_id] = facts
    if not given:
        raise NothingToGive(project_id)
    return source, given


async def make_own(conn: asyncpg.Connection, project_id: str, user_id: str) -> str:
    """Make `user_id` a map of their own from the newest map of project `project_id`; the new project's id.

    Run it in a transaction, on a connection without a user: the rows belong to somebody else than the person who gives.
    Raises what what_goes raises."""
    source, given = await what_goes(conn, project_id)
    own, own_map = generate_id(prefix="P"), generate_id(prefix="M")
    new_ids = {layer_id: generate_id(prefix="L") for layer_id in given}
    # the organization its Sage turns act for (project_partner): only one the person is in
    organization = await conn.fetchval("SELECT org_id FROM user_organizations WHERE user_id = $1 AND org_id = $2",
                                       user_id, source["partner_id"])
    await conn.execute(
        "INSERT INTO user_mundiai_projects (id, owner_uuid, maps, title, industry, partner_id) "
        "VALUES ($1, $2::uuid, ARRAY[$3], $4, $5, $6)",
        own, user_id, own_map, source["title"], source["industry"], organization,
    )
    await conn.execute(
        "INSERT INTO user_mundiai_maps (id, project_id, owner_uuid, title, layers, basemap) "
        "VALUES ($1, $2, $3::uuid, $4, $5::text[], $6)",
        own_map, own, user_id, source["map_title"], list(new_ids.values()), source["basemap"],
    )
    for layer_id, facts in given.items():
        # the day it was added stays: it is what a photo without a day of its own is said by
        await conn.execute(
            """
            INSERT INTO map_layers (layer_id, owner_uuid, name, s3_key, type, metadata, bounds, geometry_type,
                                    feature_count, size_bytes, source_map_id, created_on)
            SELECT $2, $3::uuid, name, s3_key, type, $4::jsonb, bounds, geometry_type,
                   feature_count, size_bytes, $5, created_on
              FROM map_layers WHERE layer_id = $1
            """,
            layer_id, new_ids[layer_id], user_id, json.dumps(facts_of_copy(layer_id, facts)), own_map,
        )
    for look in await conn.fetch(
        "SELECT on_map.layer_id, s.style_json::text AS style FROM map_layer_styles on_map "
        "JOIN layer_styles s ON s.style_id = on_map.style_id "
        "WHERE on_map.map_id = $1 AND on_map.layer_id = ANY($2::text[])", source["map_id"], list(given),
    ):
        layer_id, style_id = new_ids[look["layer_id"]], generate_id(prefix="S")
        await conn.execute(
            "INSERT INTO layer_styles (style_id, layer_id, style_json, created_by) VALUES ($1, $2, $3::jsonb, $4::uuid)",
            style_id, layer_id, look["style"].replace(look["layer_id"], layer_id), user_id)  # it names its layer
        await conn.execute("INSERT INTO map_layer_styles (map_id, layer_id, style_id) VALUES ($1, $2, $3)",
                           own_map, layer_id, style_id)
    for chosen in await conn.fetch("SELECT layer_id, overrides_json::text AS paint FROM layer_paint_overrides "
                                   "WHERE map_id = $1 AND layer_id = ANY($2::text[])", source["map_id"], list(given)):
        layer_id = new_ids[chosen["layer_id"]]  # the strength and colour somebody chose: the map looks as it did where it was given
        await conn.execute("INSERT INTO layer_paint_overrides (map_id, layer_id, overrides_json) VALUES ($1, $2, $3::jsonb)",
                           own_map, layer_id, chosen["paint"].replace(chosen["layer_id"], layer_id))
    logger.info("Project %s was given as %s (%d of %d layers)", project_id, own, len(given), len(source["layers"]))
    return own


async def forget_files(conn: asyncpg.Connection, layer_id: str, facts: dict[str, Any]) -> None:
    """Delete the stored files of a layer whose row is gone, each only if no other layer uses it: a map given to somebody
    points at the same files. Call it after the deletion is committed, on a connection without a user (row security
    would hide other people's layers). A failure is logged: what is left is only storage."""
    try:
        s3, bucket = await get_async_s3_client(), get_bucket_name()
        for name in ("pmtiles_key", "s3_key"):
            key = facts.get(name)
            if key:
                async with conn.transaction():
                    await stored_files.hold(conn, key)
                    if not await stored_files.layers_using(conn, key):
                        await s3.delete_object(Bucket=bucket, Key=key)
                        logger.info("Cleaned up S3 object: %s", key)
        await photo_content.forget_if_unused(conn, s3, bucket, facts)
        prefix = photo_inspections.stored_prefix(facts, layer_id)
        if prefix:
            await photo_inspections.forget_if_unused(conn, s3, bucket, prefix, photo_inspections.taken_for(facts, layer_id))
    except Exception:  # noqa: BLE001 - the layer is gone either way
        logger.warning("The files of removed layer %s were not all cleaned up", layer_id, exc_info=True)

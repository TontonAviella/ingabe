"""The record of every map that was shared, for the owner of Ingabe (Roger, 2026-12-23: "I want to see everything at once
where I can track to see who's sharing what to who, when, what, where"): the Sharing page.

Who may share and what sharing does is project_people's; this only reads what it kept (`given_maps`), the projects shared
the old way before 2026-12-23 (editor_uuids, viewer_uuids: nobody wrote down when), and where each map is.
"""

from __future__ import annotations

from typing import Any, Optional

import asyncpg

from src.services import drone_first_look

NEWEST = 500  # rows the page gets

_GIVEN = """
    SELECT g.given_at, g.accepted_at, g.expires_at, g.gave, g.email AS to_email, giver.email AS from_email, p.id AS project_id,
           p.title, EXISTS (SELECT 1 FROM given_maps b WHERE b.copy_id = p.id) AS passed_on,
           coalesce(person.created_at >= g.given_at, false) AS joined_for_it,
           CASE WHEN g.accepted_at IS NOT NULL AND theirs.id IS NOT NULL AND theirs.soft_deleted_at IS NULL THEN 'has'
                WHEN g.accepted_at IS NOT NULL THEN 'deleted'
                WHEN g.ended_at IS NOT NULL THEN 'withdrawn'
                WHEN g.expires_at <= now() THEN 'lapsed'
                ELSE 'waiting' END AS now
      FROM given_maps g
      JOIN user_mundiai_projects p ON p.id = g.project_id
      LEFT JOIN users giver ON giver.internal_uuid = g.given_by
      LEFT JOIN users person ON person.internal_uuid = g.user_id
      LEFT JOIN user_mundiai_projects theirs ON theirs.id = g.copy_id
     ORDER BY g.given_at DESC, g.id DESC LIMIT $1
"""
_THE_OLD_WAY = """
    SELECT p.id AS project_id, p.title, owner.email AS from_email, person.email AS to_email
      FROM user_mundiai_projects p
      CROSS JOIN LATERAL (SELECT DISTINCT unnest(coalesce(p.editor_uuids, '{}') || coalesce(p.viewer_uuids, '{}'))::text AS id) shared
      JOIN users person ON person.internal_uuid = shared.id
      LEFT JOIN users owner ON owner.internal_uuid = p.owner_uuid::text
     WHERE p.soft_deleted_at IS NULL AND shared.id <> p.owner_uuid::text
     ORDER BY p.title, person.email LIMIT $1
"""
# where the map is: its drone map first, else whatever else somebody uploaded on it
_BOUNDS = """
    SELECT l.bounds FROM user_mundiai_projects p
      JOIN user_mundiai_maps m ON m.id = p.maps[array_upper(p.maps, 1)]
      JOIN map_layers l ON l.layer_id = ANY(m.layers)
     WHERE p.id = $1 AND l.s3_key IS NOT NULL AND array_length(l.bounds, 1) = 4
     ORDER BY (l.type = 'raster') DESC, l.created_on LIMIT 1
"""


async def _where(conn: asyncpg.Connection, project_id: str) -> Optional[str]:
    """The cell, sector and district the map lies in, or its position where no such names are known; None: nothing on it
    has a place."""
    bounds = await conn.fetchval(_BOUNDS, project_id)
    if not bounds:
        return None
    lon, lat = (bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2
    return await drone_first_look.place_at(conn, lat, lon) or (
        f"{abs(lat):.2f}° {'S' if lat < 0 else 'N'}, {abs(lon):.2f}° {'W' if lon < 0 else 'E'}")


async def everything(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    """Every sharing, newest first, then those from before anybody wrote down when. Run on a connection without a user:
    it reads everybody's."""
    given = await conn.fetch(_GIVEN, NEWEST)
    old = await conn.fetch(_THE_OLD_WAY, NEWEST)
    places = {project_id: await _where(conn, project_id) for project_id in {r["project_id"] for r in (*given, *old)}}
    return [
        {"at": r["given_at"].isoformat(), "got_at": r["accepted_at"].isoformat() if r["accepted_at"] else None,
         "until": r["expires_at"].isoformat() if r["now"] == "waiting" else None, "from": r["from_email"], "to": r["to_email"],
         "map": r["title"], "place": places[r["project_id"]], "gave": r["gave"] or [], "now": r["now"],
         "passed_on": r["passed_on"], "new_person": r["joined_for_it"]} for r in given
    ] + [
        {"at": None, "got_at": None, "until": None, "from": r["from_email"], "to": r["to_email"], "map": r["title"],
         "place": places[r["project_id"]], "gave": [], "now": "same_map", "passed_on": False, "new_person": False} for r in old
    ]

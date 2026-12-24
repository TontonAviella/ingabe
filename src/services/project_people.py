"""Who can open a project, and sharing it: whoever a map is shared with gets a map of their own.

A project is opened by its owner (user_mundiai_projects.owner_uuid; row-level security enforces it). To share is to give
(Roger, 2026-12-23: "once it is shared then it's your own to deal with"): the other person gets a project of their own
with the same drone maps, photos and files (src/services/map_copies.py), may do everything with it, and deletes only
theirs. It is not taken back. Only that one project is given, never another of the giver's. Who was given what is kept in
`given_maps`.

Whoever works on a project may give it: a copy changes nothing on it. A colleague, someone who shares an organization with
the giver (user_organizations), gets theirs at once. Anyone else is invited by email, and gets it when that very address
(verified) signs in or opens Home; the invitation waits INVITATION_DAYS and can be withdrawn until then. The answer to an invitation is
the same whether or not the address has an account, so nobody can use sharing to learn whether an email address has one.

Until 2026-12-23 sharing opened the owner's own project to the other person, as editor (their changes changed it for
both) or viewer (they only looked), and to a guest for 1, 7 or 30 days. The projects shared that way keep their
editor_uuids and viewer_uuids, and the checks below still honour them, with what those people did there, until the owner
stops sharing with them.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import asyncpg

from src.database.pool import async_conn
from src.services import industry, map_copies, phone_push

logger = logging.getLogger(__name__)

_messages: set[asyncio.Task] = set()  # on their way to a phone: a task nobody holds can be dropped

INVITATION_DAYS = 30  # how long an invitation waits for its address to sign in
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def looks_like_email(address: str) -> bool:
    """The one email-shape check for addresses people type (sharing here, access requests in access_requests.py)."""
    return bool(_EMAIL.match(address))


class NotShareable(ValueError):
    """The address is no email address, or belongs to somebody whose map this is already; says which, in plain words."""


class NotOwner(PermissionError):
    """Someone other than the project's owner tried to change who works on it, or someone who only looks at it to give it."""


def owns(owner_uuid: Any, user_id: str) -> bool:
    """The one owner rule: `user_id` is the project's owner (owner_uuid as stored, uuid or text)."""
    return str(owner_uuid) == user_id


def can_work_on_project(owner_uuid: Any, editor_uuids: Any, user_id: str) -> bool:
    """The one rule for changing a project and what lies on its maps: its owner and its editors may, a viewer only
    looks."""
    return owns(owner_uuid, user_id) or user_id in [str(u) for u in editor_uuids or []]


def can_work_on_map(map_row: Any, user_id: str) -> bool:
    """Whether a user may work on a map, Sage included: its owner, or the owner or an editor of its project.
    `map_row` carries MAP_WORK_COLUMNS."""
    return (owns(map_row["owner_uuid"], user_id)
            or can_work_on_project(map_row["project_owner_uuid"], map_row["editor_uuids"], user_id))


# The columns can_work_on_map reads, for a query on user_mundiai_maps m joined to user_mundiai_projects p.
MAP_WORK_COLUMNS = "m.owner_uuid, p.owner_uuid AS project_owner_uuid, p.editor_uuids"


async def _require_owner(conn: asyncpg.Connection, project_id: str, user_id: str) -> None:
    owner = await conn.fetchval("SELECT owner_uuid FROM user_mundiai_projects WHERE id = $1", project_id)
    if owner is None:
        raise LookupError(project_id)
    if not owns(owner, user_id):
        raise NotOwner(project_id)


async def _require_giver(conn: asyncpg.Connection, project_id: str, user_id: str) -> str:
    """The project's owner, once it is certain that `user_id` may give people a map from it."""
    row = await conn.fetchrow("SELECT owner_uuid::text AS owner, editor_uuids FROM user_mundiai_projects WHERE id = $1", project_id)
    if row is None:
        raise LookupError(project_id)
    if not can_work_on_project(row["owner"], row["editor_uuids"], user_id):
        raise NotOwner(project_id)
    return row["owner"]


async def colleagues(conn: asyncpg.Connection, giver_id: str) -> list[dict[str, str]]:
    """The people who get a map at once: everyone else in one of the giver's organizations, by email."""
    rows = await conn.fetch(
        """
        SELECT DISTINCT u.internal_uuid AS user_id, u.email
          FROM user_organizations mine
          JOIN user_organizations theirs ON theirs.org_id = mine.org_id
          JOIN users u ON u.internal_uuid = theirs.user_id
         WHERE mine.user_id = $1 AND theirs.user_id <> $1 AND u.email IS NOT NULL
         ORDER BY u.email
        """,
        giver_id,
    )
    return [{"user_id": r["user_id"], "email": r["email"]} for r in rows]


async def people(conn: asyncpg.Connection, project_id: str) -> dict[str, Any]:
    """The project's owner, who still works on this very project with them (shared before 2026-12-23), who was given a
    map of their own from it, and which invitations to one still wait."""
    row = await conn.fetchrow(
        "SELECT owner_uuid::text AS owner, coalesce(editor_uuids, '{}')::text[] AS editors, "
        "coalesce(viewer_uuids, '{}')::text[] AS viewers FROM user_mundiai_projects WHERE id = $1",
        project_id,
    )
    if row is None:
        raise LookupError(project_id)
    roles = {u: "viewer" for u in row["viewers"]} | {u: "editor" for u in row["editors"]}
    emails = dict(await conn.fetch(
        "SELECT internal_uuid, email FROM users WHERE internal_uuid = ANY($1::text[])",
        [row["owner"], *roles],
    ))
    shared = [{"user_id": user_id, "email": emails.get(user_id), "role": role}
              for user_id, role in roles.items() if user_id != row["owner"]]
    shared.sort(key=lambda p: (p["email"] or "").lower())
    given = await conn.fetch(
        "SELECT id, email, given_by, accepted_at, expires_at FROM given_maps WHERE project_id = $1 AND ended_at IS NULL "
        "AND (expires_at IS NULL OR expires_at > now()) ORDER BY email", project_id)
    return {
        "owner": {"user_id": row["owner"], "email": emails.get(row["owner"])},
        "people": shared,
        "given": [{"email": g["email"], "since": g["accepted_at"].isoformat()} for g in given if g["expires_at"] is None],
        "invited": [{"id": g["id"], "email": g["email"], "given_by": g["given_by"], "until": g["expires_at"].isoformat()}
                    for g in given if g["expires_at"] is not None],
    }


async def share(conn: asyncpg.Connection, project_id: str, giver_id: str, email: str, again: bool = False) -> Optional[int]:
    """Gives the person with this address a map of their own from this project, or, when they are no colleague of the
    giver, an invitation to one: its id, to be sent. None: they have their map.

    Someone who has one already keeps it: `again` gives them another, from the map as it is now. Someone who works on this
    very project (shared before 2026-12-23) goes on doing so. Run it on a connection without a user: it makes rows that
    are somebody else's. NotOwner; NotShareable; map_copies.NothingToGive, NotReadyYet."""
    address = email.strip().lower()
    if not looks_like_email(address):
        raise NotShareable(f"{email} is not an email address.")
    async with conn.transaction():
        # one at a time for a project: a button pressed twice gives one map
        await conn.execute("SELECT 1 FROM user_mundiai_projects WHERE id = $1 FOR UPDATE", project_id)
        owner = await _require_giver(conn, project_id, giver_id)
        already = await conn.fetchval("SELECT internal_uuid FROM users WHERE lower(email) = $1 AND internal_uuid = ANY($2::text[])",
                                      address, [giver_id, owner])
        if already:
            raise NotShareable("That is your own address." if already == giver_id else "This map is theirs already.")
        had = await conn.fetchrow("SELECT id, user_id, copy_id FROM given_maps WHERE project_id = $1 AND email = $2 AND ended_at IS NULL",
                                  project_id, address)
        person = next((c["user_id"] for c in await colleagues(conn, giver_id) if c["email"].lower() == address),
                      had["user_id"] if had else None)
        if person is None:
            await map_copies.what_goes(conn, project_id)  # an invitation to nothing is not sent
            return await conn.fetchval(
                "INSERT INTO given_maps (project_id, email, given_by, expires_at) VALUES ($1, $2, $3, $4) "
                "ON CONFLICT (project_id, email) WHERE ended_at IS NULL DO UPDATE SET expires_at = EXCLUDED.expires_at, "
                "given_by = CASE WHEN given_maps.given_by = $5 THEN $5 ELSE EXCLUDED.given_by END RETURNING id",  # the owner's stays
                project_id, address, giver_id, datetime.now(timezone.utc) + timedelta(days=INVITATION_DAYS), owner)
        if had is None or had["copy_id"] is None or again:
            own = await map_copies.make_own(conn, project_id, person)
            if had is None or had["copy_id"] is not None:
                if had is not None:  # the one they have stays theirs, and on record
                    await conn.execute("UPDATE given_maps SET ended_at = now(), ended_why = 'again' WHERE id = $1", had["id"])
                [had] = await conn.fetch("INSERT INTO given_maps (project_id, email, given_by) VALUES ($1, $2, $3) RETURNING id",
                                         project_id, address, giver_id)
            await _has_theirs(conn, had["id"], person, own)  # or they were invited, and have become a colleague since
        return None


async def _has_theirs(conn: asyncpg.Connection, given_id: int, user_id: str, own: str) -> None:
    """Writes down that somebody got their own map `own`, and the names of what is on it (it was made just now). Its industry
    is open to them from now on."""
    await industry.given(conn, user_id, await industry.industry_of_project(conn, own))
    await conn.execute(
        "UPDATE given_maps SET user_id = $2, copy_id = $3::text, accepted_at = now(), expires_at = NULL, gave = ARRAY("
        "SELECT l.name FROM user_mundiai_projects p JOIN map_layers l ON l.source_map_id = p.maps[1] WHERE p.id = $3::text "
        "ORDER BY (l.type = 'raster') DESC, l.name) WHERE id = $1", given_id, user_id, own)


async def note_invitation(conn: asyncpg.Connection, given_id: int, invitation_id: Optional[str]) -> None:
    await conn.execute("UPDATE given_maps SET invitation_id = $2 WHERE id = $1", given_id, invitation_id)


async def claim_waiting(user_id: str, email: Optional[str], verified: bool) -> None:
    """claim_invitations for somebody who signs in or opens Home (someone who is signed in already gets no email, and
    need not sign in again). Never in their way: what goes wrong is logged, and the invitation waits."""
    if not email or not verified:
        return
    try:
        async with async_conn("given_maps.claim") as conn:  # no user: it copies projects that are not theirs
            got = await claim_invitations(conn, user_id, email, verified)
            if got:
                await _say_who_came(conn, user_id, got)
    except Exception:  # noqa: BLE001 - signing in and Home still work; logged here
        logger.warning("Claiming invitations to maps for %s failed", user_id, exc_info=True)


async def _say_who_came(conn: asyncpg.Connection, user_id: str, got: list[str]) -> None:
    """A message to staff's phones when somebody came to Ingabe for a map they were given: once a person, with their first
    maps (`got`: the projects just made theirs)."""
    came = await conn.fetchrow(
        """
        SELECT g.email, giver.email AS giver
          FROM given_maps g JOIN users person ON person.internal_uuid = g.user_id
          LEFT JOIN users giver ON giver.internal_uuid = g.given_by
         WHERE g.user_id = $1 AND g.copy_id = ANY($2::text[]) AND person.created_at >= g.given_at
           AND NOT EXISTS (SELECT 1 FROM given_maps e WHERE e.user_id = $1 AND e.accepted_at IS NOT NULL
                              AND (e.copy_id IS NULL OR e.copy_id <> ALL($2::text[])))
         ORDER BY g.given_at LIMIT 1
        """, user_id, got)
    if came is None:
        return
    task = asyncio.create_task(phone_push.send(  # signing in does not wait for it
        "Someone new joined Ingabe", f"{came['email']} opened a map that {came['giver'] or 'someone'} shared with them.",
        click_path="/admin/sharing", tags=["wave"]))
    _messages.add(task)
    task.add_done_callback(_messages.discard)


async def claim_invitations(conn: asyncpg.Connection, user_id: str, email: Optional[str], verified: bool) -> list[str]:
    """Gives a person with a verified, invited address a map of their own from each project they were invited to, as it is
    now (the invitation works only for that address); the ids of their new projects. An invitation whose map cannot be
    given now (its owner deleted it, a drone map on it is being prepared, or who sent it works on it no more) waits. Run
    on a connection without a user."""
    if not email or not verified:
        return []
    invited = await conn.fetch(
        "SELECT id, project_id FROM given_maps WHERE email = $1 AND copy_id IS NULL AND ended_at IS NULL AND expires_at > now() "
        "ORDER BY id", email.strip().lower())
    got: list[str] = []
    for invitation in invited:
        # they came for a map of this industry, also when it cannot be given just now
        await industry.given(conn, user_id, await industry.industry_of_project(conn, invitation["project_id"]))
        try:
            async with conn.transaction():
                sent = await conn.fetchrow(  # locked: two sign-ins at once give one map
                    "SELECT project_id, given_by FROM given_maps WHERE id = $1 AND copy_id IS NULL AND ended_at IS NULL "
                    "FOR UPDATE", invitation["id"])
                if sent is None:
                    continue
                await _require_giver(conn, sent["project_id"], sent["given_by"])
                own = await map_copies.make_own(conn, sent["project_id"], user_id)
                await _has_theirs(conn, invitation["id"], user_id, own)
        except (LookupError, NotOwner, map_copies.NothingToGive, map_copies.NotReadyYet) as why:
            logger.warning("Invitation %s could not be given yet: %s", invitation["id"], type(why).__name__)
            continue
        got.append(own)
    return got


def may_withdraw(invitation: dict[str, Any], owner_uuid: Any, user_id: str) -> bool:
    """Whether a user may withdraw an invitation (one of people()): the project's owner, or who sent it."""
    return owns(owner_uuid, user_id) or invitation["given_by"] == user_id


async def withdraw(conn: asyncpg.Connection, project_id: str, user_id: str, given_id: int) -> Optional[str]:
    """Withdraws an invitation that still waits; the sign-in provider's invitation to revoke (None if none).
    LookupError when there is none (a map somebody has is theirs); NotOwner unless may_withdraw."""
    listed = await people(conn, project_id)
    invitation = next((i for i in listed["invited"] if i["id"] == given_id), None)
    if invitation is None:
        raise LookupError(given_id)
    if not may_withdraw(invitation, listed["owner"]["user_id"], user_id):
        raise NotOwner(project_id)
    row = await conn.fetchrow(
        "UPDATE given_maps SET ended_at = now(), ended_why = 'removed' "
        "WHERE id = $1 AND copy_id IS NULL AND ended_at IS NULL RETURNING invitation_id", given_id)
    if row is None:  # they signed in this very moment
        raise LookupError(given_id)
    return row["invitation_id"]


async def unshare(conn: asyncpg.Connection, project_id: str, owner_id: str, user_id: str) -> list[str]:
    """Takes this very project away from someone it was shared with before 2026-12-23 (the owner keeps it), and with it
    the invitations they sent that still wait; the sign-in provider's invitations to revoke. A map given to somebody is
    theirs and stays. NotOwner unless `owner_id` owns the project."""
    await _require_owner(conn, project_id, owner_id)
    ended = await conn.fetch(
        "UPDATE given_maps SET ended_at = now(), ended_why = 'removed' "
        "WHERE project_id = $1 AND given_by = $2 AND copy_id IS NULL AND ended_at IS NULL RETURNING invitation_id",
        project_id, user_id)
    await conn.execute(
        "UPDATE user_mundiai_projects SET editor_uuids = array_remove(coalesce(editor_uuids, '{}'), $2::uuid), "
        "viewer_uuids = array_remove(coalesce(viewer_uuids, '{}'), $2::uuid) WHERE id = $1",
        project_id, user_id,
    )
    return [e["invitation_id"] for e in ended if e["invitation_id"]]

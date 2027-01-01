"""What one person outside Ingabe's own company may use: questions to Sage in a day, and room for drone maps and photos.

Roger, 2026-12-23: whoever has a map can share it on, so people come in whom nobody at Ingabe chose; they must not be able to
use up Sage's credit or fill the disk. Ingabe's own company (organizations.tier 'internal') and its staff
(PLATFORM_ADMIN_EMAILS) have no limit, and neither has an app without sign-in. Settings: SAGE_QUESTIONS_A_DAY (30),
UPLOAD_ALLOWANCE_GB (10).

The owner of Ingabe decides about the questions person by person ("I would have a say to who get 30 questions only per day"),
on the Sharing page: what they chose for somebody (table sage_allowances) comes before all of the above. The owner's own
questions have no limit. For somebody whose Sage is off (0) nothing runs that asks an AI model: no close look, no reading of
a farm document (src/dependencies/sage_allowed.py is what the routes depend on).

Both are counted from what is stored, just before it is used. A question is counted and saved in one step (question_claimed);
two files sent in the same second can go one over.
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, AsyncIterator, Optional

import asyncpg

from src.database.pool import async_conn
from src.services import workos_auth
from src.services.card_memory import DAY_ZONE

logger = logging.getLogger(__name__)

QUESTIONS_A_DAY = 30
UPLOAD_GB = 10.0
_OFF = "Sage is switched off for you. Ask Ingabe to switch it on."


class Used(Exception):
    """The person used what they may; the message says so in plain words."""


def _setting(name: str, default: float) -> float:
    given = os.environ.get(name, "").strip()
    try:
        return max(0.0, float(given)) if given else default
    except ValueError:
        logger.warning("%s is no number; %g is used", name, default)
        return default


def _size(size: float) -> str:
    return f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{max(1, round(size / 1e6))} MB"


async def is_ingabes_own(conn: asyncpg.Connection, user_id: str) -> bool:
    """Whether this is one of Ingabe's own people (its company or its staff), or an app without sign-in: no limit counts."""
    if not workos_auth.enabled():
        return True
    person = await conn.fetchrow(
        "SELECT u.email, EXISTS (SELECT 1 FROM user_organizations m JOIN organizations o ON o.id = m.org_id "
        "WHERE m.user_id = u.internal_uuid AND o.tier = 'internal') AS colleague FROM users u WHERE u.internal_uuid = $1", user_id)
    return person is not None and (person["colleague"] or workos_auth.is_platform_staff(person["email"]))


def usual_questions() -> int:
    """How many questions a day somebody from outside may ask until the owner decides."""
    return int(_setting("SAGE_QUESTIONS_A_DAY", QUESTIONS_A_DAY))


async def _asked_today(conn: asyncpg.Connection, people: list[str]) -> dict[str, int]:
    """How many questions each of these people asked Sage since midnight in Kigali."""
    midnight = datetime.now(DAY_ZONE).replace(hour=0, minute=0, second=0, microsecond=0)
    return {r["person"]: r["asked"] for r in await conn.fetch(
        "SELECT sender_id::text AS person, count(*) AS asked FROM chat_completion_messages WHERE sender_id = ANY($1::uuid[]) "
        "AND created_at >= $2 AND message_json->>'role' = 'user' GROUP BY sender_id", people, midnight)}


async def _questions_a_day(conn: asyncpg.Connection, user_id: str) -> Optional[int]:
    """How many questions this person may ask in a day; None: no limit."""
    if not workos_auth.enabled():
        return None
    row = await conn.fetchrow("SELECT u.email, a.user_id IS NOT NULL AS decided, a.questions_a_day FROM users u "
                              "LEFT JOIN sage_allowances a ON a.user_id = u.internal_uuid WHERE u.internal_uuid = $1", user_id)
    if row is not None and workos_auth.is_platform_owner(row["email"]):
        return None
    if row is not None and row["decided"]:
        return row["questions_a_day"]
    return None if await is_ingabes_own(conn, user_id) else usual_questions()


async def people(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    """Everybody in Ingabe with their companies, how many questions they asked today and how many they may ask in a day
    (`a_day`; None: no limit), for the owner. Run on a connection without a user."""
    rows = await conn.fetch(
        "SELECT u.internal_uuid AS id, u.email, (SELECT string_agg(o.name, ', ' ORDER BY o.name) FROM user_organizations m "
        "JOIN organizations o ON o.id = m.org_id WHERE m.user_id = u.internal_uuid) AS company "
        "FROM users u WHERE u.email IS NOT NULL ORDER BY u.created_at DESC NULLS LAST, u.email")
    asked = await _asked_today(conn, [r["id"] for r in rows])
    return [{"id": r["id"], "email": r["email"], "company": r["company"], "asked_today": asked.get(r["id"], 0),
             "a_day": await _questions_a_day(conn, r["id"]), "owner": workos_auth.is_platform_owner(r["email"])} for r in rows]


async def decide(conn: asyncpg.Connection, user_id: str, a_day: Optional[int], by: str) -> None:
    """The owner's word for one person: so many questions a day (0: none at all; None: no limit). LookupError: nobody."""
    if not await conn.fetchval("SELECT 1 FROM users WHERE internal_uuid = $1", user_id):
        raise LookupError(user_id)
    await conn.execute(
        "INSERT INTO sage_allowances (user_id, questions_a_day, decided_by) VALUES ($1, $2, $3) ON CONFLICT (user_id) "
        "DO UPDATE SET questions_a_day = EXCLUDED.questions_a_day, decided_by = EXCLUDED.decided_by, decided_at = now()",
        user_id, a_day, by)


async def check_switched_on(user_id: str) -> None:
    """Used when the owner switched Sage off for this person."""
    async with async_conn("allowances.switch") as conn:  # no user: everything a person used counts, also on maps they no longer see
        if await _questions_a_day(conn, user_id) == 0:
            raise Used(_OFF)


async def _refuse_if_all_asked(conn: asyncpg.Connection, user_id: str) -> None:
    most = await _questions_a_day(conn, user_id)
    if most is None:
        return
    if most == 0:
        raise Used(_OFF)
    asked = (await _asked_today(conn, [user_id])).get(user_id, 0)
    if asked >= most:
        raise Used(f"You can ask Sage {most} question{'' if most == 1 else 's'} a day, and you have asked {asked} today. "
                   "You can ask again tomorrow.")


async def check_question(user_id: str) -> None:
    """Used when this person asked Sage as much as they may in a day (it starts at midnight in Kigali)."""
    async with async_conn("allowances.question") as conn:  # no user: questions on maps they no longer see count too
        await _refuse_if_all_asked(conn, user_id)


@asynccontextmanager
async def question_claimed(user_id: str) -> AsyncIterator[asyncpg.Connection]:
    """The transaction in which a question is saved, as this person. It counts once more, and nobody else's count for the same
    person runs beside it: eight questions sent at one moment with two left let four to eight through (2027-01-01). Raises Used."""
    async with async_conn("allowances.question_claimed") as conn, conn.transaction():  # no user: everything a person used counts, also on maps they no longer see
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", f"questions:{user_id}")
        await _refuse_if_all_asked(conn, user_id)
        await conn.execute("SELECT set_config('app.user_id', $1, true)", user_id)
        yield conn


async def check_upload(user_id: str, size: int, *, s3_key: Optional[str] = None) -> None:
    """Used when a file of `size` bytes (0: not known yet) does not fit in what is left of this person's room. A map that
    was given to them takes none of it. `s3_key`: where the file is, when it is there already."""
    async with async_conn("allowances.upload") as conn:  # no user: everything a person used counts, also on maps they no longer see
        if await is_ingabes_own(conn, user_id):
            return
        used = await conn.fetchval(
            "SELECT coalesce(sum(size), 0)::bigint FROM (SELECT max(size_bytes) AS size FROM map_layers WHERE owner_uuid = $1::uuid "
            "AND s3_key IS NOT NULL AND s3_key IS DISTINCT FROM $2 AND NOT coalesce(metadata ? 'given', false) GROUP BY s3_key) f",
            user_id, s3_key) or 0
    room = _setting("UPLOAD_ALLOWANCE_GB", UPLOAD_GB) * 1e9
    if used + max(size, 1) <= room:
        return
    file = f"This file is {_size(size)}" if size else "Nothing more fits"
    raise Used(f"{file}. You have used {_size(used) if used else 'none'} of your {_size(room)} for drone maps and photos. "
               "Ask Ingabe for more room.")

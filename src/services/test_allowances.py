"""What one person outside Ingabe's own company may use: 30 questions to Sage a day, 10 GB of uploads."""

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from src.database.pool import get_async_db_connection
from src.services import allowances, map_copies

RUN_TAG = uuid.uuid4().hex[:8]
GB = 10**9


@pytest.fixture
async def people(monkeypatch):
    """Somebody of a partner company, somebody of Ingabe's own company and one of its staff who is in no company."""
    for name, value in {"AUTH_PROVIDER": "workos", "WORKOS_API_KEY": "sk_test", "WORKOS_CLIENT_ID": "client_x",
                        "WORKOS_COOKIE_PASSWORD": "x" * 32, "PLATFORM_ADMIN_EMAILS": f"owner-{RUN_TAG}@example.test, staff-{RUN_TAG}@example.test"}.items():
        monkeypatch.setenv(name, value)
    for name in ("SAGE_QUESTIONS_A_DAY", "UPLOAD_ALLOWANCE_GB"):
        monkeypatch.delenv(name, raising=False)
    who = {k: str(uuid.uuid4()) for k in ("partner", "colleague", "staff", "owner")}
    companies = {"partner": str(uuid.uuid4()), "internal": str(uuid.uuid4())}
    project, map_id = f"P{RUN_TAG}", f"M{RUN_TAG}"
    async with get_async_db_connection() as conn:
        for name, user in who.items():
            await conn.execute("INSERT INTO users (internal_uuid, email) VALUES ($1, $2)", user, f"{name}-{RUN_TAG}@example.test")
        for tier, company in companies.items():
            await conn.execute("INSERT INTO organizations (id, name, slug, tier) VALUES ($1::uuid, 'Co', $2, $3)",
                               company, f"allow-{tier}-{RUN_TAG}", tier)
        for name, tier in (("partner", "partner"), ("colleague", "internal")):
            await conn.execute("INSERT INTO user_organizations (user_id, org_id, role) VALUES ($1, $2::uuid, 'member')",
                               who[name], companies[tier])
        await conn.execute("INSERT INTO user_mundiai_projects (id, owner_uuid, maps) VALUES ($1, $2::uuid, ARRAY[$3])",
                           project, who["partner"], map_id)
        await conn.execute("INSERT INTO user_mundiai_maps (id, project_id, owner_uuid, title) VALUES ($1, $2, $3::uuid, 'a map')",
                           map_id, project, who["partner"])
    yield {**who, "map": map_id}
    async with get_async_db_connection() as conn:
        users = list(who.values())
        await conn.execute("DELETE FROM chat_completion_messages WHERE sender_id::text = ANY($1::text[])", users)
        await conn.execute("DELETE FROM conversations WHERE owner_uuid::text = ANY($1::text[])", users)
        for table in ("map_layers", "user_mundiai_maps", "user_mundiai_projects"):
            await conn.execute(f"DELETE FROM {table} WHERE owner_uuid::text = ANY($1::text[])", users)
        await conn.execute("DELETE FROM organizations WHERE id::text = ANY($1::text[])", list(companies.values()))
        await conn.execute("DELETE FROM users WHERE internal_uuid = ANY($1::text[])", users)


async def _asked(people, who: str, times: int, role: str = "user", at: datetime | None = None) -> None:
    async with get_async_db_connection() as conn:
        for _ in range(times):
            await conn.execute("INSERT INTO chat_completion_messages (map_id, sender_id, message_json, created_at) "
                               "VALUES ($1, $2::uuid, $3::jsonb, $4)", people["map"], people[who],
                               json.dumps({"role": role, "content": "?"}), at or datetime.now(timezone.utc))


async def _uploaded(people, who: str, size: int | None, facts: dict | None = None, key: str | None = None) -> str:
    key = key or f"uploads/{people[who]}/{uuid.uuid4().hex}.tif"
    async with get_async_db_connection() as conn:
        await conn.execute("INSERT INTO map_layers (layer_id, owner_uuid, name, type, s3_key, metadata, size_bytes) "
                           "VALUES ($1, $2::uuid, 'a layer', 'raster', $3, $4::jsonb, $5)",
                           f"L{uuid.uuid4().hex[:11]}", people[who], key, json.dumps(facts or {}), size)
    return key


@pytest.mark.anyio
async def test_thirty_questions_a_day_and_the_next_day_starts_anew(people):
    await _asked(people, "partner", 40, at=datetime.now(timezone.utc) - timedelta(days=1, minutes=1))  # not today's
    await _asked(people, "partner", 40, role="assistant")  # Sage's answers and tool calls are no questions
    await _asked(people, "partner", 29)
    await allowances.check_question(people["partner"])
    await _asked(people, "partner", 1)
    with pytest.raises(allowances.Used, match="30 questions a day, and you have asked 30 today. You can ask again tomorrow"):
        await allowances.check_question(people["partner"])


@pytest.mark.anyio
async def test_eight_questions_at_one_moment_take_the_two_that_are_left(people):
    """The check and the saving were two steps: eight at once read "28 asked" and four to eight got through (2027-01-01)."""
    await _asked(people, "partner", 28)
    async with get_async_db_connection() as conn:
        chat = await conn.fetchval("INSERT INTO conversations (project_id, owner_uuid, title) VALUES ($1, $2::uuid, 'x') RETURNING id",
                                   f"P{RUN_TAG}", people["partner"])

    async def ask() -> bool:
        try:
            await allowances.check_question(people["partner"])  # as before a conversation is made
            async with allowances.question_claimed(people["partner"]) as conn:
                assert await conn.fetchval("SELECT current_setting('app.user_id', true)") == people["partner"]
                await conn.execute("INSERT INTO chat_completion_messages (map_id, sender_id, message_json, conversation_id) "
                                   "VALUES ($1, $2::uuid, $3::jsonb, $4)",
                                   people["map"], people["partner"], json.dumps({"role": "user", "content": "?"}), chat)
            return True
        except allowances.Used:
            return False

    assert sum(await asyncio.gather(*(ask() for _ in range(8)))) == 2


@pytest.mark.anyio
async def test_ingabes_own_people_have_no_limit(people, monkeypatch):
    for who in ("colleague", "staff"):
        await _asked(people, who, 31)
        await _uploaded(people, who, 50 * GB)
        await allowances.check_question(people[who])
        await allowances.check_upload(people[who], 50 * GB)
    await _asked(people, "partner", 31)
    monkeypatch.setenv("AUTH_PROVIDER", "")  # an app without sign-in
    await allowances.check_question(people["partner"])


@pytest.mark.anyio
async def test_the_owners_word_for_a_person_comes_first(people):
    """Roger, 2026-12-23: "I would have a say to who get 30 questions only per day"."""
    async def decided(who: str, a_day: int | None) -> None:
        async with get_async_db_connection() as conn:
            await allowances.decide(conn, people[who], a_day, "owner")

    async def listed() -> dict:
        async with get_async_db_connection() as conn:
            return {p["id"]: (p["a_day"], p["asked_today"], p["company"], p["owner"]) for p in await allowances.people(conn)}

    await _asked(people, "partner", 31)
    seen = await listed()
    assert {k: seen[people[k]] for k in ("partner", "colleague", "staff", "owner")} == {
        "partner": (30, 31, "Co", False), "colleague": (None, 0, "Co", False), "staff": (None, 0, None, False),
        "owner": (None, 0, None, True)}
    await decided("partner", None)  # no limit
    await allowances.check_question(people["partner"])
    await allowances.check_switched_on(people["partner"])
    await decided("partner", 0)
    with pytest.raises(allowances.Used, match="Sage is switched off for you. Ask Ingabe to switch it on"):
        await allowances.check_question(people["partner"])
    with pytest.raises(allowances.Used, match="switched off"):
        await allowances.check_switched_on(people["partner"])
    await decided("colleague", 2)  # one of Ingabe's own people too
    await _asked(people, "colleague", 2)
    with pytest.raises(allowances.Used, match="2 questions a day"):
        await allowances.check_question(people["colleague"])
    await decided("owner", 0)  # nobody locks the owner out, not even the owner
    await allowances.check_question(people["owner"])
    seen = await listed()
    assert (seen[people["partner"]][0], seen[people["colleague"]][0], seen[people["owner"]][0]) == (0, 2, None)
    async with get_async_db_connection() as conn:
        with pytest.raises(LookupError):
            await allowances.decide(conn, str(uuid.uuid4()), 30, "owner")


@pytest.mark.anyio
async def test_uploads_fill_a_persons_room_and_a_given_map_takes_none_of_it(people):
    partner = people["partner"]
    await _uploaded(people, "partner", 40 * GB, map_copies.facts_of_copy("L", {"cog_key": "cog/x.tif"}))  # given to them
    await _uploaded(people, "partner", None)  # its size was never written down
    first = await _uploaded(people, "partner", 6 * GB)
    await _uploaded(people, "partner", 6 * GB, key=first)  # a file with two layers is one file
    await allowances.check_upload(partner, 4 * GB)
    with pytest.raises(allowances.Used, match=r"This file is 4.5 GB. You have used 6.0 GB of your 10.0 GB"):
        await allowances.check_upload(partner, 4_500_000_000)
    await allowances.check_upload(partner, 10 * GB, s3_key=first)  # the file itself does not count twice
    await allowances.check_upload(partner, 0)
    await _uploaded(people, "partner", 4 * GB)
    with pytest.raises(allowances.Used, match="Nothing more fits"):
        await allowances.check_upload(partner, 0)


@pytest.mark.anyio
async def test_the_limits_are_settings_and_a_wrong_one_is_not_no_limit(people, monkeypatch):
    await _asked(people, "partner", 5)
    monkeypatch.setenv("SAGE_QUESTIONS_A_DAY", "5")
    with pytest.raises(allowances.Used):
        await allowances.check_question(people["partner"])
    monkeypatch.setenv("SAGE_QUESTIONS_A_DAY", "many")
    await allowances.check_question(people["partner"])
    monkeypatch.setenv("UPLOAD_ALLOWANCE_GB", "0.5")
    with pytest.raises(allowances.Used, match="This file is 600 MB. You have used none of your 500 MB"):
        await allowances.check_upload(people["partner"], 600_000_000)

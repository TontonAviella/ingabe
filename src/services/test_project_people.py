"""Sharing a project gives a map of one's own, for good: to a colleague (someone in one of the giver's organizations) at
once, to anybody else when they sign in with the invited address. From then on neither can touch the other's."""

import asyncio
import uuid
from typing import Any

import pytest

from src.database.pool import get_async_db_connection
from src.services import project_people, sharing_record

RUN_TAG = uuid.uuid4().hex[:8]


@pytest.fixture
async def team():
    """Owner and colleague in one organization, an outsider in none, and one project of the owner's with a drone map."""
    ids = {k: str(uuid.uuid4()) for k in ("owner", "colleague", "outsider", "org")}
    email = {k: f"{k}-{RUN_TAG}@example.test" for k in ("owner", "colleague", "outsider")}
    project = f"P{RUN_TAG}"[:12]
    async with get_async_db_connection() as conn:
        for k in ("owner", "colleague", "outsider"):
            await conn.execute("INSERT INTO users (internal_uuid, email) VALUES ($1, $2)", ids[k], email[k])
        await conn.execute("INSERT INTO organizations (id, name, slug) VALUES ($1::uuid, 'Share Co', $2)",
                           ids["org"], f"share-{RUN_TAG}")
        for k, role in (("owner", "admin"), ("colleague", "member")):
            await conn.execute("INSERT INTO user_organizations (user_id, org_id, role) VALUES ($1, $2::uuid, $3)",
                               ids[k], ids["org"], role)
        await conn.execute("INSERT INTO user_mundiai_projects (id, owner_uuid, maps, partner_id) "
                           "VALUES ($1, $2::uuid, ARRAY[$3], $4::uuid)", project, ids["owner"], f"M{RUN_TAG}", ids["org"])
        await conn.execute("INSERT INTO user_mundiai_maps (id, project_id, owner_uuid, title, layers) "
                           "VALUES ($1, $2, $3::uuid, 'team map', ARRAY[$4])", f"M{RUN_TAG}", project, ids["owner"], f"L{RUN_TAG}")
        await conn.execute("INSERT INTO map_layers (layer_id, owner_uuid, name, type, s3_key, metadata) "
                           "VALUES ($1, $2::uuid, 'drone map', 'raster', 'originals/team.tif', '{\"cog_key\": \"cog/team.tif\"}')",
                           f"L{RUN_TAG}", ids["owner"])
    yield {"ids": ids, "email": email, "project": project}
    people = [ids["owner"], ids["colleague"], ids["outsider"]]
    async with get_async_db_connection() as conn:
        await conn.execute("DELETE FROM conversations WHERE owner_uuid::text = ANY($1::text[])", people)
        for table in ("map_layers", "user_mundiai_maps", "user_mundiai_projects"):
            await conn.execute(f"DELETE FROM {table} WHERE owner_uuid::text = ANY($1::text[])", people)
        await conn.execute("DELETE FROM organizations WHERE id = $1::uuid", ids["org"])
        await conn.execute("DELETE FROM users WHERE internal_uuid = ANY($1::text[])",
                           [ids["owner"], ids["colleague"], ids["outsider"]])


async def _visible_to(user_id: str, project: str) -> bool:
    async with get_async_db_connection(user_id=user_id) as conn:
        return await conn.fetchval("SELECT count(*) FROM user_mundiai_projects WHERE id = $1", project) == 1


async def _theirs(user_id: str) -> list[str]:
    """The live projects this person owns, oldest first."""
    async with get_async_db_connection() as conn:
        return [r["id"] for r in await conn.fetch("SELECT id FROM user_mundiai_projects WHERE owner_uuid = $1::uuid "
                                                  "AND soft_deleted_at IS NULL ORDER BY created_on, id", user_id)]


async def _share(team, email: str, by: str = "owner", again: bool = False) -> Any:
    async with get_async_db_connection() as conn:  # no user, as the route runs it
        return await project_people.share(conn, team["project"], team["ids"][by], email, again)


async def _listed(team) -> dict:
    async with get_async_db_connection(user_id=team["ids"]["owner"]) as conn:
        return await project_people.people(conn, team["project"])


async def _sign_in(team, who: str, verified: bool = True) -> list[str]:
    async with get_async_db_connection() as conn:  # no user, as at sign-in
        return await project_people.claim_invitations(conn, team["ids"][who], team["email"][who], verified)


async def _works_on_the_same_project(team, role: str = "editor") -> None:
    """As projects were shared before 2026-12-23."""
    async with get_async_db_connection() as conn:
        await conn.execute(f"UPDATE user_mundiai_projects SET {role}_uuids = ARRAY[$2::uuid] WHERE id = $1",
                           team["project"], team["ids"]["colleague"])


@pytest.mark.anyio
async def test_a_colleague_gets_a_map_of_their_own_and_the_owners_stays_theirs_alone(team):
    ids, email, project = team["ids"], team["email"], team["project"]
    async with get_async_db_connection(user_id=ids["owner"]) as conn:
        assert [c["email"] for c in await project_people.colleagues(conn, ids["owner"])] == [email["colleague"]]
    assert await _share(team, email["colleague"].upper()) is None  # at once: nothing to send
    listed = await _listed(team)
    assert [g["email"] for g in listed["given"]] == [email["colleague"]] and listed["people"] == listed["invited"] == []
    [own] = await _theirs(ids["colleague"])
    assert await _visible_to(ids["colleague"], own) and not await _visible_to(ids["colleague"], project)
    assert await _visible_to(ids["owner"], project) and not await _visible_to(ids["owner"], own)
    async with get_async_db_connection() as conn:  # it acts for the organization both are in
        assert await conn.fetchval("SELECT industries FROM industry_access WHERE user_id = $1", ids["colleague"]) == ["agriculture"]
        assert str(await conn.fetchval("SELECT partner_id FROM user_mundiai_projects WHERE id = $1", own)) == ids["org"]
        # the owner deletes theirs: the colleague's stays
        await conn.execute("UPDATE user_mundiai_projects SET soft_deleted_at = now() WHERE id = $1", project)
    assert await _theirs(ids["colleague"]) == [own]


@pytest.mark.anyio
async def test_a_button_pressed_twice_gives_one_map_and_another_only_when_asked(team):
    ids, email = team["ids"], team["email"]
    await asyncio.gather(_share(team, email["colleague"]), _share(team, email["colleague"]))
    assert len(await _theirs(ids["colleague"])) == 1
    await _share(team, email["colleague"], again=True)
    assert len(await _theirs(ids["colleague"])) == 2
    await _share(team, email["colleague"])
    assert len((await _listed(team))["given"]) == 1 and len(await _theirs(ids["colleague"])) == 2


@pytest.mark.anyio
async def test_who_works_on_the_owners_map_gives_it_too_but_only_the_owner_changes_who_works_on_it(team):
    """Roger, 2026-12-23: an editor of somebody's map could not share it with anybody."""
    ids, email, project = team["ids"], team["email"], team["project"]
    await _works_on_the_same_project(team, "viewer")
    with pytest.raises(project_people.NotOwner):  # who only looks gives nothing
        await _share(team, email["outsider"], by="colleague")
    await _works_on_the_same_project(team)
    with pytest.raises(project_people.NotShareable, match="theirs already"):
        await _share(team, email["owner"], by="colleague")
    await _share(team, email["outsider"], by="colleague")
    [own] = await _sign_in(team, "outsider")
    assert await _theirs(ids["outsider"]) == [own] and not await _visible_to(ids["outsider"], project)
    async with get_async_db_connection(user_id=ids["colleague"]) as conn:  # RLS lets an editor update the row
        with pytest.raises(project_people.NotOwner):
            await project_people.unshare(conn, project, ids["colleague"], ids["colleague"])


@pytest.mark.anyio
async def test_who_is_taken_off_a_map_leaves_no_invitation_behind(team):
    ids, email, project = team["ids"], team["email"], team["project"]
    await _works_on_the_same_project(team)
    await _share(team, email["outsider"], by="colleague")
    async with get_async_db_connection() as conn:  # taken off some other way: the invitation is still there, and gives nothing
        await conn.execute("UPDATE user_mundiai_projects SET editor_uuids = NULL WHERE id = $1", project)
    assert await _sign_in(team, "outsider") == [] and len((await _listed(team))["invited"]) == 1
    await _works_on_the_same_project(team)
    async with get_async_db_connection(user_id=ids["owner"]) as conn:
        [waiting] = (await project_people.people(conn, project))["invited"]
        await project_people.note_invitation(conn, waiting["id"], "inv_1")
        assert await project_people.unshare(conn, project, ids["owner"], ids["colleague"]) == ["inv_1"]  # to revoke
    assert await _sign_in(team, "outsider") == [] == (await _listed(team))["invited"]
    # one the owner sends again is the owner's, whoever sent it first
    await _works_on_the_same_project(team)
    await _share(team, email["outsider"], by="colleague")
    await _share(team, email["outsider"])
    await _share(team, email["outsider"], by="colleague")
    async with get_async_db_connection(user_id=ids["owner"]) as conn:
        await project_people.unshare(conn, project, ids["owner"], ids["colleague"])
    assert len(await _sign_in(team, "outsider")) == 1


@pytest.mark.anyio
async def test_who_works_on_the_same_map_can_have_their_own_too_and_loses_nothing(team):
    ids, email, project = team["ids"], team["email"], team["project"]
    await _works_on_the_same_project(team)
    await _share(team, email["colleague"])
    listed = await _listed(team)
    assert [p["email"] for p in listed["people"]] == [g["email"] for g in listed["given"]] == [email["colleague"]]
    assert await _visible_to(ids["colleague"], project) and len(await _theirs(ids["colleague"])) == 1


@pytest.mark.anyio
async def test_the_owner_can_also_just_stop_sharing_the_same_map(team):
    ids, project = team["ids"], team["project"]
    await _works_on_the_same_project(team, "viewer")
    async with get_async_db_connection(user_id=ids["owner"]) as conn:
        assert await project_people.unshare(conn, project, ids["owner"], ids["colleague"]) == []
        assert (await project_people.people(conn, project))["people"] == []
        await project_people.unshare(conn, project, ids["owner"], ids["owner"])
        assert (await project_people.people(conn, project))["owner"]["user_id"] == ids["owner"]
    assert not await _visible_to(ids["colleague"], project) and await _visible_to(ids["owner"], project)


@pytest.mark.anyio
async def test_the_record_says_everything_that_was_shared_and_keeps_what_came_before(team):
    """Roger, 2026-12-23: "I want to see everything at once ... who's sharing what to who, when, what, where"."""
    ids, email, project = team["ids"], team["email"], team["project"]

    async def record() -> list[dict]:
        async with get_async_db_connection() as conn:
            return [r for r in await sharing_record.everything(conn) if r["from"] == email["owner"] or r["to"] in email.values()]

    await _works_on_the_same_project(team)
    [old] = await record()
    assert (old["to"], old["now"], old["at"]) == (email["colleague"], "same_map", None)
    await _share(team, email["colleague"])
    await _share(team, email["colleague"], again=True)  # one more: both stay on record
    await _share(team, email["outsider"])
    rows = await record()
    assert [(r["to"], r["now"]) for r in rows] == [(email["outsider"], "waiting"), (email["colleague"], "has"),
                                                   (email["colleague"], "has"), (email["colleague"], "same_map")]
    assert rows[0]["until"] and rows[0]["gave"] == [] and len(rows[1]["gave"]) == 1 and rows[1]["map"] == rows[3]["map"]
    assert len(await _theirs(ids["colleague"])) == 2 and len((await _listed(team))["given"]) == 1

    invited_at = rows[0]["at"]
    async with get_async_db_connection() as conn:  # somebody who came to Ingabe for this map
        await conn.execute("UPDATE users SET created_at = now() + interval '1 second' WHERE internal_uuid = $1", ids["outsider"])
    [own] = await _sign_in(team, "outsider")
    [got] = [r for r in await record() if r["to"] == email["outsider"]]
    assert (got["now"], got["new_person"], got["at"]) == ("has", True, invited_at) and got["got_at"] > invited_at
    async with get_async_db_connection() as conn:
        await project_people.share(conn, own, ids["outsider"], email["colleague"])  # passed on
        await conn.execute("UPDATE user_mundiai_projects SET soft_deleted_at = now() WHERE id = $1", own)
    rows = await record()
    assert [(r["now"], r["passed_on"]) for r in rows if r["from"] == email["outsider"]] == [("waiting", True)]
    assert [r["now"] for r in rows if r["to"] == email["outsider"]] == ["deleted"]
    async with get_async_db_connection(user_id=ids["owner"]) as conn:
        [waiting] = await conn.fetch("SELECT id FROM given_maps WHERE project_id = $1 AND email = $2", own, email["colleague"])
        await conn.execute("UPDATE given_maps SET expires_at = now() WHERE id = $1", waiting["id"])
    assert [r["now"] for r in await record() if r["from"] == email["outsider"]] == ["lapsed"]


@pytest.mark.anyio
async def test_a_phone_message_says_once_who_came_to_ingabe_for_a_map(team, monkeypatch):
    ids, email, sent = team["ids"], team["email"], []

    async def send(title, message, **where):
        sent.append((title, message, where["click_path"]))
        return True

    monkeypatch.setattr(project_people.phone_push, "send", send)

    async def opens_home() -> None:
        await project_people.claim_waiting(ids["outsider"], email["outsider"], True)
        await asyncio.sleep(0)

    async with get_async_db_connection() as conn:
        await conn.execute("UPDATE users SET created_at = now() - interval '1 day' WHERE internal_uuid = $1", ids["outsider"])
    await _share(team, email["outsider"])
    await opens_home()
    assert len(await _theirs(ids["outsider"])) == 1 and sent == []  # they were here before the map was shared
    async with get_async_db_connection() as conn:
        await conn.execute("DELETE FROM given_maps WHERE project_id = $1", team["project"])
        await conn.execute("UPDATE users SET created_at = now() + interval '1 day' WHERE internal_uuid = $1", ids["outsider"])
    await _share(team, email["outsider"])
    await opens_home()
    assert sent == [("Someone new joined Ingabe", f"{email['outsider']} opened a map that {email['owner']} shared with them.",
                     "/admin/sharing")]
    async with get_async_db_connection() as conn:  # a second map, later
        await conn.execute("UPDATE given_maps SET ended_at = now(), ended_why = 'again' WHERE project_id = $1", team["project"])
    await _share(team, email["outsider"])
    await opens_home()
    assert len(await _theirs(ids["outsider"])) == 3 and len(sent) == 1


# --- Anybody else: invited by email, and given the map when that address signs in -------------------------------------

@pytest.fixture
async def second_project(team):
    """Another project of the owner's: who is given the first must never see it."""
    other = f"Q{RUN_TAG}"[:12]
    async with get_async_db_connection() as conn:
        await conn.execute("INSERT INTO user_mundiai_projects (id, owner_uuid, maps) VALUES ($1, $2::uuid, '{}')",
                           other, team["ids"]["owner"])
    yield other
    async with get_async_db_connection() as conn:
        await conn.execute("DELETE FROM user_mundiai_projects WHERE id = $1", other)


@pytest.mark.anyio
async def test_somebody_invited_gets_this_map_only_once_their_verified_address_signs_in(team, second_project):
    ids, email, project = team["ids"], team["email"], team["project"]
    assert await _share(team, email["outsider"].upper()) is not None  # an invitation to send
    assert [(i["email"], i["given_by"]) for i in (await _listed(team))["invited"]] == [(email["outsider"], ids["owner"])]
    assert await _sign_in(team, "outsider", verified=False) == []  # an unverified address gets nothing
    assert await _sign_in(team, "colleague") == []  # another address: a forwarded link does nothing
    [own] = await _sign_in(team, "outsider")
    assert await _theirs(ids["outsider"]) == [own]
    assert not await _visible_to(ids["outsider"], project) and not await _visible_to(ids["outsider"], second_project)
    listed = await _listed(team)
    assert listed["people"] == listed["invited"] == [] and [g["email"] for g in listed["given"]] == [email["outsider"]]
    assert await _sign_in(team, "outsider") == []  # the invitation works once
    async with get_async_db_connection() as conn:  # it acts for no organization of the owner's
        assert await conn.fetchval("SELECT partner_id FROM user_mundiai_projects WHERE id = $1", own) is None
    assert await _share(team, email["outsider"], again=True) is None and len(await _theirs(ids["outsider"])) == 2


@pytest.mark.anyio
async def test_an_invitation_can_be_withdrawn_by_who_sent_it_or_the_owner_until_it_is_used(team):
    ids, email, project = team["ids"], team["email"], team["project"]
    await _works_on_the_same_project(team)
    from_owner = await _share(team, f"someone-{RUN_TAG}@example.test")
    from_colleague = await _share(team, email["outsider"], by="colleague")
    async with get_async_db_connection() as conn:
        with pytest.raises(project_people.NotOwner):
            await project_people.withdraw(conn, project, ids["colleague"], from_owner)
        await project_people.withdraw(conn, project, ids["owner"], from_colleague)
        assert await _sign_in(team, "outsider") == []
        again = await _share(team, email["outsider"], by="colleague")
        await _sign_in(team, "outsider")
        with pytest.raises(LookupError):  # it is theirs now
            await project_people.withdraw(conn, project, ids["owner"], again)
    assert len(await _theirs(ids["outsider"])) == 1


@pytest.mark.anyio
async def test_an_invitation_that_waited_too_long_gives_nothing_until_it_is_sent_again(team):
    email, project = team["email"], team["project"]
    first = await _share(team, email["outsider"])
    async with get_async_db_connection() as conn:
        await conn.execute("UPDATE given_maps SET expires_at = now() - interval '1 second' WHERE project_id = $1", project)
    assert await _sign_in(team, "outsider") == [] == (await _listed(team))["invited"]
    assert await _share(team, email["outsider"]) == first
    assert len(await _sign_in(team, "outsider")) == 1


@pytest.mark.anyio
async def test_an_invitation_to_a_deleted_map_waits_and_gives_nothing(team):
    email, project = team["email"], team["project"]
    await _share(team, email["outsider"])
    async with get_async_db_connection() as conn:
        await conn.execute("UPDATE user_mundiai_projects SET soft_deleted_at = now() WHERE id = $1", project)
    assert await _sign_in(team, "outsider") == []
    async with get_async_db_connection() as conn:
        # they came for a farm map: that is their industry, also before they have it
        assert await conn.fetchval("SELECT industries FROM industry_access WHERE user_id = $1", team["ids"]["outsider"]) == ["agriculture"]
        await conn.execute("UPDATE user_mundiai_projects SET soft_deleted_at = NULL WHERE id = $1", project)
    assert len(await _sign_in(team, "outsider")) == 1  # put back: their next sign-in gives it


@pytest.mark.anyio
async def test_who_can_be_shared_with(team):
    email = team["email"]
    for who, why in ((email["owner"], "your own address"), ("not-an-email", "not an email address")):
        with pytest.raises(project_people.NotShareable, match=why):
            await _share(team, who)
    # The same answer whether or not the address has an account: sharing reveals nobody.
    known, unknown = await _share(team, email["outsider"]), await _share(team, f"nobody-{RUN_TAG}@example.test")
    assert isinstance(known, int) and isinstance(unknown, int)
    assert len((await _listed(team))["invited"]) == 2


class _Session:
    def __init__(self, user_id: str):
        self._user_id = user_id

    def get_user_id(self) -> str:
        return self._user_id


@pytest.mark.anyio
async def test_nobody_sees_other_peoples_sage_chats(team):
    """Roger (2026-10-26): guests must not see the Sage chats. Every chat read is the asker's own: the chat list,
    opening one (and the map's history and live replies, which use the same owner check)."""
    from fastapi import HTTPException

    from src.dependencies.conversation import get_conversation
    from src.routes.conversation_routes import list_conversations

    ids, email, project = team["ids"], team["email"], team["project"]
    async with get_async_db_connection() as conn:
        chat = await conn.fetchval("INSERT INTO conversations (project_id, owner_uuid, title) "
                                   "VALUES ($1, $2::uuid, 'Owner chat') RETURNING id", project, ids["owner"])
    try:
        await _share(team, email["outsider"])
        [own] = await _sign_in(team, "outsider")
        guest = _Session(ids["outsider"])
        assert await list_conversations(own, guest) == [] == await list_conversations(project, guest)
        with pytest.raises(HTTPException) as no:
            await get_conversation(chat, guest)
        assert no.value.status_code == 404
        assert [c.id for c in await list_conversations(project, _Session(ids["owner"]))] == [chat]
    finally:
        async with get_async_db_connection() as conn:
            await conn.execute("DELETE FROM conversations WHERE id = $1", chat)


def test_the_owner_and_the_editors_may_change_a_project_and_a_viewer_only_looks():
    owner, editor, viewer = (f"00000000-0000-0000-0000-00000000000{n}" for n in (1, 2, 3))
    may = lambda user, editors: project_people.can_work_on_project(uuid.UUID(owner), editors, user)  # noqa: E731
    assert may(owner, None) and may(editor, [uuid.UUID(editor)]) and not may(viewer, [uuid.UUID(editor)])
    assert not may(editor, None) and not may(editor, [])

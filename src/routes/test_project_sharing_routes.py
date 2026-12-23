"""The project people API: who works on a map gives people maps of their own, which they may do everything with; only a
project's owner deletes it or stops sharing that very project (shared before 2026-12-23); only a layer one may change goes
on a map."""

import uuid

import pytest

from src.database.pool import get_async_db_connection
from src.dependencies.dag import edit_layer, get_layer
from src.dependencies.session import WorkOSUserContext, verify_session_required
from src.routes import project_routes
from src.services import project_people
from src.services.test_project_people import team  # noqa: F401  (the fixture: owner, colleague, outsider, project)
from src.wsgi import app


@pytest.fixture
def signed_in_as(monkeypatch, team):  # noqa: F811
    monkeypatch.setattr(project_routes, "external_auth_enabled", lambda: True)

    def sign_in(who: str, email_verified: bool = False):
        context = WorkOSUserContext(team["ids"][who], f"user_{who}", team["email"][who], team["ids"]["org"], "member",
                                    email_verified)
        app.dependency_overrides[verify_session_required] = lambda: context

    yield sign_in
    app.dependency_overrides.pop(verify_session_required, None)


async def _works_on_the_same_project(team, project: str, role: str | None = "editor") -> None:  # noqa: F811
    """As projects were shared before 2026-12-23; None: no longer."""
    async with get_async_db_connection() as conn:
        await conn.execute("UPDATE user_mundiai_projects SET editor_uuids = '{}', viewer_uuids = '{}' WHERE id = $1", project)
        if role:
            await conn.execute(f"UPDATE user_mundiai_projects SET {role}_uuids = ARRAY[$2::uuid] WHERE id = $1",
                               project, team["ids"]["colleague"])


@pytest.mark.anyio
async def test_a_colleague_does_everything_with_the_map_they_were_given_and_nothing_to_the_owners(
        client, team, signed_in_as):  # noqa: F811
    project, email = team["project"], team["email"]
    signed_in_as("owner")
    before = (await client.get(f"/api/projects/{project}/people")).json()
    assert before["can_share"] is True and before["given"] == before["people"] == []
    assert [c["email"] for c in before["colleagues"]] == [email["colleague"]]
    r = await client.put(f"/api/projects/{project}/people", json={"email": email["colleague"]})
    assert r.status_code == 200 and [g["email"] for g in r.json()["given"]] == [email["colleague"]]

    signed_in_as("colleague")
    async with get_async_db_connection() as conn:
        own, own_map = await conn.fetchrow("SELECT id, maps[1] FROM user_mundiai_projects WHERE owner_uuid = $1::uuid",
                                           team["ids"]["colleague"])
    opened = (await client.get(f"/api/projects/{own}")).json()
    assert opened["can_edit"] is True
    assert (await client.get(f"/api/projects/{own}/people")).json()["can_share"] is True  # theirs, to give on too
    assert (await client.post("/api/conversations", json={"project_id": own})).status_code == 200  # and to ask Sage on
    layers = (await client.get(f"/api/maps/{own_map}")).json()["layers"]
    removed = await client.delete(f"/api/maps/{own_map}/layer/{layers[0]['id']}")
    assert removed.status_code == 200
    assert (await client.get(f"/api/projects/{project}")).status_code == 404  # the owner's does not exist for them
    assert (await client.delete(f"/api/projects/{project}")).status_code in (403, 404)
    assert (await client.delete(f"/api/projects/{own}")).status_code == 200  # they delete their own

    signed_in_as("owner")
    kept = (await client.get(f"/api/projects/{project}")).json()
    assert kept["id"] == project
    assert len((await client.get(f"/api/maps/{kept['maps'][-1]}")).json()["layers"]) == 1


@pytest.mark.anyio
async def test_somebody_outside_is_invited_and_the_invitation_withdrawn(client, team, signed_in_as, monkeypatch):  # noqa: F811
    sent, revoked = [], []
    monkeypatch.setattr(project_routes.workos_auth, "invite_to_map", lambda email, days: sent.append((email, days)) or "inv_1")
    monkeypatch.setattr(project_routes.workos_auth, "revoke_map_invitation", revoked.append)
    project, email = team["project"], team["email"]["outsider"]
    signed_in_as("owner")
    r = await client.put(f"/api/projects/{project}/people", json={"email": email.upper()})
    assert r.status_code == 200, r.text
    [invited] = r.json()["invited"]
    assert (invited["email"], invited["can_withdraw"], sent) == (email, True, [(email, project_people.INVITATION_DAYS)])
    r = await client.delete(f"/api/projects/{project}/invitations/{invited['id']}")
    assert r.status_code == 200 and r.json()["invited"] == [] and revoked == ["inv_1"]
    assert (await client.delete(f"/api/projects/{project}/invitations/{invited['id']}")).status_code == 404
    r = await client.put(f"/api/projects/{project}/people", json={"email": "not-an-email"})
    assert r.status_code == 400 and "not an email address" in r.json()["detail"]


@pytest.mark.anyio
async def test_somebody_signed_in_already_finds_the_map_on_home_once_their_address_is_verified(client, team, signed_in_as,  # noqa: F811
                                                                                             monkeypatch):
    monkeypatch.setattr(project_routes.workos_auth, "invite_to_map", lambda *_: None)  # no email: they have an account
    signed_in_as("owner")
    r = await client.put(f"/api/projects/{team['project']}/people", json={"email": team["email"]["outsider"]})
    assert r.status_code == 200, r.text

    async def on_home() -> int:
        listed = await client.get("/api/projects/")
        assert listed.status_code == 200, listed.text
        return len(listed.json()["projects"])

    signed_in_as("outsider")
    assert await on_home() == 0
    signed_in_as("outsider", email_verified=True)
    assert await on_home() == 1 == await on_home()


@pytest.mark.anyio
async def test_a_map_with_nothing_on_it_is_not_shared(client, team, signed_in_as):  # noqa: F811
    async with get_async_db_connection() as conn:
        await conn.execute("UPDATE user_mundiai_maps SET layers = '{}' WHERE project_id = $1", team["project"])
    signed_in_as("owner")
    for who in ("colleague", "outsider"):
        r = await client.put(f"/api/projects/{team['project']}/people", json={"email": team["email"][who]})
        assert r.status_code == 409 and "no drone map" in r.json()["detail"], r.text


@pytest.mark.anyio
async def test_an_editor_shares_the_map_but_neither_deletes_it_nor_changes_who_works_on_it(client, team, signed_in_as,  # noqa: F811
                                                                                          monkeypatch):
    monkeypatch.setattr(project_routes.workos_auth, "invite_to_map", lambda *_: None)
    project, ids, email = team["project"], team["ids"], team["email"]
    outsider = {"email": email["outsider"]}
    signed_in_as("colleague")
    await _works_on_the_same_project(team, project, "viewer")  # who only looks
    assert (await client.get(f"/api/projects/{project}/people")).json()["can_share"] is False
    assert (await client.put(f"/api/projects/{project}/people", json=outsider)).status_code == 403
    await _works_on_the_same_project(team, project)
    seen = (await client.get(f"/api/projects/{project}/people")).json()
    assert (seen["is_owner"], seen["can_share"], seen["colleagues"]) == (False, True, [])  # the owner has it already
    r = await client.put(f"/api/projects/{project}/people", json=outsider)
    assert r.status_code == 200 and [i["email"] for i in r.json()["invited"]] == [email["outsider"]]
    assert (await client.put(f"/api/projects/{project}/people", json={"email": email["owner"]})).status_code == 400
    assert (await client.delete(f"/api/projects/{project}/people/{ids['colleague']}")).status_code == 403
    r = await client.delete(f"/api/projects/{project}")
    assert r.status_code == 403 and "owner" in r.json()["detail"]

    signed_in_as("owner")
    r = await client.delete(f"/api/projects/{project}/people/{ids['colleague']}")
    assert r.status_code == 200 and r.json()["people"] == []
    assert (await client.delete(f"/api/projects/{project}")).status_code == 200


@pytest.mark.anyio
async def test_a_map_says_whether_this_person_may_change_it(client, team, signed_in_as):  # noqa: F811
    """Until 2026-12-22 a viewer's screen had every editing button, each refused by the server when it was pressed."""
    project = team["project"]
    signed_in_as("owner")
    assert (await client.get(f"/api/projects/{project}")).json()["can_edit"] is True
    signed_in_as("colleague")
    for role, may in (("editor", True), ("viewer", False)):
        await _works_on_the_same_project(team, project, role)
        assert (await client.get(f"/api/projects/{project}")).json()["can_edit"] is may


@pytest.fixture
async def shared_layer(team):  # noqa: F811
    """A layer on the map of the project that is shared, and a second project with a map of its own: `whose` says whose
    it is, `holds` whether that map has the layer too."""
    tag, made = uuid.uuid4().hex[:8], []

    async def make(whose: str, holds: bool) -> dict:
        at = {"layer": f"L{tag}", "map": f"M{tag}", "second": f"Q{tag}", "second_map": f"N{tag}"}
        made.append(at)
        owner, other = team["ids"]["owner"], team["ids"][whose]
        async with get_async_db_connection() as conn:
            await conn.execute("INSERT INTO user_mundiai_projects (id, owner_uuid, maps) VALUES ($1, $2::uuid, ARRAY[$3])",
                               at["second"], other, at["second_map"])
            for map_id, project, who, layers in ((at["map"], team["project"], owner, [at["layer"]]),
                                                 (at["second_map"], at["second"], other, [at["layer"]] if holds else [])):
                await conn.execute(
                    "INSERT INTO user_mundiai_maps (id, project_id, owner_uuid, title, layers) "
                    "VALUES ($1, $2, $3::uuid, 'sharing test', $4::text[])", map_id, project, who, layers)
            await conn.execute(
                "INSERT INTO map_layers (layer_id, owner_uuid, name, type, metadata, source_map_id) "
                "VALUES ($1, $2::uuid, 'sharing test', 'vector', '{}', $3)", at["layer"], owner, at["map"])
        return at

    yield make
    async with get_async_db_connection() as conn:
        for at in made:
            await conn.execute("DELETE FROM map_layers WHERE layer_id = $1", at["layer"])
            await conn.execute("DELETE FROM user_mundiai_maps WHERE id = ANY($1::text[])", [at["map"], at["second_map"]])
            await conn.execute("DELETE FROM user_mundiai_projects WHERE id = $1", at["second"])


def _colleague(team) -> WorkOSUserContext:  # noqa: F811
    return WorkOSUserContext(team["ids"]["colleague"], "user_colleague", team["email"]["colleague"], team["ids"]["org"], "member")


@pytest.mark.anyio
async def test_only_a_layer_one_may_change_goes_on_a_map(client, team, signed_in_as, shared_layer):  # noqa: F811
    """Who may change a map may change the layers on it: a layer goes on a map only for who may change it already."""
    at = await shared_layer("colleague", holds=False)
    for role, status in (("viewer", 403), ("editor", 200)):
        await _works_on_the_same_project(team, team["project"], role)
        signed_in_as("colleague")
        assert (await get_layer(at["layer"], _colleague(team))).layer_id == at["layer"]  # either may look at it
        r = await client.put(f"/api/maps/{at['second_map']}/layer/{at['layer']}")
        assert r.status_code == status, (role, r.text)


@pytest.mark.anyio
async def test_a_layer_never_joins_a_map_of_another_industry(client, team, signed_in_as, shared_layer):  # noqa: F811
    at = await shared_layer("owner", holds=False)
    signed_in_as("owner")
    async with get_async_db_connection() as conn:
        await conn.execute("UPDATE user_mundiai_projects SET industry = 'telecom' WHERE id = $1", at["second"])
        r = await client.put(f"/api/maps/{at['second_map']}/layer/{at['layer']}")
        assert r.status_code == 404, r.text
        assert await conn.fetchval("SELECT layers FROM user_mundiai_maps WHERE id = $1", at["second_map"]) == []


@pytest.mark.anyio
async def test_any_project_a_layer_is_in_can_give_the_right_to_it(client, team, signed_in_as, shared_layer):  # noqa: F811
    at = await shared_layer("owner", holds=True)
    colleague = _colleague(team)
    for project in (team["project"], at["second"]):  # shared with the colleague by one of the two, and then by the other
        await _works_on_the_same_project(team, project)
        assert (await edit_layer(at["layer"], colleague)).layer_id == at["layer"]
        await _works_on_the_same_project(team, project, None)

"""The project people API: the owner shares and unshares; an editor it was shared with can neither share it on nor
delete it (until 2026-10-22 any editor could delete a project); only a layer one may change goes on a map."""

import uuid

import pytest

from src.database.pool import get_async_db_connection
from src.dependencies.dag import edit_layer, get_layer
from src.dependencies.session import WorkOSUserContext, verify_session_required
from src.routes import project_routes
from src.services.test_project_people import team  # noqa: F401  (the fixture: owner, colleague, outsider, project)
from src.wsgi import app


@pytest.fixture
def signed_in_as(monkeypatch, team):  # noqa: F811
    monkeypatch.setattr(project_routes, "external_auth_enabled", lambda: True)

    def sign_in(who: str):
        context = WorkOSUserContext(team["ids"][who], f"user_{who}", team["email"][who], team["ids"]["org"], "member")
        app.dependency_overrides[verify_session_required] = lambda: context

    yield sign_in
    app.dependency_overrides.pop(verify_session_required, None)


@pytest.mark.anyio
async def test_the_owner_shares_from_the_api_and_sees_who_can_be_added(client, team, signed_in_as):  # noqa: F811
    project, email = team["project"], team["email"]
    signed_in_as("owner")
    before = (await client.get(f"/api/projects/{project}/people")).json()
    assert before["can_share"] is True and before["people"] == []
    assert [c["email"] for c in before["colleagues"]] == [email["colleague"]]

    r = await client.put(f"/api/projects/{project}/people", json={"email": email["colleague"], "role": "editor"})
    assert r.status_code == 200 and [(p["email"], p["role"]) for p in r.json()["people"]] == [
        (email["colleague"], "editor")]

    r = await client.put(f"/api/projects/{project}/people", json={"email": email["outsider"], "role": "viewer"})
    assert r.status_code == 404 and "Invite them from People first" in r.json()["detail"]

    r = await client.delete(f"/api/projects/{project}/people/{team['ids']['colleague']}")
    assert r.status_code == 200 and r.json()["people"] == []


@pytest.mark.anyio
async def test_an_editor_can_neither_share_nor_delete(client, team, signed_in_as):  # noqa: F811
    project, email = team["project"], team["email"]
    signed_in_as("owner")
    await client.put(f"/api/projects/{project}/people", json={"email": email["colleague"], "role": "editor"})

    signed_in_as("colleague")
    seen = (await client.get(f"/api/projects/{project}/people")).json()
    assert seen["can_share"] is False and seen["colleagues"] == []
    r = await client.put(f"/api/projects/{project}/people", json={"email": email["owner"], "role": "editor"})
    assert r.status_code == 403
    r = await client.delete(f"/api/projects/{project}")
    assert r.status_code == 403 and "owner" in r.json()["detail"]

    signed_in_as("owner")
    assert (await client.delete(f"/api/projects/{project}")).status_code == 200


@pytest.mark.anyio
async def test_a_map_says_whether_this_person_may_change_it(client, team, signed_in_as):  # noqa: F811
    """Until 2026-12-22 a viewer's screen had every editing button, each refused by the server when it was pressed."""
    project, email = team["project"], team["email"]
    for role, may in (("editor", True), ("viewer", False)):
        signed_in_as("owner")
        assert (await client.get(f"/api/projects/{project}")).json()["can_edit"] is True
        await client.put(f"/api/projects/{project}/people", json={"email": email["colleague"], "role": role})
        signed_in_as("colleague")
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
        signed_in_as("owner")
        await client.put(f"/api/projects/{team['project']}/people", json={"email": team["email"]["colleague"], "role": role})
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
    colleague, email = _colleague(team), team["email"]["colleague"]
    signed_in_as("owner")
    for project in (team["project"], at["second"]):  # shared with the colleague by one of the two, and then by the other
        await client.put(f"/api/projects/{project}/people", json={"email": email, "role": "editor"})
        assert (await edit_layer(at["layer"], colleague)).layer_id == at["layer"]
        await client.delete(f"/api/projects/{project}/people/{team['ids']['colleague']}")

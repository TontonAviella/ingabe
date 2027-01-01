"""Somebody a project was shared with to look at changes nothing in it.

Until 2027-01-01 five addresses that change a project asked only "may this person look?": a viewer could change a map's base map,
restyle a layer, and add, remove or describe the project's database. The first test reads every address; a new one
that changes something and only asks for the right to look is refused here. The second goes through the app as each person.
"""

import ast
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import asyncpg
import pytest

from src.database.pool import _build_postgres_url
from src.dependencies.session import ServiceUserContext, verify_session_required
from src.wsgi import app

LOOK = {"get_map", "get_layer", "get_project"}
CHANGING = {"post", "put", "patch", "delete"}
# These take something to read by POST, or write only the asker's own row, or ask for the owner or the giver themselves.
CHANGES_NOTHING_OF_THE_PROJECT = {
    "rate_sage_answer": "the asker's own opinion of Sage's answer",
    "record_drone_photo_question": "that a question was opened, without who",
    "outline_field_from_taps": "answers with an outline; saving it is another address",
    "field_through_the_year": "answers with figures",
    "parcels_of_field": "answers with parcels",
    "share_project": "project_people asks whether they may give it",
    "unshare_project": "the owner alone",
    "withdraw_map_invitation": "the owner, or who sent it",
}


def _routes():
    for path in sorted(Path(__file__).parent.glob("*.py")):
        if path.name.startswith("test_"):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.AsyncFunctionDef):
                verbs = {d.func.attr for d in node.decorator_list if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)}
                given = [d for d in [*node.args.defaults, *node.args.kw_defaults] if isinstance(d, ast.Call) and d.args]
                yield node.name, verbs, {ast.unparse(d.args[0]) for d in given if ast.unparse(d.func) == "Depends"}


def test_no_address_changes_a_project_for_somebody_who_may_only_look():
    only_look = {name for name, verbs, asked in _routes() if verbs & CHANGING and asked & LOOK}
    assert only_look == set(CHANGES_NOTHING_OF_THE_PROJECT)


@pytest.fixture
async def shared():
    people = {who: str(uuid.uuid4()) for who in ("owner", "editor", "viewer", "stranger")}
    tag = uuid.uuid4().hex[:10]
    ids = {"project": f"PW{tag}", "map": f"MW{tag}", "layer": f"LW{tag}"}
    conn = await asyncpg.connect(_build_postgres_url())
    try:
        await conn.execute("SELECT set_config('app.user_id', '', false)")
        await conn.execute("INSERT INTO user_mundiai_projects (id, owner_uuid, editor_uuids, viewer_uuids, title, industry, maps) "
                           "VALUES ($1, $2::uuid, ARRAY[$3::uuid], ARRAY[$4::uuid], 'shared', 'agriculture', ARRAY[$5])",
                           ids["project"], people["owner"], people["editor"], people["viewer"], ids["map"])
        await conn.execute("INSERT INTO map_layers (layer_id, owner_uuid, name, type, metadata) VALUES ($1, $2::uuid, 'Field', 'vector', '{}')",
                           ids["layer"], people["owner"])
        await conn.execute("INSERT INTO user_mundiai_maps (id, project_id, owner_uuid, title, layers) VALUES ($1, $2, $3::uuid, 'm', ARRAY[$4])",
                           ids["map"], ids["project"], people["owner"], ids["layer"])
    finally:
        await conn.close()
    yield {**people, **ids}
    app.dependency_overrides.pop(verify_session_required, None)


@asynccontextmanager
async def _database():
    conn = await asyncpg.connect(_build_postgres_url())
    try:
        await conn.execute("SELECT set_config('app.user_id', '', false)")
        yield conn
    finally:
        await conn.close()


@pytest.mark.anyio
@pytest.mark.parametrize("who, may", [("owner", True), ("editor", True), ("viewer", False), ("stranger", False)])
async def test_each_person_through_the_app(client, shared, who, may):
    app.dependency_overrides[verify_session_required] = lambda: ServiceUserContext(shared[who])
    said = {
        "base map": await client.patch(f"/api/maps/{shared['map']}", json={"basemap": "hybrid"}),
        "project's name": await client.post(f"/api/projects/{shared['project']}", json={"title": "Changed"}),
        "database": await client.delete(f"/api/projects/{shared['project']}/postgis-connections/Cnothere"),
    }
    refused = {what for what, answer in said.items() if answer.status_code == 403 or (who == "stranger" and answer.status_code == 404)}
    if may:
        assert not refused and said["database"].status_code == 404  # they may; there is no such connection
    else:
        assert refused == set(said)
    async with _database() as conn:
        assert await conn.fetchval("SELECT basemap FROM user_mundiai_maps WHERE id = $1", shared["map"]) == ("hybrid" if may else None)
        assert await conn.fetchval("SELECT title FROM user_mundiai_projects WHERE id = $1", shared["project"]) == ("Changed" if may else "shared")


@pytest.mark.anyio
async def test_a_style_goes_only_on_a_map_one_may_change(client, shared):
    """The map's number comes in the message: with a layer of one's own, a style could be put on anybody's map."""
    own = f"LX{uuid.uuid4().hex[:10]}"
    async with _database() as conn:
        await conn.execute("INSERT INTO map_layers (layer_id, owner_uuid, name, type, metadata) VALUES ($1, $2::uuid, 'Own', 'vector', '{}')",
                           own, shared["stranger"])
    style = [{"id": "a", "type": "fill", "source": own, "paint": {}}]
    app.dependency_overrides[verify_session_required] = lambda: ServiceUserContext(shared["stranger"])
    answer = await client.post(f"/api/layers/{own}/style", json={"maplibre_json_layers": style, "map_id": shared["map"]})
    assert answer.status_code in (403, 404)  # 404 where the database's own rule hides the map from them already
    for who in ("viewer", "stranger"):
        app.dependency_overrides[verify_session_required] = lambda who=who: ServiceUserContext(shared[who])
        answer = await client.post(f"/api/layers/{shared['layer']}/style", json={"maplibre_json_layers": [], "map_id": shared["map"]})
        assert answer.status_code == (403 if who == "viewer" else 404)
    async with _database() as conn:
        assert await conn.fetchval("SELECT count(*) FROM map_layer_styles WHERE map_id = $1", shared["map"]) == 0


@pytest.mark.anyio
async def test_what_is_not_there_or_not_understood_is_said_so(client, shared):
    """A map of a deleted project answered 500, and so did a look that is no JSON (2027-01-01)."""
    app.dependency_overrides[verify_session_required] = lambda: ServiceUserContext(shared["owner"])
    for look in ("not json", "[]", "3"):
        assert (await client.get(f"/api/maps/{shared['map']}/style.json", params={"override_layers": look})).status_code == 400
    async with _database() as conn:
        await conn.execute("UPDATE user_mundiai_projects SET soft_deleted_at = now() WHERE id = $1", shared["project"])
    answer = await client.get(f"/api/maps/{shared['map']}")
    assert answer.status_code == 404, answer.text


@pytest.mark.anyio
async def test_the_database_itself_lets_a_viewer_only_look(shared):
    """Behind the app: the database's own rule let a viewer change a project or a map (8 of 64 combinations each)."""
    async with _database() as conn:
        if await conn.fetchval("SELECT rolbypassrls OR rolsuper FROM pg_roles WHERE rolname = current_user"):
            pytest.skip("this role stands above the database's own rules")
        for who, may, sees in (("owner", True, 1), ("editor", True, 1), ("viewer", False, 1), ("stranger", False, 0)):
            await conn.execute("SELECT set_config('app.user_id', $1, false)", shared[who])
            for table, key in (("user_mundiai_projects", shared["project"]), ("user_mundiai_maps", shared["map"])):
                assert await conn.fetchval(f"SELECT count(*) FROM {table} WHERE id = $1", key) == sees, (who, table)
                assert await conn.execute(f"UPDATE {table} SET title = 'by {who}' WHERE id = $1", key) == f"UPDATE {int(may)}", (who, table)
                if who != "owner":
                    assert await conn.execute(f"DELETE FROM {table} WHERE id = $1", key) == "DELETE 0", (who, table)
            with pytest.raises(asyncpg.InsufficientPrivilegeError):  # nobody makes a project in somebody else's name
                await conn.execute("INSERT INTO user_mundiai_projects (id, owner_uuid, title) VALUES ($1, $2::uuid, 'x')",
                                   f"PX{uuid.uuid4().hex[:10]}", str(uuid.uuid4()))

"""Somebody new, from the email to the owner's word, through the real routes: a map is shared with an address nobody at Ingabe
knows, they sign in, an account and the map become theirs, the owner's phone says so, they ask Sage, and the owner limits
them, switches Sage off for them and on again. They see only the industry of that map until the owner opens the other one.
Only WorkOS and the model's reply are stand-ins; the phone message goes out
over HTTP."""

import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

import anyio
import pytest

from src._test_streaming_mock import MockResponse
from src.database.pool import get_async_db_connection
from src.dependencies import workos_session
from src.services import workos_auth

RUN_TAG = uuid.uuid4().hex[:8]
OWNER, NEW = f"owner-{RUN_TAG}@example.test", f"new-{RUN_TAG}@example.test"


@pytest.fixture
def phone(monkeypatch):
    """The channel to the owner's phone: a real HTTP server that keeps what it is sent."""
    got = []

    class Channel(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Channel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("NTFY_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("NTFY_TOPIC", "a-test")
    monkeypatch.setenv("PUBLIC_APP_URL", "https://ingabe.example")
    yield got
    server.shutdown()


@pytest.fixture
async def ingabe(client, monkeypatch):
    """The owner of Ingabe with one map, and sign-in as WorkOS does it: `sign_in(address)` goes the browser's way."""
    for k, v in {"AUTH_PROVIDER": "workos", "WORKOS_API_KEY": "sk_test", "WORKOS_CLIENT_ID": "client_x",
                 "WORKOS_COOKIE_PASSWORD": "x" * 32, "PLATFORM_ADMIN_EMAILS": OWNER, "SAGE_ABDICATION_GUARD": "0",
                 "PHOTO_INSPECTIONS": "1", "TOWERS": "1",  # as on the live site
                 "OPENAI_MODEL": "a-test-model", "OPENROUTER_FALLBACK_MODELS": "", "OPENROUTER_FALLBACK_MODEL": ""}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("SAGE_QUESTIONS_A_DAY", raising=False)
    invited = []
    monkeypatch.setattr(workos_auth, "login_url", lambda redirect_uri, state, org=None, hint=None: f"https://auth.example/?state={state}")
    monkeypatch.setattr(workos_auth, "complete_login", lambda address: (
        address, {"id": f"user_{address}", "email": address, "email_verified": True}, None))
    monkeypatch.setattr(workos_auth, "accept_pending_invitations", lambda user: [])
    monkeypatch.setattr(workos_auth, "invite_to_map", lambda email, days: invited.append((email, days)) or f"inv_{RUN_TAG}")

    async def session(cookie, refresh=True):
        return workos_auth.WorkOSSession(user_id=f"user_{cookie}", email=cookie, first_name=None, last_name=None,
                                         profile_picture_url=None, session_id="s", organization_id=None, role=None, email_verified=True)

    monkeypatch.setattr(workos_session, "load_session", session)

    async def sign_in(address: str) -> None:
        client.cookies.clear()
        start = await client.get("/auth/login", params={"confirmed": "1"}, follow_redirects=False)
        state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
        client.cookies.clear()
        back = await client.get("/auth/callback", params={"code": address, "state": state}, follow_redirects=False,
                                headers={"Cookie": f"wos_state={state.partition('.')[0]}"})
        assert (back.status_code, back.headers["location"]) == (302, "/"), back.headers
        client.cookies.clear()
        client.cookies.set("wos_session", address)

    owner, project, map_id, layer = str(uuid.uuid4()), f"P{RUN_TAG}", f"M{RUN_TAG}", f"L{RUN_TAG}"
    async with get_async_db_connection() as conn:
        await conn.execute("INSERT INTO users (internal_uuid, email) VALUES ($1, $2)", owner, OWNER)
        await conn.execute("INSERT INTO user_mundiai_projects (id, owner_uuid, maps, title, industry) "
                           "VALUES ($1, $2::uuid, ARRAY[$3], 'Hill farm', 'agriculture')", project, owner, map_id)
        await conn.execute("INSERT INTO user_mundiai_maps (id, project_id, owner_uuid, title, layers) "
                           "VALUES ($1, $2, $3::uuid, 'Hill farm', ARRAY[$4])", map_id, project, owner, layer)
        await conn.execute(
            "INSERT INTO map_layers (layer_id, owner_uuid, name, type, s3_key, size_bytes, metadata, bounds) VALUES ($1, $2::uuid, "
            "'Drone map', 'raster', $3, 20000000000, '{\"cog_key\": \"cog/hill.tif\", \"cog_status\": \"ready\"}', "
            "ARRAY[29.70, -2.20, 29.71, -2.19])", layer, owner, f"originals/{RUN_TAG}.tif")
    yield {"sign_in": sign_in, "project": project, "invited": invited}
    client.cookies.clear()
    async with get_async_db_connection() as conn:
        people = [r["internal_uuid"] for r in await conn.fetch("SELECT internal_uuid FROM users WHERE email = ANY($1::text[])", [OWNER, NEW])]
        connected = [r["id"] for r in await conn.fetch(  # the first question links a map to the Rwanda data
            "SELECT c.id FROM project_postgres_connections c JOIN user_mundiai_projects p ON p.id = c.project_id "
            "WHERE p.owner_uuid::text = ANY($1::text[])", people)]
        await conn.execute("DELETE FROM project_postgres_summary WHERE connection_id = ANY($1::text[])", connected)
        await conn.execute("DELETE FROM project_postgres_connections WHERE id = ANY($1::text[])", connected)
        for table, column in (("chat_completion_messages", "sender_id"), ("conversations", "owner_uuid"), ("map_layers", "owner_uuid"),
                              ("user_mundiai_maps", "owner_uuid"), ("user_mundiai_projects", "owner_uuid")):
            await conn.execute(f"DELETE FROM {table} WHERE {column}::text = ANY($1::text[])", people)
        await conn.execute("DELETE FROM users WHERE internal_uuid = ANY($1::text[])", people)


@pytest.mark.anyio
@pytest.mark.timeout(120)
async def test_somebody_new_comes_in_through_a_shared_map_and_the_owner_decides_what_they_may_ask(client, ingabe, phone):
    async def ask(map_id: str):
        with patch("src.routes.message_routes.get_openai_client") as model:
            model.return_value.chat.completions.create = AsyncMock(side_effect=lambda **_: MockResponse("It looks well."))
            reply = await client.post(f"/api/maps/conversations/NEW/maps/{map_id}/send", params={"await_end": "true"},
                                      json={"message": {"role": "user", "content": "How is this field?"}, "selected_feature": None})
            return reply, model.return_value.chat.completions.create.await_count

    async def decide(person: str, a_day: int | None) -> None:
        await ingabe["sign_in"](OWNER)
        assert (await client.put(f"/api/admin/companies/questions/{person}", json={"a_day": a_day})).status_code == 200
        await ingabe["sign_in"](NEW)

    async def account() -> str | None:
        async with get_async_db_connection() as conn:
            return await conn.fetchval("SELECT internal_uuid FROM users WHERE email = $1", NEW)

    # The owner shares: an invitation goes out, and nobody is a user yet.
    await ingabe["sign_in"](OWNER)
    shared = await client.put(f"/api/projects/{ingabe['project']}/people", json={"email": NEW})
    assert shared.status_code == 200, shared.text
    assert ingabe["invited"] == [(NEW, 30)] and await account() is None
    [row] = (await client.get("/api/admin/companies/sharing")).json()["shared"][:1]
    assert (row["from"], row["to"], row["map"], row["now"], row["new_person"]) == (OWNER, NEW, "Hill farm", "waiting", False)

    # They sign in with that address: an account, this one map, no company, and a message on the owner's phone.
    await ingabe["sign_in"](NEW)
    person = await account()
    assert person
    home = (await client.get("/api/projects/")).json()["projects"]
    assert [p["title"] for p in home] == ["Hill farm"] and home[0]["id"] != ingabe["project"]
    own_map = home[0]["maps"][-1]
    assert (await client.get(f"/api/projects/{ingabe['project']}")).status_code == 404  # the owner's own stays closed
    with anyio.fail_after(10):
        while not phone:
            await anyio.sleep(0.05)
    assert [(m["title"], m["message"], m["click"]) for m in phone] == [
        ("Someone new joined Ingabe", f"{NEW} opened a map that {OWNER} shared with them.", "https://ingabe.example/admin/sharing")]
    for closed in ("sharing", "questions", ""):
        assert (await client.get(f"/api/admin/companies/{closed}".rstrip("/"))).status_code == 403, closed

    # It is a farm map: they are in Agriculture without being asked, and Telecom Towers is closed to them.
    async def works_in() -> tuple:
        body = (await client.get("/api/user/industry")).json()
        return body["industry"], body["locked"]

    async def new_project() -> str:
        made = await client.post("/api/maps/create", json={"title": "Another"})
        assert made.status_code == 200, made.text
        return (await client.get(f"/api/projects/{made.json()['project_id']}")).json()["industry"]

    async def opens(industries: list[str]):
        await ingabe["sign_in"](OWNER)
        said = await client.put(f"/api/admin/companies/industries/{person}", json={"industries": industries})
        await ingabe["sign_in"](NEW)
        return said

    assert await works_in() == ("agriculture", True)
    refused = await client.put("/api/user/industry", json={"industry": "telecom"})
    assert (refused.status_code, refused.json()["detail"]) == (403, "You work in Agriculture. Ask Ingabe if that needs to change.")
    assert (await client.put(f"/api/admin/companies/industries/{person}", json={"industries": ["telecom"]})).status_code == 403  # not theirs to open
    assert await new_project() == "agriculture"

    # The owner opens the other one: they go on in Agriculture, and may switch. Closed again, it is as before.
    assert (await opens(["telecom", "agriculture"])).json() == {"industries": ["agriculture", "telecom"]}
    assert await works_in() == ("agriculture", False)
    assert (await client.put("/api/user/industry", json={"industry": "telecom"})).status_code == 200
    assert await new_project() == "telecom"
    assert (await opens([])).status_code == 400 and (await opens(["mining"])).status_code == 400
    assert (await opens(["agriculture"])).status_code == 200
    assert await works_in() == ("agriculture", True)
    assert (await client.get("/api/projects/")).json()["other_industries"] == []

    # They ask Sage; the owner allows one question a day: the next is refused before the model is asked.
    reply, calls = await ask(own_map)
    assert reply.status_code == 200 and calls >= 1, reply.text
    await decide(person, 1)
    reply, calls = await ask(own_map)
    assert (reply.status_code, calls) == (429, 0)
    assert reply.json()["detail"] == "You can ask Sage 1 question a day, and you have asked 1 today. You can ask again tomorrow."

    # Sage off: no question, no close look, no document read, no question kept to learn from.
    await decide(person, 0)
    layer = (await client.get(f"/api/maps/{own_map}")).json()["layers"][0]["id"]
    off = {"detail": "Sage is switched off for you. Ask Ingabe to switch it on."}
    reply, calls = await ask(own_map)
    assert (reply.status_code, reply.json(), calls) == (429, off, 0)
    refused = [await client.post(f"/api/layer/{layer}/close-look"),
               await client.post(f"/api/layer/{layer}/photos/{'a' * 64}/close-look"),
               await client.post(f"/api/towers/layer/{layer}/close-look"),
               await client.post(f"/api/towers/layer/{layer}/photos/{'a' * 64}/close-look"),
               await client.post(f"/api/layer/{layer}/records", files={"file": ("soil.csv", b"ph\n5", "text/csv")})]
    assert [(r.status_code, r.json()) for r in refused] == [(403, off)] * 5
    assert (await client.post(f"/api/layer/{layer}/asked", json={"question": "How is it?"})).status_code == 429
    assert (await client.get(f"/api/maps/{own_map}")).status_code == 200  # the map itself stays theirs to use

    # No limit: Sage answers again, at once.
    await decide(person, None)
    reply, calls = await ask(own_map)
    assert reply.status_code == 200 and calls >= 1, reply.text
    assert len(phone) == 1  # signing in again says nothing new

    # And the owner's page tells the whole of it.
    await ingabe["sign_in"](OWNER)
    [row] = [r for r in (await client.get("/api/admin/companies/sharing")).json()["shared"] if r["to"] == NEW]
    assert (row["now"], row["new_person"], row["gave"]) == ("has", True, ["Drone map"])
    [seen] = [p for p in (await client.get("/api/admin/companies/questions")).json()["people"] if p["id"] == person]
    assert (seen["asked_today"], seen["a_day"], seen["company"]) == (2, None, None)
    assert (seen["industries"], seen["decides"]) == (["agriculture"], "owner")

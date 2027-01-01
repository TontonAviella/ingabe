"""WorkOS sign-in routes and session middleware (WorkOS itself is mocked)."""

from __future__ import annotations

import base64
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from src.database.pool import async_conn
from src.dependencies import workos_session
from src.dependencies.session import verify_session_required
from src.routes import auth_routes
from src.services import workos_auth
from src.wsgi import app


@pytest.fixture(autouse=True)
def fresh_cookies(client):
    """The client is shared by the whole session: start and end every test with an empty cookie jar."""
    client.cookies.clear()
    yield
    client.cookies.clear()


@pytest.fixture
def workos_on(monkeypatch):
    for k, v in {"AUTH_PROVIDER": "workos", "WORKOS_API_KEY": "sk_test", "WORKOS_CLIENT_ID": "client_x",
                 "WORKOS_COOKIE_PASSWORD": "x" * 32}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(workos_auth, "login_url", lambda redirect_uri, state, org=None, hint=None:
                        f"https://auth.example/authorize?state={state}&redirect_uri={redirect_uri}")


@pytest.mark.anyio
async def test_login_redirects_to_workos_with_a_state_cookie(client, workos_on):
    r = await client.get("/auth/login", params={"return_to": "/project/abc", "confirmed": "1"}, follow_redirects=False)
    assert r.status_code == 302
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    nonce, _, target = state.partition(".")
    assert base64.urlsafe_b64decode(target).decode() == "/project/abc"
    assert f"wos_state={nonce}" in r.headers["set-cookie"]


@pytest.mark.anyio
async def test_callback_with_a_wrong_state_does_not_sign_in(client, workos_on):
    r = await client.get("/auth/callback", params={"code": "c", "state": "forged.Lw=="}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/?sign_in_error=1"
    assert "wos_session=" not in r.headers.get("set-cookie", "")


@pytest.mark.anyio
async def test_callback_sets_the_session_cookie(client, workos_on, monkeypatch):
    linked = []
    monkeypatch.setattr(workos_auth, "complete_login", lambda code: ("sealed-cookie", {"id": "user_9", "email": "x@y.rw"}, None))

    async def fake_provision(uid, email):
        linked.append((uid, email))
        return "uuid-9"

    monkeypatch.setattr(auth_routes, "provision_workos_user", fake_provision)
    target = base64.urlsafe_b64encode(b"/project/abc").decode()
    client.cookies.set("wos_state", "n1", path="/auth/")
    r = await client.get("/auth/callback", params={"code": "c", "state": f"n1.{target}"}, follow_redirects=False)
    client.cookies.delete("wos_state", path="/auth/")
    assert r.status_code == 302 and r.headers["location"] == "/project/abc"
    assert "wos_session=sealed-cookie" in r.headers["set-cookie"] and "HttpOnly" in r.headers["set-cookie"]
    assert linked == [("user_9", "x@y.rw")]
    assert any("ingabe_signed_in_before=1" in v and "Max-Age" in v for v in r.headers.get_list("set-cookie"))


@pytest.mark.anyio
async def test_a_callback_started_on_workos_page_signs_in_again_from_here(client, workos_on):
    """An invitation email's link signs the person in on WorkOS' page, which sends them back with no state."""
    r = await client.get("/auth/callback", params={"code": "c"}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/auth/login?confirmed=1"
    assert "wos_session=" not in r.headers.get("set-cookie", "")


@pytest.mark.anyio
async def test_a_browser_that_never_signed_in_first_sees_the_invitation_step(client, workos_on):
    """WorkOS' page sends codes only to invited addresses and does not say so: people waited (2026-11-07)."""
    r = await client.get("/auth/login", params={"return_to": "/project/abc", "lang": "fr"}, follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "/sign-in?return_to=%2Fproject%2Fabc&lang=fr"
    assert "wos_state=" not in r.headers.get("set-cookie", "")


@pytest.mark.anyio
async def test_the_step_never_passes_on_an_outside_address(client, workos_on):
    r = await client.get("/auth/login", params={"return_to": "https://evil.example/x", "lang": "xx"},
                         follow_redirects=False)
    assert r.headers["location"] == "/sign-in?return_to=%2F"


@pytest.mark.anyio
@pytest.mark.parametrize("params", [{"organization_id": "org_1"}, {"confirmed": "1"}])
async def test_switching_company_or_a_confirmed_sign_in_goes_straight_to_workos(client, workos_on, params):
    r = await client.get("/auth/login", params=params, follow_redirects=False)
    assert r.headers["location"].startswith("https://auth.example/authorize?")


@pytest.mark.anyio
async def test_a_signed_in_browser_goes_straight_to_workos(client, workos_on, monkeypatch):
    """No cookie yet (signed in before the step existed), but a live session: nothing to explain."""
    live = workos_auth.WorkOSSession(
        user_id="user_9", email="x@y.rw", first_name=None, last_name=None, profile_picture_url=None,
        session_id="sess_9", organization_id=None, role=None)

    async def fake_load(cookie):
        return live

    monkeypatch.setattr(workos_session, "load_session", fake_load)
    client.cookies.set("wos_session", "live")
    r = await client.get("/auth/login", follow_redirects=False)
    client.cookies.delete("wos_session")
    assert r.headers["location"].startswith("https://auth.example/authorize?")


@pytest.mark.anyio
async def test_people_signed_in_before_the_step_existed_get_the_cookie_on_their_next_visit(client, workos_on, monkeypatch):
    """Otherwise everyone signed in at deploy time would see the invitation step once their session ends."""
    async def fake_me(request, session):
        return {"user": {"email": "x@y.rw"}}

    monkeypatch.setattr(auth_routes, "_me", fake_me)
    app.dependency_overrides[verify_session_required] = lambda: object()
    try:
        r = await client.get("/api/auth/me")
    finally:
        app.dependency_overrides.pop(verify_session_required, None)
    assert r.status_code == 200
    assert any("ingabe_signed_in_before=1" in v for v in r.headers.get_list("set-cookie"))


@pytest.mark.anyio
async def test_a_sign_up_while_sign_up_is_open_goes_straight_to_workos(client, workos_on, monkeypatch):
    monkeypatch.setenv("WORKOS_SELF_SIGN_UP", "1")
    r = await client.get("/auth/login", params={"screen_hint": "sign-up"}, follow_redirects=False)
    assert r.headers["location"].startswith("https://auth.example/authorize?")


@pytest.mark.anyio
async def test_a_garbled_confirmed_value_shows_the_step_not_an_error(client, workos_on):
    r = await client.get("/auth/login", params={"confirmed": "yes-please"}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/sign-in?return_to=%2F"


@pytest.mark.anyio
async def test_a_browser_that_signed_in_before_goes_straight_to_workos(client, workos_on):
    client.cookies.set("ingabe_signed_in_before", "1")
    r = await client.get("/auth/login", params={"return_to": "/project/abc"}, follow_redirects=False)
    assert r.headers["location"].startswith("https://auth.example/authorize?")


@pytest.mark.anyio
async def test_an_invited_person_without_an_organization_is_signed_into_the_one_they_were_invited_to(
        client, workos_on, monkeypatch):
    user = {"id": "user_7", "email": "arnold@x.rw", "email_verified": True}
    monkeypatch.setattr(workos_auth, "complete_login", lambda code: ("no-org-cookie", user, None))
    monkeypatch.setattr(workos_auth, "accept_pending_invitations", lambda u: ["org_7"] if u is user else [])
    switched = []

    def switch(sealed, org):
        switched.append((sealed, org))
        return SimpleNamespace(refreshed_cookie="org-7-cookie")

    monkeypatch.setattr(workos_auth, "switch_organization", switch)

    async def fake_provision(uid, email):
        return "uuid-7"

    monkeypatch.setattr(auth_routes, "provision_workos_user", fake_provision)
    client.cookies.set("wos_state", "n2", path="/auth/")
    r = await client.get("/auth/callback", params={"code": "c", "state": "n2.Lw=="}, follow_redirects=False)
    client.cookies.delete("wos_state", path="/auth/")
    assert r.status_code == 302 and r.headers["location"] == "/"
    assert switched == [("no-org-cookie", "org_7")]
    assert "wos_session=org-7-cookie" in r.headers["set-cookie"]


@pytest.mark.anyio
async def test_api_needs_a_session_when_workos_is_on(client, workos_on):
    r = await client.get("/api/auth/me")
    assert r.status_code == 401


@pytest.mark.anyio
async def test_middleware_sends_back_a_refreshed_cookie(client, workos_on, monkeypatch):
    refreshed = workos_auth.WorkOSSession(
        user_id="user_9", email="x@y.rw", first_name=None, last_name=None, profile_picture_url=None,
        session_id="sess_9", organization_id=None, role=None, refreshed_cookie="fresh")

    async def fake_load(cookie):
        return refreshed

    monkeypatch.setattr(workos_session, "load_session", fake_load)
    client.cookies.set("wos_session", "stale")
    r = await client.get("/auth/login", follow_redirects=False)
    client.cookies.delete("wos_session")
    assert any("wos_session=fresh" in v for v in r.headers.get_list("set-cookie"))


@pytest.mark.anyio
async def test_the_app_page_is_revalidated_after_deploys(client):
    r = await client.get("/project/anything")  # served by the SPA fallback
    if r.headers.get("content-type", "").startswith("text/html"):
        assert r.headers["cache-control"] == "no-cache"


@pytest.mark.anyio
async def test_logout_ends_the_workos_session_and_lands_on_the_app(client, workos_on, monkeypatch):
    """No WorkOS logout redirect: it errors until a sign-out URL is set in the WorkOS dashboard."""
    revoked = []
    signed_in = workos_auth.WorkOSSession(
        user_id="user_9", email="x@y.rw", first_name=None, last_name=None, profile_picture_url=None,
        session_id="sess_9", organization_id=None, role=None)

    async def fake_load(cookie):
        return signed_in

    monkeypatch.setattr(workos_session, "load_session", fake_load)
    monkeypatch.setattr(workos_auth, "revoke_session", lambda session_id: revoked.append(session_id))
    client.cookies.set("wos_session", "sealed")
    r = await client.get("/auth/logout", follow_redirects=False)
    async with async_conn("test") as conn:  # whoever still holds a copy of the cookie is refused from now on
        assert await conn.fetchval("DELETE FROM ended_sessions WHERE session_id = 'sess_9' RETURNING why") == "signed out"
    assert r.status_code == 302 and r.headers["location"] == "/?signed_out=1"
    assert revoked == ["sess_9"]
    assert 'wos_session=""' in r.headers["set-cookie"] or "Max-Age=0" in r.headers["set-cookie"]
    assert r.headers["clear-site-data"] == '"cache"'  # the maps' pictures do not stay on a shared computer

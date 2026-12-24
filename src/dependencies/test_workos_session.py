"""The session middleware and the WebSocket handshake against a fake WorkOS (real SDK, real tokens).

The 2026-10-06 sign-outs, each as a test: two map tiles refreshing the same expired cookie
while WorkOS' clock ran ahead (one response deleting the cookie), a check that could not
finish answering 401, and the chat WebSocket spending the single-use refresh token on a
handshake that cannot send the new cookie back.
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
import time
from http.cookies import SimpleCookie
from types import SimpleNamespace

import httpx
import pytest
from fastapi import Depends, FastAPI, Request, Response, WebSocketException

from src.dependencies import session as session_dep, workos_session
from src.dependencies.session import WS_SESSION_REFRESH_NEEDED, verify_session_required, verify_websocket
from src.dependencies.workos_session import WorkOSSessionMiddleware
from src.services import access_removal, workos_auth
from src.services._test_workos_fake import USER, fake_workos_fixture  # noqa: F401 - the fake_workos fixture

KEPT = "kept"


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(WorkOSSessionMiddleware)

    @app.get("/who")
    async def who(request: Request):  # what the middleware decided, without provisioning database rows
        ws_session = request.state.workos_session
        return {"user": ws_session.user_id if ws_session else None}

    @app.get("/private")
    async def private(_session=Depends(verify_session_required)):
        return {}

    @app.get("/api/basemaps/render.png")
    async def public_tile():  # public data: CacheControlMiddleware (src/wsgi.py) lets a CDN keep it
        return Response(b"tile", media_type="image/png", headers={"Cache-Control": "public, max-age=300, s-maxage=3600"})

    return app


async def _get(path: str, cookie: str, times: int = 1) -> list[httpx.Response]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()), base_url="http://localhost:8000") as c:
        return await asyncio.gather(*[c.get(path, cookies={workos_auth.COOKIE_NAME: cookie}) for _ in range(times)])


def _cookie_sent(resp: httpx.Response) -> str | None:
    """The session cookie a response sets: its value, None when it deletes it, KEPT when untouched."""
    for header in resp.headers.get_list("set-cookie"):
        morsel = SimpleCookie(header).get(workos_auth.COOKIE_NAME)
        if morsel is not None:
            return None if morsel["max-age"] == "0" or not morsel.value.strip('"') else morsel.value
    return KEPT


class _Handshake:
    def __init__(self, cookie: str) -> None:
        self.cookies = {workos_auth.COOKIE_NAME: cookie}
        self.query_params: dict[str, str] = {}
        self.accepted = False

    async def accept(self) -> None:
        self.accepted = True


@pytest.fixture
def no_db_context(monkeypatch):
    """verify_websocket without provisioning database rows."""
    async def context(ws_session):
        return SimpleNamespace(user=ws_session.user_id)

    monkeypatch.setattr(session_dep, "workos_context", context)


@pytest.mark.anyio
async def test_tiles_sharing_an_expired_cookie_get_one_refresh_and_the_same_new_cookie(fake_workos):
    fake_workos.clock_ahead = 1.0  # as at 04:04:31: the first tile's refresh used to fail the clock check
    responses = await _get("/who", fake_workos.cookie(), times=3)
    assert [r.json()["user"] for r in responses] == [USER["id"]] * 3
    sent = {_cookie_sent(r) for r in responses}
    assert len(sent) == 1 and None not in sent and KEPT not in sent
    assert fake_workos.refresh_calls == 1


@pytest.mark.anyio
async def test_a_check_that_cannot_finish_answers_503_and_still_sends_the_new_cookie(fake_workos):
    fake_workos.clock_ahead = 600  # a token this server cannot check yet
    old = fake_workos.cookie()
    responses = await _get("/private", old, times=2)
    assert [r.status_code for r in responses] == [503, 503]
    new = {_cookie_sent(r) for r in responses}
    assert len(new) == 1 and new.pop() not in (None, KEPT, old)
    assert fake_workos.refresh_calls == 1


@pytest.mark.anyio
async def test_workos_unreachable_answers_503_and_keeps_the_cookie(fake_workos):
    """A 401 here sent the page to the sign-in screen on a network blip (2026-10-06 14:05)."""
    fake_workos.down = True
    (resp,) = await _get("/private", fake_workos.cookie())
    assert resp.status_code == 503 and _cookie_sent(resp) == KEPT


@pytest.mark.anyio
async def test_a_spent_cookie_is_signed_out_and_deleted(fake_workos):
    cookie = fake_workos.cookie()
    assert workos_auth.load(cookie) is not None  # spends its refresh token outside the middleware
    (resp,) = await _get("/private", cookie)
    assert resp.status_code == 401 and _cookie_sent(resp) is None


@pytest.mark.anyio
async def test_the_websocket_handshake_never_spends_the_refresh_token(fake_workos, no_db_context):
    """The handshake used to refresh: the browser kept the old cookie, and its next request
    carried a spent refresh token and was signed out."""
    cookie = fake_workos.cookie()
    handshake = _Handshake(cookie)
    with pytest.raises(WebSocketException) as closed:
        await verify_websocket(handshake)
    assert closed.value.code == WS_SESSION_REFRESH_NEEDED and handshake.accepted  # the page sees the code
    assert fake_workos.refresh_calls == 0
    (resp,) = await _get("/who", cookie)  # the request the page makes before reconnecting
    assert resp.json()["user"] == USER["id"] and _cookie_sent(resp) not in (None, KEPT)
    assert fake_workos.refresh_calls == 1


@pytest.mark.anyio
async def test_the_websocket_uses_a_refresh_a_page_request_just_made(fake_workos, no_db_context):
    cookie = fake_workos.cookie()
    await _get("/who", cookie)
    handshake = _Handshake(cookie)  # the browser has not applied the new cookie yet
    assert (await verify_websocket(handshake)).user == USER["id"]
    assert fake_workos.refresh_calls == 1 and not handshake.accepted  # the route accepts, not the check
    assert (await verify_websocket(_Handshake(fake_workos.cookie(expired=False)))).user == USER["id"]


@pytest.mark.anyio
async def test_the_squares_of_a_map_share_one_check_and_a_cut_off_applies_at_once(fake_workos, monkeypatch):
    """Seen live on 24 December 2026: a square that took 0.2 s to draw stood 1.5 s in a line of sign-in checks."""
    checks, load = [], workos_auth.load
    monkeypatch.setattr(workos_session, "_shared", {})
    monkeypatch.setattr(workos_auth, "load", lambda *asked: checks.append(1) or load(*asked))
    cookie = fake_workos.cookie(expired=False)
    responses = await _get("/who", cookie, times=40)
    assert [r.json()["user"] for r in responses] == [USER["id"]] * 40 and len(checks) == 1
    assert {_cookie_sent(r) for r in responses} == {KEPT} and fake_workos.refresh_calls == 0
    ((until, _),) = workos_session._shared.values()
    assert until - time.monotonic() <= workos_session._CHECKED_SECONDS <= access_removal.REFRESH_SECONDS
    monkeypatch.setattr(workos_session, "_shared", {key: (0.0, outcome) for key, (_, outcome) in workos_session._shared.items()})  # later
    await _get("/who", cookie)
    assert len(checks) == 2
    monkeypatch.setattr(access_removal, "_blocked", {USER["id"]})
    monkeypatch.setattr(access_removal, "_read_at", time.monotonic())
    (resp,) = await _get("/private", cookie)
    assert resp.status_code == 401 and _cookie_sent(resp) is None and len(checks) == 2


@pytest.mark.anyio
async def test_somebody_elses_request_does_not_let_a_cookie_be_refreshed_twice(fake_workos, monkeypatch):
    """The refresh token is good for one use: whoever refreshes second is signed out."""
    begun, go, load = threading.Event(), threading.Event(), workos_auth.load

    def slow(*asked):
        begun.set()
        go.wait(10)
        return load(*asked)

    cookie = fake_workos.cookie()
    key = hashlib.sha256(cookie.encode()).hexdigest()
    monkeypatch.setattr(workos_auth, "load", slow)
    monkeypatch.setattr(workos_session, "_shared", {key: (0.0, None)})  # it was good a while ago, and has run out
    monkeypatch.setattr(workos_session, "_locks", {key: asyncio.Lock()})
    first = asyncio.create_task(_get("/who", cookie))
    await asyncio.to_thread(begun.wait, 10)
    workos_session._share("somebody else's", None)
    second = asyncio.create_task(_get("/who", cookie))
    await asyncio.sleep(0.1)
    go.set()
    (one,), (other,) = await first, await second
    assert one.json()["user"] == other.json()["user"] == USER["id"] and fake_workos.refresh_calls == 1
    assert _cookie_sent(one) == _cookie_sent(other) not in (None, KEPT)


@pytest.mark.anyio
async def test_long_work_on_the_shared_threads_does_not_hold_up_a_sign_in(fake_workos):
    go = threading.Event()
    busy = [asyncio.create_task(asyncio.to_thread(go.wait, 20)) for _ in range(64)]
    try:
        (resp,) = await asyncio.wait_for(_get("/who", fake_workos.cookie(expired=False)), 5)
        assert resp.json()["user"] == USER["id"]
    finally:
        go.set()
        await asyncio.gather(*busy)


# The renewed (or deleted) session cookie rides on whatever request renews it, a public basemap tile too: a CDN such as
# Cloudflare keeping that reply would hand one person's sign-in to the next request for the same address.
@pytest.mark.anyio
async def test_a_reply_that_renews_the_sign_in_is_kept_by_no_cache(fake_workos):
    (resp,) = await _get("/api/basemaps/render.png", fake_workos.cookie())
    assert _cookie_sent(resp) not in (None, KEPT)
    assert resp.headers.get_list("cache-control") == ["private, no-store"]


@pytest.mark.anyio
async def test_a_reply_that_signs_out_is_kept_by_no_cache(fake_workos):
    cookie = fake_workos.cookie()
    assert workos_auth.load(cookie) is not None  # spends its refresh token outside the middleware
    (resp,) = await _get("/api/basemaps/render.png", cookie)
    assert _cookie_sent(resp) is None
    assert resp.headers.get_list("cache-control") == ["private, no-store"]


@pytest.mark.anyio
async def test_a_reply_that_leaves_the_sign_in_alone_keeps_its_cache_control(fake_workos):
    (resp,) = await _get("/api/basemaps/render.png", fake_workos.cookie(expired=False))
    assert _cookie_sent(resp) == KEPT
    assert resp.headers.get_list("cache-control") == ["public, max-age=300, s-maxage=3600"]

# Copyright (C) 2025 Ingabe Ltd.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
"""HTTP side of the WorkOS session: verify the cookie once per request, refresh it.

``WorkOSSessionMiddleware`` unseals and verifies the session cookie (see
src.services.workos_auth) and puts the result on ``request.state.workos_session``
for ``verify_session``. When the access token had expired it refreshes the
session and sends the re-sealed cookie back with the response. When the check
could not finish (WorkOS unreachable) it sets ``workos_session_unavailable``:
the request is refused with 503, not 401, and the cookie is kept.

Only HTTP responses refresh, because only they can carry the new cookie back
(the WebSocket handshake asks the page to make a request first, see
src.dependencies.session.verify_websocket).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional, Union

from starlette.requests import HTTPConnection
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.services import access_removal, workos_auth

logger = logging.getLogger(__name__)

_SHARE_SECONDS = 60  # what a refresh decided
# The answer that carries the new cookie can be lost on a weak signal: the browser then asks again with the old one, whose refresh
# token is spent, and after a minute the person was signed out. So what a refresh decided holds until the new cookie is seen in use,
# this long at most and never longer than WorkOS' own pass in it lasts (who was taken out of a company there is out as soon as
# before); from then on the old one is good for a minute, as before (proved with TLA+, 2027-01-01).
_UNSEEN_SECONDS = 600
_CHECKED_SECONDS = 10  # that a cookie was good and needed nothing: as long as a removal may take to be seen (access_removal)
# Threads of its own: a check is half a millisecond, but on the threads everybody shares it waited behind their long work.
_THREADS = ThreadPoolExecutor(max_workers=8, thread_name_prefix="sign-in")
_Outcome = Union[Optional[workos_auth.WorkOSSession], workos_auth.SessionCheckUnavailable]
_shared: dict[str, tuple[float, _Outcome]] = {}
_locks: dict[str, asyncio.Lock] = {}
_replaces: dict[str, str] = {}  # a new cookie -> the old one it came from, for as long as the old one's outcome is kept
_KEEP = object()  # leave the browser's cookie as it is
_COOKIE_IS = f"{workos_auth.COOKIE_NAME}=".encode()


def is_secure(conn: HTTPConnection) -> bool:
    return conn.url.scheme == "https" or conn.headers.get("x-forwarded-proto", "") == "https"


def set_session_cookie(response: Response, value: Optional[str], secure: bool) -> None:
    """Write (or, with None, clear) the session cookie on a response."""
    if value is None:
        response.delete_cookie(workos_auth.COOKIE_NAME, path="/")
    else:
        response.set_cookie(
            workos_auth.COOKIE_NAME, value, max_age=workos_auth.COOKIE_MAX_AGE,
            httponly=True, samesite="lax", secure=secure, path="/",
        )


def _key(cookie: str) -> str:
    return hashlib.sha256(cookie.encode()).hexdigest()


def _shared_outcome(key: str) -> tuple[bool, Optional[workos_auth.WorkOSSession]]:
    """(True, outcome) while a refresh outcome for this cookie is shared, else (False, None)."""
    hit = _shared.get(key)
    if hit is None or hit[0] <= time.monotonic():
        # Let go of here, where the next check begins: _share clears what ran out together with its lock, and without the lock
        # another request with this cookie would refresh it a second time while the first is still at it.
        _shared.pop(key, None)
        return False, None
    outcome = hit[1]
    if isinstance(outcome, workos_auth.SessionCheckUnavailable):
        raise workos_auth.SessionCheckUnavailable(str(outcome), outcome.refreshed_cookie)
    return True, outcome


def _share(key: str, outcome: _Outcome, seconds: float = _SHARE_SECONDS) -> None:
    now = time.monotonic()
    for k in [k for k, (exp, _) in _shared.items() if exp <= now]:
        _shared.pop(k, None)
        _locks.pop(k, None)
    _shared[key] = (now + seconds, outcome)


def _share_refreshed(key: str, outcome: _Outcome, new_cookie: str) -> None:
    lasts = outcome.valid_for if isinstance(outcome, workos_auth.WorkOSSession) else _UNSEEN_SECONDS
    _share(key, outcome, max(_SHARE_SECONDS, min(_UNSEEN_SECONDS, lasts)))
    for new in [new for new, old in _replaces.items() if old not in _shared]:
        _replaces.pop(new)
    _replaces[_key(new_cookie)] = key


def _seen(key: str) -> None:
    """The browser has the cookie: the one it replaced is needed only by requests that were already on their way."""
    old = _replaces.get(key)
    if old is not None and old in _shared:
        until, outcome = _shared[old]
        _shared[old] = (min(until, time.monotonic() + _SHARE_SECONDS), outcome)  # min: each later use makes it no longer


def forget(cookie: str) -> None:
    """The person signed out: what was decided for this cookie, and for the one it replaced, holds no longer. WorkOS has ended the
    session, so whoever still shows either of them is refused."""
    key = _key(cookie)
    for ended in (key, _replaces.pop(key, None)):
        if ended is not None:
            _shared.pop(ended, None)
            _locks.pop(ended, None)


async def load_session(cookie: str, refresh: bool = True) -> Optional[workos_auth.WorkOSSession]:
    """The signed-in session in a cookie, or None, as `_check_cookie` decides; also None for a session that
    src.services.access_removal ended or a person it blocked, so a cut-off applies on the next request (the cookie
    is then cleared like any sign-out)."""
    session = await _check_cookie(cookie, refresh)
    if session is not None and await access_removal.is_cut_off(session.user_id, session.session_id):
        logger.info("WorkOS session %s of %s refused: access removed", session.session_id, session.user_id)
        return None
    return session


async def _check_cookie(cookie: str, refresh: bool = True) -> Optional[workos_auth.WorkOSSession]:
    """Verify a session cookie; what one refresh decided holds for every request carrying it.

    Refresh tokens are single-use. Requests that arrive together with the same expired
    cookie must not each refresh it, and a second refresh with the old cookie must not
    overrule the first (one response setting the new cookie while another deletes it).
    So every request with that cookie gets the first outcome: the new session or
    "refreshed but not checkable yet" (with the new cookie) until a minute after the
    new cookie was first used, a sign-out for a minute.
    With ``refresh=False`` a shared outcome is still used, but an expired token raises
    workos_auth.RefreshNeeded instead of being refreshed.

    A cookie that was good is not looked at again for some seconds. The squares of a map come by the dozen, and each stood
    in line for a check of its own: one waited 1.5 s for 0.2 s of drawing (2026-12-24). Whether the person was cut off
    meanwhile is asked on every request all the same (load_session).
    """
    key = _key(cookie)
    _seen(key)
    found, shared = _shared_outcome(key)
    if found:
        return shared
    if not refresh:
        return await asyncio.get_running_loop().run_in_executor(_THREADS, workos_auth.load, cookie, False)
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        found, shared = _shared_outcome(key)
        if found:
            return shared
        try:
            result = await asyncio.get_running_loop().run_in_executor(_THREADS, workos_auth.load, cookie)
        except workos_auth.SessionCheckUnavailable as e:
            if e.refreshed_cookie:
                _share_refreshed(key, e, e.refreshed_cookie)
            raise
        if result is not None and result.refreshed_cookie:
            _share_refreshed(key, result, result.refreshed_cookie)
        else:
            _share(key, result, _SHARE_SECONDS if result is None else _CHECKED_SECONDS)
    return result


class WorkOSSessionMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not workos_auth.enabled():
            await self.app(scope, receive, send)
            return
        conn = HTTPConnection(scope)
        cookie = conn.cookies.get(workos_auth.COOKIE_NAME)
        ws_session = None
        unavailable = False
        new_cookie: object = _KEEP
        if cookie:
            try:
                ws_session = await load_session(cookie)
            except Exception as e:  # noqa: BLE001 - WorkOS unreachable or the new token not checkable: refuse, never sign out
                logger.warning("WorkOS session check failed: %s", e)
                unavailable = True
                if isinstance(e, workos_auth.SessionCheckUnavailable) and e.refreshed_cookie:
                    new_cookie = e.refreshed_cookie  # the old cookie's refresh token is spent
            else:
                if ws_session is None:
                    new_cookie = None
                elif ws_session.refreshed_cookie:
                    new_cookie = ws_session.refreshed_cookie
        state = scope.setdefault("state", {})
        state["workos_session"] = ws_session
        state["workos_session_unavailable"] = unavailable

        if new_cookie is _KEEP:
            await self.app(scope, receive, send)
            return
        cookie_update = Response()
        set_session_cookie(cookie_update, new_cookie if isinstance(new_cookie, str) else None, is_secure(conn))
        extra = [(k, v) for k, v in cookie_update.raw_headers if k == b"set-cookie"]

        async def send_with_cookie(message: Message) -> None:
            if message["type"] == "http.response.start":
                # A reply carrying someone's session cookie is theirs alone, whatever the route said (a basemap tile
                # is public): a CDN keeping it would hand the cookie to the next request for the same address.
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"cache-control"]
                # Signing in and signing out set the cookie themselves, and theirs is the last word: a sign-out that came with
                # an expired token was given the renewed cookie right after its own was taken away (found 2027-01-01).
                decided = any(k.lower() == b"set-cookie" and v.startswith(_COOKIE_IS) for k, v in headers)
                message["headers"] = headers + [(b"cache-control", b"private, no-store")] + ([] if decided else extra)
            await send(message)

        await self.app(scope, receive, send_with_cookie)

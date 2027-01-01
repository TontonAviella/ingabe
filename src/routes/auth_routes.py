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
"""Sign-in with WorkOS: /auth/login, /auth/callback, /auth/logout and /api/auth/*.

The pages redirect (to the WorkOS-hosted sign-in page and back); the API
tells the app who is signed in, which organizations they belong to, and
switches between them. All WorkOS calls go through src.services.workos_auth.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import secrets
import time
from typing import Any, Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

from src.database.pool import async_conn, get_async_db_connection
from src.dependencies.session import UserContext, provision_workos_user, verify_session_required, workos_context
from src.dependencies.workos_session import forget, is_secure, set_session_cookie
from src.services import access_removal, project_people, workos_auth

logger = logging.getLogger(__name__)

pages = APIRouter()
api = APIRouter()

_STATE_COOKIE = "wos_state"
# Set after a sign-in finishes: this browser has signed in before, so its next sign-in skips Ingabe's own step.
_SIGNED_IN_BEFORE_COOKIE = "ingabe_signed_in_before"
_SIGNED_IN_BEFORE_SECONDS = 400 * 24 * 3600
_orgs_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _require_enabled() -> None:
    if not workos_auth.enabled():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="WorkOS sign-in is not enabled")


def _mark_signed_in_before(response: Response, request: Request) -> None:
    """This browser has signed in: its next sign-in skips Ingabe's invitation step (auth_login)."""
    response.set_cookie(_SIGNED_IN_BEFORE_COOKIE, "1", max_age=_SIGNED_IN_BEFORE_SECONDS, httponly=True,
                        samesite="lax", secure=is_secure(request), path="/")


def _redirect_uri(request: Request) -> str:
    return os.environ.get("WORKOS_REDIRECT_URI") or str(request.url_for("auth_callback"))


@pages.get("/auth/login")
async def auth_login(request: Request, return_to: str = "/", organization_id: Optional[str] = None,
                     screen_hint: Optional[str] = None, confirmed: Optional[str] = None, lang: Optional[str] = None):
    """Send the user to the WorkOS-hosted sign-in page (a sign-up, while Ingabe is invite-only, to Request access).

    A browser that has never signed in first sees Ingabe's own step (/sign-in): WorkOS' page asks only for an email
    and sends a code only to invited addresses, so people who were not invited waited for a code that never came
    (2026-11-07). The step says so and offers Request access; its Sign in button comes back with confirmed=1.
    It says nothing about any particular address, so it cannot tell who is on Ingabe.
    """
    _require_enabled()
    if screen_hint == "sign-up" and not workos_auth.sign_up_open():
        # WorkOS would refuse the sign-up and still ask for a code it never sends (2026-11-01).
        return RedirectResponse("/request-access", status_code=status.HTTP_302_FOUND)
    first_time_here = not request.cookies.get(_SIGNED_IN_BEFORE_COOKIE) and getattr(
        request.state, "workos_session", None) is None
    # confirmed is text, not a bool: a mangled value shows the step instead of a JSON 422 on a page.
    if first_time_here and confirmed != "1" and screen_hint != "sign-up" and organization_id is None:
        query = {"return_to": workos_auth.safe_return_to(return_to)}
        if lang in ("en", "fr"):
            query["lang"] = lang
        return RedirectResponse(f"/sign-in?{urlencode(query)}", status_code=status.HTTP_302_FOUND)
    nonce = secrets.token_urlsafe(16)
    target = base64.urlsafe_b64encode(workos_auth.safe_return_to(return_to).encode()).decode()
    url = await asyncio.to_thread(
        workos_auth.login_url, _redirect_uri(request), f"{nonce}.{target}", organization_id,
        screen_hint if screen_hint in ("sign-in", "sign-up") else None,
    )
    response = RedirectResponse(url, status_code=status.HTTP_302_FOUND)
    response.set_cookie(_STATE_COOKIE, nonce, max_age=600, httponly=True, samesite="lax",
                        secure=is_secure(request), path="/auth/")
    return response


@pages.get("/auth/callback", name="auth_callback")
async def auth_callback(request: Request, code: Optional[str] = None, state: Optional[str] = None,
                        error: Optional[str] = None):
    """WorkOS sends the user back here; exchange the code and set the session cookie."""
    _require_enabled()
    if code and not state and not error:
        # Started on WorkOS' page (an invitation email's link): sign in again from here, which WorkOS' own session
        # makes immediate, so the callback carries this app's state. The invitation is accepted below.
        logger.info("WorkOS callback without state (started on WorkOS' page): signing in again")
        return RedirectResponse("/auth/login?confirmed=1", status_code=status.HTTP_302_FOUND)
    nonce, _, target = (state or "").partition(".")
    if error or not code or not nonce or nonce != request.cookies.get(_STATE_COOKIE):
        logger.warning("WorkOS callback rejected: error=%s code=%s state_ok=%s", error, bool(code),
                       bool(nonce) and nonce == request.cookies.get(_STATE_COOKIE))
        return RedirectResponse("/?sign_in_error=1", status_code=status.HTTP_302_FOUND)
    try:
        return_to = workos_auth.safe_return_to(base64.urlsafe_b64decode(target.encode()).decode())
    except Exception:  # noqa: BLE001 - a garbled state just lands on the home page
        return_to = "/"
    try:
        sealed, user, org = await asyncio.to_thread(workos_auth.complete_login, code)
    except Exception as e:  # noqa: BLE001 - shown to the user as a failed sign-in, logged here
        logger.warning("WorkOS code exchange failed: %s", e)
        return RedirectResponse("/?sign_in_error=1", status_code=status.HTTP_302_FOUND)
    internal_id = await provision_workos_user(user["id"], user.get("email"))  # links an existing account by email
    await project_people.claim_waiting(internal_id, user.get("email"), bool(user.get("email_verified")))
    try:
        joined = await asyncio.to_thread(workos_auth.accept_pending_invitations, user)
    except Exception:  # noqa: BLE001 - signing in still works; the invitation stays pending, logged here
        logger.warning("Accepting the invitations of %s failed", user["id"], exc_info=True)
        joined = []
    if joined:
        _orgs_cache.pop(user["id"], None)
    if joined and not org:
        try:
            switched = await asyncio.to_thread(workos_auth.switch_organization, sealed, joined[0])
        except workos_auth.SessionCheckUnavailable as e:  # the person can still choose it once signed in
            logger.warning("Opening the organization just joined failed: %s", e)
            switched = None
            sealed = e.refreshed_cookie or sealed
        if switched is not None and switched.refreshed_cookie:
            sealed = switched.refreshed_cookie
    response = RedirectResponse(return_to, status_code=status.HTTP_302_FOUND)
    set_session_cookie(response, sealed, is_secure(request))
    _mark_signed_in_before(response, request)
    response.delete_cookie(_STATE_COOKIE, path="/auth/")
    return response


@pages.get("/auth/logout")
async def auth_logout(request: Request):
    """End the WorkOS session and clear the cookie."""
    if workos_auth.enabled():
        # Read from the cookie itself, so that it also ends while WorkOS cannot be asked whether the sign-in is still good.
        cookie, ws_session = request.cookies.get(workos_auth.COOKIE_NAME, ""), getattr(request.state, "workos_session", None)
        whose = (ws_session.user_id, ws_session.session_id) if ws_session else workos_auth.session_in(cookie)
        if whose:
            await access_removal.sign_out(*whose)
        forget(cookie)
    response = RedirectResponse("/?signed_out=1", status_code=status.HTTP_302_FOUND)
    set_session_cookie(response, None, is_secure(request))
    # The browser keeps pictures of maps and photos for days (layer_router.py): on a shared computer they go with the person.
    response.headers["Clear-Site-Data"] = '"cache"'
    return response


async def _organizations(workos_user_id: str) -> list[dict[str, Any]]:
    hit = _orgs_cache.get(workos_user_id)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    orgs = await asyncio.to_thread(workos_auth.user_organizations, workos_user_id)
    _orgs_cache[workos_user_id] = (time.monotonic() + 60, orgs)
    return orgs


async def _me(request: Request, session: UserContext) -> dict[str, Any]:
    ws_session = getattr(request.state, "workos_session", None)
    org = None
    if session.get_org_id():
        async with get_async_db_connection() as conn:  # no user: this tells who somebody is
            name = await conn.fetchval("SELECT name FROM organizations WHERE id::text = $1", session.get_org_id())
        org = {"id": ws_session.organization_id if ws_session else None, "name": name, "role": session.get_org_role()}
    return {
        "provider": "workos",
        "user": {
            "email": session.get_email(),
            "first_name": ws_session.first_name if ws_session else None,
            "last_name": ws_session.last_name if ws_session else None,
            "picture": ws_session.profile_picture_url if ws_session else None,
        },
        "organization": org,
        "organizations": await _organizations(ws_session.user_id) if ws_session else [],
        "is_staff": workos_auth.is_platform_staff(ws_session.email if ws_session else None),
        "is_owner": workos_auth.is_platform_owner(ws_session.email if ws_session else None),
    }


@api.get("/me")
async def auth_me(request: Request, response: Response, session: UserContext = Depends(verify_session_required)):
    """Who is signed in, the active organization, and the organizations they can switch to.

    Also marks the browser as one that has signed in, for people who signed in before that mark existed: without it
    they would see the invitation step (auth_login) once their session ends.
    """
    _require_enabled()
    if not request.cookies.get(_SIGNED_IN_BEFORE_COOKIE):
        _mark_signed_in_before(response, request)
    return await _me(request, session)


class OrganizationSwitch(BaseModel):
    organization_id: Optional[str] = None  # None: no organization (personal)


@api.post("/organization")
async def auth_switch_organization(body: OrganizationSwitch, request: Request,
                                   session: UserContext = Depends(verify_session_required)):
    """Make another of the user's organizations the active one."""
    _require_enabled()
    cookie = request.cookies.get(workos_auth.COOKIE_NAME)
    if not cookie:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Sign in required")
    # renewed on the way in: the browser's own cookie is spent, and switching with it answered "Not a member" (2027-01-01)
    cookie = getattr(getattr(request.state, "workos_session", None), "refreshed_cookie", None) or cookie
    try:
        switched = await asyncio.to_thread(workos_auth.switch_organization, cookie, body.organization_id)
    except workos_auth.SessionCheckUnavailable as e:
        logger.warning("Organization switch could not finish: %s", e)
        response = JSONResponse({"detail": "Could not switch organization just now; try again"},
                                status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
        if e.refreshed_cookie:  # the old cookie's refresh token is spent
            set_session_cookie(response, e.refreshed_cookie, is_secure(request))
        return response
    if switched is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not a member of that organization")
    request.state.workos_session = switched
    new_session = await workos_context(switched)
    response = JSONResponse(await _me(request, new_session))
    set_session_cookie(response, switched.refreshed_cookie, is_secure(request))
    return response


# ── Organization members ───────────────────────────────────────────────────

_ADMIN_ROLES = {"admin", "owner"}


def _active_org(request: Request) -> tuple[Any, str]:
    """The WorkOS session and its active organization id, or 400 without one."""
    _require_enabled()
    ws_session = getattr(request.state, "workos_session", None)
    if ws_session is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Sign in required")
    if not ws_session.organization_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Choose an organization first")
    return ws_session, ws_session.organization_id


def _require_admin(ws_session: Any) -> None:
    if (ws_session.role or "") not in _ADMIN_ROLES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only organization admins can do that")


@api.get("/organization/members")
async def organization_members(request: Request, session: UserContext = Depends(verify_session_required)):
    """Members and pending invitations of the active organization."""
    ws_session, org = _active_org(request)
    members, invitations = await asyncio.gather(
        asyncio.to_thread(workos_auth.organization_members, org),
        asyncio.to_thread(workos_auth.open_invitations, org),
    )
    return {
        "organization_id": org,
        "can_manage": (ws_session.role or "") in _ADMIN_ROLES,
        "me": ws_session.user_id,
        "roles": list(workos_auth.ASSIGNABLE_ROLES),
        "members": members,
        "invitations": invitations if (ws_session.role or "") in _ADMIN_ROLES else [],
    }


class Invite(BaseModel):
    email: str
    role: str = "member"


@api.post("/organization/invitations")
async def organization_invite(body: Invite, request: Request, session: UserContext = Depends(verify_session_required)):
    """Invite someone by email; WorkOS sends the invitation."""
    ws_session, org = _active_org(request)
    _require_admin(ws_session)
    if "@" not in body.email:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Enter an email address")
    try:
        return await asyncio.to_thread(workos_auth.invite, org, body.email.strip(), body.role, ws_session.user_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@api.post("/organization/invitations/{invitation_id}/resend")
async def organization_resend(invitation_id: str, request: Request, session: UserContext = Depends(verify_session_required)):
    """Send an invitation of the active organization again (also one that expired)."""
    ws_session, org = _active_org(request)
    _require_admin(ws_session)
    if not any(i["id"] == invitation_id for i in await asyncio.to_thread(workos_auth.open_invitations, org)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such invitation in this organization")
    try:
        return await asyncio.to_thread(workos_auth.resend_invitation, invitation_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@api.delete("/organization/invitations/{invitation_id}")
async def organization_revoke(invitation_id: str, request: Request, session: UserContext = Depends(verify_session_required)):
    ws_session, org = _active_org(request)
    _require_admin(ws_session)
    try:
        await asyncio.to_thread(workos_auth.revoke_invitation, invitation_id, org)
    except PermissionError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    return {"revoked": invitation_id}


class RoleChange(BaseModel):
    role: str


@api.patch("/organization/members/{membership_id}")
async def organization_set_role(membership_id: str, body: RoleChange, request: Request,
                                session: UserContext = Depends(verify_session_required)):
    ws_session, org = _active_org(request)
    _require_admin(ws_session)
    try:
        member = await asyncio.to_thread(workos_auth.set_member_role, membership_id, org, body.role)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except PermissionError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    _orgs_cache.pop(member["user_id"], None)
    return member


@api.delete("/organization/members/{membership_id}")
async def organization_remove(membership_id: str, request: Request, session: UserContext = Depends(verify_session_required)):
    """Take a member out of the active organization; their open sessions end at once (src/services/access_removal.py)."""
    ws_session, org = _active_org(request)
    _require_admin(ws_session)
    try:
        async with async_conn("organization.remove_member") as conn:  # no user: the company's people, checked above
            removed = await access_removal.remove_from_company(conn, org, membership_id, ws_session.user_id,
                                                               ws_session.email)
    except LookupError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not a member of this organization")
    except access_removal.NotAllowed as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except access_removal.SessionsNotEnded as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e))
    _orgs_cache.pop(removed["user_id"], None)
    return removed

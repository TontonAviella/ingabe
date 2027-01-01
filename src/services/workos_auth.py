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
"""WorkOS AuthKit sign-in, the server-side way.

The browser never holds a WorkOS token. /auth/login sends the user to the
WorkOS-hosted sign-in page; /auth/callback exchanges the code here and stores
the access and refresh tokens in one sealed (encrypted) HTTP-only cookie.
Every request unseals it, verifies the access token against WorkOS' JWKS and,
when the 5-minute access token has expired, refreshes it and re-seals the
cookie. The browser-only SDK would need a paid custom auth domain (or keep the
refresh token in localStorage); this way costs nothing.

Everything WorkOS-specific lives here; ``src.dependencies.session`` turns the
result into a UserContext (user and partner ids) and provisions the rows.

Env: AUTH_PROVIDER=workos, WORKOS_API_KEY, WORKOS_CLIENT_ID,
WORKOS_COOKIE_PASSWORD (any secret of 32+ characters; encrypts the cookie).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import os
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Iterable, Optional
from urllib.parse import unquote, urlparse

import jwt
from cryptography.fernet import InvalidToken

logger = logging.getLogger(__name__)

COOKIE_NAME = "wos_session"
COOKIE_MAX_AGE = 30 * 24 * 3600  # the refresh token, not the cookie, bounds the session
# Clocks drift: on 2026-10-06 WorkOS ran 0.5-0.9 s ahead of this server, and with no
# leeway PyJWT rejects a token whose issue time (iat) is a fraction of a second ahead.
JWT_LEEWAY_SECONDS = 60


class SessionCheckUnavailable(Exception):
    """The session could not be checked just now: deny the request, but do not sign the user out.

    ``refreshed_cookie`` is set when WorkOS had already refreshed the session. It must still
    reach the browser, because the old cookie's refresh token is spent.
    """

    def __init__(self, message: str, refreshed_cookie: Optional[str] = None) -> None:
        super().__init__(message)
        self.refreshed_cookie = refreshed_cookie


class RefreshNeeded(Exception):
    """The access token has expired and this caller may not refresh it (see load())."""


def selected() -> bool:
    """True when AUTH_PROVIDER names WorkOS, whether or not its keys are set."""
    return os.environ.get("AUTH_PROVIDER", "").strip().lower() == "workos"


def enabled() -> bool:
    """True when WorkOS is the configured sign-in provider and its keys are set."""
    return selected() and all(
        os.environ.get(k) for k in ("WORKOS_API_KEY", "WORKOS_CLIENT_ID", "WORKOS_COOKIE_PASSWORD")
    )


@lru_cache(maxsize=1)
def _client():
    from workos import WorkOSClient  # lazy: only loaded when WorkOS is the provider

    return WorkOSClient(api_key=os.environ["WORKOS_API_KEY"], client_id=os.environ["WORKOS_CLIENT_ID"],
                        jwt_leeway=JWT_LEEWAY_SECONDS)


def warm_up() -> None:
    """Load the SDK and check the cookie secret at startup, not on someone's first sign-in.

    Importing the WorkOS SDK takes ~7 s in the local (emulated) image; done lazily,
    the first visitor waited that long on /auth/login.
    """
    if not enabled():
        return
    _client()
    _cookie_password()


def _cookie_password() -> str:
    """The cookie key in the form the SDK needs: a Fernet key (32 bytes, url-safe base64).

    WorkOS documents the cookie password as "32+ characters", but the Python SDK
    passes it straight to Fernet, which only takes that exact encoding. A key
    already in that form is used as is (existing cookies stay valid); any other
    secret of 32+ characters is turned into one with SHA-256.
    """
    return cookie_key(os.environ["WORKOS_COOKIE_PASSWORD"])


def cookie_key(secret: str) -> str:
    secret = secret.strip()
    try:
        if len(base64.urlsafe_b64decode(secret.encode())) == 32 and len(secret) == 44:
            return secret
    except (binascii.Error, ValueError):
        pass
    if len(secret) < 32:
        raise RuntimeError("WORKOS_COOKIE_PASSWORD must be at least 32 characters")
    return base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()).decode()


def _value(x: Any) -> Any:
    """An enum's value, or the thing itself."""
    return getattr(x, "value", x)


def _remove_dot_segments(path: str) -> str:
    """The path a browser asks for (RFC 3986 5.2.4): "." and ".." resolved, empty segments kept, so "/.//x" is "//x"."""
    out: list[str] = []
    for segment in path.split("/"):
        if segment == ".":
            continue
        if segment == "..":
            if len(out) > 1:
                out.pop()
            continue
        out.append(segment)
    return "/".join(out)


def safe_return_to(value: Optional[str]) -> str:
    """Only same-site paths: an absolute or protocol-relative URL becomes "/".

    A backslash or control character also becomes "/": browsers read "/\\evil.example" as "//evil.example"
    and drop tabs and newlines, so either would leave the site (2026-11-07). So do /sign-in and /auth/*, however
    spelled ("/./auth/logout", "/%61uth/logout"), the same rule as the sign-in page's sameSitePath.
    """
    if not value or not value.startswith("/") or value.startswith("//"):
        return "/"
    if "\\" in value or any(ord(c) < 0x20 or ord(c) == 0x7F for c in value):
        return "/"
    parsed = urlparse(value)
    if parsed.scheme or parsed.netloc:
        return "/"
    # Back to sign-in or sign-out would loop or sign the person out; compare the path the browser will ask for.
    path = _remove_dot_segments(unquote(parsed.path))
    if path.startswith("//") or path in ("/sign-in", "/auth") or path.startswith(("/sign-in/", "/auth/")):
        return "/"
    return value


@dataclass
class WorkOSSession:
    """What a valid session cookie says about the signed-in user."""

    user_id: str  # WorkOS user id (user_...)
    email: Optional[str]
    first_name: Optional[str]
    last_name: Optional[str]
    profile_picture_url: Optional[str]
    session_id: str
    organization_id: Optional[str]  # WorkOS org id (org_...)
    role: Optional[str]
    permissions: list[str] = field(default_factory=list)
    refreshed_cookie: Optional[str] = None  # set when the cookie had to be refreshed
    email_verified: bool = False  # WorkOS checked that the address is theirs
    valid_for: float = 0.0  # of a refreshed one: seconds its access token was good for when it came


def _from_response(resp: Any, refreshed_cookie: Optional[str] = None) -> WorkOSSession:
    user = resp.user if isinstance(resp.user, dict) else (resp.user.__dict__ if resp.user else {})
    return WorkOSSession(
        user_id=user.get("id", ""),
        email=user.get("email"),
        first_name=user.get("first_name"),
        last_name=user.get("last_name"),
        profile_picture_url=user.get("profile_picture_url"),
        session_id=resp.session_id,
        organization_id=resp.organization_id,
        role=resp.role,
        permissions=list(resp.permissions or []),
        refreshed_cookie=refreshed_cookie,
        email_verified=user.get("email_verified") is True,
    )


def login_url(redirect_uri: str, state: str, organization_id: Optional[str] = None,
              screen_hint: Optional[str] = None) -> str:
    return _client().user_management.get_authorization_url(
        provider="authkit", redirect_uri=redirect_uri, state=state,
        organization_id=organization_id, screen_hint=screen_hint,
    )


def complete_login(code: str) -> tuple[str, dict[str, Any], Optional[str]]:
    """Exchange the callback code: (sealed cookie, WorkOS user, organization id)."""
    from workos.session import seal_session_from_auth_response  # lazy: WorkOS SDK

    resp = _client().user_management.authenticate_with_code(code=code)
    user = _user_dict(resp.user)
    sealed = seal_session_from_auth_response(
        access_token=resp.access_token, refresh_token=resp.refresh_token,
        user=user, cookie_password=_cookie_password(),
    )
    return sealed, user, resp.organization_id


def _user_dict(user: Any) -> dict[str, Any]:
    if isinstance(user, dict):
        return user
    to_dict = getattr(user, "to_dict", None)
    if callable(to_dict):
        return to_dict()
    return {k: getattr(user, k, None) for k in ("id", "email", "first_name", "last_name", "profile_picture_url")}


def load(sealed: Optional[str], refresh: bool = True) -> Optional[WorkOSSession]:
    """The session in a cookie, refreshing an expired access token; None if not signed in.

    Every None is logged with its reason, so a 401 with no "WorkOS session" line before it
    means the browser sent no session cookie. Raises SessionCheckUnavailable when it cannot
    decide now. With ``refresh=False`` an expired token raises RefreshNeeded instead: a
    caller that cannot send the new cookie back (a WebSocket handshake) must not spend the
    single-use refresh token.
    """
    if not sealed:
        logger.info("WorkOS session: no cookie")
        return None
    session = _client().user_management.load_sealed_session(session_data=sealed, cookie_password=_cookie_password())
    try:
        auth = session.authenticate()
    except jwt.PyJWKClientError as e:
        if "Unable to find a signing key" in str(e):
            # Signed by a key this WorkOS environment does not have: a cookie from another environment (2026-10-15,
            # the move from staging to production showed "could not load your industry"). Not signed in here.
            logger.info("WorkOS session cookie rejected: signed by a key of another WorkOS environment")
            return None
        raise SessionCheckUnavailable(f"WorkOS signing keys unavailable: {e}") from e  # the keys could not be fetched
    if auth.authenticated:
        return _from_response(auth)
    reason = _value(getattr(auth, "reason", None))
    if reason != "invalid_jwt":  # a cookie we cannot read
        logger.info("WorkOS session cookie rejected: %s (%d characters)", reason, len(sealed))
        return None
    if not refresh:
        raise RefreshNeeded()
    return _refresh(sealed)


def _refresh(sealed: str, organization_id: Optional[str] = None) -> Optional[WorkOSSession]:
    """Trade the cookie's refresh token for new tokens; None if WorkOS refuses.

    Not the SDK's Session.refresh(): it checks the new access token before returning it
    and, when that check fails, drops the new tokens although the old refresh token is
    spent. On 2026-10-06 that signed users out 13 times ("refresh denied: invalid_jwt",
    each ~3 ms after WorkOS answered 200): WorkOS' clock ran ahead of ours, so a fresh
    token's iat was "in the future" here. The new cookie is sealed before the check.
    """
    from workos.session import seal_session_from_auth_response, unseal_data  # lazy: WorkOS SDK

    try:
        refresh_token = unseal_data(sealed, _cookie_password()).get("refresh_token")
    except (InvalidToken, ValueError):  # not a cookie we sealed: logged as rejected below
        refresh_token = None
    if not refresh_token:
        logger.info("WorkOS session cookie rejected: no refresh token in it")
        return None
    try:
        resp = _client().user_management.authenticate_with_refresh_token(
            refresh_token=refresh_token, organization_id=organization_id)
    except Exception as e:  # noqa: BLE001 - WorkOS SDK errors, sorted below
        refusal = _refusal(e)
        if refusal is not None and getattr(e, "status_code", None) != 429:
            logger.info("WorkOS session refresh denied: %s", refusal)
            return None
        raise SessionCheckUnavailable(f"WorkOS session refresh failed: {e}") from e
    new_sealed = seal_session_from_auth_response(
        access_token=resp.access_token, refresh_token=resp.refresh_token,
        user=_user_dict(resp.user), cookie_password=_cookie_password())
    try:
        auth = _client().user_management.load_sealed_session(
            session_data=new_sealed, cookie_password=_cookie_password()).authenticate()
    except Exception as e:  # noqa: BLE001 - e.g. WorkOS' keys unreachable: the new cookie must still be sent
        raise SessionCheckUnavailable(f"refreshed WorkOS token could not be checked: {e}",
                                      refreshed_cookie=new_sealed) from e
    if not auth.authenticated:
        raise SessionCheckUnavailable(
            f"refreshed WorkOS token rejected here ({_value(auth.reason)}): {_clock_note(resp.access_token)}",
            refreshed_cookie=new_sealed)
    return replace(_from_response(auth, refreshed_cookie=new_sealed), valid_for=_claims(resp.access_token).get("exp", 0) - time.time())


def _claims(access_token: str) -> dict[str, Any]:
    """What stands in a token that was checked already, or that is only read for the log."""
    return dict(jwt.decode(access_token, options={"verify_signature": False}))


def session_in(sealed: Optional[str]) -> Optional[tuple[str, str]]:
    """(the person, their session) as a cookie of ours says, without asking WorkOS and whether or not its token has run out: enough
    to end that session. None for a cookie we did not seal."""
    from workos.session import unseal_data  # lazy: WorkOS SDK

    try:
        claims = _claims(unseal_data(sealed or "", _cookie_password())["access_token"])
        return str(claims["sub"]), str(claims["sid"])
    except (InvalidToken, ValueError, KeyError, TypeError, jwt.PyJWTError):
        return None


def _clock_note(access_token: str) -> str:
    """Where a token's issue and expiry times fall against this server's clock, for the log."""
    claims = _claims(access_token)
    now = time.time()
    return (f"issued {claims.get('iat', now) - now:+.1f} s, expiring {claims.get('exp', now) - now:+.1f} s "
            f"from this server's clock (leeway {JWT_LEEWAY_SECONDS} s)")


def switch_organization(sealed: str, organization_id: Optional[str]) -> Optional[WorkOSSession]:
    """Re-issue the session for another organization the user belongs to; None if WorkOS refuses."""
    return _refresh(sealed, organization_id)


def revoke_session(session_id: str) -> None:
    """End the session at WorkOS, so the hosted page asks for sign-in again.

    Done over the API instead of WorkOS' logout redirect: that redirect only
    works once a sign-out URL is configured in the WorkOS dashboard, and without
    it WorkOS shows an error page ("app-homepage-url-not-found").
    """
    _client().user_management.revoke_session(session_id=session_id)


def organization_name(organization_id: str) -> str:
    return _client().organizations.get_organization(organization_id).name


def user_organizations(user_id: str) -> list[dict[str, Any]]:
    """The organizations a user belongs to, with their role in each."""
    page = _client().organization_membership.list_organization_memberships(user_id=user_id, limit=100)
    out = []
    for m in _all(page):
        if _value(getattr(m, "status", "active")) != "active":
            continue
        role = getattr(m, "role", None)
        out.append({
            "id": m.organization_id,
            "name": getattr(m, "organization_name", None) or organization_name(m.organization_id),
            "role": getattr(role, "slug", role) if role is not None else None,
        })
    return out


# ── Organization members (free WorkOS user management) ────────────────────

ASSIGNABLE_ROLES = ("admin", "member")  # WorkOS default roles


def _membership_dict(m: Any) -> dict[str, Any]:
    user = getattr(m, "user", None)
    user = _user_dict(user) if user is not None else {}
    role = getattr(m, "role", None)
    name = " ".join(p for p in (user.get("first_name"), user.get("last_name")) if p) or None
    return {
        "id": m.id, "user_id": m.user_id, "email": user.get("email"), "name": name,
        "picture": user.get("profile_picture_url"), "role": getattr(role, "slug", role),
        "status": _value(getattr(m, "status", None)), "last_sign_in_at": _when(user.get("last_sign_in_at")),
    }


def _when(value: Any) -> Optional[str]:
    """A WorkOS time as an ISO string, or None."""
    if value is None or value == "":
        return None
    iso = getattr(value, "isoformat", None)
    return iso() if callable(iso) else str(value)


def _all(page: Any) -> Iterable[Any]:
    """Everything in a list of WorkOS, page after page: it hands over at most 100 at a time, and the rest was left out until 2027-01-01."""
    return page.auto_paging_iter() if hasattr(page, "auto_paging_iter") else getattr(page, "data", page)


def organization_members(organization_id: str) -> list[dict[str, Any]]:
    page = _client().organization_membership.list_organization_memberships(
        organization_id=organization_id, limit=100)
    members = [_membership_dict(m) for m in _all(page)]
    for m in members:  # the list may not include the user object
        if not m["email"] or m["last_sign_in_at"] is None:
            user = _user_dict(_client().user_management.get_user(m["user_id"]))
            m["email"] = user.get("email")
            m["name"] = " ".join(p for p in (user.get("first_name"), user.get("last_name")) if p) or None
            m["picture"] = user.get("profile_picture_url")
            m["last_sign_in_at"] = _when(user.get("last_sign_in_at"))
    return members


def pending_invitations(organization_id: str) -> list[dict[str, Any]]:
    page = _client().user_management.list_invitations(organization_id=organization_id, limit=100)
    return [
        {"id": i.id, "email": i.email, "role": i.role_slug, "expires_at": str(i.expires_at)}
        for i in _all(page) if _value(i.state) == "pending"
    ]


def open_invitations(organization_id: str) -> list[dict[str, Any]]:
    """The organization's invitations not yet accepted or cancelled (waiting or expired), newest first, each with its
    link: an admin can send the link another way (WhatsApp) when the email does not reach the person."""
    page = _client().user_management.list_invitations(organization_id=organization_id, limit=100)
    out = [
        {"id": i.id, "email": i.email, "role": i.role_slug, "state": _value(i.state),
         "created_at": _when(getattr(i, "created_at", None)), "expires_at": _when(i.expires_at),
         "link": getattr(i, "accept_invitation_url", None)}
        for i in _all(page) if _value(i.state) in ("pending", "expired")
    ]
    return sorted(out, key=lambda i: i["created_at"] or "", reverse=True)


def _refusal(e: Exception) -> Optional[str]:
    """WorkOS' own words when it refused a request (4xx), else None."""
    status_code = getattr(e, "status_code", None)
    if isinstance(status_code, int) and 400 <= status_code < 500:
        return getattr(e, "message", None) or str(e)
    return None


def _invitation_dict(inv: Any, resent: bool = False) -> dict[str, Any]:
    return {"id": inv.id, "email": inv.email, "role": inv.role_slug, "expires_at": str(inv.expires_at), "resent": resent,
            "link": getattr(inv, "accept_invitation_url", None)}


def invite(organization_id: str, email: str, role: str, inviter_user_id: Optional[str]) -> dict[str, Any]:
    """Email an invitation to join the organization (WorkOS sends the email).

    Someone who already has a pending invitation gets it sent again (WorkOS
    refuses a second one). Any other refusal becomes a ValueError carrying
    WorkOS' message, so the page can show it.
    """
    if role not in ASSIGNABLE_ROLES:
        raise ValueError(f"role must be one of {', '.join(ASSIGNABLE_ROLES)}")
    try:
        inv = _client().user_management.send_invitation(
            email=email, organization_id=organization_id, role_slug=role, inviter_user_id=inviter_user_id)
    except Exception as e:  # noqa: BLE001 - WorkOS SDK errors, sorted below
        if getattr(e, "code", None) == "email_already_invited_to_organization":
            page = _client().user_management.list_invitations(organization_id=organization_id, email=email, limit=10)
            pending = next((i for i in _all(page) if _value(i.state) == "pending"), None)
            if pending is not None:
                return _invitation_dict(_client().user_management.resend_invitation(pending.id), resent=True)
        message = _refusal(e)
        if message:
            raise ValueError(message) from e
        raise
    return _invitation_dict(inv)


def invite_to_map(email: str, days: int) -> Optional[str]:
    """Email an invitation to sign in to the app, joining no organization, good for `days` (WorkOS sends it): somebody a
    map is shared with (src/services/project_people.py). The invitation id, or None when WorkOS refuses (an address
    that already has an account, for one): they still get the map by signing in with that address, and the giver is
    told the same either way so sharing never reveals who has an account."""
    try:
        inv = _client().user_management.send_invitation(email=email, organization_id=None, expires_in_days=days)
    except Exception as e:  # noqa: BLE001 - WorkOS SDK errors: logged; the invitation stands
        logger.info("Invitation email to a map not sent (%s)", getattr(e, "code", type(e).__name__))
        return None
    return getattr(inv, "id", None)


def revoke_map_invitation(invitation_id: str) -> None:
    """Withdraw an invitation email to a map (best effort: one already accepted or expired cannot be)."""
    try:
        _client().user_management.revoke_invitation(invitation_id)
    except Exception as e:  # noqa: BLE001 - the invitation is already withdrawn in the database
        logger.info("Invitation %s to a map not revoked (%s)", invitation_id, getattr(e, "code", type(e).__name__))


def _membership_in(membership_id: str, organization_id: str) -> Any:
    m = _client().organization_membership.get_organization_membership(membership_id)
    if m.organization_id != organization_id:
        raise PermissionError("membership belongs to another organization")
    return m


def set_member_role(membership_id: str, organization_id: str, role: str) -> dict[str, Any]:
    from workos.organization_membership import RoleSingle  # lazy: WorkOS SDK

    if role not in ASSIGNABLE_ROLES:
        raise ValueError(f"role must be one of {', '.join(ASSIGNABLE_ROLES)}")
    _membership_in(membership_id, organization_id)
    updated = _client().organization_membership.update_organization_membership(
        membership_id, role=RoleSingle(role_slug=role))
    return _membership_dict(updated)


def remove_member(membership_id: str, organization_id: str) -> dict[str, Any]:
    """Take a member out of an organization: the membership as it was (user_id, email, role), for the caller to end
    the person's sessions (src/services/access_removal.py)."""
    member = _membership_dict(_membership_in(membership_id, organization_id))
    if not member["email"]:
        member["email"] = _user_dict(_client().user_management.get_user(member["user_id"])).get("email")
    _client().organization_membership.delete_organization_membership(membership_id)
    return member


def user_email(user_id: str) -> Optional[str]:
    return _user_dict(_client().user_management.get_user(user_id)).get("email")


def active_session_ids(user_id: str) -> list[str]:
    """The person's sessions WorkOS still counts as active (the sid in their access tokens)."""
    page = _client().user_management.list_sessions(user_id, limit=100)
    return [s.id for s in _all(page) if _value(getattr(s, "status", None)) == "active"]


def accept_pending_invitations(user: dict[str, Any]) -> list[str]:
    """Accept the invitations waiting for a person who signed in with the invited, verified address: the
    organizations they joined. The invitation email's link signs the person in on WorkOS' page, which sends them
    back without this app's sign-in state, so the link cannot accept it by itself (2026-10-14: an invited partner
    signed in and saw no organization, the invitation still pending)."""
    email = (user.get("email") or "").lower()
    if not email or not user.get("email_verified"):
        return []
    page = _client().user_management.list_invitations(email=email, limit=20)
    joined = []
    for inv in _all(page):
        if _value(inv.state) != "pending" or not inv.organization_id or (inv.email or "").lower() != email:
            continue
        _client().user_management.accept_invitation(inv.id)
        logger.info("Invitation %s to %s accepted at sign-in", inv.id, inv.organization_id)
        joined.append(inv.organization_id)
    return joined


def revoke_invitation(invitation_id: str, organization_id: str) -> None:
    if not any(i["id"] == invitation_id for i in pending_invitations(organization_id)):
        raise PermissionError("invitation belongs to another organization or is no longer pending")
    _client().user_management.revoke_invitation(invitation_id)


def create_partner(name: str, admin_email: str) -> dict[str, Any]:
    """Create a partner organization (or reuse the one with this exact name) and invite its first admin.

    WorkOS emails the invitation; once the admin signs in they manage the rest of
    their staff on the app's members page. Nothing else needs the WorkOS dashboard.
    """
    name = name.strip()
    page = _client().organizations.list_organizations(search=name, limit=100)
    org = next((o for o in _all(page) if o.name.strip().lower() == name.lower()), None)
    created = org is None
    if org is None:
        org = _client().organizations.create_organization(name=name)
    invitation = invite(org.id, admin_email.strip(), "admin", None)
    return {"organization_id": org.id, "name": org.name, "created": created, "invitation": invitation}


# ---------------------------------------------------------------------------
# Companies (partner organizations), for Ingabe staff
# ---------------------------------------------------------------------------

def sign_up_open() -> bool:
    """Whether anyone may sign up (WORKOS_SELF_SIGN_UP=1, matching the "Sign up" switch in the WorkOS dashboard).
    Off by default: Ingabe is invite-only, and a sign-up link then leads to the Request access page instead
    (src/services/access_requests.py)."""
    return os.environ.get("WORKOS_SELF_SIGN_UP", "").strip().lower() in {"1", "true", "yes", "on"}


def _platform_admins() -> list[str]:
    return [e.strip().lower() for e in os.environ.get("PLATFORM_ADMIN_EMAILS", "").split(",") if e.strip()]


def internal_organization_ids() -> set[str]:
    """The WorkOS ids of Ingabe's own company (INGABE_WORKOS_ORG_IDS, comma-separated): it sees every industry
    (organizations.tier 'internal'; src/services/industry.py)."""
    return {o.strip() for o in os.environ.get("INGABE_WORKOS_ORG_IDS", "").split(",") if o.strip()}


def is_platform_staff(email: Optional[str]) -> bool:
    """Ingabe staff who may add companies: PLATFORM_ADMIN_EMAILS, comma-separated."""
    return bool(email) and email.strip().lower() in _platform_admins()


def is_platform_owner(email: Optional[str]) -> bool:
    """The system owner: the FIRST email in PLATFORM_ADMIN_EMAILS (sees WorkOS dashboard guidance)."""
    admins = _platform_admins()
    return bool(email) and bool(admins) and email.strip().lower() == admins[0]


def _company_status(active_members: int, invitations: list[dict[str, Any]]) -> dict[str, str]:
    """One plain-language line per company, for the Companies page."""
    if active_members:
        return {"code": "active", "text": f"Active: {active_members} {'person' if active_members == 1 else 'people'}"}
    pending = [i for i in invitations if i["state"] == "pending"]
    if pending:
        return {"code": "invited", "text": f"Invited: waiting for {pending[0]['email']} to accept"}
    if any(i["state"] == "expired" for i in invitations):
        return {"code": "expired", "text": "Invitation expired: send it again"}
    return {"code": "no_admin", "text": "No admin yet: invite one"}


def _is_workos_sample(org: Any) -> bool:
    """WorkOS' built-in "Test Organization" (staging only): it carries the reserved example.com domain.

    WorkOS refuses to rename or delete it, and no real company has that domain.
    """
    return any(getattr(d, "domain", None) == "example.com" for d in (getattr(org, "domains", None) or []))


def companies() -> list[dict[str, Any]]:
    """Every company with its people and invitations, newest first."""
    page = _client().organizations.list_organizations(limit=100)
    out = []
    for org in _all(page):
        if _is_workos_sample(org):
            continue
        memberships = _client().organization_membership.list_organization_memberships(organization_id=org.id, limit=100)
        active = [m for m in _all(memberships) if _value(getattr(m, "status", None)) == "active"]
        invs = _client().user_management.list_invitations(organization_id=org.id, limit=100)
        invitations = [
            {"id": i.id, "email": i.email, "state": _value(i.state), "role": i.role_slug,
             "expires_at": str(i.expires_at), "created_at": str(getattr(i, "created_at", ""))}
            for i in _all(invs)
        ]
        out.append({
            "id": org.id, "name": org.name, "created_at": str(getattr(org, "created_at", "")),
            "active_members": len(active), "invitations": invitations,
            "status": _company_status(len(active), invitations),
        })
    return out


def resend_invitation(invitation_id: str) -> dict[str, Any]:
    try:
        inv = _client().user_management.resend_invitation(invitation_id)
    except Exception as e:  # noqa: BLE001 - WorkOS SDK errors: a refusal becomes a readable message
        message = _refusal(e)
        if message:
            raise ValueError(message) from e
        raise
    return {"id": inv.id, "email": inv.email, "state": _value(inv.state), "expires_at": str(inv.expires_at)}


def _workos_time(when: datetime) -> str:
    """A time as WorkOS' API takes it: UTC, milliseconds, `Z` (2026-10-30T06:06:35.147Z). It refuses Python's
    default isoformat (microseconds, `+00:00`) as "not a valid ISO 8601 date" (2026-11-01)."""
    return when.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def list_events(kinds: list[str], after: datetime, cap: int = 1000) -> list[Any]:
    """WorkOS' log of these event kinds since `after`, oldest first (at most `cap`): Event objects with event,
    created_at and data."""
    page = _client().events.list_events(events=kinds, range_start=_workos_time(after), order="asc", limit=100)
    found = []
    for ev in page:  # the SDK fetches the following pages as it goes
        found.append(ev)
        if len(found) >= cap:
            logger.warning("WorkOS events: stopped at %d %s events since %s", cap, kinds, after.isoformat())
            break
    return found

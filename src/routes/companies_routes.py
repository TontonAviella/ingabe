"""Companies page API (/api/admin/companies): Ingabe staff add partner companies and invite their admins.

Each company is a WorkOS organization. Staff add it here with a first admin's
email and its industry; WorkOS emails the invitation; from then on the company's
own admins manage their people on /settings/organization. A partner company's
people work only in its industry (src/services/industry.py); Ingabe's own
company (tier 'internal') sees every industry. Staff are listed in
PLATFORM_ADMIN_EMAILS. People who asked to join (src/services/access_requests.py) are approved here, with an
invitation into a company, or declined. Staff also take people out of a company or block them from Ingabe
(src/services/access_removal.py), effective at the person's next request. Deeper troubleshooting (sign-in logs, branding, sign-in
methods, paid SSO) stays in the WorkOS dashboard. The owner of Ingabe also sees every map that was shared and decides who may ask Sage how much (the Sharing page).
"""

from __future__ import annotations

import asyncio
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from src.database.pool import async_conn, get_async_db_connection
from src.dependencies.session import UserContext, provision_organization, verify_session_required
from src.services import access_removal, access_requests, allowances, industry, sharing_record, workos_auth

router = APIRouter()


def _require_staff(request: Request) -> Any:
    ws_session = getattr(request.state, "workos_session", None)
    if not workos_auth.enabled() or ws_session is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Sign in required")
    if not workos_auth.is_platform_staff(ws_session.email):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only Ingabe staff can manage companies")
    return ws_session


def _require_owner(request: Request) -> Any:
    ws_session = _require_staff(request)
    if not workos_auth.is_platform_owner(ws_session.email):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only the owner of Ingabe can see this")
    return ws_session


@router.get("")
async def list_companies(request: Request, session: UserContext = Depends(verify_session_required)):
    _require_staff(request)
    found = await asyncio.to_thread(workos_auth.companies)
    async with get_async_db_connection() as conn:  # no user: a page for Ingabe's own people or a company's head, over other people's rows
        rows = await conn.fetch("SELECT workos_org_id, industry, tier FROM organizations WHERE workos_org_id = ANY($1)",
                                [c["id"] for c in found])
    by_org = {r["workos_org_id"]: r for r in rows}
    for c in found:
        row = by_org.get(c["id"])
        # "all": Ingabe's own company; None: a partner company not given an industry yet.
        c["industry"] = "all" if row and row["tier"] == "internal" else (row["industry"] if row else None)
    return {"companies": found, "industries": [{"key": k, "label": v["label"]} for k, v in industry.INDUSTRIES.items()]}


class NewCompany(BaseModel):
    name: str
    admin_email: str
    industry: str


async def _set_company_industry(workos_org_id: str, name: str, value: str) -> None:
    async with get_async_db_connection() as conn:  # no user: a page for Ingabe's own people or a company's head, over other people's rows
        org_id = await provision_organization(conn, workos_org_id, name)
        await industry.save_company_industry(conn, org_id, value)


@router.post("")
async def add_company(body: NewCompany, request: Request, session: UserContext = Depends(verify_session_required)):
    """Create the company (or reuse one with this exact name) and email its first admin."""
    _require_staff(request)
    if not body.name.strip():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Enter the company name")
    if "@" not in body.admin_email:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Enter the admin's email address")
    if body.industry not in industry.INDUSTRIES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Choose the company's industry")
    try:
        created = await asyncio.to_thread(workos_auth.create_partner, body.name, body.admin_email)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    # Set before anyone signs in, so the company's people only ever see this industry. A company that already existed
    # (same name: the form was used to invite another admin) keeps its industry: that is changed on its own row.
    async with get_async_db_connection() as conn:  # no user: a page for Ingabe's own people or a company's head, over other people's rows
        org_id = await provision_organization(conn, created["organization_id"], created["name"])
        current = await industry.company_industry(conn, org_id)
        if created["created"] or current is None:
            await industry.save_company_industry(conn, org_id, body.industry)
            current = body.industry
    return {**created, "industry": current, "industry_kept": current != body.industry}


async def _company_name(organization_id: str) -> str:
    """The company's name from WorkOS; 404 when WorkOS has no such company, 502 when it did not answer."""
    try:
        return await asyncio.to_thread(workos_auth.organization_name, organization_id)
    except Exception as e:  # noqa: BLE001 - WorkOS SDK errors: only its 404 means the company does not exist
        if getattr(e, "status_code", None) == 404:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such company") from e
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"WorkOS did not answer: {e}") from e


class CompanyIndustry(BaseModel):
    industry: str


@router.put("/{organization_id}/industry")
async def set_company_industry(organization_id: str, body: CompanyIndustry, request: Request,
                               session: UserContext = Depends(verify_session_required)):
    """Change a partner company's industry; its people then see only that one."""
    _require_staff(request)
    if body.industry not in industry.INDUSTRIES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Choose one of the industries")
    name = await _company_name(organization_id)
    await _set_company_industry(organization_id, name, body.industry)
    return {"organization_id": organization_id, "industry": body.industry}


class AdminInvite(BaseModel):
    email: str


@router.post("/{organization_id}/admins")
async def invite_admin(organization_id: str, body: AdminInvite, request: Request,
                       session: UserContext = Depends(verify_session_required)):
    """Invite another admin to a company (e.g. the first one left, or never answered)."""
    _require_staff(request)
    if "@" not in body.email:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Enter an email address")
    try:
        return await asyncio.to_thread(workos_auth.invite, organization_id, body.email.strip(), "admin", None)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.post("/invitations/{invitation_id}/resend")
async def resend(invitation_id: str, request: Request, session: UserContext = Depends(verify_session_required)):
    _require_staff(request)
    try:
        return await asyncio.to_thread(workos_auth.resend_invitation, invitation_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.get("/sharing")
async def list_sharing(request: Request, session: UserContext = Depends(verify_session_required)):
    """Every map that was shared: who, to whom, when, which map, where, and what came of it. For the owner of Ingabe only:
    it names everybody's maps and addresses."""
    _require_owner(request)
    async with async_conn("sharing_record.everything") as conn:  # no user: it is everybody's
        return {"shared": await sharing_record.everything(conn)}


@router.get("/questions")
async def list_questions(request: Request, session: UserContext = Depends(verify_session_required)):
    """Everybody in Ingabe, how many questions each may ask Sage in a day, and which industries are open to them. For the
    owner of Ingabe only."""
    _require_owner(request)
    async with async_conn("allowances.people") as conn:  # no user: a page for Ingabe's own people or a company's head, over other people's rows
        people = [{**p, **await industry.access(conn, p["id"])} for p in await allowances.people(conn)]
        return {"people": people, "usual": allowances.usual_questions(),
                "industries": [{"key": k, "label": v["label"]} for k, v in industry.INDUSTRIES.items()]}


class Questions(BaseModel):
    a_day: Optional[int] = Field(ge=0, le=10_000, description="0: none at all; null: no limit")


@router.put("/questions/{user_id}")
async def decide_questions(user_id: str, body: Questions, request: Request,
                           session: UserContext = Depends(verify_session_required)):
    owner = _require_owner(request)
    async with async_conn("allowances.decide") as conn:  # no user: a page for Ingabe's own people or a company's head, over other people's rows
        try:
            await allowances.decide(conn, user_id, body.a_day, owner.email)
        except LookupError as e:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This person is not in Ingabe any more") from e
    return {"a_day": body.a_day}


class OpenIndustries(BaseModel):
    industries: list[str]


@router.put("/industries/{user_id}")
async def decide_industries(user_id: str, body: OpenIndustries, request: Request,
                            session: UserContext = Depends(verify_session_required)):
    """The owner's word for one person without a company: which industries are open to them (industry.decide)."""
    owner = _require_owner(request)
    async with async_conn("industry.decide") as conn:  # no user: a page for Ingabe's own people or a company's head, over other people's rows
        try:
            if (await industry.access(conn, user_id))["decides"] != "owner":
                raise ValueError("Their company decides this, on the Companies page")
            return {"industries": await industry.decide(conn, user_id, body.industries, owner.email)}
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
        except LookupError as e:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This person is not in Ingabe any more") from e


@router.get("/access-requests")
async def list_access_requests(request: Request, session: UserContext = Depends(verify_session_required)):
    """People who asked to join: open ones first (longest waiting first), then those decided lately."""
    _require_staff(request)
    async with async_conn("access_requests.list") as conn:  # no user: a page for Ingabe's own people or a company's head, over other people's rows
        return {"requests": await access_requests.listing(conn)}


class Approval(BaseModel):
    organization_id: str
    role: Literal["member", "admin"] = "member"
    already_invited: bool = False  # the Add company form just invited them as its first admin


@router.post("/access-requests/{request_id}/approve")
async def approve_access_request(request_id: int, body: Approval, request: Request,
                                 session: UserContext = Depends(verify_session_required)):
    """Invite the person into a company (WorkOS emails the invitation) and close the request."""
    ws_session = _require_staff(request)
    async with async_conn("access_requests.approve") as conn:  # no user: a page for Ingabe's own people or a company's head, over other people's rows
        open_request = await access_requests.get_open(conn, request_id)
        if open_request is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This request is no longer open")
        company = await _company_name(body.organization_id)
        try:
            if not body.already_invited:
                await asyncio.to_thread(workos_auth.invite, body.organization_id, open_request["email"], body.role,
                                        ws_session.user_id)
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
        decided = await access_requests.decide(conn, request_id, "approved", ws_session.email,
                                               f"Invited to {company} as {body.role}")
    if decided is None:  # someone else decided it while the invitation went out
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Someone else just decided this request")
    return decided


@router.post("/access-requests/{request_id}/decline")
async def decline_access_request(request_id: int, request: Request,
                                 session: UserContext = Depends(verify_session_required)):
    """Close the request without an invitation (the person is not told automatically)."""
    ws_session = _require_staff(request)
    async with async_conn("access_requests.decline") as conn:  # no user: a page for Ingabe's own people or a company's head, over other people's rows
        decided = await access_requests.decide(conn, request_id, "declined", ws_session.email, "Declined")
    if decided is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This request is no longer open")
    return decided


@router.get("/{organization_id}/people")
async def company_people(organization_id: str, request: Request, session: UserContext = Depends(verify_session_required)):
    """A company's members (each marked if blocked) and its open invitations, for removing access."""
    _require_staff(request)
    members, invitations = await asyncio.gather(
        asyncio.to_thread(workos_auth.organization_members, organization_id),
        asyncio.to_thread(workos_auth.open_invitations, organization_id))
    async with async_conn("access_removal.people") as conn:  # no user: a page for Ingabe's own people or a company's head, over other people's rows
        blocked = {b["user_id"] for b in await access_removal.blocked_people(conn)}
    for m in members:
        m["blocked"] = m["user_id"] in blocked
    return {"members": members, "invitations": invitations}


@router.delete("/{organization_id}/members/{membership_id}")
async def remove_company_member(organization_id: str, membership_id: str, request: Request,
                                session: UserContext = Depends(verify_session_required)):
    """Take someone out of a company; their open sessions end at once."""
    ws_session = _require_staff(request)
    try:
        async with async_conn("access_removal.remove") as conn:  # no user: a page for Ingabe's own people or a company's head, over other people's rows
            return await access_removal.remove_from_company(conn, organization_id, membership_id,
                                                            ws_session.user_id, ws_session.email)
    except LookupError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    except access_removal.NotAllowed as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    except access_removal.SessionsNotEnded as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e)) from e


@router.delete("/{organization_id}/invitations/{invitation_id}")
async def cancel_company_invitation(organization_id: str, invitation_id: str, request: Request,
                                    session: UserContext = Depends(verify_session_required)):
    """Cancel an invitation not yet accepted, so its link no longer lets anyone in."""
    _require_staff(request)
    try:
        await asyncio.to_thread(workos_auth.revoke_invitation, invitation_id, organization_id)
    except PermissionError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    return {"cancelled": invitation_id}


@router.get("/blocked")
async def list_blocked(request: Request, session: UserContext = Depends(verify_session_required)):
    _require_staff(request)
    async with async_conn("access_removal.blocked") as conn:  # no user: a page for Ingabe's own people or a company's head, over other people's rows
        return {"blocked": await access_removal.blocked_people(conn)}


class BlockReason(BaseModel):
    reason: str | None = None


@router.post("/people/{workos_user_id}/block")
async def block_person(workos_user_id: str, body: BlockReason, request: Request,
                       session: UserContext = Depends(verify_session_required)):
    """Refuse this person everywhere in Ingabe from their next request, until unblocked. Nothing is deleted."""
    ws_session = _require_staff(request)
    try:
        async with async_conn("access_removal.block") as conn:  # no user: a page for Ingabe's own people or a company's head, over other people's rows
            return await access_removal.block(conn, workos_user_id, ws_session.user_id, ws_session.email, body.reason)
    except access_removal.NotAllowed as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


@router.delete("/people/{workos_user_id}/block")
async def unblock_person(workos_user_id: str, request: Request, session: UserContext = Depends(verify_session_required)):
    _require_staff(request)
    async with async_conn("access_removal.unblock") as conn:  # no user: a page for Ingabe's own people or a company's head, over other people's rows
        if not await access_removal.unblock(conn, workos_user_id):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This person is not blocked")
    return {"user_id": workos_user_id, "blocked": False}

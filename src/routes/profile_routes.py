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
"""The signed-in user's own settings: who they are when they read about telecom towers, and which industry they work in."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from src.dependencies.session import UserContext, verify_session_required
from src.services import industry, reader_roles
from src.database.pool import get_async_db_connection

router = APIRouter()


class RoleUpdate(BaseModel):
    audience: Optional[str] = None  # None clears the user's choice


async def _role_payload(conn, session: UserContext) -> dict:
    """The user's role in Telecom Towers (src/services/reader_roles.py), whether they chose it, and the roles there are."""
    saved = await reader_roles.saved_role(conn, session.get_user_id())
    return {
        "audience": saved or reader_roles.DEFAULT_ROLE,
        "source": "user" if saved else "default",
        "options": [{"key": o["id"], "label": o["label"]} for o in reader_roles.options()],
    }


# The address is from when this was the reader of Sage's reports too; the tower screens open in people's browsers ask it.
@router.get("/report-audience")
async def get_tower_role(session: UserContext = Depends(verify_session_required)):
    """Who the tower questions are worded for."""
    async with get_async_db_connection() as conn:  # no user: the person's own row, by their number
        return await _role_payload(conn, session)


@router.put("/report-audience")
async def put_tower_role(body: RoleUpdate, session: UserContext = Depends(verify_session_required)):
    """Save the user's own role in Telecom Towers, or clear it."""
    async with get_async_db_connection() as conn:  # no user: the person's own row, by their number
        try:
            saved = await reader_roles.save_role(conn, session.get_user_id(), body.audience)
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
        if not saved:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="saving a role needs a signed-in account")
        return await _role_payload(conn, session)


class IndustryUpdate(BaseModel):
    industry: str


async def _industry_payload(conn, session: UserContext) -> dict:
    user_id, org_id = session.get_user_id(), session.get_org_id()
    current, source = await industry.current_industry_and_source(conn, user_id, org_id)
    locked = await industry.locked_industry(conn, user_id, org_id) is not None
    company = None
    if org_id:
        name = await conn.fetchval("SELECT name FROM organizations WHERE id::text = $1", org_id)
        if name is not None:
            # The company the user acts for, and its industry: the default for members who never chose their own.
            company = {"name": name, "industry": await industry.company_industry(conn, org_id)}
    return {
        # The industry the user works in now: their home lists its projects and new projects take it (None: the
        # app asks).
        "industry": current,
        "source": source,
        "company": company,
        # A partner company's people work only in its industry, and whoever a map was shared with in that map's: the app
        # shows no other industry and no switch.
        "locked": locked,
        # Only an account row can keep a choice (the legacy single-user mode has none): the app asks only then.
        "can_choose": bool(user_id) and await conn.fetchval("SELECT 1 FROM users WHERE internal_uuid = $1", user_id) is not None,
        "options": [{"key": k, **v} for k, v in industry.INDUSTRIES.items()],
    }


@router.get("/industry")
async def get_industry(session: UserContext = Depends(verify_session_required)):
    """The industry this user works in; null until they choose (the app then asks)."""
    async with get_async_db_connection() as conn:  # no user: the person's own row, by their number
        return await _industry_payload(conn, session)


@router.put("/industry")
async def put_industry(body: IndustryUpdate, session: UserContext = Depends(verify_session_required)):
    """Save the user's own industry: agriculture or telecom. Refused for whoever is held to one: the people of a partner
    company that has an industry, and somebody without a company to whom only one is open. For the first person of a partner company without one, the choice becomes
    the company's industry for everyone (src/services/industry.py)."""
    async with get_async_db_connection() as conn:  # no user: the person's own row, by their number
        org_id = session.get_org_id()
        locked = await industry.locked_industry(conn, session.get_user_id(), org_id)
        if locked == body.industry:  # already where they work (e.g. a second person's first choice in a company)
            return await _industry_payload(conn, session)
        if locked:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=_locked_message(locked, org_id))
        # Only a person's first choice can give an unclaimed company its industry: a later switch (a tab, a shared
        # map from another industry) must never move a whole company.
        first_choice = await industry.industry_of(conn, session.get_user_id()) is None
        try:
            saved = await industry.save_industry(conn, session.get_user_id(), body.industry)
        except ValueError as e:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
        if not saved:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="saving an industry needs a signed-in account")
        if first_choice and not await industry.claim_company_industry(conn, org_id, body.industry):
            won = await industry.locked_industry(conn, session.get_user_id(), org_id)
            if won and won != body.industry:  # a colleague chose first, a moment ago
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_locked_message(won, org_id))
        return await _industry_payload(conn, session)


def _locked_message(locked: str, org_id: str | None) -> str:
    who = "Your company works" if org_id else "You work"
    return f"{who} in {industry.INDUSTRIES[locked]['label']}. Ask Ingabe if that needs to change."

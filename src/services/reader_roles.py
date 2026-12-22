"""Who a person is when they read the questions and answers of a telecom tower (Roger, 2026-10-25): the owner, the operations
manager or the field technician. The role decides which questions come first and how they are worded
(src/services/tower_cards.py), and it changes the advice: a technician is told what to climb to, an owner what to ask for. The
answers are written in two voices (VOICE): an operations manager reads the owner's. Each person's is kept in
users.asset_role; without one they read as the owner.

Agriculture had seven roles from 2026-10-25 to 2026-12-22. They worded the same facts seven ways, four people in five never
chose one, and Roger ended them: what a farm photo says is written once, in words anyone can read (drone_cards). Who a report
is for is said to Sage when it is asked for (insurance_engine.normalize_audience). What was chosen is still in
users.report_audience, which nothing reads any more.
"""

from __future__ import annotations

from typing import Any, Optional

ASSETS = {
    "owner": "Owner",
    "manager": "Operations manager",
    "technician": "Field technician",
}
DEFAULT_ROLE = "owner"
VOICE = {"owner": "owner", "manager": "owner", "technician": "technician"}

# Other names people use for a role.
ALIASES = {"asset_manager": "manager", "operations_manager": "manager", "field_technician": "technician"}


def known(role: Optional[str]) -> Optional[str]:
    """The role for a name (aliases accepted); None when it is no role."""
    key = (role or "").strip().lower().replace(" ", "_")
    key = ALIASES.get(key, key)
    return key if key in ASSETS else None


def voice(role: str) -> str:
    """The voice the answers are written in for a role."""
    return VOICE[role]


def options() -> list[dict[str, str]]:
    """The roles a reader can pick, for the screen."""
    return [{"id": key, "label": label} for key, label in ASSETS.items()]


async def saved_role(conn: Any, user_id: Optional[str]) -> Optional[str]:
    """The role a person chose; None when they never did."""
    return known(await conn.fetchval("SELECT asset_role FROM users WHERE internal_uuid = $1", user_id)) if user_id else None


async def save_role(conn: Any, user_id: str, role: Optional[str]) -> bool:
    """Save a role (None clears it). ValueError for an unknown role; False without an account row."""
    value = None if role is None else known(role)
    if role is not None and value is None:
        raise ValueError(f"the role must be one of {', '.join(ASSETS)}")
    status = await conn.execute("UPDATE users SET asset_role = $2 WHERE internal_uuid = $1", user_id, value)
    return status.endswith(" 1")


async def role_of(conn: Any, user_id: Optional[str]) -> str:
    """The role to read with: the one chosen, else the owner."""
    return await saved_role(conn, user_id) or DEFAULT_ROLE

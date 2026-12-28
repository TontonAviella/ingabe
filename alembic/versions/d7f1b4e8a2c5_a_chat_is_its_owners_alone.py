"""A chat with Sage is read by the person who holds it, and by nobody else (2026-12-28)

Revision ID: d7f1b4e8a2c5
Revises: c9e5a1b7d3f4
Create Date: 2026-12-28

The program asked in every query whose chat it is, but the database did not: it let everybody on a project read all its
conversations, and the owner of a map every message on that map. On the live database it would have shown one person 12 chats
of somebody else. Sage may now look back into a person's other chats (src/services/chat_memory.py), so the database holds the
rule too: a conversation is its owner's, and a message is read and written only in one's own conversation, on a map of one's
own or of a project one owns or edits. A connection without a user (background work, migrations) sees all, as before.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "d7f1b4e8a2c5"
down_revision: Union[str, None] = "c9e5a1b7d3f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ME = "current_setting('app.user_id', true)"
_ME_UUID = f"NULLIF({_ME}, '')::uuid"

_MY_CHAT = f"owner_uuid::text = {_ME}"
_A_CHAT_OF_MY_PROJECTS = f"""{_MY_CHAT}
                 OR project_id IN (
                     SELECT id FROM user_mundiai_projects
                     WHERE owner_uuid::text = {_ME} OR {_ME_UUID} = ANY(editor_uuids) OR {_ME_UUID} = ANY(viewer_uuids))"""

_IN_MY_CHAT = f"conversation_id IN (SELECT id FROM conversations WHERE {_MY_CHAT})"
_ON_MY_MAP = f"map_id IN (SELECT id FROM user_mundiai_maps WHERE owner_uuid::text = {_ME})"
_ON_A_PROJECT_I_EDIT = f"""map_id IN (
                    SELECT m.id FROM user_mundiai_maps m JOIN user_mundiai_projects p ON p.id = m.project_id
                    WHERE p.owner_uuid::text = {_ME} OR {_ME_UUID} = ANY(p.editor_uuids))"""


def _rule(allowed: str) -> str:
    return f"""
            CASE
                WHEN coalesce({_ME}, '') = '' THEN true
                ELSE {allowed}
            END"""


def _set(conversations: str, messages: str) -> None:
    # Messages first: a message that is being written holds its own table and then asks for conversations.
    op.execute(f"ALTER POLICY tenant_isolation_chat_messages ON chat_completion_messages "
               f"USING ({_rule(messages)}) WITH CHECK ({_rule(messages)})")
    op.execute(f"ALTER POLICY tenant_isolation_conversations ON conversations USING ({_rule(conversations)})")


def upgrade() -> None:
    _set(_MY_CHAT, f"{_IN_MY_CHAT} AND ({_ON_MY_MAP} OR {_ON_A_PROJECT_I_EDIT})")


def downgrade() -> None:
    _set(_A_CHAT_OF_MY_PROJECTS, f"{_ON_MY_MAP} OR ({_IN_MY_CHAT} AND {_ON_A_PROJECT_I_EDIT})")

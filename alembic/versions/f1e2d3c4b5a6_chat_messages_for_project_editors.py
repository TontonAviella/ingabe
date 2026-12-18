"""An editor's own chat with Sage can be kept: chat messages for project editors (2026-12-18)

Revision ID: f1e2d3c4b5a6
Revises: e7b3c5d9a2f4
Create Date: 2026-12-18

A chat message could be written and read only on a map the person owns. An editor of a shared project
(Roger on the Murambi map) could start a chat with Sage but not keep a single message in it. Now a message
may also be written and read when it is in the person's OWN conversation, on a map of a project they own or
edit. Nobody sees another person's chat by this: the conversation must be theirs. The map owner's existing
rule is unchanged. Admin/migration bypass (empty app.user_id) is kept, as before.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "f1e2d3c4b5a6"
down_revision: Union[str, None] = "e7b3c5d9a2f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_OWNER = """map_id IN (
                    SELECT id FROM user_mundiai_maps
                    WHERE owner_uuid::text = current_setting('app.user_id', true)
                )"""

_OWN_CHAT_ON_A_PROJECT_THEY_EDIT = """(
                    conversation_id IN (
                        SELECT id FROM conversations
                        WHERE owner_uuid::text = current_setting('app.user_id', true)
                    )
                    AND map_id IN (
                        SELECT m.id FROM user_mundiai_maps m
                        JOIN user_mundiai_projects p ON p.id = m.project_id
                        WHERE p.owner_uuid::text = current_setting('app.user_id', true)
                           OR NULLIF(current_setting('app.user_id', true), '')::uuid = ANY(p.editor_uuids)
                    )
                )"""


def _rule(allowed: str) -> str:
    return f"""
            CASE
                WHEN coalesce(current_setting('app.user_id', true), '') = '' THEN true
                ELSE {allowed}
            END"""


def _set(allowed: str) -> None:
    op.execute("DROP POLICY IF EXISTS tenant_isolation_chat_messages ON chat_completion_messages")
    op.execute(f"""
        CREATE POLICY tenant_isolation_chat_messages ON chat_completion_messages
        USING ({_rule(allowed)})
        WITH CHECK ({_rule(allowed)})
    """)


def upgrade() -> None:
    _set(f"{_OWNER}\n                OR {_OWN_CHAT_ON_A_PROJECT_THEY_EDIT}")


def downgrade() -> None:
    _set(_OWNER)

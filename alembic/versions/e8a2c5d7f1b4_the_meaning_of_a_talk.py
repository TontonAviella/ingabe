"""What each question to Sage and its answer were about, kept as a meaning, for its owner alone (2026-12-28)

Revision ID: e8a2c5d7f1b4
Revises: d7f1b4e8a2c5
Create Date: 2026-12-28

A person who asks "what did you tell me about nutrients in the ground?" means the talk about phosphorus, which shares no word
with it (src/services/chat_memory.py). A row holds numbers only (the embedding made by our own server), never the words: those
stay in the chat and nowhere else. A row goes with its message or its chat, and the database shows it to the chat's owner alone.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "e8a2c5d7f1b4"
down_revision: Union[str, None] = "d7f1b4e8a2c5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_MINE = """
            CASE
                WHEN coalesce(current_setting('app.user_id', true), '') = '' THEN true
                ELSE conversation_id IN (SELECT id FROM conversations WHERE owner_uuid::text = current_setting('app.user_id', true))
            END"""


def upgrade() -> None:
    op.execute("""
        CREATE TABLE chat_meanings (
            question_id INTEGER PRIMARY KEY REFERENCES chat_completion_messages(id) ON DELETE CASCADE,
            conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            model TEXT NOT NULL,
            meaning vector(768) NOT NULL,
            made_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX ix_chat_meanings_conversation_id ON chat_meanings (conversation_id)")
    op.execute("ALTER TABLE chat_meanings ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE chat_meanings FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_isolation_chat_meanings ON chat_meanings USING ({_MINE}) WITH CHECK ({_MINE})")


def downgrade() -> None:
    op.execute("DROP TABLE chat_meanings")

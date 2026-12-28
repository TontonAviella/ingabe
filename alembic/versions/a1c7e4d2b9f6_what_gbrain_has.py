"""Which pages the real GBrain has, for the owner of each alone (2026-12-28)

Revision ID: a1c7e4d2b9f6
Revises: e8a2c5d7f1b4
Create Date: 2026-12-28

GBrain runs beside the app and finds a person's earlier talks and notes (src/services/gbrain.py). A row says that it was given one:
never the words, only the number of the talk's question or of the note's page. `stamp` is empty until GBrain has taken the page, and
`gone` marks one to be taken back. The rows do not refer to the talk or the note itself: when that is deleted, the row must stay
until GBrain has given the page back. `chat_meanings`, which this replaces, is left for the version before; it can go with the next.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "a1c7e4d2b9f6"
down_revision: Union[str, None] = "e8a2c5d7f1b4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_MINE = "coalesce(current_setting('app.user_id', true), '') = '' OR owner_uuid::text = current_setting('app.user_id', true)"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE gbrain_pages (
            kind TEXT NOT NULL CHECK (kind IN ('talk', 'note')),
            ref BIGINT NOT NULL,
            chat_id INTEGER,
            owner_uuid UUID NOT NULL,
            reader TEXT NOT NULL,
            stamp TEXT,
            gone BOOLEAN NOT NULL DEFAULT false,
            given_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (kind, ref)
        )
    """)
    op.execute("CREATE INDEX ix_gbrain_pages_chat_id ON gbrain_pages (chat_id)")
    op.execute("ALTER TABLE gbrain_pages ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE gbrain_pages FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY tenant_isolation_gbrain_pages ON gbrain_pages USING ({_MINE}) WITH CHECK ({_MINE})")


def downgrade() -> None:
    op.execute("DROP TABLE gbrain_pages")

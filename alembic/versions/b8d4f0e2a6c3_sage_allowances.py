"""How many questions a day the owner of Ingabe lets each person ask Sage (2026-12-23)

Revision ID: b8d4f0e2a6c3
Revises: a7c3e9d1f5b2
Create Date: 2026-12-23

A row is the owner's word for one person (src/services/allowances.py): questions_a_day, 0 for none at all, NULL for no limit.
Nobody has a row until the owner decides.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "b8d4f0e2a6c3"
down_revision: Union[str, None] = "a7c3e9d1f5b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE sage_allowances (
            user_id VARCHAR PRIMARY KEY REFERENCES users(internal_uuid) ON DELETE CASCADE,
            questions_a_day INTEGER CONSTRAINT ck_sage_allowances_questions CHECK (questions_a_day >= 0),
            decided_by TEXT NOT NULL,
            decided_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE sage_allowances")

"""Which industries somebody without a company works in (2026-12-24)

Revision ID: c9e5a1b7d3f4
Revises: b8d4f0e2a6c3
Create Date: 2026-12-24

Roger, 2026-12-24: whoever a map is shared with sees only the industry of that map, until the owner opens the other one for
them. A row is one person (src/services/industry.py): the industries of the maps they were given, or, once `decided_by` says
who, the owner's word, which later maps do not change. Nobody without a row is held to anything.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "c9e5a1b7d3f4"
down_revision: Union[str, None] = "b8d4f0e2a6c3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE industry_access (
            user_id VARCHAR PRIMARY KEY REFERENCES users(internal_uuid) ON DELETE CASCADE,
            industries TEXT[] NOT NULL CONSTRAINT ck_industry_access_industries
                CHECK (cardinality(industries) > 0 AND industries <@ ARRAY['agriculture', 'telecom']),
            decided_by TEXT,
            decided_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        INSERT INTO industry_access (user_id, industries)
        SELECT u.internal_uuid, array_agg(DISTINCT p.industry)
          FROM users u JOIN user_mundiai_projects p ON p.owner_uuid::text = u.internal_uuid
         WHERE p.industry IN ('agriculture', 'telecom')
           AND EXISTS (SELECT 1 FROM given_maps g WHERE g.user_id = u.internal_uuid AND g.copy_id IS NOT NULL)
         GROUP BY u.internal_uuid
    """)  # their own projects count too (industry.given): nobody loses sight of what they work on


def downgrade() -> None:
    op.execute("DROP TABLE industry_access")

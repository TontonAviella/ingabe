"""Sharing gives a person a map of their own (2026-12-23)

Revision ID: a7c3e9d1f5b2
Revises: f1e2d3c4b5a6
Create Date: 2026-12-23

Roger (2026-12-23): whoever a map is shared with owns theirs: "once it is shared then it's your own to deal with", and "if
they delete project then they will delete their own, not other's own". `project_guests` (one project opened to a guest, as
editor or viewer, for a time) becomes `given_maps`: who was given a map of their own from which project, which project it
is (`copy_id`), and for an invitation that still waits until when (`expires_at`; NULL: they have their map). There are no
roles any more. src/services/project_people.py owns the rules. The table is renamed, not made anew, so an open invitation
stays one.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "a7c3e9d1f5b2"
down_revision: Union[str, None] = "f1e2d3c4b5a6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # A guest still on somebody's project leaves it here: nothing takes them off any more when their time runs out. Their
    # invitation stays open until then, so their next sign-in gives them a map of their own.
    for column in ("editor_uuids", "viewer_uuids"):
        op.execute(f"""
            UPDATE user_mundiai_projects p
               SET {column} = ARRAY(SELECT person FROM unnest(p.{column}) AS person WHERE NOT EXISTS (
                       SELECT 1 FROM project_guests g
                        WHERE g.project_id = p.id AND g.ended_at IS NULL AND g.user_id = person::text))
             WHERE EXISTS (SELECT 1 FROM project_guests g WHERE g.project_id = p.id AND g.ended_at IS NULL
                              AND g.user_id = ANY(p.{column}::text[]))
        """)
    op.execute("ALTER TABLE project_guests RENAME TO given_maps")
    op.execute("ALTER SEQUENCE project_guests_id_seq RENAME TO given_maps_id_seq")
    op.execute("ALTER INDEX uq_project_guests_open RENAME TO uq_given_maps_open")
    op.execute("DROP INDEX ix_project_guests_due")  # nothing looks for guests whose time ran out any more
    # 'again': they were given one more, and keep the one this row says (src/services/sharing_record.py shows both)
    op.execute("ALTER TABLE given_maps DROP CONSTRAINT ck_project_guests_ended_why")
    op.execute("ALTER TABLE given_maps ADD CONSTRAINT ck_given_maps_ended_why "
               "CHECK (ended_why IS NULL OR ended_why IN ('expired', 'removed', 'colleague', 'again'))")
    op.execute("ALTER TABLE given_maps RENAME COLUMN invited_by TO given_by")
    op.execute("ALTER TABLE given_maps RENAME COLUMN invited_at TO given_at")
    op.execute("ALTER TABLE given_maps ALTER COLUMN expires_at DROP NOT NULL")
    op.execute("ALTER TABLE given_maps DROP COLUMN role")  # and its check, ck_project_guests_role
    op.execute("ALTER TABLE given_maps ADD COLUMN copy_id VARCHAR(12) "
               "REFERENCES user_mundiai_projects(id) ON DELETE SET NULL")
    op.execute("ALTER TABLE given_maps ADD COLUMN gave TEXT[]")  # the names of what went along


def downgrade() -> None:
    op.execute("DELETE FROM given_maps WHERE expires_at IS NULL")  # who has a map of their own is no guest of the project
    op.execute("ALTER TABLE given_maps DROP COLUMN copy_id")
    op.execute("ALTER TABLE given_maps DROP COLUMN gave")
    op.execute("ALTER TABLE given_maps ADD COLUMN role VARCHAR(10) NOT NULL DEFAULT 'viewer' "
               "CONSTRAINT ck_project_guests_role CHECK (role IN ('editor', 'viewer'))")
    op.execute("ALTER TABLE given_maps ALTER COLUMN role DROP DEFAULT")
    op.execute("ALTER TABLE given_maps ALTER COLUMN expires_at SET NOT NULL")
    op.execute("ALTER TABLE given_maps RENAME COLUMN given_at TO invited_at")
    op.execute("ALTER TABLE given_maps RENAME COLUMN given_by TO invited_by")
    op.execute("ALTER TABLE given_maps DROP CONSTRAINT ck_given_maps_ended_why")
    op.execute("ALTER TABLE given_maps ADD CONSTRAINT ck_project_guests_ended_why "
               "CHECK (ended_why IS NULL OR ended_why IN ('expired', 'removed', 'colleague'))")
    op.execute("ALTER INDEX uq_given_maps_open RENAME TO uq_project_guests_open")
    op.execute("ALTER SEQUENCE given_maps_id_seq RENAME TO project_guests_id_seq")
    op.execute("ALTER TABLE given_maps RENAME TO project_guests")
    op.execute("CREATE INDEX ix_project_guests_due ON project_guests (expires_at) WHERE ended_at IS NULL")

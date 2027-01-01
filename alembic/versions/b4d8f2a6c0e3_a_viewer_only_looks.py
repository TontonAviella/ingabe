"""The database itself lets a viewer only look (2027-01-01)

Revision ID: b4d8f2a6c0e3
Revises: a1c7e4d2b9f6
Create Date: 2027-01-01

One rule served for reading and for changing a project or a map, so the database let a viewer change both; only the app stood in
between. As for the layers since e7a1c4d9b2f3:
- read: owner, editor, viewer (and who made the map), as before;
- change: owner or editor (and who made the map, while they may still see it);
- add: a project in one's own name; a map in a project one owns or edits;
- delete: the owner of the project (the app only marks a project or a map as deleted).
An editor could write the look of a layer on any version of the map, and not read it on a version somebody else made: a layer
added to an older version came without its look to the newest. What they may write they may read.
An empty app.user_id (migrations, seeders, background work) still sees and changes everything, as before.

Visitors are on the app while this runs. Each table changes in a transaction of its own, which waits for no second table while
others wait for it, and asks again after two seconds instead of keeping everybody waiting behind it.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "b4d8f2a6c0e3"
down_revision: Union[str, None] = "a1c7e4d2b9f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ME = "current_setting('app.user_id', true)"
_ME_UUID = f"NULLIF({_ME}, '')::uuid"
_OWN = f"owner_uuid::text = {_ME}"
_WORK = f"{_OWN} OR {_ME_UUID} = ANY(editor_uuids)"
_LOOK = f"{_WORK} OR {_ME_UUID} = ANY(viewer_uuids)"


def _rule(rule: str) -> str:
    return f"CASE WHEN coalesce({_ME}, '') = '' THEN true ELSE ({rule}) END"


def _in_a_project(roles: str) -> str:
    return f"project_id IN (SELECT id FROM user_mundiai_projects WHERE {roles})"


def _by_itself(table: str, *changes: str) -> None:
    """Every change of one table at one moment. A DO block is a transaction by itself here; a table that stays taken for two seconds
    is asked for again, at most 40 times."""
    with op.get_context().autocommit_block():
        op.execute(f"""
            DO $do$
            DECLARE tries int := 0;
            BEGIN
                SET LOCAL lock_timeout = '2s';
                LOOP
                    BEGIN
                        LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE;
                        EXIT;
                    EXCEPTION WHEN lock_not_available THEN
                        tries := tries + 1;
                        IF tries >= 40 THEN RAISE; END IF;
                        PERFORM pg_sleep(0.5);
                    END;
                END LOOP;
                {"; ".join(changes)};
            END $do$
        """)


def _gone(table: str) -> list[str]:
    """Without any rule of before or after: a run that was cut off between two tables can be repeated."""
    return [f"DROP POLICY IF EXISTS {name} ON user_mundiai_{table}"
            for name in (f"tenant_isolation_{table}", *(f"{table}_{what}" for what in ("read", "change", "add", "delete")))]


def _rules(table: str, look: str, work: str, add: str, own: str) -> None:
    _by_itself(
        f"user_mundiai_{table}", *_gone(table),
        f"CREATE POLICY {table}_read ON user_mundiai_{table} FOR SELECT USING ({_rule(look)})",
        f"CREATE POLICY {table}_change ON user_mundiai_{table} FOR UPDATE USING ({_rule(work)}) WITH CHECK ({_rule(work)})",
        f"CREATE POLICY {table}_add ON user_mundiai_{table} FOR INSERT WITH CHECK ({_rule(add)})",
        f"CREATE POLICY {table}_delete ON user_mundiai_{table} FOR DELETE USING ({_rule(own)})")


def _looks_read_by(roles: str) -> None:
    rule = _rule(f"map_id IN (SELECT id FROM user_mundiai_maps WHERE {roles})")
    _by_itself("map_layer_styles", f"ALTER POLICY tenant_isolation_map_layer_styles ON map_layer_styles USING ({rule})")


def upgrade() -> None:
    _rules("projects", look=_LOOK, work=_WORK, add=_OWN, own=_OWN)
    _rules("maps", look=f"{_OWN} OR {_in_a_project(_LOOK)}", work=f"{_OWN} OR {_in_a_project(_WORK)}",
           add=_in_a_project(_WORK), own=_in_a_project(_OWN))
    _looks_read_by(f"{_OWN} OR {_in_a_project(_WORK)}")


def downgrade() -> None:
    _looks_read_by(_OWN)
    look = _rule(f"{_OWN} OR {_in_a_project(_LOOK)}")
    _by_itself("user_mundiai_maps", *_gone("maps"),
               f"CREATE POLICY tenant_isolation_maps ON user_mundiai_maps USING ({look}) WITH CHECK ({look})")
    _by_itself("user_mundiai_projects", *_gone("projects"),
               f"CREATE POLICY tenant_isolation_projects ON user_mundiai_projects USING ({_rule(_LOOK)})")

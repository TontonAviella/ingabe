"""The database's rules on projects and maps change while visitors are on the app (migration b4d8f2a6c0e3). In one transaction for
both tables it could stop a visitor, or be stopped by one: each held the table the other waited for."""

import importlib.util
import pathlib
import threading
import time
import uuid

import pytest
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, text

from src.database import pool

FILE = next(pathlib.Path(__file__).parents[2].glob("alembic/versions/b4d8f2a6c0e3_*.py"))
RULES = ("SELECT tablename, policyname, cmd, qual, with_check FROM pg_policies WHERE schemaname = :schema ORDER BY 1, 2")


@pytest.fixture
def apart():
    """The three tables by themselves, with the rules of before, and a way to open a session on them."""
    schema, engine = f"apart_{uuid.uuid4().hex[:8]}", create_engine(pool._build_postgres_url())

    def session():
        conn = engine.connect()
        conn.execute(text(f"SET search_path TO {schema}"))
        conn.commit()
        return conn
    with session() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))
        conn.execute(text("CREATE TABLE user_mundiai_projects (id text, owner_uuid uuid, editor_uuids uuid[], viewer_uuids uuid[])"))
        conn.execute(text("CREATE TABLE user_mundiai_maps (id text, project_id text, owner_uuid uuid)"))
        conn.execute(text("CREATE TABLE map_layer_styles (map_id text, layer_id text, style_id text)"))
        conn.execute(text("CREATE POLICY tenant_isolation_projects ON user_mundiai_projects USING (true)"))
        conn.execute(text("CREATE POLICY tenant_isolation_maps ON user_mundiai_maps USING (true)"))
        conn.execute(text("CREATE POLICY tenant_isolation_map_layer_styles ON map_layer_styles USING (true)"))
        conn.commit()
    yield schema, session
    with session() as conn:
        conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        conn.commit()
    engine.dispose()


def _migrate(session, which: str) -> None:
    spec = importlib.util.spec_from_file_location("a_viewer_only_looks", FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with session() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context), context.begin_transaction():
            getattr(module, which)()


def _rules(schema, session) -> list:
    with session() as conn:
        return [tuple(row) for row in conn.execute(text(RULES), {"schema": schema})]


def _in_the_background(work) -> tuple[threading.Thread, list]:
    failed: list = []

    def run():
        try:
            work()
        except Exception as error:  # noqa: BLE001 - told by the test
            failed.append(error)
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, failed


def _until_waiting(session, schema: str, number: int) -> None:
    with session() as conn:
        for _ in range(200):
            waiting = conn.execute(text("SELECT count(*) FROM pg_locks l JOIN pg_class c ON c.oid = l.relation JOIN pg_namespace n "
                                        "ON n.oid = c.relnamespace WHERE NOT l.granted AND n.nspname = :schema"), {"schema": schema}).scalar()
            conn.commit()
            if waiting >= number:
                return
            time.sleep(0.005)
    raise AssertionError(f"{number} should be waiting")


def test_neither_a_visitor_nor_the_change_is_stopped(apart):
    schema, session = apart
    with session() as reader, session() as visitor:
        reader.execute(text("SELECT count(*) FROM user_mundiai_projects"))  # a longer request holds the projects
        change, change_failed = _in_the_background(lambda: _migrate(session, "upgrade"))
        _until_waiting(session, schema, 1)
        visitor.execute(text("SELECT count(*) FROM user_mundiai_maps"))  # opens a map: first the map, then its project
        asks, visitor_failed = _in_the_background(lambda: visitor.execute(text("SELECT count(*) FROM user_mundiai_projects")))
        _until_waiting(session, schema, 2)
        reader.commit()
        asks.join(10)
        if not visitor_failed:
            visitor.commit()
        change.join(20)
    assert (visitor_failed, change_failed, change.is_alive()) == ([], [], False)
    assert [(table, rule) for table, rule, *_ in _rules(schema, session)] == [
        ("map_layer_styles", "tenant_isolation_map_layer_styles"),
        *(("user_mundiai_maps", f"maps_{what}") for what in ("add", "change", "delete", "read")),
        *(("user_mundiai_projects", f"projects_{what}") for what in ("add", "change", "delete", "read"))]


def test_a_table_that_stays_taken_is_asked_for_again_and_nobody_waits_behind(apart):
    schema, session = apart
    with session() as reader, session() as visitor:
        reader.execute(text("SELECT count(*) FROM user_mundiai_projects"))
        change, change_failed = _in_the_background(lambda: _migrate(session, "upgrade"))
        _until_waiting(session, schema, 1)
        visitor.execute(text("SET statement_timeout = '4s'"))
        visitor.execute(text("SELECT count(*) FROM user_mundiai_projects"))
        visitor.commit()
        assert change.is_alive()
        reader.commit()
        change.join(20)
    assert (change_failed, change.is_alive()) == ([], False)


def test_twice_and_back_again(apart):
    schema, session = apart
    _migrate(session, "upgrade")
    once = _rules(schema, session)
    _migrate(session, "upgrade")  # a first run that was cut off before it was noted
    assert _rules(schema, session) == once
    _migrate(session, "downgrade")
    assert {rule for _, rule, *_ in _rules(schema, session)} == {
        "tenant_isolation_projects", "tenant_isolation_maps", "tenant_isolation_map_layer_styles"}

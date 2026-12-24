"""The row that says who belongs to a company: written when somebody comes with a session, not again on each of its requests."""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest

from src import structures
from src.dependencies import session


@pytest.fixture
def rows(monkeypatch):
    """What was written, in place of the database."""
    written: list[tuple] = []

    class Conn:
        async def fetchval(self, sql, *values):
            return "0f0f0f0f-0000-0000-0000-000000000001"

        async def execute(self, sql, *values):
            if getattr(Conn, "down", False):
                raise ConnectionError("no answer")
            written.append(values)

    @asynccontextmanager
    async def conn(*_, **__):
        yield Conn()

    clock = [1000.0]
    monkeypatch.setattr(structures, "async_conn", conn)
    monkeypatch.setattr(session, "_workos_org_ids", {})
    monkeypatch.setattr(session, "_memberships", {})
    monkeypatch.setattr(session.time, "monotonic", lambda: clock[0])
    return written, clock, Conn


@pytest.mark.anyio
async def test_a_maps_many_requests_write_the_row_once(rows):
    written, clock, _ = rows
    for _ in range(40):
        assert await session.resolve_workos_org("org_1", "user-1", "admin", "session_1") == "0f0f0f0f-0000-0000-0000-000000000001"
    assert len(written) == 1
    clock[0] += session._MEMBERSHIP_HOLDS_S + 1  # a row lost meanwhile comes back
    await session.resolve_workos_org("org_1", "user-1", "admin", "session_1")
    assert len(written) == 2 and len(session._memberships) == 1  # and what ran out is not held on to


@pytest.mark.anyio
async def test_a_new_role_another_person_and_a_new_sign_in_are_written_at_once(rows):
    written, _, _ = rows
    await session.resolve_workos_org("org_1", "user-1", "admin", "session_1")
    await session.resolve_workos_org("org_1", "user-1", "member", "session_1")
    await session.resolve_workos_org("org_1", "user-2", "member", "session_2")
    await session.resolve_workos_org("org_1", "user-1", "member", "session_3")  # taken out of the company, and let in again
    assert [(user, role) for user, _, role in written] == [("user-1", "admin"), ("user-1", "member"), ("user-2", "member"), ("user-1", "member")]


@pytest.mark.anyio
async def test_a_row_that_could_not_be_written_does_not_count_as_written(rows, monkeypatch):
    written, _, conn = rows
    monkeypatch.setattr(conn, "down", True, raising=False)
    with pytest.raises(ConnectionError):
        await session.resolve_workos_org("org_1", "user-1", "admin", "session_1")
    monkeypatch.setattr(conn, "down", False)
    await session.resolve_workos_org("org_1", "user-1", "admin", "session_1")
    assert len(written) == 1

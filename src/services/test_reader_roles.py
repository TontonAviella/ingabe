"""Who reads the questions of a telecom tower: the owner, the operations manager or the field technician."""

import pytest

from src.services import reader_roles


class _Conn:
    """users.asset_role, as reader_roles reads and writes it."""

    def __init__(self, role=None, account=True):
        self.role, self.account = role, account

    async def fetchval(self, sql, _user):
        assert "asset_role" in sql
        return self.role

    async def execute(self, sql, _user, value):
        assert "asset_role" in sql
        self.role = value
        return "UPDATE 1" if self.account else "UPDATE 0"


@pytest.mark.anyio
async def test_a_role_is_saved_under_any_of_its_names_and_without_one_the_owner_reads():
    conn = _Conn()
    assert await reader_roles.role_of(conn, "u1") == "owner" and await reader_roles.saved_role(conn, "u1") is None
    assert await reader_roles.save_role(conn, "u1", "Field technician") and conn.role == "technician"
    assert await reader_roles.role_of(conn, "u1") == "technician"
    assert await reader_roles.save_role(conn, "u1", None) and conn.role is None  # cleared
    assert await reader_roles.role_of(conn, None) == "owner"  # nobody signed in
    assert not await reader_roles.save_role(_Conn(account=False), "u1", "owner")  # no account row
    # the farm's roles are gone: a name from there is none here
    for name in ("farmer", "agronomist", "insurance", "astronaut"):
        with pytest.raises(ValueError):
            await reader_roles.save_role(conn, "u1", name)


def test_the_answers_are_written_in_two_voices():
    assert {role: reader_roles.voice(role) for role in reader_roles.ASSETS} == {
        "owner": "owner", "manager": "owner", "technician": "technician"}
    assert [o["id"] for o in reader_roles.options()] == ["owner", "manager", "technician"]

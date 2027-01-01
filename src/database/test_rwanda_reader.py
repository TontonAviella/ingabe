"""The internal Rwanda connection's logins read only their approved tables (audit R1-5), and only agriculture
projects' login reads the farm caches (R1-13)."""

import contextlib
import uuid

import asyncpg
import pytest

from src.database.pool import get_async_db_connection
from src.database import rwanda_reader
from src.database.rwanda_reader import GENERAL_READER_ROLE, READER_ROLE, reader_uri

_OTHER_PEOPLES_DATA = (
    "SELECT email FROM users LIMIT 1",
    "SELECT d.district, u.internal_uuid FROM rwanda_district_boundaries d, users u LIMIT 1",  # the comma join
    "SELECT compiled_truth FROM brain_pages LIMIT 1",
    "SELECT connection_uri FROM project_postgres_connections LIMIT 1",
    "SELECT query_to_xml('SELECT * FROM user_mundiai_projects', true, false, '')",
    "SELECT * FROM ndvi_parcel_cache LIMIT 1",  # every user's parcels, no owner column
)


async def _login(industry: str) -> asyncpg.Connection:
    from src.routes.message_routes import _have_province_table

    async with get_async_db_connection() as conn:  # runs the migrations first
        await _have_province_table(conn)
    return await asyncpg.connect(reader_uri(industry).replace("?sslmode=disable", ""), ssl=False)


@pytest.mark.anyio
@pytest.mark.parametrize("industry, role", [("agriculture", READER_ROLE), ("telecom", GENERAL_READER_ROLE)])
async def test_each_login_reads_boundaries_and_nothing_private(industry, role):
    reader = await _login(industry)
    try:
        assert await reader.fetchval("SELECT current_user") == role
        assert await reader.fetchval("SELECT count(*) FROM rwanda_district_boundaries") >= 0
        assert await reader.fetchval("SELECT count(*) FROM rwanda_province_boundaries") >= 0
        for query in _OTHER_PEOPLES_DATA:
            with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
                await reader.fetch(query)
        with pytest.raises(asyncpg.exceptions.ReadOnlySQLTransactionError):
            await reader.execute("CREATE TEMP TABLE x (a int)")
    finally:
        await reader.close()


@pytest.mark.anyio
async def test_only_agriculture_reads_the_farm_caches():
    farm, grid = await _login("agriculture"), await _login("telecom")
    try:
        assert await farm.fetchval("SELECT count(*) FROM ndvi_cell_cache") >= 0
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await grid.fetch("SELECT * FROM ndvi_cell_cache LIMIT 1")
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await grid.fetch("SELECT * FROM drought_cache LIMIT 1")
    finally:
        await farm.close()
        await grid.close()


@pytest.mark.anyio
async def test_no_login_is_shown_the_crop_classification_table():
    """Its job was removed and it holds no rows; Sage queried it step after step because it was listed."""
    from src.database.rwanda_reader import INTERNAL_RWANDA_ALLOWED_TABLES

    assert "crop_classification_cache" not in INTERNAL_RWANDA_ALLOWED_TABLES
    farm = await _login("agriculture")
    try:
        with pytest.raises(asyncpg.exceptions.InsufficientPrivilegeError):
            await farm.fetch("SELECT * FROM crop_classification_cache LIMIT 1")
        listed = await farm.fetch(
            "SELECT table_name FROM information_schema.tables WHERE table_name = 'crop_classification_cache'")
        assert listed == []  # the list Sage is shown is read through this login
    finally:
        await farm.close()


@pytest.mark.anyio
@pytest.mark.parametrize("industry, role", [("agriculture", READER_ROLE), ("telecom", GENERAL_READER_ROLE)])
async def test_internal_connections_log_in_as_their_industrys_reader(industry, role):
    from src.routes.message_routes import (
        RWANDA_INTERNAL_CONNECTION_NAME,
        _ensure_rwanda_postgis_connection,
        validate_internal_rwanda_query,
    )

    project_id = f"P{uuid.uuid4().hex[:11]}"
    async with get_async_db_connection() as conn:
        await conn.execute("INSERT INTO user_mundiai_projects (id, owner_uuid, maps, industry) VALUES ($1, "
                           "'00000000-0000-0000-0000-000000000000', '{}', $2)", project_id, industry)
        connection_id = await _ensure_rwanda_postgis_connection(conn, project_id, "00000000-0000-0000-0000-000000000000")
        row = await conn.fetchrow("SELECT connection_uri, connection_name FROM project_postgres_connections WHERE id = $1",
                                  connection_id)
    assert row["connection_uri"].startswith(f"postgresql://{role}:")
    assert row["connection_name"] == RWANDA_INTERNAL_CONNECTION_NAME == "Rwanda data (internal)"
    validate_internal_rwanda_query("SELECT * FROM rwanda_district_boundaries", industry)
    if industry != "agriculture":
        from fastapi import HTTPException

        with pytest.raises(HTTPException):
            validate_internal_rwanda_query("SELECT * FROM ndvi_cell_cache", industry)


@pytest.mark.parametrize("role", rwanda_reader.READER_ROLES)
def test_a_restored_database_gives_each_login_its_tables_and_no_other(role):
    """A backup holds the tables, not who may read them (scripts/restore.sh)."""
    mine = [line for line in rwanda_reader.rights() if role in line.replace(";", " ").split() or f"'{role}'" in line]
    given = {line.split("GRANT SELECT ON public.")[1].split()[0] for line in mine if "GRANT SELECT" in line}
    assert given == rwanda_reader.tables_of_role(role) and len(given) > 5
    assert not [line for line in mine if "ALL TABLES" in line or "INSERT" in line or "UPDATE" in line]
    assert any("default_transaction_read_only = on" in line for line in mine)
    # a login that is there already is the running app's too: its password is set only when it is made
    with_password = [line for line in mine if "PASSWORD" in line]
    assert len(with_password) == 1 and with_password[0].startswith("DO $$ BEGIN IF NOT EXISTS")


@pytest.mark.anyio
@pytest.mark.parametrize("missing", [True, False])
async def test_the_table_of_provinces_is_made_only_where_it_is_missing(missing):
    """Every question made it anew; of two at the same moment the database refused one."""
    from src.routes.message_routes import _have_province_table

    said = []

    class Conn:
        async def fetchval(self, sql):
            return missing

        async def execute(self, sql):
            said.append(" ".join(sql.split())[:40])

        def transaction(self):
            return contextlib.nullcontext()

    await _have_province_table(Conn())
    assert len(said) == (2 + len(rwanda_reader.READER_ROLES) if missing else 0)
    assert all(line.startswith("SELECT pg_advisory_xact_lock") for line in said[:1])  # of two at once the second waits

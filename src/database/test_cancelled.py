"""A request that is cancelled gives its database connection back, at whatever moment that happens. Until 2027-01-01 one cancelled
while its connection was being opened or given back kept it for ever; ten of those, and the app stood still."""

import asyncio

import asyncpg
import pytest

from src.database import pool


@pytest.fixture
def one_connection(monkeypatch):
    """A way to run a check on a pool of a single connection, as the app's own pool is used."""
    async def run(check):
        single = await asyncpg.create_pool(dsn=pool._build_postgres_url(), min_size=1, max_size=1)

        async def the_pool():
            return single
        monkeypatch.setattr(pool, "IS_RUNNING_PYTEST", False)
        monkeypatch.setattr(pool, "_get_async_connection_pool", the_pool)
        try:
            await check(single)
        finally:
            single.terminate()  # close() would wait for ever for a connection that never came back
    return run


def _who():
    return pool.BorrowingConnection("test.cancelled", user_id="00000000-0000-0000-0000-000000000001", partner_id="p")


async def _free(single):
    """The one connection is there again, and says nothing of who had it before."""
    async with asyncio.timeout(5), single.acquire() as conn:
        assert not await conn.fetchval("SELECT current_setting('app.user_id', true)")
        assert not await conn.fetchval("SELECT current_setting('app.partner_id', true)")


@pytest.mark.anyio
async def test_cancelled_at_every_moment_the_connection_comes_back(one_connection):
    async def check(single):
        cut = whole = 0
        for step in range(400):  # each step lets the request go one turn of the loop further before it is cancelled
            asking = asyncio.create_task(_who().fetchval("SELECT 7"))
            for _ in range(step):
                await asyncio.sleep(0)
            asking.cancel()
            try:
                assert await asking == 7
                whole += 1
            except asyncio.CancelledError:
                cut += 1
            await _free(single)
            if whole == 3:
                break
        assert cut and whole
    await one_connection(check)


@pytest.mark.anyio
@pytest.mark.parametrize("words", ["set_config('app.user_id'", "set_config('app.partner_id'", "RESET app.user_id"])
async def test_cancelled_while_it_is_opened_or_given_back(one_connection, monkeypatch, words):
    async def check(single):
        real, reached = asyncpg.Connection.execute, asyncio.Event()

        async def slow(self, query, *args, **options):
            if words in query:
                reached.set()
                await asyncio.sleep(30)
            return await real(self, query, *args, **options)
        with monkeypatch.context() as patched:
            patched.setattr(asyncpg.Connection, "execute", slow)
            asking = asyncio.create_task(_who().fetchval("SELECT 7"))
            await asyncio.wait_for(reached.wait(), 5)
            asking.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asking
        await _free(single)
    await one_connection(check)


@pytest.mark.anyio
async def test_a_connection_the_database_ended_is_replaced(one_connection):
    async def check(single):
        with pytest.raises(asyncpg.PostgresError):
            await _who().fetchval("SELECT pg_terminate_backend(pg_backend_pid())")
        await _free(single)
    await one_connection(check)

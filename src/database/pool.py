"""Async connection pool management for the primary (write) and read-replica databases.

All runtime database access should use the helpers exported here:

* ``get_async_db_connection()`` — write connection
* ``get_async_read_connection()`` — read-only connection (replica or primary)
* ``async_conn(span_name)`` — write connection with OpenTelemetry span
* ``async_read_conn(span_name)`` — read connection with OpenTelemetry span
"""

from __future__ import annotations

import asyncio
import os
import sys
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from typing import Any, AsyncIterator, Optional

import asyncpg
from opentelemetry import trace

IS_RUNNING_PYTEST = "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ

_async_connection_pool: Optional[asyncpg.Pool] = None
_async_pool_lock = asyncio.Lock()

_async_read_pool: Optional[asyncpg.Pool] = None
_async_read_pool_lock = asyncio.Lock()

tracer = trace.get_tracer(__name__)


def _configured_pool_size(env_name: str) -> int:
    """Keep each worker's pool within the shared Postgres connection budget."""
    return max(2, int(os.environ.get(env_name, "10")))


# How long a request waits for a free connection. Nothing that holds one may ask for a second (test_one_connection.py), so
# connections always come back; should one ever not, those who wait get an error instead of an app that stands still.
CONNECTION_WAIT_S = 30.0


# ---------------------------------------------------------------------------
# DSN builder
# ---------------------------------------------------------------------------

def _build_postgres_url(host: Optional[str] = None, port: Optional[str] = None) -> str:
    """Build a PostgreSQL DSN from environment variables."""
    from urllib.parse import quote_plus

    user = os.environ["POSTGRES_USER"]
    password = quote_plus(os.environ["POSTGRES_PASSWORD"])
    h = host or os.environ["POSTGRES_HOST"]
    p = port or os.environ.get("POSTGRES_PORT", "5432")
    db = os.environ["POSTGRES_DB"]
    return f"postgresql://{user}:{password}@{h}:{p}/{db}"


# ---------------------------------------------------------------------------
# Pool getters (double-checked locking)
# ---------------------------------------------------------------------------

async def _get_async_connection_pool() -> asyncpg.Pool:
    global _async_connection_pool
    if _async_connection_pool is None:
        async with _async_pool_lock:
            if _async_connection_pool is None:
                _pool_max = _configured_pool_size("DB_POOL_MAX_SIZE")
                _async_connection_pool = await asyncpg.create_pool(
                    dsn=_build_postgres_url(),
                    min_size=2,
                    max_size=_pool_max,
                )
    return _async_connection_pool  # type: ignore[return-value]


async def _get_async_read_pool() -> asyncpg.Pool:
    """Return the read-replica pool, or the primary pool when no replica is configured."""
    read_host = os.environ.get("POSTGRES_READ_HOST")
    if not read_host:
        return await _get_async_connection_pool()

    global _async_read_pool
    if _async_read_pool is None:
        async with _async_read_pool_lock:
            if _async_read_pool is None:
                read_port = os.environ.get(
                    "POSTGRES_READ_PORT",
                    os.environ.get("POSTGRES_PORT", "5432"),
                )
                _read_pool_max = _configured_pool_size("DB_READ_POOL_MAX_SIZE")
                _async_read_pool = await asyncpg.create_pool(
                    dsn=_build_postgres_url(host=read_host, port=read_port),
                    min_size=2,
                    max_size=_read_pool_max,
                )
    return _async_read_pool  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Connection context managers
# ---------------------------------------------------------------------------

class AsyncDatabaseConnection:
    """Context-manager that yields an *exclusive* asyncpg connection.

    Set ``readonly=True`` to route to the read replica when configured.
    """

    def __init__(
        self,
        span_name: Optional[str] = None,
        readonly: bool = False,
        user_id: Optional[str] = None,
        partner_id: Optional[str] = None,
        role: Optional[str] = None,
    ):
        self.conn: Optional[asyncpg.Connection] = None
        self._pool: Optional[asyncpg.Pool] = None
        self.span: Optional[trace.Span] = None
        self.span_name: Optional[str] = span_name
        self.readonly: bool = readonly
        self.user_id: Optional[str] = user_id
        self.partner_id: Optional[str] = partner_id
        self.role: Optional[str] = role

    async def __aenter__(self) -> asyncpg.Connection:
        current_span = trace.get_current_span()
        if current_span.is_recording():
            self.span = tracer.start_span(self.span_name or "asyncpg")

        if IS_RUNNING_PYTEST:
            self.conn = await asyncpg.connect(_build_postgres_url())
        else:
            if self.readonly:
                self._pool = await _get_async_read_pool()
            else:
                self._pool = await _get_async_connection_pool()
            self.conn = await self._pool.acquire(timeout=CONNECTION_WAIT_S)
        try:
            await self._say_who()
        except BaseException:  # also a cancelled request: __aexit__ does not run for it, and the pool must have its place back
            self._end()
            raise
        return self.conn

    async def _say_who(self) -> None:
        assert self.conn is not None
        # Set RLS context so row-level security policies can filter by user.
        # is_local=false (session-level) so settings persist across implicit
        # transactions in asyncpg. With true the value is lost after execute().
        if self.user_id:
            await self.conn.execute(
                "SELECT set_config('app.user_id', $1, false)", self.user_id
            )
        if self.partner_id:
            await self.conn.execute(
                "SELECT set_config('app.partner_id', $1, false)", self.partner_id
            )
        if self.role:
            await self.conn.execute(
                "SELECT set_config('app.role', $1, false)", self.role
            )
        industry = _request_industry.get()
        if industry:
            await self.conn.execute(
                "SELECT set_config('app.industry', $1, false)", industry
            )

    def _end(self) -> None:
        """Ends the connection at once, without waiting for it; the pool then has its place back and opens a new one there."""
        with suppress(asyncpg.InterfaceError):  # it ended by itself, and has left the pool already
            if self.conn is not None:
                self.conn.terminate()
        if self.span:
            self.span.end()

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        assert self.conn is not None
        if self._pool is None:  # a test's own connection
            await self.conn.close()
        else:
            # Always reset ALL GUCs before returning to pool, regardless
            # of which ones this request set. A previous request may have
            # set partner_id on this connection; leaving it is a data leak.
            try:
                await self.conn.execute(
                    "RESET app.user_id; RESET app.partner_id; RESET app.role; RESET app.industry"
                )
            except BaseException as error:  # broken, or the request was cancelled just now: it may still say whose it was
                self._end()
                if not isinstance(error, Exception):
                    raise
                return
            await self._pool.release(self.conn)
        if self.span:
            self.span.end()


# ---------------------------------------------------------------------------
# Public convenience helpers
# ---------------------------------------------------------------------------

# The industry of the project the current request works for (set once per Sage turn or tool call). Every
# connection opened while it is set carries it as app.industry, which Brain's row-level security reads, so no
# individual query can forget it. Each asyncio task has its own copy, so turns never see each other's.
_request_industry: ContextVar[Optional[str]] = ContextVar("request_industry", default=None)


def set_request_industry(industry: Optional[str]) -> None:
    """Scope every connection opened from now on in this task (and tasks it starts) to one industry."""
    _request_industry.set(industry)


def get_request_industry() -> Optional[str]:
    """The industry set for the current request, or None outside a Sage turn or tool call."""
    return _request_industry.get()


def get_async_db_connection(
    user_id: Optional[str] = None,
    partner_id: Optional[str] = None,
    role: Optional[str] = None,
) -> AsyncDatabaseConnection:
    """Return a write connection to the primary database."""
    return AsyncDatabaseConnection(
        user_id=user_id, partner_id=partner_id, role=role,
    )


def get_async_read_connection(
    user_id: Optional[str] = None,
    partner_id: Optional[str] = None,
    role: Optional[str] = None,
) -> AsyncDatabaseConnection:
    """Return a read-only connection routed to the replica (or primary)."""
    return AsyncDatabaseConnection(
        readonly=True, user_id=user_id, partner_id=partner_id, role=role,
    )


def async_conn(
    span_name: Optional[str] = None,
    user_id: Optional[str] = None,
    partner_id: Optional[str] = None,
    role: Optional[str] = None,
) -> AsyncDatabaseConnection:
    """Write connection with OpenTelemetry span."""
    return AsyncDatabaseConnection(
        f"pg {span_name}", user_id=user_id, partner_id=partner_id, role=role,
    )


def async_read_conn(
    span_name: Optional[str] = None,
    user_id: Optional[str] = None,
    partner_id: Optional[str] = None,
    role: Optional[str] = None,
) -> AsyncDatabaseConnection:
    """Read-only connection with OpenTelemetry span, routed to the replica."""
    return AsyncDatabaseConnection(
        f"pg:ro {span_name}", readonly=True,
        user_id=user_id, partner_id=partner_id, role=role,
    )


class BorrowingConnection:
    """A connection for work that waits for other things in between: one of Sage's tools asking satellites, weather services or a
    model. It holds nothing. Each statement borrows a connection from the pool and gives it back; a transaction keeps one for as
    long as it lasts.

    Such work used to hold one connection from start to end and ask for a second to save its answer. Ten chats at once then held
    all ten and waited for an eleventh, and the whole app stood still (found 2027-01-01).
    """

    def __init__(self, span_name: Optional[str] = None, user_id: Optional[str] = None, partner_id: Optional[str] = None):
        self._span_name, self._user_id, self._partner_id = span_name, user_id, partner_id
        self._kept: Optional[asyncpg.Connection] = None  # the transaction's own

    @asynccontextmanager
    async def _one(self) -> AsyncIterator[asyncpg.Connection]:
        if self._kept is not None:
            yield self._kept
        else:
            async with async_conn(self._span_name, user_id=self._user_id, partner_id=self._partner_id) as conn:
                yield conn

    async def fetch(self, query: str, *args: Any, **options: Any) -> list[asyncpg.Record]:
        async with self._one() as conn:
            return await conn.fetch(query, *args, **options)

    async def fetchrow(self, query: str, *args: Any, **options: Any) -> Optional[asyncpg.Record]:
        async with self._one() as conn:
            return await conn.fetchrow(query, *args, **options)

    async def fetchval(self, query: str, *args: Any, **options: Any) -> Any:
        async with self._one() as conn:
            return await conn.fetchval(query, *args, **options)

    async def execute(self, query: str, *args: Any, **options: Any) -> str:
        async with self._one() as conn:
            return await conn.execute(query, *args, **options)

    async def executemany(self, command: str, args: Any, **options: Any) -> None:
        async with self._one() as conn:
            await conn.executemany(command, args, **options)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        before = self._kept
        async with self._one() as conn, conn.transaction():
            self._kept = conn
            try:
                yield
            finally:
                self._kept = before


# ---------------------------------------------------------------------------
# Synchronous connection (for thread-pool work in FastAPI endpoints)
# ---------------------------------------------------------------------------

from contextlib import contextmanager


@contextmanager
def get_sync_db_connection(
    user_id: Optional[str] = None,
    partner_id: Optional[str] = None,
    role: Optional[str] = None,
):
    """Yield a synchronous psycopg2 connection using the same env vars as the async pool.

    Intended for ``run_in_executor`` blocks where async connections are unavailable.
    The connection is auto-closed on exit.
    """
    import psycopg2

    conn = psycopg2.connect(dsn=_build_postgres_url())
    try:
        with conn.cursor() as cur:
            if user_id:
                cur.execute("SELECT set_config('app.user_id', %s, false)", (user_id,))
            if partner_id:
                cur.execute("SELECT set_config('app.partner_id', %s, false)", (partner_id,))
            if role:
                cur.execute("SELECT set_config('app.role', %s, false)", (role,))
            if _request_industry.get():
                cur.execute("SELECT set_config('app.industry', %s, false)", (_request_industry.get(),))
            conn.commit()
        yield conn
    finally:
        conn.close()

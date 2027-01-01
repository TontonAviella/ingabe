"""src/time_limit.py: a time limit that never loses a cancellation."""

import asyncio
import pathlib

import asyncpg
import pytest

from src.routes import websocket
from src.time_limit import within

SRC = pathlib.Path(__file__).parent


@pytest.mark.anyio
async def test_the_result_or_the_limit():
    async def seven(after):
        await asyncio.sleep(after)
        return 7
    assert await within(seven(0), 1) == 7 and await within(seven(0), None) == 7
    with pytest.raises(TimeoutError):
        await within(seven(5), 0.01)


@pytest.mark.anyio
async def test_told_to_stop_in_the_instant_the_work_is_done():
    async def quick():
        asyncio.get_running_loop().call_soon(task.cancel)
        return 7

    async def for_ever():
        while True:
            await within(quick(), 10)
            await asyncio.sleep(60)
    task = asyncio.create_task(for_ever())
    done, _ = await asyncio.wait({task}, timeout=1)
    task.cancel()
    assert done and task.cancelled()


@pytest.mark.anyio
async def test_the_listener_stops_though_its_connection_is_made_in_the_same_instant(monkeypatch):
    class Listening:
        async def add_listener(self, *_):
            return None

        async def close(self):
            return None

    async def connect(_):
        asyncio.get_running_loop().call_soon(task.cancel)
        return Listening()
    monkeypatch.setattr(asyncpg, "connect", connect)
    task = asyncio.create_task(websocket._chat_pg_listener("nowhere"))
    done, _ = await asyncio.wait({task}, timeout=1)
    task.cancel()
    assert done and task.cancelled()


def test_nobody_uses_the_call_that_forgets():
    """On Python 3.11. When the app runs on 3.12 or newer this rule can go."""
    found = [str(file.relative_to(SRC)) for file in SRC.rglob("*.py")
             if not file.name.startswith("test_") and "asyncio.wait_for(" in file.read_text()]
    assert found == []

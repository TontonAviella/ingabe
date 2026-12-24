"""Work whose result everybody who asked waits for, and a lock kept while work goes on (src/services/background_jobs.py)."""

from __future__ import annotations

import asyncio

import pytest
from redis.exceptions import ConnectionError as RedisAway
from redis.exceptions import LockNotOwnedError

from src.services import background_jobs


@pytest.mark.asyncio
async def test_a_job_that_cannot_start_leaves_none_behind():
    """Asked for from a thread it was written down as running, and nothing ran: the list said "making" until the app was started again
    (2026-12-24)."""
    async def work(_):
        return None

    with pytest.raises(RuntimeError):
        await asyncio.to_thread(background_jobs.start, "from a thread", work)
    assert background_jobs.status("from a thread") is None


@pytest.mark.asyncio
async def test_shared_work_runs_once_and_everybody_gets_what_came_of_it():
    runs, go = [], asyncio.Event()

    async def work():
        runs.append(1)
        await go.wait()
        if len(runs) == 1:
            raise ValueError("no answer")
        return "an answer"

    asked = [asyncio.create_task(background_jobs.shared("k", work)) for _ in range(3)]
    await asyncio.sleep(0)
    asked[0].cancel()  # the one who started it has left
    await asyncio.sleep(0)
    go.set()
    left, *others = await asyncio.gather(*asked, return_exceptions=True)
    assert isinstance(left, asyncio.CancelledError) and [str(why) for why in others] == ["no answer"] * 2
    assert await background_jobs.shared("k", work) == "an answer" and len(runs) == 2  # an error is not kept


@pytest.mark.asyncio
async def test_nobody_waits_for_shared_work_longer_than_they_want_to():
    runs, go = [], asyncio.Event()

    async def work():
        runs.append(1)
        await go.wait()
        return "an answer"

    for _ in range(2):
        with pytest.raises(TimeoutError):
            await background_jobs.shared("k", work, 0.01)
    go.set()
    assert await background_jobs.shared("k", work, 1) == "an answer" and len(runs) == 1


class _Lock:
    """The two things a run does to its lock, and how often. `trouble`: what the first of each gets for an answer."""

    def __init__(self, trouble: Exception | None):
        self.renewed, self.released, self.trouble = 0, 0, trouble

    async def reacquire(self):
        self.renewed += 1
        if self.trouble and self.renewed == 1:
            raise self.trouble

    async def release(self):
        self.released += 1
        if self.trouble:
            raise self.trouble


@pytest.mark.asyncio
@pytest.mark.parametrize("trouble", [None, RedisAway("Connection refused")], ids=["none", "Redis is away for a moment"])
async def test_a_lock_is_kept_while_the_work_goes_on_and_let_go_after(trouble):
    lock = _Lock(trouble)
    async with asyncio.timeout(5), background_jobs.holding(lock, 0.03, "a run"):
        while lock.renewed < 3:
            await asyncio.sleep(0.01)
    assert lock.released == 1
    renewed = lock.renewed
    await asyncio.sleep(0.05)
    assert lock.renewed == renewed


@pytest.mark.asyncio
async def test_a_lock_that_is_lost_is_left_to_whoever_holds_it():
    lock = _Lock(LockNotOwnedError("Cannot reacquire a lock that's no longer owned"))
    async with background_jobs.holding(lock, 0.03, "a run"):
        await asyncio.sleep(0.1)
    assert lock.renewed == 1


@pytest.mark.anyio
async def test_work_that_ran_out_of_its_own_time_is_not_taken_for_still_running():
    async def work():
        raise TimeoutError("a worker did not answer")

    with pytest.raises(TimeoutError) as why:
        await background_jobs.shared("own", work, 5)
    assert not isinstance(why.value, background_jobs.StillRunning)

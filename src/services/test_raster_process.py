"""Raster reads in a worker process do not stall the app's event loop (2026-10-07).

rasterio holds the GIL during part of a remote read, so asyncio.to_thread did not protect the loop:
one WaPOR point read held it for ~2.5 s. `sum(range(n))` stands in for that read here: it holds the
GIL in C for its whole run, like the read does.
"""

from __future__ import annotations

import asyncio
import multiprocessing
import os
import signal
import time
from concurrent.futures.process import BrokenProcessPool

import psutil
import pytest

from src.services import raster_process

GIL_HOLD_START = 60_000_000  # ~0.3-2 s of C code holding the GIL, depending on the machine


def _worst_loop_delay(blocking_call) -> float:
    """Seconds the event loop woke up late, at worst, while blocking_call ran in a thread."""
    async def watch() -> float:
        work = asyncio.ensure_future(asyncio.to_thread(blocking_call))
        worst = 0.0
        while not work.done():
            started = time.monotonic()
            await asyncio.sleep(0.02)
            worst = max(worst, time.monotonic() - started - 0.02)
        await work
        return worst

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(watch())
    finally:
        loop.close()


def _work_that_holds_the_gil(at_least: float = 0.5) -> tuple[range, float]:
    """A sum long enough to block the loop for `at_least` seconds on this machine: a fixed size took
    0.34 s on a fast CI runner and the test failed before it measured anything."""
    n = GIL_HOLD_START
    for _ in range(5):
        work = range(n)
        delay = _worst_loop_delay(lambda: sum(work))
        if delay > at_least:
            break
        n *= 2
    return work, delay


def test_work_runs_in_another_process_and_returns():
    assert raster_process.run(os.getpid) != os.getpid()
    assert raster_process.run(sum, [1, 2, 3]) == 6


def test_an_exception_comes_back_to_the_caller():
    with pytest.raises(ValueError):
        raster_process.run(int, "not a number")


def test_a_worker_that_dies_is_replaced():
    with pytest.raises(BrokenProcessPool):
        raster_process.run(os._exit, 1)
    assert raster_process.run(sum, [2, 2]) == 4


def _use_the_pool_then_return(answer_pipe) -> None:
    """A stand-in for a Dagster run: a spawned child that reads through the pool and finishes."""
    answer_pipe.send(raster_process.run(os.getpid))
    answer_pipe.close()


def _gone(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def test_a_child_process_that_used_the_pool_exits():
    """2026-12-01: every Dagster run that read rasters hung for ever after succeeding (~330 MB each)."""
    ctx = multiprocessing.get_context("spawn")
    ours, theirs = ctx.Pipe()
    child = ctx.Process(target=_use_the_pool_then_return, args=(theirs,))
    child.start()
    worker = ours.recv()
    child.join(timeout=30)
    if child.is_alive():
        child.kill()
        psutil.Process(worker).kill()
    assert child.exitcode == 0
    deadline = time.monotonic() + 10
    while not _gone(worker) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert _gone(worker)


def test_workers_exit_when_their_parent_is_killed():
    """2026-12-01: runs killed for memory left their workers behind, ~170 MB each, until the container filled."""
    ctx = multiprocessing.get_context("spawn")
    ours, theirs = ctx.Pipe()
    child = ctx.Process(target=_hold_the_pool, args=(theirs,))
    child.start()
    worker = ours.recv()
    assert child.pid is not None
    os.kill(child.pid, signal.SIGKILL)
    child.join(timeout=10)
    deadline = time.monotonic() + raster_process.PARENT_CHECK_S * 5
    while not _gone(worker) and time.monotonic() < deadline:
        time.sleep(0.2)
    alive = not _gone(worker)
    if alive:
        psutil.Process(worker).kill()
    assert not alive


def _hold_the_pool(answer_pipe) -> None:
    answer_pipe.send(raster_process.run(os.getpid))
    time.sleep(60)  # killed by the test long before this ends


def test_the_loop_keeps_running_while_a_worker_holds_its_own_gil():
    raster_process.run(sum, [])  # start the workers first: spawning is not what is measured
    work, in_thread = _work_that_holds_the_gil()
    in_worker = _worst_loop_delay(lambda: raster_process.run(sum, work))
    assert in_thread > 0.5  # the stand-in really holds the GIL
    assert in_worker < 0.2

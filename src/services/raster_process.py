"""Remote raster reads run in a separate process.

rasterio 1.4 holds the GIL during part of every read of a remote COG: one WaPOR point read held the
app's event loop for ~2.5 s even inside asyncio.to_thread, and an insurance report's WaPOR reads for
10-24 s (measured in mundi-app on 2026-10-07; GDAL's own Python bindings did not hold it, at 0.03 s).
The app answers every user from one event loop, so everyone waited. Reads that go over the network
therefore run in a small pool of worker processes: the calling thread waits on the result without
holding the GIL, and the loop keeps running.

A function run here must be defined at module level (it is pickled by name), take and return
picklable values (numbers, strings, numpy arrays, rasterio Affine), and do no logging of its own:
it returns what happened and the caller logs it.

The workers must never outlive the process that started them (found 2026-12-01 on the server: a dozen
leftover workers, ~170 MB each, filled the Dagster container's 2 GB and every job was killed at start):
- A Dagster run is itself a multiprocessing child. When its work is done, multiprocessing joins the
  child's own children before Python's pool shutdown has run, so the run waited for ever on workers
  that were waiting for work. The pool is therefore shut down by a multiprocessing finalizer, which
  runs before that join.
- A run killed by the kernel (out of memory) leaves its workers behind. Each worker therefore watches
  its parent and exits when it is gone.
"""

from __future__ import annotations

import importlib
import multiprocessing
import os
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from multiprocessing import util as mp_util
from typing import Any, Callable, TypeVar

T = TypeVar("T")

# Each worker holds rasterio, numpy and GDAL (~110 MB, measured 2026-10-07). Started on first use.
WORKERS = 3
# A read is bounded by its own GDAL limits (gdal_http.GDAL_HTTP_TIMEOUTS); this only stops a caller
# waiting for ever on a worker that is wedged.
WAIT_LIMIT_S = 180.0
# How often a worker checks that the process that started it is still there.
PARENT_CHECK_S = 2.0
# What GDAL may keep of the files a worker read. Left alone it is 5% of the machine's memory for each: over 1 GB on the server, where
# three such workers took a 2 GB container to its limit (2026-12-24). A window is read once, so little of it is ever used again.
GDAL_CACHE_MB = "128"

_pool: ProcessPoolExecutor | None = None
_pool_lock = threading.Lock()


def _watch_parent(parent_pid: int) -> None:
    while True:
        time.sleep(PARENT_CHECK_S)
        if os.getppid() != parent_pid:  # the parent died and this worker was handed to another process
            os._exit(0)


def _worker_start(parent_pid: int) -> None:
    os.environ.setdefault("GDAL_CACHEMAX", GDAL_CACHE_MB)  # read by GDAL at its first use, which comes after this
    threading.Thread(target=_watch_parent, args=(parent_pid,), daemon=True, name="raster-parent-watch").start()


def _shutdown() -> None:
    """Stop the workers; run before multiprocessing joins this process's children at exit."""
    global _pool
    with _pool_lock:
        pool, _pool = _pool, None
    if pool is not None:
        pool.shutdown(wait=True, cancel_futures=True)


def fresh() -> None:
    """Stop the workers at once, a wedged one too; the next call starts new ones. For a job that is alone in its process: whoever
    else waits for a worker gets BrokenProcessPool."""
    global _pool
    with _pool_lock:
        pool, _pool = _pool, None
    if pool is not None:
        workers = list((pool._processes or {}).values())
        pool.shutdown(wait=False, cancel_futures=True)
        for worker in workers:
            worker.kill()


def _executor() -> ProcessPoolExecutor:
    global _pool
    with _pool_lock:
        if _pool is None:
            # spawn, not fork: forking a process that runs threads (uvicorn, GDAL) can deadlock the child.
            _pool = ProcessPoolExecutor(
                max_workers=WORKERS, mp_context=multiprocessing.get_context("spawn"),
                initializer=_worker_start, initargs=(os.getpid(),),
            )
            # Registered here, not at import: a spawned child clears its finalizers after loading its code,
            # so one registered at import would be gone. exitpriority >= 0 runs it in multiprocessing's exit
            # function before that function joins the children (see the module docstring), and above 10 so
            # it runs before the pool's own call queue is closed (priority 10): after that, the stop
            # messages never reach the workers and shutting down waits for ever.
            mp_util.Finalize(None, _shutdown, exitpriority=100)
        return _pool


def _load(module: str) -> None:
    importlib.import_module(module)
    time.sleep(0.5)  # so that the next one goes to another worker


def warm_up(module: str) -> None:
    """Start the workers and have each load the code it will run. Left to the first question after a restart, that was 5 to 12 s
    of its wait (2026-12-24)."""
    pool = _executor()
    for each in [pool.submit(_load, module) for _ in range(WORKERS)]:
        each.result(timeout=WAIT_LIMIT_S)


def run(fn: Callable[..., T], *args: Any) -> T:
    """fn(*args) in a raster worker process; its exception, if any, is raised here.

    A pool whose worker died (killed, out of memory) is replaced for the next call; this call raises
    BrokenProcessPool. Waiting longer than WAIT_LIMIT_S raises TimeoutError.
    """
    global _pool
    pool = _executor()
    try:
        return pool.submit(fn, *args).result(timeout=WAIT_LIMIT_S)
    except BrokenProcessPool:
        with _pool_lock:
            if _pool is pool:
                _pool = None
        raise

"""Long work started by a request and finished in the background: one job per key, with its progress (`start`), or work whose
result everyone who asked waits for (`shared`).

Both live in this process only. If the app restarts, the next request starts it again; results
are kept by the caller (in object storage), not here. Work that no other process may start either holds a lock in Redis
(`holding`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator, Awaitable, Callable, Coroutine, Optional, TypeVar

from redis.exceptions import LockError, RedisError

logger = logging.getLogger(__name__)

Progress = Callable[[int, int], None]  # (parts done, parts)
T = TypeVar("T")


@dataclass(frozen=True)
class Job:
    state: str  # "running" or "failed"
    parts_done: int
    parts: int
    started: float
    error: Optional[str] = None

    @property
    def minutes_left(self) -> Optional[int]:
        if self.state != "running" or self.parts_done == 0:
            return None
        per_part = (time.time() - self.started) / self.parts_done
        return max(1, round(per_part * (self.parts - self.parts_done) / 60))


_jobs: dict[str, Job] = {}


def stop_me_first() -> None:
    """For a process of its own doing background work: short of memory, the system stops it, not the app."""
    if os.path.exists("/proc/self/oom_score_adj"):
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")


def status(key: str) -> Optional[Job]:
    """The running or failed job for this key; None when there is none (never started, or finished)."""
    return _jobs.get(key)


def room_for(key: str, most: int) -> bool:
    """Whether fewer than `most` pieces of work of this kind (the key up to its first colon) go on."""
    kind = key.partition(":")[0] + ":"
    jobs = sum(one.startswith(kind) and job.state == "running" for one, job in _jobs.items())
    return jobs + sum(one.startswith(kind) and not task.done() for one, task in _shared.items()) < most


def start(key: str, work: Callable[[Progress], Awaitable[None]]) -> Job:
    """Run `work` in the background once per key; a job already running is returned as it is."""
    current = _jobs.get(key)
    if current is not None and current.state == "running":
        return current
    loop = asyncio.get_running_loop()  # before anything is written down: off the loop nothing would run, and the job would "run" for ever
    started = time.time()
    _jobs[key] = Job(state="running", parts_done=0, parts=1, started=started)

    def progress(done: int, parts: int) -> None:
        _jobs[key] = Job(state="running", parts_done=done, parts=parts, started=started)

    async def run() -> None:
        try:
            await work(progress)
            _jobs.pop(key, None)
        except Exception as exc:  # the caller shows the failure; the next request may start it again
            logger.exception("background job %s failed", key)
            last = _jobs.get(key)
            _jobs[key] = Job(state="failed", parts_done=last.parts_done if last else 0,
                             parts=last.parts if last else 1, started=started, error=str(exc)[:200])

    loop.create_task(run())
    return _jobs[key]


_shared: dict[str, asyncio.Task[Any]] = {}


class StillRunning(TimeoutError):
    """The shared work goes on; an error of the work itself, a TimeoutError too, comes as it is."""


async def shared(key: str, work: Callable[[], Coroutine[Any, Any, T]], wait_s: Optional[float] = None, most: Optional[int] = None) -> T:
    """What `work` gives, or its error: run once for however many ask while it runs. It goes on when one who asked has left.
    With `wait_s` nobody waits longer than that (StillRunning), and whoever asks next finds the same work further on. With `most` no
    more of its kind (room_for) go on at once: the next waits for its turn in that time, and who has left never takes one."""
    until = None if wait_s is None else time.monotonic() + wait_s
    while (task := _shared.get(key)) is None or task.done():
        if most is None or room_for(key, most):
            task = _shared[key] = asyncio.get_running_loop().create_task(work())
            task.add_done_callback(lambda done: _shared.pop(key, None) if _shared.get(key) is done else None)
            break
        if until is not None and time.monotonic() >= until:
            raise StillRunning()
        await asyncio.sleep(0.1)
    done, _ = await asyncio.wait({task}, timeout=None if until is None else max(0.0, until - time.monotonic()))
    if not done:
        raise StillRunning()
    return task.result()


@contextlib.asynccontextmanager
async def holding(lock: Any, ttl_s: float, what: str) -> AsyncIterator[None]:
    """Keeps an acquired Redis lock while the work inside goes on, however long that takes, and releases it after. `ttl_s`: the
    lock's own time, after which another worker may take over from one that stopped."""
    async def renew() -> None:
        while True:
            await asyncio.sleep(ttl_s / 3)
            try:
                await lock.reacquire()
            except LockError:
                logger.warning("%s lost its lock; another worker may take over", what)
                return
            except RedisError as e:  # away for a moment: the lock may still be there when it is back
                logger.warning("%s could not renew its lock, and tries again: %s", what, e)

    renewing = asyncio.create_task(renew())
    try:
        yield
    finally:
        renewing.cancel()
        try:
            await lock.release()
        except LockError:
            pass  # it ran out, and is another worker's by now
        except RedisError as e:
            logger.warning("%s could not release its lock, which runs out by itself: %s", what, e)

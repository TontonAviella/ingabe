"""Reading several places from the satellite archive while somebody waits.

One place takes 5 to 40 s. Read on the app's loop that froze everybody (ten minutes for a district of 14 sectors, 2026-10-07). So
places are read in threads, a few at a time, for a limited number of them, and the answer goes out at a deadline.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Sequence

from src.services import satellite_analytics

logger = logging.getLogger(__name__)

AT_ONCE = 4


@dataclass
class Live:
    read: list[tuple[Any, dict[str, Any]]] = field(default_factory=list)  # (the place, its get_agri_stats answer)
    failed: list[tuple[Any, str]] = field(default_factory=list)  # reported, never told as "no scenes" (2026-10-07)
    not_read: list[Any] = field(default_factory=list)  # too many to read live, or not read in time


async def read_places(rows: Sequence[Any], date_from: str, date_to: str, most: int, deadline_s: float) -> Live:
    """Each row's `geom` (GeoJSON text) read by the nightly job's rule; the rows in the order given."""
    chosen = list(rows[:most])
    gate = asyncio.Semaphore(AT_ONCE)

    async def one(row: Any) -> dict[str, Any]:
        async with gate:
            return await asyncio.to_thread(satellite_analytics.get_agri_stats, geometry=json.loads(row["geom"]), date_from=date_from, date_to=date_to)

    tasks = [asyncio.create_task(one(row)) for row in chosen]
    done, pending = await asyncio.wait(tasks, timeout=deadline_s) if tasks else (set(), set())
    for task in pending:
        task.cancel()  # a read already in its thread finishes there; its result is dropped
    live = Live(not_read=list(rows[most:]))
    for task, row in zip(tasks, chosen):
        if task not in done:
            live.not_read.append(row)
            continue
        problem = task.exception() or task.result().get("error")
        if problem:
            logger.warning("Live satellite read failed: %s", problem)
            live.failed.append((row, str(problem)))
        else:
            live.read.append((row, task.result()))
    return live

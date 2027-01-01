"""Something that may take only so long."""

from __future__ import annotations

import asyncio
from typing import Awaitable, Optional, TypeVar

Result = TypeVar("Result")


async def within(work: Awaitable[Result], timeout: Optional[float]) -> Result:
    """The result of `work`, or TimeoutError after `timeout` seconds; the work is then cancelled. In the place of asyncio.wait_for,
    which on Python 3.11 forgets a cancellation that comes in the same instant as the result: a task that was told to stop went on
    for ever, and the app could not close (found 2027-01-01; Python 3.12 repairs it in this same way)."""
    async with asyncio.timeout(timeout):
        return await work

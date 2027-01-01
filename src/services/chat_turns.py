"""Whose turn it is in a chat: Sage answers one question at a time in one conversation, and within a fixed time.

The lock lasts for as long as its turn works, and only that turn frees it. Until 2027-01-01 it lasted 30 seconds whatever the turn
did and had no owner. A question that came after the 30th second was answered beside the first one; the turn that ended first freed
the other's lock and wrote "Something went wrong" under a question that was still being answered (17 of 73 answers took longer than
30 seconds). Proved as a model before it was written: one at a time, freed once, and free again within LOCK_S when the server dies.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

logger = logging.getLogger(__name__)

LOCK_S = 60  # a lock nobody renews (the server died) is gone after this
RENEW_S = 15

ANSWER_WITHIN_S = 180.0  # the longest anybody waits for Sage; none of 73 answers in the 60 days before took as long (the longest: 169 s)
WAIT_FOR_LAST_S = 5.0  # an answer is on the screen a moment before its turn has ended: a question asked in that moment waits for it
LOOK_UP_FOR_S = 130.0  # after this she looks nothing up any more and answers with what she has

# Only who holds the lock may free or renew it, and looking and doing are one step for Redis.
_FREE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end return 0"
_RENEW = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('expire', KEYS[1], ARGV[2]) end return 0"


class Busy(Exception):
    """Sage is still answering the last question in this conversation."""


def lock_key(conversation_id: int) -> str:
    """Redis lock for one conversation's turn, per database (conversation ids repeat across databases)."""
    return f"chat_lock:{os.environ.get('POSTGRES_DB', 'mundidb')}:{conversation_id}"


class Turn:
    """One question's turn, from the moment it is taken until end(). `redis`: the client, whose failures never stop an answer."""

    def __init__(self, redis: Any, conversation_id: int):
        self._redis, self._key, self._token = redis, lock_key(conversation_id), uuid.uuid4().hex
        self._started = time.monotonic()

    def take(self) -> "Turn":
        """Raises Busy when another question holds the conversation."""
        try:
            taken = self._redis.set(self._key, self._token, nx=True, ex=LOCK_S)
        except Exception:  # noqa: BLE001 - without Redis Sage still answers
            logger.warning("Redis unavailable: %s is answered without a lock", self._key)
            return self
        if not taken:
            raise Busy
        return self

    async def take_soon(self, wait_s: float | None = None) -> "Turn":
        """take(), after the turn before it when that one ends within `wait_s` (WAIT_FOR_LAST_S)."""
        until = time.monotonic() + (WAIT_FOR_LAST_S if wait_s is None else wait_s)
        while True:
            try:
                taken = self.take()
                self._started = time.monotonic()
                return taken
            except Busy:
                if time.monotonic() >= until:
                    raise
                await asyncio.sleep(0.1)

    def end(self) -> None:
        """Frees the conversation, if this turn still has it. Harmless a second time."""
        try:
            self._redis.eval(_FREE, 1, self._key, self._token)
        except Exception:  # noqa: BLE001 - it frees itself after LOCK_S
            logger.warning("Redis unavailable: %s frees itself after %d s", self._key, LOCK_S)

    @asynccontextmanager
    async def working(self) -> AsyncIterator[None]:
        """Keeps the lock while Sage works, and frees it when she is done, however she ends."""
        renewing = asyncio.create_task(self._renew())
        try:
            yield
        finally:
            renewing.cancel()
            self.end()

    async def _renew(self) -> None:
        while True:
            await asyncio.sleep(RENEW_S)
            try:
                if not self._redis.eval(_RENEW, 1, self._key, self._token, LOCK_S):
                    self._redis.set(self._key, self._token, nx=True, ex=LOCK_S)  # Redis started again: taken back, if nobody has it
            except Exception:  # noqa: BLE001 - tried again in RENEW_S
                logger.warning("Redis unavailable: %s could not be renewed", self._key)

    def left(self) -> float:
        """Seconds until this turn must have ended."""
        return max(0.0, ANSWER_WITHIN_S - (time.monotonic() - self._started))

    def look_up_left(self) -> float:
        """Seconds in which Sage may still look things up."""
        return max(0.0, LOOK_UP_FOR_S - (time.monotonic() - self._started))


def running(redis: Any, conversation_id: int) -> bool:
    """Whether Sage is answering a question in this conversation now."""
    try:
        return bool(redis.exists(lock_key(conversation_id)))
    except Exception:  # noqa: BLE001
        return False

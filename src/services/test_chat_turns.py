"""One question at a time in one chat, for as long as Sage works on it (src/services/chat_turns.py)."""

import asyncio

import pytest

from src.services import chat_turns


class Redis:
    """What the lock needs of Redis, with a clock the test turns."""

    def __init__(self):
        self.now, self.kept = 0.0, {}

    def _get(self, key):
        value, until = self.kept.get(key, (None, 0))
        return value if until > self.now else None

    def set(self, key: str, value: str, nx: bool = False, ex: int = 0):
        if nx and self._get(key) is not None:
            return None
        self.kept[key] = (value, self.now + ex)
        return True

    def exists(self, key):
        return int(self._get(key) is not None)

    def eval(self, script: str, _count: int, key: str, token: str, seconds: int = 0):
        if self._get(key) != token:
            return 0
        if script == chat_turns._FREE:
            del self.kept[key]
        else:
            self.kept[key] = (token, self.now + seconds)
        return 1


class NoRedis:
    def __getattr__(self, name):
        raise ConnectionError("no Redis")


def test_a_second_question_waits_until_the_first_is_done():
    redis = Redis()
    first = chat_turns.Turn(redis, 7).take()
    with pytest.raises(chat_turns.Busy):
        chat_turns.Turn(redis, 7).take()
    chat_turns.Turn(redis, 8).take()  # another chat
    first.end()
    chat_turns.Turn(redis, 7).take()


def test_a_question_never_frees_the_lock_of_another():
    redis = Redis()
    first = chat_turns.Turn(redis, 7).take()
    redis.now += chat_turns.LOCK_S + 1  # the server stood still; the lock ran out
    second = chat_turns.Turn(redis, 7).take()
    first.end()
    assert chat_turns.running(redis, 7)
    second.end()
    second.end()
    assert not chat_turns.running(redis, 7)


@pytest.mark.anyio
async def test_the_lock_lasts_while_she_works_however_long_that_is(monkeypatch):
    monkeypatch.setattr(chat_turns, "RENEW_S", 0.001)
    redis = Redis()
    async with chat_turns.Turn(redis, 7).take().working():
        for _ in range(20):  # twenty times 50 seconds
            redis.now += 50
            await asyncio.sleep(0.005)
            with pytest.raises(chat_turns.Busy):
                chat_turns.Turn(redis, 7).take()
    assert not chat_turns.running(redis, 7)
    await asyncio.sleep(0.005)
    assert not chat_turns.running(redis, 7)  # nothing renews it after the end


@pytest.mark.anyio
async def test_a_turn_that_fails_or_is_cancelled_frees_the_chat():
    redis = Redis()
    with pytest.raises(ValueError):
        async with chat_turns.Turn(redis, 7).take().working():
            raise ValueError
    assert not chat_turns.running(redis, 7)

    async def work():
        async with chat_turns.Turn(redis, 7).take().working():
            await asyncio.sleep(60)

    task = asyncio.create_task(work())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not chat_turns.running(redis, 7)


@pytest.mark.anyio
async def test_without_redis_sage_still_answers(monkeypatch):
    monkeypatch.setattr(chat_turns, "RENEW_S", 0.001)
    async with chat_turns.Turn(NoRedis(), 7).take().working():
        await asyncio.sleep(0.005)
    assert chat_turns.running(NoRedis(), 7) is False


def test_the_time_a_turn_has(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(chat_turns.time, "monotonic", lambda: clock[0])
    turn = chat_turns.Turn(Redis(), 7)
    assert (turn.look_up_left(), turn.left()) == (130, 180)
    clock[0] += 129
    assert turn.look_up_left() == 1
    clock[0] += 60
    assert (turn.look_up_left(), turn.left()) == (0, 0)


@pytest.mark.anyio
async def test_a_question_asked_as_the_last_answer_ends_waits_a_moment(monkeypatch):
    """The answer is on the screen before its turn has ended; the next question must not be refused in between."""
    redis = Redis()
    first = chat_turns.Turn(redis, 7).take()
    asyncio.get_running_loop().call_later(0.25, first.end)
    second = await chat_turns.Turn(redis, 7).take_soon(wait_s=2)
    assert chat_turns.running(redis, 7) and second.left() > chat_turns.ANSWER_WITHIN_S - 1  # its time begins when its turn does
    with pytest.raises(chat_turns.Busy):
        await chat_turns.Turn(redis, 7).take_soon(wait_s=0.25)

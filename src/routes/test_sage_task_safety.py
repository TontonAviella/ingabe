from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from src.routes import message_routes
from src.services import chat_turns


@pytest.mark.anyio
async def test_safe_chat_task_cancellation_clears_frontend_state(monkeypatch):
    captured: list[tuple[str, dict]] = []
    stream_events: list[dict] = []
    error_messages: list[str] = []
    freed_keys: list[str] = []

    async def cancel_task(*args, **kwargs):
        raise asyncio.CancelledError()

    async def fake_stream_token(conversation_id, token, done=False, turn_id=None):
        stream_events.append(
            {
                "conversation_id": conversation_id,
                "token": token,
                "done": done,
                "turn_id": turn_id,
            }
        )

    async def fake_notify_error(conversation_id, error_message):
        error_messages.append(error_message)

    def fake_capture_for_session(event, session, properties):
        captured.append((event, properties))

    class FakeRedis:
        def eval(self, script, count, key, *args):
            freed_keys.append(key)

    monkeypatch.setattr(message_routes, "process_chat_interaction_task", cancel_task)
    monkeypatch.setattr(message_routes, "kue_stream_token", fake_stream_token)
    monkeypatch.setattr(message_routes, "kue_notify_error", fake_notify_error)
    monkeypatch.setattr(message_routes, "capture_for_session", fake_capture_for_session)
    monkeypatch.setattr(message_routes, "redis", FakeRedis())

    conversation = SimpleNamespace(id=123)

    with pytest.raises(asyncio.CancelledError):
        await message_routes.process_chat_interaction_task_safely(
            request=None,
            map_id="Mtest",
            session=object(),
            user_id="user-1",
            chat_args=None,
            map_state=None,
            conversation=conversation,
            system_prompt_provider=None,
            connection_manager=None,
            pydantic_tool_calls={},
            client_turn_id="turn_cancelled",
            user_message_id="42",
        )

    assert captured[0][0] == "backend_sage_message_failed"
    assert captured[0][1]["error_type"] == "CancelledError"
    assert captured[0][1]["client_turn_id"] == "turn_cancelled"
    assert stream_events == [
        {
            "conversation_id": 123,
            "token": "",
            "done": True,
            "turn_id": None,
        }
    ]
    assert error_messages == [message_routes.UNFINISHED_TURN_REPLY]  # beside the chat, for there is no database here to keep it in
    assert freed_keys == [chat_turns.lock_key(123)]


@pytest.mark.asyncio
async def test_a_tool_that_never_returns_is_stopped_and_the_model_told(monkeypatch):
    monkeypatch.setattr(message_routes, "_tool_timeout_seconds", lambda: 0.05)

    async def stalled() -> dict:
        await asyncio.sleep(60)
        return {"status": "success"}

    result = await message_routes._within_tool_limit("get_insurance_intelligence", stalled())
    assert result["status"] == "error"
    assert "did not finish within 0 seconds" in result["error"] and "which part is missing" in result["error"]


@pytest.mark.asyncio
async def test_a_tool_within_the_limit_returns_its_own_result():
    async def quick() -> dict:
        return {"status": "success", "value": 1}

    assert await message_routes._within_tool_limit("x", quick()) == {"status": "success", "value": 1}


def _call(call_id: str) -> dict:
    return {"id": call_id, "type": "function", "function": {"name": "get_ndvi_stats", "arguments": "{}"}}


def test_a_turn_cut_off_mid_tool_does_not_break_the_conversation():
    """A restart killed a turn after 2 of its 3 tool results: every later message got HTTP 400."""
    history = [
        {"role": "user", "content": "How is cassava doing?"},
        {"role": "assistant", "content": "", "tool_calls": [_call("a"), _call("b"), _call("c")]},
        {"role": "tool", "tool_call_id": "a", "content": "{}"},
        {"role": "tool", "tool_call_id": "b", "content": "{}"},
        {"role": "system", "content": "<MapState />"},
        {"role": "user", "content": "And now?"},
    ]
    paired = message_routes._pair_tool_results(history)
    assert [m.get("tool_call_id") for m in paired[2:5]] == ["a", "b", "c"]
    assert "did not finish" in paired[4]["content"]
    assert paired[5]["role"] == "system" and paired[-1]["content"] == "And now?"


def test_a_result_without_its_call_is_dropped_and_whole_turns_are_untouched():
    history = [
        {"role": "assistant", "content": "", "tool_calls": [_call("a")]},
        {"role": "tool", "tool_call_id": "a", "content": "{}"},
        {"role": "tool", "tool_call_id": "gone", "content": "{}"},
        {"role": "assistant", "content": "Cassava looks fine."},
    ]
    paired = message_routes._pair_tool_results(history)
    assert paired == [history[0], history[1], history[3]]


def test_only_the_newest_map_state_is_replayed():
    history = [
        {"role": "system", "content": "<MapState>old map</MapState>"},
        {"role": "system", "content": "<CurrentAOI>old view</CurrentAOI>"},
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "first answer"},
        {"role": "system", "content": "<MapState>new map</MapState>"},
        {"role": "system", "content": "<CurrentAOI>new view</CurrentAOI>"},
        {"role": "system", "content": "<BrainContext>memory</BrainContext>"},
        {"role": "user", "content": "second question"},
    ]
    kept = message_routes._latest_context_only(history)
    assert [m["content"] for m in kept] == [
        "first question", "first answer", "<MapState>new map</MapState>", "<CurrentAOI>new view</CurrentAOI>",
        "<BrainContext>memory</BrainContext>", "second question"]


def test_old_tool_results_are_shortened_and_this_turns_are_kept_whole():
    big = "x" * 20_000
    history = [
        {"role": "user", "content": "rain?"},
        {"role": "assistant", "content": "", "tool_calls": [_call("a")]},
        {"role": "tool", "tool_call_id": "a", "content": big},
        {"role": "assistant", "content": "58 mm."},
        {"role": "user", "content": "and the forecast?"},
        {"role": "assistant", "content": "", "tool_calls": [_call("b")]},
        {"role": "tool", "tool_call_id": "b", "content": big},
    ]
    replayed = message_routes._shorten_old_tool_results(history)
    assert len(replayed[2]["content"]) < 1_700 and "shortened" in replayed[2]["content"]
    assert replayed[6]["content"] == big


@pytest.mark.parametrize("finish_reason, note", [
    ("stop", None),
    (None, None),  # a provider that does not say why it stopped
    ("length", message_routes.CUT_REPLY_NOTE),
    ("content_filter", message_routes.NO_REPLY_NOTE),
])
def test_a_reply_that_ended_early_says_so(finish_reason, note):
    assert message_routes._ending_note(finish_reason) == note


def test_a_half_written_tool_call_is_sent_back_and_not_run():
    assert message_routes._call_not_run("get_ndvi_stats", cut=False, unreadable=False) is None
    for broken in ({"cut": True, "unreadable": False}, {"cut": False, "unreadable": True}):
        result = message_routes._call_not_run("get_ndvi_stats", **broken)
        assert result and result["status"] == "error" and "was not run" in result["error"]


@pytest.mark.asyncio
async def test_a_tool_gets_no_more_than_the_turn_has_left():
    async def stalled() -> dict:
        await asyncio.sleep(60)
        return {"status": "success"}

    result = await asyncio.wait_for(message_routes._within_tool_limit("get_ndvi_stats", stalled(), 0.02), timeout=2)
    assert result["status"] == "error" and "which part is missing" in result["error"]


@pytest.mark.anyio
async def test_a_turn_that_takes_too_long_ends_and_says_so(monkeypatch):
    """Without this 25 steps of two minutes each were allowed: 50 minutes (2027-01-01)."""
    closed, errors, outcomes = [], [], []

    async def never_ends(*args, **kwargs):
        await asyncio.sleep(60)

    async def close(conversation_id, map_id, user_id, reply=message_routes.UNFINISHED_TURN_REPLY, **more):
        closed.append(reply)
        return True

    async def nothing(*args, **kwargs):
        return None

    async def error(conversation_id, text):
        errors.append(text)

    async def count(name, labels):
        outcomes.append((name, labels.get("outcome")))

    class FakeRedis:
        def eval(self, *args):
            return 1

    monkeypatch.setattr(chat_turns, "ANSWER_WITHIN_S", 0.05)
    monkeypatch.setattr(message_routes, "process_chat_interaction_task", never_ends)
    monkeypatch.setattr(message_routes, "close_unfinished_turn", close)
    monkeypatch.setattr(message_routes, "kue_stream_token", nothing)
    monkeypatch.setattr(message_routes, "kue_notify_error", error)
    monkeypatch.setattr(message_routes.health_metrics, "count", count)
    monkeypatch.setattr(message_routes.health_metrics, "observe", nothing)
    monkeypatch.setattr(message_routes, "capture_for_session", lambda *a, **k: None)
    monkeypatch.setattr(message_routes, "redis", FakeRedis())

    nobody: Any = None
    chat: Any = SimpleNamespace(id=5)
    await asyncio.wait_for(message_routes.process_chat_interaction_task_safely(
        nobody, "M", nobody, "u", nobody, nobody, chat, nobody, nobody, {}), timeout=5)
    assert closed == [message_routes.TOO_LONG_TURN_REPLY] and errors == []
    assert ("sage_turns_total", "too_long") in outcomes

"""The live loop's abdication-guard retry (src/routes/message_routes.py)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from src._test_anthropic_api import HAIKU, OPUS_5_5, OPUS_5_6, AnthropicApi
from src.dependencies.pydantic_tools import get_pydantic_tool_calls
from src.dependencies.sage_turn_request import KEEP_ANSWER_TOOL, build_sage_tools_payload
from src.routes import message_routes


class _FakeCompletions:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.kwargs = response, error, None

    async def create(self, **kwargs):
        self.kwargs = kwargs
        if self.error:
            raise self.error
        return self.response


def _client(completions):
    # Like the real AsyncOpenAI client: the guard reads base_url to pick provider-only request fields.
    return SimpleNamespace(base_url="https://openrouter.ai/api/v1/", chat=SimpleNamespace(completions=completions))


def _response(*names):
    calls = [SimpleNamespace(id=f"c{i}", function=SimpleNamespace(name=n, arguments='{"district": "Musanze"}'))
             for i, n in enumerate(names)]
    return SimpleNamespace(model="m", choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=calls, content=None),
                                                               finish_reason="tool_calls" if calls else "stop")])


TOOLS = build_sage_tools_payload(get_pydantic_tool_calls(), {})
TEXT = "will it rain in Musanze next week?"


@pytest.mark.asyncio
async def test_guard_retry_forces_a_tool_over_the_short_list(monkeypatch) -> None:
    monkeypatch.setenv("BRAIN_EMBEDDINGS_DISABLED", "1")  # BM25 ranking only
    completions = _FakeCompletions(response=_response("get_forecast"))
    calls = await message_routes._run_abdication_guard(
        _client(completions), {"model": "test-chat-model", "messages": []}, TEXT, [], TOOLS)
    assert calls == {0: {"id": "c0", "type": "function",
                         "function": {"name": "get_forecast", "arguments": '{"district": "Musanze"}'}}}
    assert completions.kwargs["tool_choice"] == "required"
    assert completions.kwargs["stream"] is False
    # The short list, plus the one way out when no tool fits (so the guard cannot force a wrong tool).
    names = [tool["function"]["name"] for tool in completions.kwargs["tools"]]
    assert len(names) == 6 and names[-1] == KEEP_ANSWER_TOOL


@pytest.mark.parametrize("model", [HAIKU, OPUS_5_5, OPUS_5_6])
@pytest.mark.asyncio
async def test_claude_takes_the_guard_retry_as_the_live_loop_sends_it(model, monkeypatch) -> None:
    monkeypatch.setenv("BRAIN_EMBEDDINGS_DISABLED", "1")
    api = AnthropicApi(calls=(("get_forecast", '{"district": "Musanze"}'),))
    turn = {"model": model, "messages": [{"role": "system", "content": "You are Sage."}, {"role": "user", "content": TEXT}],
            "tools": TOOLS, "tool_choice": "auto", "max_tokens": 4096, "stream_options": {"include_usage": True},
            "extra_body": {}}  # the turn's own request, which the loop streams
    as_sent = {**turn, "messages": list(turn["messages"])}
    calls = await message_routes._run_abdication_guard(api.client(), turn, TEXT, [], TOOLS)
    assert [c["function"]["name"] for c in calls.values()] == ["get_forecast"]
    (sent,) = api.sent
    if model == HAIKU:
        assert sent["tool_choice"] == "required" and sent["messages"] == turn["messages"]
    else:  # Opus refuses a forced call, so it is asked for one in words, after the person's question
        assert sent["tool_choice"] == "auto" and sent["messages"][:-1] == turn["messages"]
        assert sent["messages"][-1]["role"] == "user" and KEEP_ANSWER_TOOL in sent["messages"][-1]["content"]
    assert turn == as_sent  # the turn's own request is left as it was


@pytest.mark.asyncio
async def test_guard_retry_without_tool_call_keeps_the_prose(monkeypatch) -> None:
    monkeypatch.setenv("BRAIN_EMBEDDINGS_DISABLED", "1")
    calls = await message_routes._run_abdication_guard(
        _client(_FakeCompletions(response=_response())), {"model": "m", "messages": []}, TEXT, [], TOOLS)
    assert calls == {}


@pytest.mark.asyncio
async def test_a_guard_retry_that_was_cut_off_keeps_the_prose(monkeypatch) -> None:
    # A half-written call would run its tool without what the person asked for, and the written answer would be lost.
    monkeypatch.setenv("BRAIN_EMBEDDINGS_DISABLED", "1")
    turn = {"model": HAIKU, "messages": [{"role": "user", "content": TEXT}]}
    for cut in (AnthropicApi(calls=(("get_forecast", '{"district": "Mus'),), finish_reason="length"),
                _client(_FakeCompletions(response=SimpleNamespace(model="m", choices=[])))):
        client = cut.client() if isinstance(cut, AnthropicApi) else cut
        assert await message_routes._run_abdication_guard(client, turn, TEXT, [], TOOLS) == {}


@pytest.mark.asyncio
async def test_guard_retry_failure_is_logged_not_raised(monkeypatch) -> None:
    monkeypatch.setenv("BRAIN_EMBEDDINGS_DISABLED", "1")
    # Recorded on the module logger itself: once the app's logging config is
    # loaded (full suite), "src" loggers stop propagating to caplog's handler.
    warnings: list[str] = []
    monkeypatch.setattr(message_routes.logger, "warning",
                        lambda msg, *args, **kwargs: warnings.append(msg % args if args else msg))
    calls = await message_routes._run_abdication_guard(
        _client(_FakeCompletions(error=RuntimeError("provider down"))), {"model": "m", "messages": []},
        TEXT, [], TOOLS)
    assert calls == {}
    assert any("abdication guard retry failed" in w for w in warnings)

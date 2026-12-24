"""Sage's chat over Anthropic's own API: what is sent, what is paid once, and what the chat loop reads back."""

import json

import httpx
import openai
import pytest
from openai import AsyncOpenAI

from src._test_anthropic_api import BASE_URL, HAIKU, SONNET_5_6, ClaudeApi
from src.dependencies import health_metrics
from src.dependencies.sage_turn_request import add_tool_call_delta, guard_request, guard_tool_calls, rate_limit_retry_after
from src.services import claude_chat, llm_cache
from src.services.claude_chat import claude_request, with_prompt_cache
from src.services.life_harness import apply_life_harness_system_prompt

TOOLS = [{"type": "function", "function": {"name": name, "description": f"What {name} does", "parameters": {
    "type": "object", "properties": {"place": {"type": "string"}}}}} for name in ("get_forecast", "zoom_to_bounds")]
INSTRUCTIONS = "You are Sage. " * 40


def _asked(question: str) -> list[dict]:
    return [{"role": "system", "content": apply_life_harness_system_prompt(INSTRUCTIONS, question)},
            {"role": "system", "content": "<CurrentAOI>Musanze</CurrentAOI>"}, {"role": "user", "content": question}]


def _step(call_id: str, name: str, result: str, words: str = "") -> list[dict]:
    return [{"role": "assistant", "content": words, "tool_calls": [
                {"id": call_id, "type": "function", "function": {"name": name, "arguments": '{"place": "Musanze"}'}}]},
            {"role": "tool", "tool_call_id": call_id, "content": result}]


@pytest.fixture
def claude(monkeypatch):
    """A Claude that gives these answers, and the client the chat loop talks to it with."""
    def make(*answers):
        api = ClaudeApi(*answers)
        monkeypatch.setattr(claude_chat, "AsyncAnthropic", api.client)
        return api, with_prompt_cache(AsyncOpenAI(api_key="test", base_url=BASE_URL))
    return make


async def _read(stream) -> dict:
    """The answer as the chat loop puts it together."""
    words, calls, ending, usage = "", {}, None, None
    async for chunk in stream:
        usage = chunk.usage or usage
        if chunk.choices:
            ending = llm_cache.stream_end(chunk) or ending
            words += chunk.choices[0].delta.content or ""
            for call in chunk.choices[0].delta.tool_calls or []:
                add_tool_call_delta(calls, call)
    return {"words": words, "calls": calls, "ending": ending, "usage": usage}


def _text(words: str, stop: str = "end_turn"):
    return [{"type": "text", "text": words}], stop


def test_only_claude_gets_its_own_interface():
    other = AsyncOpenAI(api_key="test", base_url="https://openrouter.ai/api/v1")
    assert with_prompt_cache(other) is other
    assert with_prompt_cache(AsyncOpenAI(api_key="test", base_url=BASE_URL)).base_url == BASE_URL


def test_nothing_the_model_was_told_is_lost():
    messages = [*_asked("Rain?"), *_step("a", "get_forecast", "58 mm", "I look it up."), {"role": "assistant", "content": "58 mm."},
                {"role": "system", "content": "<Brain>Notes</Brain>"}, {"role": "user", "content": "And here?"}]
    sent = claude_request(messages, TOOLS, "auto")
    assert "".join(b["text"] for b in sent["system"]) == "\n".join(m["content"] for m in messages if m["role"] == "system")
    assert [(turn["role"], [b["type"] for b in turn["content"]]) for turn in sent["messages"]] == [
        ("user", ["text"]), ("assistant", ["text", "tool_use"]), ("user", ["tool_result"]), ("assistant", ["text"]), ("user", ["text"])]
    assert sent["messages"][1]["content"][1]["input"] == {"place": "Musanze"}
    assert [t["input_schema"] for t in sent["tools"]] == [t["function"]["parameters"] for t in TOOLS]


# Anthropic refused both as they are stored, over its OpenAI-compatible endpoint too (HTTP 400, 2026-12-23).
@pytest.mark.anyio
@pytest.mark.parametrize("cut_or_late", ["the call was cut from a long history", "the result came after the next question"])
async def test_a_tool_result_out_of_its_place_does_not_stop_the_chat(claude, cut_or_late):
    asked, (call, result) = _asked("Rain?"), _step("a", "get_forecast", "58 mm")
    after = {"role": "user", "content": "And tomorrow?"}
    history = [*asked[:2], result, after] if cut_or_late.startswith("the call") else [*asked, call, after, result]
    api, client = claude(_text("Dry."))
    await client.chat.completions.create(model=SONNET_5_6, max_tokens=4096, messages=history, tools=TOOLS)
    assert api.sent[0]["messages"][-1]["content"][-1]["text"] == "And tomorrow?"
    assert ("58 mm" in json.dumps(api.sent[0])) == (not cut_or_late.startswith("the call"))


def test_a_question_in_parts_is_read():
    parts = [{"type": "text", "text": "Rain?"}, {"type": "text", "text": " "}, {"type": "text", "text": "In Musanze."}]
    sent = claude_request([*_asked("x")[:2], {"role": "user", "content": parts}], None)
    assert [b["text"] for b in sent["messages"][0]["content"]] == ["Rain?", "In Musanze."]


@pytest.mark.anyio
async def test_the_next_step_of_an_answer_reads_all_of_the_one_before(claude):
    api, client = claude(_text("One moment."), _text("58 mm."))
    first = _asked("Rain in Musanze?")
    ask = {"model": SONNET_5_6, "max_tokens": 4096, "tools": TOOLS, "tool_choice": "auto", "stream": True}
    one = await _read(await client.chat.completions.create(messages=first, **ask))
    two = await _read(await client.chat.completions.create(messages=[*first, *_step("a", "get_forecast", "58 mm")], **ask))
    before, after = one["usage"].prompt_tokens_details, two["usage"].prompt_tokens_details
    assert before.cached_tokens == 0 and before.cache_write_tokens == one["usage"].prompt_tokens
    assert after.cached_tokens == one["usage"].prompt_tokens


@pytest.mark.anyio
async def test_another_question_reads_the_tools_and_shared_instructions(claude):
    api, client = claude(_text("58 mm."), _text("Green."))
    ask = {"model": SONNET_5_6, "max_tokens": 4096, "tools": TOOLS}
    await client.chat.completions.create(messages=_asked("Will it rain on my maize in Musanze?"), **ask)
    other = await client.chat.completions.create(messages=_asked("How green is my field?"), **ask)
    assert other.usage.prompt_tokens_details.cached_tokens > len(INSTRUCTIONS) + len(json.dumps(TOOLS)) / 2


@pytest.mark.anyio
async def test_words_and_calls_arrive_whole(claude):
    calls = [{"type": "tool_use", "id": f"toolu_{i}", "name": t["function"]["name"], "input": {"place": "Musanze"}}
             for i, t in enumerate(TOOLS)]
    _, client = claude(([{"type": "text", "text": "I look| it up."}, *calls], "tool_use"))
    answer = await _read(await client.chat.completions.create(
        model=SONNET_5_6, max_tokens=4096, messages=_asked("Rain?"), tools=TOOLS, stream=True,
        stream_options={"include_usage": True}, extra_body={}))
    assert (answer["words"], answer["ending"]) == ("I look it up.", "tool_calls")
    assert [(c["id"], c["function"]["name"], json.loads(c["function"]["arguments"])) for c in answer["calls"].values()] == [
        (c["id"], c["name"], c["input"]) for c in calls]


@pytest.mark.anyio
@pytest.mark.parametrize("stop, ending", [("max_tokens", "length"), ("refusal", "content_filter"),
                                          ("model_context_window_exceeded", "length"), ("a reason of tomorrow", "length")])
async def test_an_answer_that_was_not_finished_says_so(claude, stop, ending):
    _, client = claude(_text("Your field", stop), _text("Your field", stop))
    ask = {"model": SONNET_5_6, "max_tokens": 4096, "messages": _asked("Rain?")}
    assert (await _read(await client.chat.completions.create(**ask, stream=True)))["ending"] == ending
    assert (await client.chat.completions.create(**ask)).choices[0].finish_reason == ending
    assert llm_cache.ended_early(ending)


@pytest.mark.anyio
@pytest.mark.parametrize("status, kind, message, error, known_as", [
    (400, "invalid_request_error", "Your credit balance is too low", openai.BadRequestError, "credit"),
    (401, "authentication_error", "invalid x-api-key", openai.AuthenticationError, "auth"),
    (429, "rate_limit_error", "Too many requests", openai.RateLimitError, "rate_limit"),
    (529, "overloaded_error", "Overloaded", openai.InternalServerError, "overloaded")])
async def test_a_failure_is_one_the_chat_loop_knows(claude, status, kind, message, error, known_as):
    api, client = claude()
    api.failure = httpx.Response(status, headers={"retry-after": "3"}, json={"type": "error", "error": {"type": kind, "message": message}})
    with pytest.raises(error) as failed:
        await client.chat.completions.create(model=SONNET_5_6, max_tokens=4096, messages=_asked("Rain?"), stream=True)
    assert health_metrics.llm_error_kind(failed.value) == known_as and failed.value.status_code == status
    assert rate_limit_retry_after(failed.value, client.base_url) == (3.0 if status == 429 else None)


@pytest.mark.anyio
async def test_a_failure_in_the_middle_of_an_answer_is_known_too(claude):
    api, client = claude()
    api.failure = httpx.Response(200, headers={"content-type": "text/event-stream"}, text=(
        'event: error\ndata: {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}\n\n'))
    with pytest.raises(openai.APIError) as failed:
        await _read(await client.chat.completions.create(model=SONNET_5_6, max_tokens=4096, messages=_asked("Rain?"), stream=True))
    assert health_metrics.llm_error_kind(failed.value) == "overloaded"


@pytest.mark.anyio
async def test_no_connection_is_known_too(claude, monkeypatch):
    api, client = claude()

    def unreachable(request):
        raise httpx.ConnectError("no route", request=request)
    monkeypatch.setattr(api, "_answer", unreachable)
    monkeypatch.setattr(claude_chat, "AsyncAnthropic", api.client)
    client = with_prompt_cache(AsyncOpenAI(api_key="test", base_url=BASE_URL))
    with pytest.raises(openai.APIConnectionError):
        await client.chat.completions.create(model=SONNET_5_6, max_tokens=4096, messages=_asked("Rain?"))


@pytest.mark.anyio
@pytest.mark.parametrize("model, choice", [(SONNET_5_6, "auto"), (HAIKU, "any")])
async def test_the_guards_second_try_goes_through(claude, model, choice):
    api, client = claude(([{"type": "tool_use", "id": "toolu_1", "name": "get_forecast", "input": {}}], "tool_use"))
    turn = {"model": model, "max_tokens": 4096, "messages": _asked("Rain?"), "stream_options": {"include_usage": True}, "extra_body": {}}
    response = await client.chat.completions.create(**guard_request(turn, TOOLS))
    assert [c.function.name for c in guard_tool_calls(llm_cache.finished_calls(response))] == ["get_forecast"]
    assert api.sent[0]["tool_choice"]["type"] == choice


@pytest.mark.parametrize("asked, sent", [("auto", "auto"), ("none", "none"), ("required", "any"), (None, "auto")])
def test_sage_can_be_told_to_answer_without_another_tool(asked, sent):
    assert claude_chat.claude_request(_asked("Rain?"), TOOLS, asked)["tool_choice"] == {"type": sent}

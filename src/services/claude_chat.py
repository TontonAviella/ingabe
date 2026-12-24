"""Sage's chat with Claude, over Anthropic's own Messages API, so that repeated text costs a twentieth.

Every step of an answer sends the tools, the instructions and the conversation again: about 41,000 tokens a call, of
which an answer is 280 (59 calls of 2026-12-16 to 23). Anthropic keeps a marked beginning for five minutes and reads it
again at 5% of the price, but not through its OpenAI-compatible endpoint, which has no prompt cache. This module takes the
request the chat loop makes for any provider and gives back the same answer shapes, so the loop does not know the
difference. Two places are marked: after the tools and the instructions that every question shares, and after the last
message, which the next step of the same answer repeats.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, Optional, Union
from urllib.parse import urlsplit

import anthropic
import openai
from anthropic import AsyncAnthropic
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletion, ChatCompletionChunk

from src.services.life_harness import RULES_START

_KEEP = {"cache_control": {"type": "ephemeral"}}  # Anthropic keeps everything up to here for five minutes
# Why Claude stopped, in the words of the OpenAI interface. A reason not listed here is an answer that was not finished.
_ENDINGS = {"end_turn": "stop", "stop_sequence": "stop", "tool_use": "tool_calls", "refusal": "content_filter"}
_ERRORS: dict[int, type[openai.APIStatusError]] = {
    400: openai.BadRequestError, 401: openai.AuthenticationError, 403: openai.PermissionDeniedError,
    404: openai.NotFoundError, 429: openai.RateLimitError}


def with_prompt_cache(client: AsyncOpenAI) -> Union[AsyncOpenAI, ClaudeChat]:
    """The client to chat with: Claude's own interface when `client` points to Anthropic, else `client` itself."""
    return ClaudeChat(client) if urlsplit(str(client.base_url)).hostname == "api.anthropic.com" else client


def _text_blocks(content: Any) -> list[dict[str, Any]]:
    """What a person or Sage wrote, a string or a list of text parts; Claude refuses an empty text."""
    texts = [content or ""] if not isinstance(content, list) else [part["text"] for part in content]
    return [{"type": "text", "text": text} for text in texts if text.strip()]


def claude_request(messages: list[dict[str, Any]], tools: Optional[list[dict[str, Any]]],
                   tool_choice: Any = None) -> dict[str, Any]:
    """An OpenAI-shaped request as Anthropic's. All system messages go before the conversation, as its OpenAI-compatible
    endpoint does. Each tool result goes right after its call, or Claude refuses the chat, now and at every later question:
    a result can be stored after the person's next question, and the call of an old one can be cut from a long history,
    which leaves nothing the result would answer."""
    shared, rules, own = str(messages[0]["content"]).partition(RULES_START)
    rest = [rules + own, *(m["content"] for m in messages[1:] if m["role"] == "system")]
    system = [{"type": "text", "text": shared, **_KEEP}]
    if after := "\n".join(text for text in rest if text.strip()):
        system.append({"type": "text", "text": after})

    results = {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}
    talk: list[dict[str, Any]] = []

    def say(role: str, blocks: list[dict[str, Any]]) -> None:
        if blocks and talk and talk[-1]["role"] == role:
            talk[-1]["content"].extend(blocks)
        elif blocks:
            talk.append({"role": role, "content": blocks})

    for m in messages[1:]:
        if m["role"] in ("user", "assistant"):
            say(m["role"], _text_blocks(m.get("content")))
            calls = m.get("tool_calls") or []
            say("assistant", [{"type": "tool_use", "id": call["id"], "name": call["function"]["name"],
                               "input": json.loads(call["function"]["arguments"] or "{}")} for call in calls])
            say("user", [{"type": "tool_result", "tool_use_id": call["id"], "content": results[call["id"]]} for call in calls])
    if talk:
        talk[-1]["content"][-1] |= _KEEP

    request: dict[str, Any] = {"system": system, "messages": talk}
    if tools:
        request["tools"] = [{"name": f["name"], "description": f.get("description", ""), "input_schema": f["parameters"]}
                            for f in (tool["function"] for tool in tools)]
        request["tool_choice"] = {"type": {"required": "any", "none": "none"}.get(tool_choice, "auto")}
    return request


def _usage(read: Any, output_tokens: int) -> dict[str, Any]:
    """Claude counts what it read from the cache and wrote to it apart from the rest of the prompt; here all of it is the
    prompt, as llm_cache.record expects."""
    cached, written = read.cache_read_input_tokens or 0, read.cache_creation_input_tokens or 0
    prompt = read.input_tokens + cached + written
    return {"prompt_tokens": prompt, "completion_tokens": output_tokens, "total_tokens": prompt + output_tokens,
            "prompt_tokens_details": {"cached_tokens": cached, "cache_write_tokens": written}}


def _as_openai_error(error: anthropic.APIError) -> openai.APIError:
    """The same failure as the chat loop knows it: it waits, tries again or tells the person by these types."""
    if isinstance(error, anthropic.APIStatusError):
        body = error.body.get("error", error.body) if isinstance(error.body, dict) else error.body
        other = openai.InternalServerError if error.status_code >= 500 else openai.APIStatusError
        return _ERRORS.get(error.status_code, other)(error.message, response=error.response, body=body)
    if isinstance(error, anthropic.APITimeoutError):
        return openai.APITimeoutError(request=error.request)
    if isinstance(error, anthropic.APIConnectionError):
        return openai.APIConnectionError(message=error.message, request=error.request)
    return openai.APIError(error.message, error.request, body=error.body)


class ClaudeChat:
    """What the chat loop uses of an OpenAI client (`base_url`, `chat.completions.create`), answered by Claude."""

    def __init__(self, client: AsyncOpenAI) -> None:
        self.base_url = client.base_url
        self._claude = AsyncAnthropic(api_key=client.api_key, base_url=f"https://{client.base_url.host}")
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, *, model: str, messages: list[dict[str, Any]], max_tokens: int,
                      tools: Optional[list[dict[str, Any]]] = None, tool_choice: Any = None, stream: bool = False,
                      stream_options: Any = None, extra_body: Any = None) -> Any:
        """`stream_options` and `extra_body` ask a provider to report the tokens of a call; Claude always does."""
        request = {"model": model, "max_tokens": max_tokens, **claude_request(messages, tools, tool_choice)}
        try:
            answer: Any = await self._claude.messages.create(**request, stream=stream)
        except anthropic.APIError as e:
            raise _as_openai_error(e) from e
        return _chunks(answer) if stream else _completion(answer)


def _completion(answer: Any) -> ChatCompletion:
    calls = [{"id": b.id, "type": "function", "function": {"name": b.name, "arguments": json.dumps(b.input)}}
             for b in answer.content if b.type == "tool_use"]
    text = "".join(b.text for b in answer.content if b.type == "text")
    return ChatCompletion.model_validate({
        "id": answer.id, "object": "chat.completion", "created": int(time.time()), "model": answer.model,
        "choices": [{"index": 0, "finish_reason": _ENDINGS.get(answer.stop_reason, "length"), "logprobs": None,
                     "message": {"role": "assistant", "content": text or None, "tool_calls": calls or None}}],
        "usage": _usage(answer.usage, answer.usage.output_tokens)})


async def _chunks(events: Any) -> AsyncIterator[ChatCompletionChunk]:
    """Claude's stream as the pieces the chat loop puts together: words, tool calls (each under its own number), why it
    ended, and last the tokens."""
    first: Any = None
    calls = 0

    def chunk(delta: Optional[dict[str, Any]] = None, ending: Optional[str] = None,
              usage: Optional[dict[str, Any]] = None) -> ChatCompletionChunk:
        choices = [] if usage else [{"index": 0, "delta": delta or {}, "finish_reason": ending}]
        return ChatCompletionChunk.model_validate({
            "id": first.id, "object": "chat.completion.chunk", "created": int(time.time()), "model": first.model,
            "choices": choices, "usage": usage})

    try:
        async with events:
            async for event in events:
                if event.type == "message_start":
                    first = event.message
                elif event.type == "content_block_start" and event.content_block.type == "tool_use":
                    calls += 1
                    yield chunk({"tool_calls": [{"index": calls - 1, "id": event.content_block.id, "type": "function",
                                                 "function": {"name": event.content_block.name, "arguments": ""}}]})
                elif event.type == "content_block_delta" and event.delta.type == "text_delta":
                    yield chunk({"content": event.delta.text})
                elif event.type == "content_block_delta" and event.delta.type == "input_json_delta":
                    yield chunk({"tool_calls": [{"index": calls - 1, "function": {"arguments": event.delta.partial_json}}]})
                elif event.type == "message_delta":
                    yield chunk(ending=_ENDINGS.get(event.delta.stop_reason, "length"))
                    yield chunk(usage=_usage(first.usage, event.usage.output_tokens))
    except anthropic.APIError as e:
        raise _as_openai_error(e) from e

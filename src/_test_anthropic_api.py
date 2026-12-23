"""Anthropic's OpenAI-compatible endpoint, and its own Messages API (`ClaudeApi`), for tests.

The real openai client talks to it, and it refuses what the real endpoint refuses, in its own words (each refusal was
recorded from the real one on 2026-12-22, HTTP 400). So what our code sends to Claude is checked as it is sent. A mock
that takes any request hid refusals like these from the tests for weeks (CODING_STANDARDS.md, Lessons log).
"""

from __future__ import annotations

import base64
import io
import json
from typing import Any, Optional

import anthropic
import httpx
from openai import AsyncOpenAI
from PIL import Image

BASE_URL = "https://api.anthropic.com/v1/"
HAIKU, OPUS_5_5, OPUS_5_6 = "claude-haiku-5-5", "claude-opus-5-5", "claude-opus-5-6"
SONNET_5_6 = "claude-sonnet-5-6"
_NO_FORCED_TOOL_CALL = (OPUS_5_5, OPUS_5_6, SONNET_5_6)


def refusal(body: dict[str, Any]) -> Optional[str]:
    """What the endpoint says is wrong with a request; None when it takes it."""
    parts = [part for m in body["messages"] if isinstance(m["content"], list) for part in m["content"]]
    if "temperature" in body:
        return "`temperature` is deprecated for this model."
    if any(part["type"] == "file" for part in parts):
        return "messages.0.user.content.str: Input should be a valid string"
    for label, picture in (part["image_url"]["url"].split(";base64,") for part in parts if part["type"] == "image_url"):
        if len(picture) > 10 * 1024 * 1024:
            return f"messages.0.content.0.image.source.base64: image exceeds 10 MB maximum: {len(picture)} bytes > 10485760 bytes"
        with Image.open(io.BytesIO(base64.b64decode(picture))) as seen:
            size, inside = seen.size, "image/jpeg" if seen.format == "MPO" else Image.MIME[str(seen.format)]
        if max(size) > 8000:
            return ("messages.0.content.0.image.source.base64.data: At least one of the image dimensions exceed max allowed "
                    "size: 8000 pixels")
        if label != f"data:{inside}":
            return (f"messages.0.content.0.image.source.base64: The image was specified using the {label[5:]} media type, "
                    f"but the image appears to be a {inside} image")
    if body["model"] in _NO_FORCED_TOOL_CALL and body.get("tool_choice", "auto") not in ("auto", "none"):
        return 'tool_choice: type "tool" and "any" are not supported for this model.'
    if "stream_options" in body and not body.get("stream"):
        return "'stream_options' is only allowed when 'stream' is enabled"
    return None


class AnthropicApi:
    """Answers every request it takes with `text` (and calls of the tools named in `calls`), ended by `finish_reason`:
    "stop" for a whole answer (sent as "tool_calls" when it calls tools); "length" for one cut at max_tokens, and for
    one that never fitted the JSON schema asked for. `sent` holds every request, refused ones too."""

    def __init__(self, text: str = "", finish_reason: str = "stop", calls: tuple[tuple[str, str], ...] = ()) -> None:
        self.text, self.finish_reason, self.calls = text, finish_reason, calls
        self.sent: list[dict[str, Any]] = []

    def client(self, **_: Any) -> AsyncOpenAI:
        """The real client, wired to this endpoint; takes (and ignores) what `AsyncOpenAI` is given, to stand in for it."""
        return AsyncOpenAI(api_key="test", base_url=BASE_URL, max_retries=0,
                           http_client=httpx.AsyncClient(transport=httpx.MockTransport(self._answer)))

    def _answer(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.sent.append(body)
        if (wrong := refusal(body)) is not None:
            return httpx.Response(400, json={"error": {"code": "invalid_request_error", "message": wrong,
                                                       "type": "invalid_request_error", "param": None}})
        message: dict[str, Any] = {"role": "assistant", "content": self.text}
        if self.calls:
            message["tool_calls"] = [{"id": f"toolu_{i}", "type": "function", "function": {"name": n, "arguments": a}}
                                     for i, (n, a) in enumerate(self.calls)]
        return httpx.Response(200, json={
            "id": "msg_test", "object": "chat.completion", "created": 1_766_400_000, "model": body["model"],
            "choices": [{"index": 0, "message": message, "logprobs": None,
                         "finish_reason": "tool_calls" if self.calls and self.finish_reason == "stop" else self.finish_reason}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100}})


class ClaudeApi:
    """Anthropic's Messages API. Gives `answers` in turn, each the content blocks and why it stopped, whole or streamed. It
    keeps every beginning a request marks and counts the tokens (here: characters) as the real one does: read from what
    is kept, written to it, or neither. `sent` holds every request."""

    def __init__(self, *answers: tuple[list[dict[str, Any]], str]) -> None:
        self.answers, self.sent, self.kept = list(answers), [], set()
        self.failure: Optional[httpx.Response] = None  # given instead of an answer

    def client(self, api_key: str, base_url: str) -> anthropic.AsyncAnthropic:
        """The real client, wired to this API; stands in for `claude_chat.AsyncAnthropic`."""
        return anthropic.AsyncAnthropic(api_key=api_key, base_url=base_url, max_retries=0,
                                        http_client=httpx.AsyncClient(transport=httpx.MockTransport(self._answer)))

    def _wrong(self, body: dict[str, Any]) -> Optional[str]:
        blocks = [b for m in body["messages"] for b in m["content"]]
        if any(b["type"] == "text" and not b["text"].strip() for b in blocks):
            return "messages: text content blocks must contain non-whitespace text"
        if body["model"] in _NO_FORCED_TOOL_CALL and body.get("tool_choice", {}).get("type") in ("any", "tool"):
            return 'tool_choice: type "tool" and "any" are not supported for this model.'
        for asked, given in zip(body["messages"], [*body["messages"][1:], {"content": []}]):
            calls = {b["id"] for b in asked["content"] if b["type"] == "tool_use"}
            if calls - {b["tool_use_id"] for b in given["content"] if b["type"] == "tool_result"}:
                return "messages: `tool_use` ids were found without `tool_result` blocks immediately after"
        for before, given in zip([{"content": []}, *body["messages"]], body["messages"]):
            calls = {b["id"] for b in before["content"] if b["type"] == "tool_use"}
            if {b["tool_use_id"] for b in given["content"] if b["type"] == "tool_result"} - calls:
                return "messages: unexpected `tool_use_id` found in `tool_result` blocks"
        if sum("cache_control" in b for b in [*body.get("tools", []), *body["system"], *blocks]) > 4:
            return "A maximum of 4 blocks with cache_control may be provided."
        return None

    def _usage(self, body: dict[str, Any]) -> dict[str, int]:
        so_far, ends = body["model"], []
        for block in [*body.get("tools", []), *body["system"], *(b for m in body["messages"] for b in m["content"])]:
            so_far += json.dumps({k: v for k, v in block.items() if k != "cache_control"})
            if "cache_control" in block:
                ends.append(so_far)
        read = max((len(e) for e in self.kept if so_far.startswith(e)), default=0)
        written = max(max(map(len, ends), default=0) - read, 0)
        self.kept.update(ends)
        return {"input_tokens": len(so_far) - read - written, "cache_read_input_tokens": read,
                "cache_creation_input_tokens": written, "output_tokens": 1}

    def _answer(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.sent.append(body)
        if self.failure is not None:
            return self.failure
        if (wrong := self._wrong(body)) is not None:
            return httpx.Response(400, json={"type": "error", "error": {"type": "invalid_request_error", "message": wrong}})
        content, stop = self.answers.pop(0)
        message = {"id": "msg_test", "type": "message", "role": "assistant", "model": body["model"], "content": content,
                   "stop_reason": stop, "stop_sequence": None, "usage": {**self._usage(body), "output_tokens": 100}}
        if not body.get("stream"):
            return httpx.Response(200, json=message)
        events: list[dict[str, Any]] = [{"type": "message_start", "message": {
            **message, "content": [], "stop_reason": None, "usage": {**message["usage"], "output_tokens": 1}}}]
        for i, block in enumerate(content):
            if block["type"] == "text":
                start, pieces = {"type": "text", "text": ""}, [{"type": "text_delta", "text": t} for t in block["text"].split("|")]
            else:
                whole = json.dumps(block["input"])
                start = {**block, "input": {}}
                pieces = [{"type": "input_json_delta", "partial_json": t} for t in (whole[:5], whole[5:])]
            events += [{"type": "content_block_start", "index": i, "content_block": start},
                       *({"type": "content_block_delta", "index": i, "delta": p} for p in pieces),
                       {"type": "content_block_stop", "index": i}]
        events += [{"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                    "usage": {"output_tokens": 100}}, {"type": "message_stop"}]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text="".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events))

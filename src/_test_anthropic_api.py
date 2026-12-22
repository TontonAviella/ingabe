"""Anthropic's OpenAI-compatible endpoint, for tests.

The real openai client talks to it, and it refuses what the real endpoint refuses, in its own words (each refusal was
recorded from the real one on 2026-12-22, HTTP 400). So what our code sends to Claude is checked as it is sent. A mock
that takes any request hid refusals like these from the tests for weeks (CODING_STANDARDS.md, Lessons log).
"""

from __future__ import annotations

import base64
import io
import json
from typing import Any, Optional

import httpx
from openai import AsyncOpenAI
from PIL import Image

BASE_URL = "https://api.anthropic.com/v1/"
HAIKU, OPUS_5_5, OPUS_5_6 = "claude-haiku-5-5", "claude-opus-5-5", "claude-opus-5-6"
_NO_FORCED_TOOL_CALL = (OPUS_5_5, OPUS_5_6)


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

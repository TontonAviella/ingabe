"""Naming a chat from its first messages (label_conversation_inline, src/routes/message_routes.py)."""
from __future__ import annotations

import json
from contextlib import asynccontextmanager

import pytest

from src._test_anthropic_api import OPUS_5_6, AnthropicApi
from src.routes import message_routes


@pytest.mark.parametrize("finish_reason, named", [("stop", ["Dry maize in Musanze"]), ("length", [])])
@pytest.mark.asyncio
async def test_a_chat_takes_only_a_name_the_model_finished(finish_reason, named, monkeypatch) -> None:
    api, written = AnthropicApi('"Dry maize in Musanze."', finish_reason), []

    class Conn:
        async def fetch(self, *_):
            return [{"message_json": json.dumps({"role": "user", "content": "Is my maize in Musanze dry?"})}]

        async def execute(self, _sql, title, *_):
            written.append(title)

    @asynccontextmanager
    async def conn(*_, **__):
        yield Conn()

    async def nothing_kept(kind, key, compute):
        return await compute(), False

    monkeypatch.setattr(message_routes, "async_conn", conn)
    monkeypatch.setattr(message_routes, "get_chat_client_for_model", lambda _request: (api.client(), OPUS_5_6))
    monkeypatch.setattr(message_routes.llm_cache, "answer", nothing_kept)
    assert await message_routes.label_conversation_inline(1) == (named[0] if named else None)
    assert written == named and len(api.sent) == 1

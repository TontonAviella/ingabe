"""A question to Sage through the whole chat, with Claude behind it: the second step of an answer sends the first one again
unchanged, so that nearly all of it is read from Anthropic's prompt cache."""

import json
import uuid

import pytest
from openai import AsyncOpenAI

from src._test_anthropic_api import BASE_URL, SONNET_5_6, ClaudeApi
from src._test_streaming_mock import recv_non_streaming
from src.routes import message_routes
from src.services import claude_chat, llm_cache


def _unmarked(blocks: list[dict]) -> list[dict]:
    return [{k: v for k, v in block.items() if k != "cache_control"} for block in blocks]


@pytest.mark.anyio
@pytest.mark.timeout(120)
async def test_the_second_step_of_an_answer_repeats_the_first(sync_auth_client, websocket_url_for_map, monkeypatch):
    # Without a slug and key this tool answers before it touches the Brain.
    call = {"type": "tool_use", "id": "toolu_1", "name": "brain_trajectory", "input": {"slug": "", "key": ""}}
    api = ClaudeApi(([{"type": "text", "text": "I look it up."}, call], "tool_use"),
                    ([{"type": "text", "text": "I need the| field's name."}], "end_turn"))
    monkeypatch.setattr(claude_chat, "AsyncAnthropic", api.client)
    monkeypatch.setattr(message_routes, "get_openai_client", lambda _: AsyncOpenAI(api_key="test", base_url=BASE_URL))
    monkeypatch.setenv("OPENAI_MODEL", SONNET_5_6)
    counted = []
    monkeypatch.setattr(llm_cache, "record", lambda kind, usage, model=None: counted.append((kind, usage)) or 0.0)

    client = sync_auth_client
    made = client.post("/api/maps/create", json={"title": f"Claude {uuid.uuid4()}", "link_accessible": True}).json()
    conversation = client.post("/api/conversations", json={"project_id": made["project_id"]}).json()["id"]
    with client.websocket_connect(websocket_url_for_map(made["id"], conversation)) as websocket:
        assert client.post(
            f"/api/maps/conversations/{conversation}/maps/{made['id']}/send",
            json={"message": {"role": "user", "content": "how has the NDVI of my field changed?"}, "selected_feature": None},
        ).status_code == 200
        for _ in range(40):
            message = recv_non_streaming(websocket)
            if message.get("role") == "assistant" and not message.get("has_tool_calls"):
                break

    assert client.get(f"/api/conversations/{conversation}/messages").json()[-1]["content"] == "I need the field's name."
    first, second = api.sent
    assert "slug and key are both required" in json.dumps(second["messages"][-1])  # the tool ran, and Claude was told
    for part in ("tools", "system"):
        assert _unmarked(first[part]) == _unmarked(second[part])
    assert [_unmarked(m["content"]) for m in first["messages"]] == [
        _unmarked(m["content"]) for m in second["messages"][:len(first["messages"])]]
    one, two = (usage for kind, usage in counted if kind == "sage")
    assert two.prompt_tokens_details.cached_tokens == one.prompt_tokens

"""A Sage reply the model did not finish, through the whole chat loop: the person is told, a half-written tool call is
sent back and not run, and an empty reply is not stored."""

import json
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from openai.types.chat import ChatCompletionMessageToolCall
from openai.types.chat.chat_completion_message_tool_call import Function

from src._test_streaming_mock import MockResponse, recv_non_streaming
from src.routes import message_routes

QUESTION = "how has the NDVI of my field changed?"
# Without a slug and key this tool answers before it touches the Brain, with these words: they show that it ran.
RAN = "slug and key are both required"


def _call(arguments: str) -> list[ChatCompletionMessageToolCall]:
    return [ChatCompletionMessageToolCall(id="call_1", type="function",
                                          function=Function(name="brain_trajectory", arguments=arguments))]


def _ask(client, websocket_url_for_map, replies: list[MockResponse]) -> tuple[list[dict], list[dict]]:
    """Sends one question to a model that gives `replies` in turn: what the model was sent, and the stored messages."""
    made = client.post("/api/maps/create", json={"title": f"Unfinished {uuid.uuid4()}", "link_accessible": True}).json()
    sent: list[dict] = []

    async def answer(*_, **kwargs):
        sent.append(kwargs)
        return replies.pop(0)

    with patch("src.routes.message_routes.get_openai_client") as model:
        model.return_value = AsyncMock()
        model.return_value.chat.completions.create = AsyncMock(side_effect=answer)
        conversation = client.post("/api/conversations", json={"project_id": made["project_id"]}).json()["id"]
        with client.websocket_connect(websocket_url_for_map(made["id"], conversation)) as websocket:
            assert client.post(
                f"/api/maps/conversations/{conversation}/maps/{made['id']}/send",
                json={"message": {"role": "user", "content": QUESTION}, "selected_feature": None},
            ).status_code == 200
            for _ in range(40):
                message = recv_non_streaming(websocket)
                if message.get("role") == "assistant" and not message.get("has_tool_calls"):
                    break
    return sent, client.get(f"/api/conversations/{conversation}/messages").json()


@pytest.mark.anyio
@pytest.mark.timeout(120)
async def test_an_answer_cut_at_the_limit_says_so(sync_auth_client, websocket_url_for_map):
    _, stored = _ask(sync_auth_client, websocket_url_for_map, [
        MockResponse("Your field was greenest in", finish_reason="length")])
    assert stored[-1]["content"] == f"Your field was greenest in\n\n{message_routes.CUT_REPLY_NOTE}"


@pytest.mark.anyio
@pytest.mark.timeout(120)
async def test_a_half_written_call_goes_back_to_the_model(sync_auth_client, websocket_url_for_map):
    sent, stored = _ask(sync_auth_client, websocket_url_for_map, [
        MockResponse(None, _call('{"slug": "", "ke'), finish_reason="length"),
        MockResponse(None, _call(json.dumps({"slug": "", "key": ""}))),
        MockResponse("I need the field's name.")])
    results = [[m["content"] for m in request["messages"] if m.get("role") == "tool"] for request in sent]
    assert "was not run" in results[1][0] and RAN not in results[1][0]
    assert RAN in results[2][-1]  # sent again whole, it ran
    assert stored[-1]["content"] == "I need the field's name."


@pytest.mark.anyio
@pytest.mark.timeout(120)
async def test_an_empty_reply_is_not_kept_and_the_person_is_told(sync_auth_client, websocket_url_for_map):
    _, stored = _ask(sync_auth_client, websocket_url_for_map, [MockResponse("")])
    assert [m["content"] for m in stored if m["role"] == "assistant"] == [message_routes.UNFINISHED_TURN_REPLY]

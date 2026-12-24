"""A question the code answers by itself waits for nothing that only the model needs; one the model answers has it all, in order.

Live on 2026-12-24 the map was described before every answer began: 2 to 6 s on a map with many layers."""

import uuid
from unittest.mock import AsyncMock, patch

import pytest

from src._test_streaming_mock import MockResponse, recv_non_streaming
from src.routes import message_routes

QUESTION = "What should I do this week?"


def _ask(client, websocket_url_for_map, questions: list[str]) -> tuple[list[dict], list[dict]]:
    """What the model was sent for these questions of one conversation, and the messages kept."""
    made = client.post("/api/maps/create", json={"title": f"Quick {uuid.uuid4()}", "link_accessible": True}).json()
    sent: list[dict] = []

    async def answer(*_, **kwargs):
        sent.append(kwargs)
        return MockResponse(f"Answer {len(sent)}.")

    with patch("src.routes.message_routes.get_openai_client") as model:
        model.return_value = AsyncMock()
        model.return_value.chat.completions.create = AsyncMock(side_effect=answer)
        conversation = client.post("/api/conversations", json={"project_id": made["project_id"]}).json()["id"]
        for question in questions:
            with client.websocket_connect(websocket_url_for_map(made["id"], conversation)) as websocket:
                assert client.post(f"/api/maps/conversations/{conversation}/maps/{made['id']}/send",
                                   json={"message": {"role": "user", "content": question}, "selected_feature": None}).status_code == 200
                for _ in range(40):
                    message = recv_non_streaming(websocket)
                    if message.get("role") == "assistant" and not message.get("has_tool_calls"):
                        break
    return sent, client.get(f"/api/conversations/{conversation}/messages").json()


@pytest.mark.anyio
@pytest.mark.timeout(120)
async def test_the_model_reads_the_map_before_each_question(sync_auth_client, websocket_url_for_map):
    sent, stored = _ask(sync_auth_client, websocket_url_for_map, [QUESTION, "And next week?"])
    for request, question in zip(sent, (QUESTION, "And next week?"), strict=True):
        messages = request["messages"]
        asked = next(n for n, m in enumerate(messages) if m["role"] == "user" and question in str(m["content"]))
        assert asked == max(n for n, m in enumerate(messages) if m["role"] == "user")
        told = [n for n, m in enumerate(messages) if "<MapState>" in str(m["content"])]
        assert told and told[-1] < asked
    assert [m["content"] for m in stored if m["role"] in ("user", "assistant")] == [QUESTION, "Answer 1.", "And next week?", "Answer 2."]


@pytest.mark.anyio
@pytest.mark.timeout(120)
async def test_a_quick_answer_does_not_wait_for_the_description_of_the_map(sync_auth_client, websocket_url_for_map, monkeypatch):
    async def quick(*, map_id, session, user_id, conversation, openai_messages):
        assert openai_messages[-1] == {"role": "user", "content": QUESTION}
        await message_routes._say_without_model("Done.", map_id=map_id, user_id=user_id, partner_id=session.get_org_id(),
                                                conversation_id=conversation.id, turn_id="quick")
        return "place_plants"

    describe = AsyncMock(side_effect=AssertionError("the map was described for nobody"))
    monkeypatch.setattr(message_routes, "_run_first_fast_path", quick)
    monkeypatch.setattr(message_routes, "get_map_description", describe)
    sent, stored = _ask(sync_auth_client, websocket_url_for_map, [QUESTION])
    assert sent == [] and describe.await_count == 0
    assert [(m["role"], m["content"]) for m in stored] == [("user", QUESTION), ("assistant", "Done.")]

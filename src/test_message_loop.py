import pytest
import uuid
import os
from unittest.mock import patch, AsyncMock

from src._test_streaming_mock import MockResponse, recv_non_streaming


@pytest.fixture
def test_map_fixture(sync_auth_client):
    # Create a map with a project embedded
    response = sync_auth_client.post(
        "/api/maps/create",
        json={
            "title": f"Test Message Loop Map {uuid.uuid4()}",
            "link_accessible": True,
        },
    )
    assert response.status_code == 200
    data = response.json()
    map_id = data["id"]
    project_id = data["project_id"]

    return {"map_id": map_id, "project_id": project_id}


@pytest.fixture
def test_vector_layer(sync_auth_client, test_map_fixture):
    map_id = test_map_fixture["map_id"]
    with open("/app/test_fixtures/UScounties.gpkg", "rb") as f:
        response = sync_auth_client.post(
            f"/api/maps/{map_id}/layers",
            files={"file": ("UScounties.gpkg", f, "application/octet-stream")},
            data={"layer_name": "US Counties", "add_layer_to_map": "true"},
        )

    assert response.status_code == 200
    layer_data = response.json()
    layer_id = layer_data["id"]

    return layer_id


@pytest.mark.anyio
@pytest.mark.timeout(120)
async def test_message_simple_response(
    test_map_fixture, sync_auth_client, websocket_url_for_map
):
    map_id = test_map_fixture["map_id"]
    project_id = test_map_fixture["project_id"]

    def create_response_queue():
        return [
            MockResponse(
                "This is a test map without layers.",
                None,
            ),
        ]

    response_queue = create_response_queue()

    with patch("src.routes.message_routes.get_openai_client") as mock_get_client:
        mock_client = AsyncMock()

        async def mock_create(*args, **kwargs):
            return response_queue.pop(0)

        mock_client.chat.completions.create = AsyncMock(side_effect=mock_create)
        mock_get_client.return_value = mock_client

        # Create a conversation
        conversation_response = sync_auth_client.post(
            "/api/conversations",
            json={"project_id": project_id},
        )
        assert conversation_response.status_code == 200
        conversation_id = conversation_response.json()["id"]

        with sync_auth_client.websocket_connect(
            websocket_url_for_map(map_id, conversation_id)
        ) as websocket:
            response = sync_auth_client.post(
                f"/api/maps/conversations/{conversation_id}/maps/{map_id}/send",
                json={
                    "message": {
                        "role": "user",
                        "content": "Hello, can you tell me about this map?",
                    },
                    "selected_feature": None,
                },
            )

            assert response.status_code == 200
            result = response.json()
            assert result["status"] == "processing_started"

            sent_msg = recv_non_streaming(websocket)
            assert sent_msg["role"] == "user"
            assert "tell me about this map" in sent_msg["content"]
            assert not sent_msg["has_tool_calls"]
            assert sent_msg["conversation_id"] == conversation_id

            msg = recv_non_streaming(websocket)
            assert msg["ephemeral"] and msg["action"] == "Sage is thinking..."
            msg = recv_non_streaming(websocket)
            assert (
                msg["ephemeral"]
                and msg["action"] == "Sage is thinking..."
                and msg["status"] == "completed"
            )

            assistant_msg = recv_non_streaming(websocket)
            assert assistant_msg["role"] == "assistant"
            assert "test map without layers" in assistant_msg["content"]
            assert assistant_msg["conversation_id"] == conversation_id

        messages_response = sync_auth_client.get(
            f"/api/conversations/{conversation_id}/messages",
        )

        assert messages_response.status_code == 200
        messages = messages_response.json()

        user_messages = [m for m in messages if m["role"] == "user"]
        assistant_messages = [m for m in messages if m["role"] == "assistant"]

        assert len(user_messages) >= 1
        assert len(assistant_messages) >= 1
        assert user_messages[0]["content"] == "Hello, can you tell me about this map?"
        assert "test map without layers" in assistant_messages[0]["content"]
        assert len(assistant_messages[0]["content"]) > 0


@pytest.mark.skipif(
    os.environ.get("MUNDI_RUN_LIVE_LLM_TESTS") != "1"
    or os.environ.get("OPENAI_API_KEY") in (None, ""),
    reason="Set MUNDI_RUN_LIVE_LLM_TESTS=1 and OPENAI_API_KEY to run live LLM tests",
)
def test_error_recovery(test_map_fixture, sync_auth_client):
    map_id = test_map_fixture["map_id"]
    project_id = test_map_fixture["project_id"]

    # Create a conversation
    conversation_response = sync_auth_client.post(
        "/api/conversations",
        json={"project_id": project_id},
    )
    assert conversation_response.status_code == 200
    conversation_id = conversation_response.json()["id"]

    response = sync_auth_client.post(
        f"/api/maps/conversations/{conversation_id}/maps/{map_id}/send",
        json={
            "message": {
                "role": "user",
                "content": "Calculate centroids for a layer with ID 'nonexistent_123'.",
            },
            "selected_feature": None,
        },
    )

    assert response.status_code == 200

    response = sync_auth_client.post(
        f"/api/maps/conversations/{conversation_id}/maps/{map_id}/send",
        json={
            "message": {
                "role": "user",
                "content": "What GIS operations are available in this system?",
            },
            "selected_feature": None,
        },
    )

    assert response.status_code == 200
    messages_response = sync_auth_client.get(
        f"/api/conversations/{conversation_id}/messages",
    )

    assert messages_response.status_code == 200
    messages = messages_response.json()

    user_messages = [m for m in messages if m["role"] == "user"]
    assistant_messages = [
        m
        for m in messages
        if m["role"] == "assistant" and "content" in m and m["content"]
    ]

    assert len(user_messages) >= 2
    assert len(assistant_messages) >= 2

    last_response = assistant_messages[-1]["content"].lower()
    operation_terms = ["gis", "operation", "analysis", "function", "tool"]
    has_operation_info = any(term in last_response for term in operation_terms)
    assert has_operation_info


@pytest.mark.anyio
@pytest.mark.timeout(120)
async def test_sequential_response_handling(
    test_map_fixture, sync_auth_client, websocket_url_for_map
):
    map_id = test_map_fixture["map_id"]
    project_id = test_map_fixture["project_id"]

    def create_response_queue():
        return [
            MockResponse(
                "First, GIS is a system for spatial data. Second, spatial analysis examines location relationships. Third, GIS enables spatial analysis.",
                None,
            ),
        ]

    response_queue = create_response_queue()

    with patch("src.routes.message_routes.get_openai_client") as mock_get_client:
        mock_client = AsyncMock()

        async def mock_create(*args, **kwargs):
            return response_queue.pop(0)

        mock_client.chat.completions.create = AsyncMock(side_effect=mock_create)
        mock_get_client.return_value = mock_client

        # Create a conversation
        conversation_response = sync_auth_client.post(
            "/api/conversations",
            json={"project_id": project_id},
        )
        assert conversation_response.status_code == 200
        conversation_id = conversation_response.json()["id"]

        with sync_auth_client.websocket_connect(
            websocket_url_for_map(map_id, conversation_id)
        ) as websocket:
            response = sync_auth_client.post(
                f"/api/maps/conversations/{conversation_id}/maps/{map_id}/send",
                json={
                    "message": {
                        "role": "user",
                        "content": (
                            "First, describe what a GIS is. Second, explain what spatial analysis is. "
                            "Third, tell me about the relationship between them."
                        ),
                    },
                    "selected_feature": None,
                },
            )

            assert response.status_code == 200

            sent_msg = recv_non_streaming(websocket)
            assert sent_msg["role"] == "user"
            assert not sent_msg["has_tool_calls"]
            assert sent_msg["conversation_id"] == conversation_id

            msg = recv_non_streaming(websocket)
            assert msg["ephemeral"] and msg["action"] == "Sage is thinking..."
            msg = recv_non_streaming(websocket)
            assert (
                msg["ephemeral"]
                and msg["action"] == "Sage is thinking..."
                and msg["status"] == "completed"
            )

            assistant_msg = recv_non_streaming(websocket)
            assert assistant_msg["role"] == "assistant"
            assert "GIS" in assistant_msg["content"]
            assert assistant_msg["conversation_id"] == conversation_id

        messages_response = sync_auth_client.get(
            f"/api/conversations/{conversation_id}/messages",
        )

        assert messages_response.status_code == 200
        messages = messages_response.json()

        assistant_messages = [
            m
            for m in messages
            if m["role"] == "assistant" and "content" in m and m["content"]
        ]

        assert len(assistant_messages) >= 1

        combined_response = " ".join([m["content"].lower() for m in assistant_messages])

        assert "gis" in combined_response, "Response should mention GIS"
        assert "spatial analysis" in combined_response, (
            "Response should mention spatial analysis"
        )
        assert "relationship" in combined_response or "connect" in combined_response, (
            "Response should discuss the relationship"
        )

        structure_indicators = [
            "first",
            "second",
            "third",
            "1.",
            "2.",
            "3.",
            "what is gis",
            "spatial analysis is",
            "relationship between",
        ]

        has_structure = any(
            indicator in combined_response for indicator in structure_indicators
        )
        assert has_structure, (
            "Response should have a structured format addressing each part"
        )


@pytest.mark.anyio
@pytest.mark.skipif(
    os.environ.get("OPENAI_API_KEY") is None or os.environ.get("OPENAI_API_KEY") == "",
    reason="OPENAI_API_KEY is required for these tests",
)
async def test_map_locking_prevents_concurrent_requests(auth_client, monkeypatch):
    import asyncio

    monkeypatch.setattr("src.services.chat_turns.WAIT_FOR_LAST_S", 0.0)

    map_response = await auth_client.post(
        "/api/maps/create",
        json={
            "title": f"Test Lock Map {uuid.uuid4()}",
            "link_accessible": True,
        },
    )
    assert map_response.status_code == 200
    map_id = map_response.json()["id"]

    # Extract project_id from map response
    project_id = map_response.json()["project_id"]

    # Create a conversation
    conversation_response = await auth_client.post(
        "/api/conversations",
        json={"project_id": project_id},
    )
    assert conversation_response.status_code == 200
    conversation_id = conversation_response.json()["id"]

    tasks = [
        auth_client.post(
            f"/api/maps/conversations/{conversation_id}/maps/{map_id}/send",
            json={
                "message": {
                    "role": "user",
                    "content": "Hi",
                },
                "selected_feature": None,
            },
        ),
        auth_client.post(
            f"/api/maps/conversations/{conversation_id}/maps/{map_id}/send",
            json={
                "message": {
                    "role": "user",
                    "content": "Hi",
                },
                "selected_feature": None,
            },
        ),
    ]

    response1, response2 = await asyncio.gather(*tasks, return_exceptions=True)

    # Narrow types by asserting no exceptions were returned
    maybe_responses = [response1, response2]
    exceptions = [e for e in maybe_responses if isinstance(e, BaseException)]
    assert not exceptions, f"Requests raised exceptions: {exceptions}"

    responses = [r for r in maybe_responses if not isinstance(r, BaseException)]
    status_codes = [r.status_code for r in responses]

    assert 200 in status_codes, "At least one request should succeed"
    assert 409 in status_codes, "At least one request should be blocked by locking"

    conflict_response = next(r for r in responses if r.status_code == 409)
    assert "still answering your last question" in conflict_response.json()["detail"]


@pytest.mark.anyio
@pytest.mark.timeout(120)
async def test_a_figure_that_stands_nowhere_is_counted_after_the_answer(test_map_fixture, sync_auth_client, websocket_url_for_map, monkeypatch):
    """Nothing looked at Sage's numbers once she was live; 731 stands in nothing she was given (src/services/sage_numbers.py)."""
    import asyncio

    from src.dependencies import health_metrics

    counted: dict[str, int] = {}
    real = health_metrics.count

    async def count(name, labels=None, by=1):
        if name == "sage_figures_total":
            counted[labels["source"]] = counted.get(labels["source"], 0) + by
        await real(name, labels, by)

    monkeypatch.setattr(health_metrics, "count", count)
    map_id = test_map_fixture["map_id"]
    with patch("src.routes.message_routes.get_openai_client") as client:
        model = AsyncMock()
        model.chat.completions.create = AsyncMock(side_effect=lambda *a, **k: MockResponse("Your field of 14.9 ha holds 731 plants.", None))
        client.return_value = model
        chat = sync_auth_client.post("/api/conversations", json={"project_id": test_map_fixture["project_id"]}).json()["id"]
        with sync_auth_client.websocket_connect(websocket_url_for_map(map_id, chat)) as websocket:
            sent = sync_auth_client.post(f"/api/maps/conversations/{chat}/maps/{map_id}/send", json={
                "message": {"role": "user", "content": "My field is 14.87 ha. Write one sentence about it."}, "selected_feature": None})
            assert sent.status_code == 200
            for _ in range(6):
                if recv_non_streaming(websocket).get("role") == "assistant":
                    break
            for _ in range(50):
                if counted:
                    break
                await asyncio.sleep(0.1)
    assert counted == {"found": 1, "none": 1}

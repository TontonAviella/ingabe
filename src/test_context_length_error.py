import pytest
import uuid
from unittest.mock import patch, AsyncMock
from openai import BadRequestError

from src._test_streaming_mock import recv_non_streaming
from src.routes import message_routes


@pytest.fixture
def test_map_fixture(sync_auth_client):
    map_title = f"Test Context Length Error Map {uuid.uuid4()}"

    response = sync_auth_client.post(
        "/api/maps/create",
        json={
            "title": map_title,
            "link_accessible": True,
        },
    )
    assert response.status_code == 200
    data = response.json()
    return {"map_id": data["id"], "project_id": data["project_id"]}


@pytest.mark.anyio
@pytest.mark.timeout(120)
async def test_websocket_context_length_exceeded_error(
    test_map_fixture, sync_auth_client, websocket_url_for_map
):
    """Test that context length exceeded error is properly handled and sent via websocket"""

    # Create the BadRequestError with the specific error format
    # Note: OpenAI library expects code/type/param at top level of body, not nested under 'error'
    error_body = {
        "message": "This model's maximum context length is 200000 tokens. However, your messages resulted in 311486 tokens (309560 in the messages, 1926 in the functions). Please reduce the length of the messages or functions.",
        "type": "invalid_request_error",
        "param": "messages",
        "code": "context_length_exceeded",
    }

    def mock_openai_error(*args, **kwargs):
        from unittest.mock import Mock

        response = Mock()
        response.request = Mock()
        response.status_code = 400
        response.headers = {"x-request-id": "test"}
        raise BadRequestError("Error code: 400", response=response, body=error_body)

    with patch("src.routes.message_routes.get_openai_client") as mock_get_client:
        mock_client = AsyncMock()
        mock_client.chat.completions.create = AsyncMock(side_effect=mock_openai_error)
        mock_get_client.return_value = mock_client

        map_id = test_map_fixture["map_id"]
        project_id = test_map_fixture["project_id"]

        # Create conversation
        response = sync_auth_client.post(
            "/api/conversations",
            json={"project_id": project_id},
        )
        assert response.status_code == 200
        conversation_id = response.json()["id"]

        with sync_auth_client.websocket_connect(
            websocket_url_for_map(map_id, conversation_id)
        ) as websocket:
            # Send message that will trigger the error
            response = sync_auth_client.post(
                f"/api/maps/conversations/{conversation_id}/maps/{map_id}/send",
                json={
                    "message": {
                        "role": "user",
                        "content": "This should trigger context length exceeded error",
                    },
                    "selected_feature": None,
                },
            )
            assert response.status_code == 200

            # said in the chat itself, once, in words without "LLM" or a bug of "Mundi" (until 2027-01-01)
            told = None
            for _ in range(20):
                message = recv_non_streaming(websocket)
                assert "error_message" not in message
                if message.get("role") == "assistant":
                    told = message["content"]
                    break
        assert told == message_routes.CHAT_TOO_LONG_REPLY
        kept = sync_auth_client.get(f"/api/conversations/{conversation_id}/messages").json()
        assert [m["content"] for m in kept if m["role"] == "assistant"] == [message_routes.CHAT_TOO_LONG_REPLY]

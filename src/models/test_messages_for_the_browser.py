"""What the browser gets of a chat: words. Which tools Sage used, and with what inputs, stays on the server."""
import datetime
import json
from types import SimpleNamespace

from src.models.messages import convert_mundi_message_to_sanitized


def _sent(message: dict) -> str:
    row = SimpleNamespace(id=1, message_json=message, map_id="M1", conversation_id=5,
                          created_at=datetime.datetime(2026, 12, 24, tzinfo=datetime.timezone.utc))
    return convert_mundi_message_to_sanitized(row).model_dump_json()  # type: ignore[arg-type]


def test_a_step_is_sent_without_its_tool_or_inputs():
    call = {"id": "call_1", "type": "function", "function": {
        "name": "new_layer_from_postgis", "arguments": json.dumps({"query": "SELECT secret FROM farms"})}}
    sent = _sent({"role": "assistant", "content": "Let me look.", "tool_calls": [call]})
    assert json.loads(sent)["has_tool_calls"] is True and json.loads(sent)["content"] == "Let me look."
    for inside in ("new_layer_from_postgis", "SELECT", "farms", "call_1"):
        assert inside not in sent


def test_what_a_tool_answered_is_not_sent():
    sent = _sent({"role": "tool", "tool_call_id": "call_1", "content": json.dumps({"status": "error", "error": "no such table"})})
    assert "no such table" not in sent and json.loads(sent)["content"] is None


def test_a_reply_read_from_a_question_card_says_which_one():
    card = {"layer_id": "L1", "card_id": "plant_count", "plot": 5}
    assert json.loads(_sent({"role": "assistant", "content": "Plot 5.", "card": card}))["card"] == card
    assert json.loads(_sent({"role": "assistant", "content": "Hello."}))["card"] is None

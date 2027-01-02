"""The pieces of an answer are numbered, so that the page can tell when one is missing (frontendts/src/lib/sageLine.ts)."""
import pytest

from src.routes import websocket


@pytest.mark.anyio
async def test_every_answer_counts_its_pieces_from_the_first(monkeypatch):
    sent = []

    async def send(payload):
        sent.append((payload.conversation_id, payload.turn_id, payload.piece, payload.token, payload.done))

    monkeypatch.setattr(websocket, "_publish_and_distribute", send)
    await websocket.kue_stream_token(7, "Let me ", turn_id="a")
    await websocket.kue_stream_token(8, "Another chat", turn_id="b")
    await websocket.kue_stream_token(7, "check…", turn_id="a")
    await websocket.kue_stream_token(7, "", done=True, turn_id="a")
    await websocket.kue_stream_token(7, "The plants are green.", turn_id="a")  # after the step: the same turn, a new text
    assert sent == [(7, "a", 0, "Let me ", False), (8, "b", 0, "Another chat", False), (7, "a", 1, "check…", False), (7, "a", 0, "", True),
                    (7, "a", 0, "The plants are green.", False)]

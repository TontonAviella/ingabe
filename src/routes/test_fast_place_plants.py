"""A plain question about one place is answered by the code, without a model (_maybe_run_fast_place_plants_turn)."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

import src.routes.message_routes as message_routes
from src.tools import place_view

TOLD = {"status": "success", "place": "Kivumu cell", "within": {}, "showing": "Plants", "one_tap_away": [], "missing": [],
        "map": {"says": "Kivumu cell reads 0.62.", "facts": ["Kivumu cell reads 0.62"]}, "layers": [], "not_drawn": [], "sources": ["Plants: Sentinel-2, 10 m squares."]}


@pytest.fixture
def turn(monkeypatch):
    state: dict[str, Any] = {"result": TOLD, "asked": [], "saved": [], "said": []}

    class Conn:
        async def fetchval(self, *args):
            return "Pproject"

        async def execute(self, sql, *values):
            state["saved"].append(json.loads(values[2])["content"])

    @asynccontextmanager
    async def conn(*args, **kwargs):
        yield Conn()

    @asynccontextmanager
    async def action(*args, **kwargs):
        yield None

    async def tool(args, meta):
        state["asked"].append((args, meta.project_id))
        return state["result"]

    async def token(conversation_id, text, done=False, turn_id=None):
        state["said"].append((text, done))

    monkeypatch.setattr(message_routes, "async_conn", conn)
    monkeypatch.setattr(message_routes, "kue_ephemeral_action", action)
    monkeypatch.setattr(message_routes, "kue_stream_token", token)
    monkeypatch.setattr(message_routes, "capture_for_session", lambda *args: None)
    monkeypatch.setattr(message_routes, "get_request_industry", lambda: "agriculture")
    monkeypatch.setattr(place_view, "show_plants_of_a_place", tool)

    def ask(text: str, messages: list[dict] | None = None) -> bool:
        return asyncio.run(message_routes._maybe_run_fast_place_plants_turn(
            map_id="Mmap", session=SimpleNamespace(get_org_id=lambda: None), user_id="11111111-1111-1111-1111-111111111111",  # type: ignore[arg-type]
            conversation=SimpleNamespace(id=7), openai_messages=messages or [{"role": "user", "content": text}]))  # type: ignore[arg-type]

    state["ask"] = ask
    return state


def test_the_places_map_is_told_and_kept_in_the_conversation(turn):
    assert turn["ask"]("How green was Kivumu cell last month?") is True
    args, project = turn["asked"][0]
    assert (args.name, args.level, args.months_back, project) == ("Kivumu", "cell", [1], "Pproject")
    assert len(turn["saved"]) == 1 and "Kivumu cell reads 0.62" in turn["saved"][0]
    assert turn["said"] == [(turn["saved"][0], False), ("", True)]


def test_a_name_several_places_share_is_asked_about(turn):
    turn["result"] = {"status": "ambiguous", "admin_level": "sector", "admin_name": "Remera", "match_count": 2,
                      "candidates": [{"name": "Remera", "district": "Gasabo"}, {"name": "Remera", "district": "Musanze"}]}
    assert turn["ask"]("How green is Remera sector?") is True
    assert "Which one do you mean?" in turn["saved"][0] and "Gasabo" in turn["saved"][0]


def test_the_reading_is_not_run_again_at_each_step_of_the_models_answer(turn):
    """It failed, the model took over and called a tool of its own: the question is still the last thing the person said."""
    question = {"role": "user", "content": "How green is Kivumu cell?"}
    working = [question, {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]}, {"role": "tool", "tool_call_id": "1", "content": "{}"}]
    assert turn["ask"]("", working) is False and turn["asked"] == []
    assert turn["ask"]("", [question, {"role": "system", "content": "The map holds no photo."}]) is True


def test_a_reading_that_takes_too_long_is_left_to_the_model(turn, monkeypatch):
    async def never(args, meta):
        await asyncio.sleep(5)

    monkeypatch.setattr(place_view, "show_plants_of_a_place", never)
    monkeypatch.setattr(message_routes, "_tool_timeout_seconds", lambda: 0.01)
    assert turn["ask"]("How green is Kivumu cell?") is False and turn["saved"] == []


@pytest.mark.parametrize("text, result", [
    ("How green is Kivum cell?", {"status": "not_found", "error": "There is no Rwanda cell named 'Kivum'."}),
    ("How green is Kivumu cell?", {"status": "error", "error": "The satellite's picture could not be made just now."}),
    ("Why is Kivumu cell less green?", TOLD)])
def test_what_the_code_cannot_settle_is_left_to_the_model(turn, text, result):
    turn["result"] = result
    assert turn["ask"](text) is False and turn["saved"] == [] and turn["said"] == []

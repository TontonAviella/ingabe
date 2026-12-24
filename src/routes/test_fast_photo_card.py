"""A question that a card of the drone photo answers is answered from the card, without a model (_maybe_run_fast_photo_card_turn)."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

import src.routes.message_routes as message_routes
from src.tools import drone_photo_tools

CARD = {"layer_id": "L1", "card_id": "plant_count", "plot": None}


def _photo(layer_id: str, name: str) -> dict[str, Any]:
    return {"layer_id": layer_id, "name": name, "type": "raster", "metadata": {"cog_key": f"cog/{layer_id}.tif", "cog_status": "ready"}, "bounds": [29.5, -2.3, 29.6, -2.2]}


@pytest.fixture
def turn(monkeypatch):
    state: dict[str, Any] = {"told": ("**1,400 plants.**", CARD), "photos": [_photo("L1", "Hill map")], "industry": "agriculture",
                             "asked": [], "saved": [], "said": []}

    class Conn:
        async def fetchval(self, *args):
            return "Pproject"

        async def execute(self, sql, *values):
            state["saved"].append(json.loads(values[2]))

    @asynccontextmanager
    async def conn(*args, **kwargs):
        yield Conn()

    @asynccontextmanager
    async def action(*args, **kwargs):
        yield None

    async def rasters(*args):
        return state["photos"]

    async def answer(layer_id, *, card_id, land, meta):
        state["asked"].append((layer_id, card_id, land, meta.project_id))
        return state["told"]

    async def token(conversation_id, text, done=False, turn_id=None):
        state["said"].append((text, done))

    monkeypatch.setattr(message_routes, "async_conn", conn)
    monkeypatch.setattr(message_routes, "_map_rasters", rasters)
    monkeypatch.setattr(message_routes, "kue_ephemeral_action", action)
    monkeypatch.setattr(message_routes, "kue_stream_token", token)
    monkeypatch.setattr(message_routes, "capture_for_session", lambda *args: None)
    monkeypatch.setattr(message_routes, "get_request_industry", lambda: state["industry"])
    monkeypatch.setattr(drone_photo_tools, "answer_from_card", answer)

    def ask(*questions: str) -> bool:
        messages = [message for question in questions for message in ({"role": "assistant", "content": "Yes?"}, {"role": "user", "content": question})]
        return asyncio.run(message_routes._maybe_run_fast_photo_card_turn(
            map_id="Mmap", session=SimpleNamespace(get_org_id=lambda: None), user_id="11111111-1111-1111-1111-111111111111",  # type: ignore[arg-type]
            conversation=SimpleNamespace(id=7), openai_messages=messages))  # type: ignore[arg-type]

    state["ask"] = ask
    return state


def test_the_cards_answer_is_told_and_kept_with_the_card_it_came_from(turn):
    assert turn["ask"]("How many plants came up?") is True
    assert turn["asked"] == [("L1", "plant_count", None, "Pproject")]
    assert turn["saved"] == [{"role": "assistant", "content": "**1,400 plants.**", "card": CARD}]
    assert turn["said"] == [("**1,400 plants.**", False), ("", True)]


def test_one_plot_is_asked_for_by_its_number(turn):
    assert turn["ask"]("how many plants in plot 5") is True
    assert turn["asked"] == [("L1", "plant_count", "Plot 5", "Pproject")]


def test_what_a_card_does_not_answer_goes_to_the_model(turn):
    turn["told"] = None
    assert turn["ask"]("How many plants came up?") is False and turn["saved"] == turn["said"] == []
    turn["asked"].clear()
    assert turn["ask"]("Which plot has the most plants?") is False
    assert turn["ask"]("How big is plot 5?", "how many plants are there?") is False  # there: in plot 5?
    turn["industry"] = "telecom"
    assert turn["ask"]("How many plants came up?") is False
    assert turn["asked"] == []


def test_a_card_that_cannot_be_read_leaves_the_question_to_the_model(turn, monkeypatch):
    async def broken(*args, **kwargs):
        raise OSError("the storage did not answer")

    async def never(*args, **kwargs):
        await asyncio.sleep(5)

    monkeypatch.setattr(message_routes, "PHOTO_CARD_SECONDS", 0.01)
    for reading in (broken, never):
        monkeypatch.setattr(drone_photo_tools, "answer_from_card", reading)
        assert turn["ask"]("How many plants came up?") is False
    assert turn["saved"] == turn["said"] == []


def test_of_two_photos_the_one_named_is_read_and_none_is_guessed(turn):
    turn["photos"].append(_photo("L2", "Valley map"))
    assert turn["ask"]("How many plants came up?") is False and turn["asked"] == []
    assert turn["ask"]('About the drone photo "Valley map": How many plants came up?') is True
    assert [asked[0] for asked in turn["asked"]] == ["L2"]

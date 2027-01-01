"""The close look at one tower photo and the questions others asked (src/routes/tower_routes.py), end to end on a seeded inspection
(test_fixtures/towers.py) with its photo in storage. Only the model's answers are stood in for."""

from __future__ import annotations

import asyncio
import io
import time

import pytest
from PIL import Image

from src.dependencies.sage_allowed import question_left, sage_on
from src.routes import tower_routes
from src.routes.test_tower_routes import _as, _base, seeded, switched_on  # noqa: F401  (two are fixtures)
from src.services import asked_questions, close_look, tower_inspection
from src.wsgi import app
from test_fixtures.towers import SHA, admin


@pytest.fixture
def looks(monkeypatch, switched_on):  # noqa: F811
    """The pictures the model was shown; the close look switched on, no suggestions on the photo, no day's limit for anybody."""
    shown: list[tuple[int, int]] = []

    async def look_at_photo(redis, photo, facts, parts, nouns):
        shown.append(photo.size)
        return {"method": close_look.METHOD, "worries": [{"text": "rust on a bolt"}]}

    async def no_work(*args, **kwargs):
        return {}

    monkeypatch.setattr(close_look, "enabled", lambda: True)
    monkeypatch.setattr(close_look, "look_at_photo", look_at_photo)
    monkeypatch.setattr(tower_inspection, "photo_work", no_work)
    for limit in (question_left, sage_on):
        app.dependency_overrides[limit] = lambda: None
    yield shown
    for limit in (question_left, sage_on):
        app.dependency_overrides.pop(limit, None)


@pytest.mark.anyio
async def test_a_photo_is_looked_at_once_and_its_look_and_small_picture_stay(client, seeded, looks):  # noqa: F811
    ids = await seeded.make()
    _as(ids["owner"])
    photo = f"{_base(ids['layer'])}/photos/{SHA}/close-look"
    assert (await client.get(photo)).json()["status"] == "none"
    assert (await client.get(f"{photo}/photo.jpg")).status_code == 404

    state = (await client.post(photo)).json()
    deadline = time.monotonic() + 15
    while state["status"] == "working" and time.monotonic() < deadline:  # it goes on in the background
        await asyncio.sleep(0.05)
        state = (await client.get(photo)).json()
    assert state["status"] == "ready" and state["result"]["worries"] == [{"text": "rust on a bolt"}]

    small = await client.get(f"{photo}/photo.jpg")
    assert small.headers["content-type"] == "image/jpeg" and "private" in small.headers["cache-control"]
    assert max(Image.open(io.BytesIO(small.content)).size) == min(close_look.THUMB_PX, max(looks[0]))
    assert (await client.post(photo)).json()["status"] == "ready" and len(looks) == 1  # paid for once


@pytest.mark.anyio
async def test_a_question_is_offered_to_others_once_enough_people_asked_it(client, seeded, looks, monkeypatch):  # noqa: F811
    ids = await seeded.make()
    asked = f"{_base(ids['layer'])}/asked"
    monkeypatch.setattr(asked_questions, "MIN_ASKERS", 1)
    question = f"Which bolts look {ids['layer'].lower().translate(str.maketrans('0123456789', 'ghijklmnop'))} today?"  # this test's own

    async def read(industry, words, cards, learned):
        assert industry == "telecom" and words == "what about my bolts at Mast 7"
        return {"kind": "new", "id": "", "question": question}

    monkeypatch.setattr(asked_questions, "_read", read)
    _as(ids["owner"])
    try:
        assert (await client.post(asked, json={"question": " what about  my bolts at Mast 7"})).json() == {"kept": True}
        monkeypatch.setattr(asked_questions, "SHOWN", 1000)
        assert question in (await client.get(asked)).json()["questions"]  # the general words, never the person's own
        monkeypatch.setattr(asked_questions, "MIN_ASKERS", 2)
        assert question not in (await client.get(asked)).json()["questions"]
    finally:
        conn = await admin()
        await conn.execute("DELETE FROM asked_questions WHERE layer_id = $1", ids["layer"])
        await conn.execute("DELETE FROM common_questions WHERE question = $1", question)
        await conn.close()


def test_only_suggestions_of_tower_parts_have_a_word_for_the_model():
    assert set(tower_routes._NOUNS) == set(tower_inspection.PARTS)

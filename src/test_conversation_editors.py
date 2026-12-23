"""A project's editor can start a chat with Sage on it, as its owner can; a viewer and a stranger cannot."""
import uuid

import asyncpg
import pytest

from src.database.pool import _build_postgres_url
from src.dependencies.session import ServiceUserContext, verify_session_required
from src.wsgi import app


@pytest.fixture
async def shared():
    owner, editor, viewer = (str(uuid.uuid4()) for _ in range(3))
    tag = uuid.uuid4().hex[:10]  # each test its own project: the ids are unique keys
    project, map_id = f"PE{tag}", f"ME{tag}"
    conn = await asyncpg.connect(_build_postgres_url())
    try:
        await conn.execute("SELECT set_config('app.user_id', '', false)")  # seeding: the admin branch of RLS
        await conn.execute(
            "INSERT INTO user_mundiai_projects (id, owner_uuid, editor_uuids, viewer_uuids, title, industry) "
            "VALUES ($1, $2::uuid, ARRAY[$3::uuid], ARRAY[$4::uuid], 'shared', 'agriculture')",
            project, owner, editor, viewer)
        await conn.execute("INSERT INTO user_mundiai_maps (id, project_id, owner_uuid, title, layers) "
                           "VALUES ($1, $2, $3::uuid, 'shared', '{}')", map_id, project, owner)
    finally:
        await conn.close()
    yield {"owner": owner, "editor": editor, "viewer": viewer, "project": project, "map": map_id}
    app.dependency_overrides.pop(verify_session_required, None)


@pytest.mark.anyio
async def test_an_editor_starts_a_chat_on_a_project_they_edit(client, shared):
    for who, allowed in (("owner", True), ("editor", True), ("viewer", False), ("stranger", False)):
        user = shared.get(who) or str(uuid.uuid4())
        app.dependency_overrides[verify_session_required] = lambda user=user: ServiceUserContext(user)
        response = await client.post("/api/conversations", json={"project_id": shared["project"]})
        assert (response.status_code == 200) is allowed, (who, response.status_code)
        if allowed:
            assert response.json()["owner_uuid"] == user  # the chat is the asker's own
            listed = await client.get(f"/api/conversations?project_id={shared['project']}")
            assert response.json()["id"] in [c["id"] for c in listed.json()]


@pytest.mark.anyio
async def test_an_editor_starts_a_chat_from_a_first_message(shared):
    from src.dependencies.conversation import get_or_create_conversation

    made = await get_or_create_conversation("NEW", shared["map"], ServiceUserContext(shared["editor"]))
    assert made.project_id == shared["project"] and str(made.owner_uuid) == shared["editor"]
    with pytest.raises(Exception, match="not found"):
        await get_or_create_conversation("NEW", shared["map"], ServiceUserContext(shared["viewer"]))


@pytest.mark.anyio
async def test_an_editor_sends_messages_in_their_own_chat_and_no_one_else_does(shared):
    from fastapi import HTTPException

    from src.dependencies.conversation import get_or_create_conversation

    made = await get_or_create_conversation("NEW", shared["map"], ServiceUserContext(shared["editor"]))
    again = await get_or_create_conversation(str(made.id), shared["map"], ServiceUserContext(shared["editor"]))
    assert again.id == made.id  # the next message goes to the same chat
    for who in ("owner", "viewer"):  # a chat is its asker's alone, even for the project's owner
        with pytest.raises(HTTPException, match="not found"):
            await get_or_create_conversation(str(made.id), shared["map"], ServiceUserContext(shared[who]))


@pytest.mark.anyio
@pytest.mark.timeout(120)
async def test_an_editor_asks_sage_and_gets_an_answer(client, shared, monkeypatch):
    """The whole path of a first question, as the project's editor: chat, map description, the turn, the reply."""
    from unittest.mock import AsyncMock, patch

    from src._test_streaming_mock import MockResponse

    monkeypatch.setenv("SAGE_ABDICATION_GUARD", "0")
    app.dependency_overrides[verify_session_required] = lambda: ServiceUserContext(shared["viewer"])
    assert (await client.get(f"/api/maps/{shared['map']}/describe")).status_code == 403  # a viewer reads no description
    app.dependency_overrides[verify_session_required] = lambda: ServiceUserContext(shared["editor"])
    assert (await client.get(f"/api/maps/{shared['map']}/describe")).status_code == 200
    with patch("src.routes.message_routes.get_openai_client") as get_client:
        model = AsyncMock()
        model.chat.completions.create = AsyncMock(side_effect=lambda *a, **k: MockResponse("about 3,400 plants"))
        get_client.return_value = model
        sent = await client.post(f"/api/maps/conversations/NEW/maps/{shared['map']}/send?await_end=true",
                                 json={"message": {"role": "user", "content": "how many plants in plot 5?"},
                                       "selected_feature": None})
        assert sent.status_code == 200, sent.text
        chat = sent.json()["conversation_id"]
    said = (await client.get(f"/api/conversations/{chat}/messages")).json()
    assert any("about 3,400 plants" in str(m) for m in said), said
    assert (await client.post(f"/api/maps/{shared['map']}/messages/cancel")).status_code != 401  # may stop Sage
    # the chat is the editor's: another member of the project reads none of it
    conn = await asyncpg.connect(_build_postgres_url())
    try:
        await conn.execute("SELECT set_config('app.user_id', $1, false)", shared["viewer"])
        assert await conn.fetchval("SELECT count(*) FROM chat_completion_messages WHERE conversation_id = $1", chat) == 0
        await conn.execute("SELECT set_config('app.user_id', $1, false)", shared["editor"])
        assert await conn.fetchval("SELECT count(*) FROM chat_completion_messages WHERE conversation_id = $1", chat) > 0
    finally:
        await conn.close()


@pytest.mark.anyio
async def test_stop_stops_ones_own_chat_only(client, shared):
    """Two people ask on one map at the same moment: until 2026-12-23 one person's Stop also stopped the other's answer."""
    from src.dependencies.conversation import get_or_create_conversation
    from src.routes import message_routes

    chats = {who: (await get_or_create_conversation("NEW", shared["map"], ServiceUserContext(shared[who]))).id
             for who in ("owner", "editor")}
    conn = await asyncpg.connect(_build_postgres_url())
    try:
        await conn.execute("SELECT set_config('app.user_id', '', false)")
        for who in ("editor", "owner"):  # both wait for Sage; the owner asked last
            await conn.execute("INSERT INTO chat_completion_messages (map_id, sender_id, message_json, conversation_id) "
                               "VALUES ($1, $2::uuid, '{\"role\": \"user\", \"content\": \"how many?\"}', $3)",
                               shared["map"], shared[who], chats[who])
    finally:
        await conn.close()
    app.dependency_overrides[verify_session_required] = lambda: ServiceUserContext(shared["editor"])
    stop = f"/api/maps/{shared['map']}/messages/cancel"

    assert (await client.post(stop, json={"conversation_id": chats["editor"]})).status_code == 200
    assert message_routes._stop_asked(chats["editor"]) and not message_routes._stop_asked(chats["owner"])
    assert not message_routes._stop_asked(chats["editor"])  # read once: the next answer is not stopped
    assert (await client.post(stop, json={})).status_code == 200  # an older page names no chat: the person's own latest
    assert message_routes._stop_asked(chats["editor"]) and not message_routes._stop_asked(chats["owner"])
    assert (await client.post(stop, json={"conversation_id": chats["owner"]})).status_code == 404
    assert not message_routes._stop_asked(chats["owner"])

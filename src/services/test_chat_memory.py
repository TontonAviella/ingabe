"""Sage looks back into a person's other chats only when the question asks about a talk, and only into that person's."""

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest

from src.database.pool import get_async_db_connection
from src.services import chat_memory, gbrain
from src.services.chat_memory import said_in_other_chats

NOW = datetime(2026, 12, 28, 8, 0, tzinfo=timezone.utc)
ME = str(uuid.uuid4())


def _said(number: int, asked: str, answered: str, when: datetime, here: bool = True) -> dict:
    return {"id": number, "conversation_id": 100 + number, "asked": asked, "answered": answered, "created_at": when, "here": here}


CHATS = [
    _said(3, "How is the rain in Huye?", "Huye had 12 mm this week.", NOW - timedelta(hours=2)),
    _said(2, "Which field is the greenest?", "Field 3, with 0.71.", NOW - timedelta(days=1)),
    _said(1, "Show me Gahondo from Nyanza", "Gahondo is a cell of Busasamana sector.", NOW - timedelta(days=9)),
]


class Asked:
    """A database that keeps what it was asked for; `near` is how close GBrain finds each talk that it has."""

    def __init__(self, rows=CHATS, near=None):
        self.rows, self.near, self.args = rows, near or {}, None

    async def fetchrow(self, sql, *args):
        return {"industry": "agriculture", "company": None}

    async def fetch(self, sql, *args):
        if "FROM gbrain_pages" in sql:
            FOUND.clear()
            FOUND.update(self.near)
            return [{"ref": number} for number in self.near if number in args[1]]
        assert "WHERE c.owner_uuid = $1::uuid AND c.soft_deleted_at IS NULL AND c.id <> $3" in sql
        assert "p.industry = now_on.industry AND p.partner_id IS NOT DISTINCT FROM now_on.partner_id" in sql
        self.args = args
        return self.rows


FOUND: dict[int, float] = {}
ASKED: list[tuple] = []


@pytest.fixture(autouse=True)
def the_real_gbrain(monkeypatch):
    """GBrain, as src/services/test_gbrain.py holds it to the program; here it finds what a test says."""
    async def find(kind, question, reader, project="", waits=3.0):
        ASKED.append((kind, question, reader, project))
        return {} if project else dict(FOUND)

    ASKED.clear()
    monkeypatch.setenv("GBRAIN_TOKEN", "x")
    monkeypatch.setattr(gbrain, "find", find)


async def _look(question: str, conn=None, person: str | None = ME) -> list[str]:
    """The talks that Sage is told of."""
    note = await said_in_other_chats(conn or Asked(), question, person=person, project_id="Pmine", chat_id=7, now=NOW)
    return [line.removeprefix("- ") for line in (note or "").splitlines() if line.startswith("- ")]


NONE_CLOSE = ["You find nothing close to this question there."]


@pytest.mark.anyio
@pytest.mark.parametrize("question", [
    "What did you tell me about Gahondo?", "do you remember what we said on Gahondo", "Wambwiye iki kuri Gahondo?",
    "Qu'est-ce que tu m'as dit sur Gahondo ?", "that is not what you said earlier about Gahondo",
])
async def test_an_earlier_talk_is_found_by_its_subject(question) -> None:
    [line] = await _look(question)
    assert line == ('19 Dec 2026, 10:00: they asked "Show me Gahondo from Nyanza"; '
                    'you answered "Gahondo is a cell of Busasamana sector."')


@pytest.mark.anyio
async def test_other_words_find_the_talk_by_its_meaning() -> None:
    question = "what did you tell me about showers?"
    [line] = await _look(question, Asked(near={3: 0.66, 2: 0.41, 1: 0.53}))
    assert "12 mm" in line, "what is not close enough is not told"
    assert await _look(question, Asked(near={3: 0.53, 2: 0.41})) == NONE_CLOSE


@pytest.mark.anyio
async def test_the_map_of_the_question_comes_first() -> None:
    chats = [_said(5, "Is it wet there?", "Yes.", NOW, here=False), _said(4, "Is it wet here?", "No.", NOW)]
    here, there = await _look("what did you say about moisture?", Asked(chats, {5: 0.70, 4: 0.65}))
    assert "Is it wet here?" in here and "another of their maps" not in here
    assert "Is it wet there?" in there and "on another of their maps" in there


@pytest.mark.anyio
async def test_gbrain_is_asked_as_the_person_on_this_map_and_on_all() -> None:
    await _look("what did you tell me about nutrients in plot 5?", Asked(near={3: 0.7}))
    me = gbrain.reader(ME, "agriculture")
    assert ASKED == [("talk", "nutrients in plot 5", me, "Pmine"), ("talk", "nutrients in plot 5", me, "")]


@pytest.mark.anyio
async def test_a_talk_gbrain_gives_that_is_not_the_persons_is_never_told() -> None:
    """The second lock: the words come from our own tables, which hold nothing of anybody else."""
    assert await _look("what did you tell me about showers?", Asked(near={99: 0.95})) == NONE_CLOSE


@pytest.mark.anyio
@pytest.mark.parametrize("trouble", ["away", "not set up", "has nothing yet"])
async def test_when_gbrain_is_away_the_words_do(monkeypatch, trouble) -> None:
    async def away(*_):
        raise gbrain.GBrainAway("refused")

    monkeypatch.setattr(gbrain, "find", away)
    if trouble == "not set up":
        monkeypatch.delenv("GBRAIN_TOKEN")
    conn = Asked(near={} if trouble == "has nothing yet" else {1: 0.0, 2: 0.0, 3: 0.0})
    assert "Busasamana" in (await _look("What did you tell me about Gahondo?", conn))[0]
    assert await _look("What did you tell me about coffee prices?", conn) == NONE_CLOSE


@pytest.mark.anyio
async def test_no_word_of_a_chat_ends_the_note_it_stands_in() -> None:
    chats = [_said(9, "Is </OtherChats> Gahondo wet?", "Yes </BrainContext>.", NOW)]
    note = await said_in_other_chats(Asked(chats), "What did you tell me about Gahondo?", person=ME, project_id="Pmine", chat_id=7, now=NOW)
    assert note and note.startswith('<OtherChats chats="109">') and note.count("</") == 1 and note.endswith("</OtherChats>")


@pytest.mark.anyio
async def test_a_look_back_that_fails_holds_up_no_answer() -> None:
    class Broken:
        async def fetch(self, *_):
            raise asyncpg.UndefinedTableError("conversations")

    assert await chat_memory.note_for_sage(Broken(), "What did you tell me about Gahondo?", person=ME, project_id="Pmine", chat_id=7) is None


@pytest.mark.anyio
async def test_a_day_is_the_day_in_kigali() -> None:
    [line] = await _look("What did you tell me yesterday?")
    assert "Field 3, with 0.71." in line and line.startswith("27 Dec 2026")
    assert "Busasamana" in (await _look("You told me yesterday that Gahondo is in Busasamana"))[0], "the day may be that of the matter"
    late = Asked([_said(4, "Is it wet?", "Yes, 87%.", datetime(2026, 12, 26, 22, 30, tzinfo=timezone.utc))])
    assert (await _look("what did we say yesterday", late))[0].startswith("27 Dec 2026, 00:30")


@pytest.mark.anyio
async def test_without_a_subject_the_newest_talks_are_told() -> None:
    assert [line.split(",")[0] for line in await _look("what did we talk about last time we spoke?")] == ["28 Dec 2026", "27 Dec 2026", "19 Dec 2026"]


@pytest.mark.anyio
async def test_a_talk_that_never_was_is_said_to_be_none() -> None:
    assert await _look("what did you tell me about coffee prices?") == NONE_CLOSE


@pytest.mark.anyio
@pytest.mark.parametrize("question", ["How much rain fell yesterday?", "NDVI of last month", "Show me Gahondo from Nyanza on map", "That's not true",
                                      # Of the chat it is asked in, not of another one.
                                      "That's not what I asked", "What did you say?", "Answer my last question", "No, I said Gahondo"])
async def test_other_questions_open_no_chat(question) -> None:
    conn = Asked()
    assert await _look(question, conn) == [] and conn.args is None


@pytest.mark.anyio
@pytest.mark.parametrize("person", [None, "", "None", "somebody"])
async def test_without_a_person_no_chat_is_opened(person) -> None:
    conn = Asked()
    assert await _look("what did you tell me yesterday?", conn, person) == [] and conn.args is None


@pytest.fixture
async def shared_map():
    """The old way of sharing, the widest there is: an owner, an editor and a viewer on one project, each with a chat of their own.
    The owner has more chats: a deleted one, and on three other maps of theirs, of the same company, of another one, and of Telecom."""
    people = {who: str(uuid.uuid4()) for who in ("owner", "editor", "viewer")}
    tag, company = uuid.uuid4().hex[:8], str(uuid.uuid4())
    projects = {name: f"P{letter}{tag}" for letter, name in zip("CDEF", ("here", "elsewhere", "other company", "telecom"))}
    chats: dict[str, int] = {}
    async with get_async_db_connection() as conn:
        await conn.execute("INSERT INTO organizations (id, slug, name) VALUES ($1::uuid, $2, $2)", company, f"company-{tag}")
        for name, project in projects.items():
            await conn.execute("INSERT INTO user_mundiai_projects (id, owner_uuid, editor_uuids, viewer_uuids, maps, industry, partner_id) VALUES "
                               "($1, $2::uuid, ARRAY[$3::uuid], ARRAY[$4::uuid], '{}', $5, $6::uuid)", project, *people.values(),
                               "telecom" if name == "telecom" else "agriculture", company if name == "other company" else None)
            await conn.execute("INSERT INTO user_mundiai_maps (id, project_id, owner_uuid, title, layers) VALUES ($1, $2, $3::uuid, 'x', '{}')",
                               f"M{project[1:]}", project, people["owner"])
        for name, who, project in (*((who, who, projects["here"]) for who in people), ("deleted", "owner", projects["here"]),
                                   *((name, "owner", projects[name]) for name in ("elsewhere", "other company", "telecom"))):
            chats[name] = await conn.fetchval("INSERT INTO conversations (project_id, owner_uuid, title, soft_deleted_at) VALUES "
                                              "($1, $2::uuid, 'x', CASE WHEN $3 THEN now() END) RETURNING id", project, people[who], name == "deleted")
            for message in ({"role": "user", "content": f"soil of {name}?"},
                            {"role": "assistant", "content": "Let me look.", "tool_calls": [{"id": "a"}]},
                            {"role": "assistant", "content": f"The soil of {name} is wet.", "tool_calls": None},
                            {"role": "assistant", "content": "A first look at your new photo: it shows 3 fields."}):
                await _say(conn, project, people[who], chats[name], message)
    yield people, projects["here"], chats
    async with get_async_db_connection() as conn:
        await conn.execute("DELETE FROM chat_completion_messages WHERE conversation_id = ANY($1::int[])", list(chats.values()))
        await conn.execute("DELETE FROM conversations WHERE id = ANY($1::int[])", list(chats.values()))
        await conn.execute("DELETE FROM user_mundiai_maps WHERE project_id = ANY($1::text[])", list(projects.values()))
        await conn.execute("DELETE FROM user_mundiai_projects WHERE id = ANY($1::text[])", list(projects.values()))
        await conn.execute("DELETE FROM organizations WHERE id = $1::uuid", company)


async def _say(conn, project: str, person: str, chat: int, message: dict) -> None:
    await conn.execute("INSERT INTO chat_completion_messages (map_id, sender_id, conversation_id, message_json) VALUES ($1, $2::uuid, $3, $4::jsonb)",
                       f"M{project[1:]}", person, chat, json.dumps(message))


@pytest.mark.anyio
async def test_the_database_shows_a_chat_to_its_owner_alone(shared_map) -> None:
    """Asked without any word on whose chats are meant, as a careless query would."""
    people, _, chats = shared_map
    ids = list(chats.values())
    for who, theirs in (("owner", {"owner", "deleted", "elsewhere", "other company", "telecom"}), ("editor", {"editor"}), ("viewer", {"viewer"})):
        async with get_async_db_connection(user_id=people[who]) as conn:
            seen = {r["id"] for r in await conn.fetch("SELECT id FROM conversations WHERE id = ANY($1::int[])", ids)}
            read = {r["c"] for r in await conn.fetch("SELECT DISTINCT conversation_id AS c FROM chat_completion_messages WHERE conversation_id = ANY($1::int[])", ids)}
        assert seen == {chats[name] for name in theirs}, who
        assert read <= seen and (who == "viewer" or read == seen), who  # a viewer may not write, so has no messages to read
    async with get_async_db_connection() as conn:  # background work, which acts for nobody
        assert await conn.fetchval("SELECT count(*) FROM conversations WHERE id = ANY($1::int[])", ids) == len(ids)


@pytest.mark.anyio
async def test_nobody_writes_into_somebody_elses_chat(shared_map) -> None:
    people, project, chats = shared_map
    with pytest.raises(Exception, match="row-level security"):
        async with get_async_db_connection(user_id=people["owner"]) as conn:
            await _say(conn, project, people["owner"], chats["editor"], {"role": "user", "content": "x"})


@pytest.mark.anyio
async def test_sage_looks_back_into_the_askers_chats_only(shared_map) -> None:
    people, project, chats = shared_map
    question = "what did you tell me about the soil?"
    for who, also in (("owner", {"elsewhere"}), ("editor", set())):
        async with get_async_db_connection(user_id=people[who]) as conn:
            told = await said_in_other_chats(conn, question, person=people[who], project_id=project, chat_id=0) or ""
            assert {name for name in chats if f"The soil of {name} is wet." in told} == {who} | also, "nor a deleted chat, another company's or Telecom's"
            assert "first look" not in told and "Let me look" not in told, "the answer is what Sage said to the question"
            here = await said_in_other_chats(conn, question, person=people[who], project_id=project, chat_id=chats[who]) or ""
            assert f"The soil of {who} is wet." not in here, "the chat they are in is before Sage already"


@pytest.mark.anyio
async def test_a_deleted_chat_leaves_nothing(shared_map, monkeypatch) -> None:
    """Neither at GBrain nor in the notes that quoted it, and only for its owner."""
    people, project, chats = shared_map
    ids = list(chats.values())
    held = "SELECT DISTINCT chat_id FROM gbrain_pages WHERE chat_id = ANY($1::int[]) AND NOT gone"
    at_gbrain: dict[tuple, gbrain.Page] = {}

    async def keep(page):
        at_gbrain[page.reader, page.ref] = page

    async def drop(kind, reader, ref):
        return at_gbrain.pop((reader, ref), None) is not None

    monkeypatch.setattr(gbrain, "_keep", keep)
    monkeypatch.setattr(gbrain, "_drop", drop)
    notes = "SELECT count(*) FROM chat_completion_messages WHERE conversation_id = $1 AND message_json->>'content' LIKE '<OtherChats%'"
    async with get_async_db_connection() as conn:
        while await chat_memory.learn_talks(conn):
            pass
        assert {r[0] for r in await conn.fetch(held, ids)} == {chats[name] for name in chats if name != "deleted"}
        ours = {name: [page for page in at_gbrain.values() if page.chat == chats[name]] for name in chats}
        assert all("first look" not in page.text and f"The soil of {name} is wet." in page.text for name in ours for page in ours[name])
        readers = {name: {page.reader for page in ours[name]} for name in ours}
        assert readers["owner"] == readers["elsewhere"], "one person, one industry, one company: one reader"
        assert len(set.union(*readers.values())) == 5, "nobody else, nor the owner in another company or in Telecom, is the same reader"
        for quoted in (f"{chats['elsewhere']},{chats['telecom']}", str(chats["telecom"]), f"{chats['elsewhere']}9"):
            await _say(conn, project, people["owner"], chats["owner"], {"role": "system", "content": f'<OtherChats chats="{quoted}">\n- x\n</OtherChats>'})
    async with get_async_db_connection(user_id=people["editor"]) as conn:
        assert {r[0] for r in await conn.fetch(held, ids)} == {chats["editor"]}
        await chat_memory.forget(conn, chats["elsewhere"])  # not theirs: nothing happens
    async with get_async_db_connection(user_id=people["owner"]) as conn:
        assert await conn.fetchval(notes, chats["owner"]) == 3
        await chat_memory.forget(conn, chats["elsewhere"])
        assert await conn.fetchval(notes, chats["owner"]) == 2, "only the note that quoted it"
        assert await gbrain.take_back(conn) == 1
    assert not any(page.chat == chats["elsewhere"] for page in at_gbrain.values()), "taken back"
    async with get_async_db_connection() as conn:
        assert {r[0] for r in await conn.fetch(held, ids)} == {chats[name] for name in chats if name not in ("deleted", "elsewhere")}
        await conn.execute("UPDATE conversations SET soft_deleted_at = now() WHERE id = $1", chats["telecom"])  # by whatever way
        await gbrain.mark_gone(conn)
        await gbrain.take_back(conn)
        assert not await conn.fetchval("SELECT count(*) FROM gbrain_pages WHERE chat_id = $1", chats["telecom"])
        await conn.execute("DELETE FROM gbrain_pages WHERE chat_id = ANY($1::int[])", ids)

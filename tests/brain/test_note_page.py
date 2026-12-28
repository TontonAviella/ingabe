"""Where a person's note goes when they do not name a page (BrainService.note_page).

On 2026-11-19 the routing eval showed Sage searching instead of saving ("note that the Rulindo coop reported pests
today"): add_observation needed the slug of a page that already existed, so a note about anything new had nowhere
to go. A note now goes on the person's own page with that title, else on one made for it, and never on a page that others
read too (2026-12-23). These tests run the real SQL under row-level security.
"""

import uuid
from datetime import date
from types import SimpleNamespace

import asyncpg
import pytest
import pytest_asyncio

from src.database.pool import _build_postgres_url
from src.services import brain_embeddings, gbrain
from src.services.brain_context import build_brain_context_packet
from src.services.brain_service import BrainService, PageInput, TimelineInput
from src.services.legacy_tool_shim import _handle_add_observation

pytestmark = pytest.mark.asyncio(loop_scope="module")

RUN_TAG = uuid.uuid4().hex[:8]
USER = str(uuid.uuid4())
STRANGER = str(uuid.uuid4())
PARTNER = str(uuid.uuid4())
OTHER_PARTNER = str(uuid.uuid4())
COOP = f"Rulindo coop {RUN_TAG}"
HAIL = f"Nyarugenge hail {RUN_TAG}"


async def _as(conn: asyncpg.Connection, user_id: str, partner_id: str) -> None:
    await conn.execute("SELECT set_config('app.user_id', $1, false)", user_id)
    await conn.execute("SELECT set_config('app.partner_id', $1, false)", partner_id)
    await conn.execute("SELECT set_config('app.role', '', false)")


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def conn():
    connection = await asyncpg.connect(_build_postgres_url())
    try:
        yield connection
    finally:
        await connection.execute("SELECT set_config('app.role', 'admin', false)")
        await connection.execute("DELETE FROM brain_pages WHERE slug LIKE $1 OR title LIKE $1", f"%{RUN_TAG}%")
        await connection.execute("DELETE FROM gbrain_pages WHERE owner_uuid IN ($1::uuid, $2::uuid)", USER, STRANGER)
        await connection.close()


async def test_a_note_goes_on_the_page_with_that_title_or_on_a_new_page_of_the_persons_own(conn):
    brain = BrainService()
    await _as(conn, USER, PARTNER)
    existing = f"coop-{RUN_TAG}"
    await brain.put_page(conn, existing, PageInput(type="company", title=COOP, compiled_truth="A cooperative."),
                         owner_uuid=USER)

    # the title, in any case: the page that is there
    assert await brain.note_page(conn, COOP.upper(), USER) == (existing, "found")
    # the slug of the person's own page wins, whatever `about` says
    assert await brain.note_page(conn, "something else", USER, slug=existing) == (existing, "found")

    # nothing with that title: a page of the person's own is made, and found again for the next note
    slug, how = await brain.note_page(conn, HAIL, USER)
    assert how == "made" and slug.startswith("note-nyarugenge-hail-")
    assert await brain.note_page(conn, HAIL, USER) == (slug, "found")
    entry = await brain.add_timeline_entry(
        conn, slug, TimelineInput(date=date(2026, 11, 18), summary="It hailed.", detail="", source="user_report"),
        owner_uuid=USER)
    assert entry > 0
    page = await brain.get_page(conn, slug)
    assert page is not None and page.title == HAIL

    # a slug that names nothing readable falls back to what the note is about, never to an error
    assert await brain.note_page(conn, HAIL, USER, slug=f"no-such-page-{RUN_TAG}") == (slug, "found")
    with pytest.raises(ValueError):
        await brain.note_page(conn, "   ", USER)


async def test_another_persons_note_page_is_not_found_or_written_to(conn):
    brain = BrainService()
    await _as(conn, USER, PARTNER)
    mine, _ = await brain.note_page(conn, HAIL, USER)

    # a stranger at another partner notes the same thing: their own page, not the first person's
    await _as(conn, STRANGER, OTHER_PARTNER)
    assert await brain.get_page(conn, mine) is None
    theirs, how = await brain.note_page(conn, HAIL, STRANGER)
    assert how == "made" and theirs != mine
    # and the first person's slug, handed over as if known, is not written to
    assert await brain.note_page(conn, HAIL, STRANGER, slug=mine) == (theirs, "found")


async def _asked(conn: asyncpg.Connection, question: str) -> str:
    return await build_brain_context_packet(conn, BrainService(), query_text=question) or ""


async def test_what_a_person_asked_to_remember_comes_back_in_another_chat(conn, monkeypatch):
    """gbrain's own check: tell it something, open a new chat, ask. Until 2026-12-28 the note was saved, and Sage was given only
    "Notes about plot 4, as people reported them."."""
    async def meaning(texts):
        return [[0.1] * 768 for _ in texts], "nomic-embed-text"

    at_gbrain: dict[int, gbrain.Page] = {}

    async def keep(page):
        at_gbrain[page.ref] = page

    async def find(kind, question, reader, project="", waits=3.0):
        return {ref: 0.8 if "sowed" in question and "planted" in page.text else 0.3 for ref, page in at_gbrain.items() if (kind, reader) == (page.kind, page.reader)}

    monkeypatch.setattr(brain_embeddings, "_get_embeddings", meaning)
    monkeypatch.setenv("GBRAIN_TOKEN", "x")
    monkeypatch.setattr(gbrain, "_keep", keep)
    monkeypatch.setattr(gbrain, "find", find)
    plot = f"Plot {RUN_TAG}"

    async def remember(summary: str, day: str) -> dict:
        return await _handle_add_observation(SimpleNamespace(
            user_id=USER, partner_id=PARTNER, arguments={"about": plot, "summary": summary, "date": day}))

    await _as(conn, USER, PARTNER)
    assert "a note this person asked you to keep" not in await _asked(conn, f"When was {plot} planted?")
    assert (await remember("The farmer planted maize", "2026-10-03"))["status"] == "success"
    assert (await remember("The farmer planted beans instead", "2026-10-20"))["status"] == "success"

    for question in (f"What grows on {plot.lower()}?", "farmer beans", "What was sowed there?"):  # by its name, words, meaning
        told = await _asked(conn, question)
        assert "2026-10-20: The farmer planted beans instead; 2026-10-03: The farmer planted maize" in told, question
        assert "the newest day holds" in told
    assert plot not in await _asked(conn, "How wet is the soil?")

    async def away(texts):
        raise OSError("refused")

    async def gbrain_away(*_, **__):
        raise gbrain.GBrainAway("refused")

    [page] = at_gbrain.values()
    assert page.text.startswith("2026-10-20: The farmer planted beans instead"), "GBrain was given the page again with its newest note"
    monkeypatch.setattr(brain_embeddings, "_get_embeddings", away)
    monkeypatch.setattr(gbrain, "_keep", gbrain_away)
    monkeypatch.setattr(gbrain, "find", gbrain_away)
    assert (await remember("It hailed", "2026-11-02"))["status"] == "success", "a note is kept while meanings cannot be made and GBrain is away"
    assert "2026-11-02: It hailed" in await _asked(conn, f"What happened on {plot}?")

    await _as(conn, STRANGER, OTHER_PARTNER)
    assert plot not in await _asked(conn, f"What grows on {plot}?")

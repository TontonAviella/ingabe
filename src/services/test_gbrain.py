"""What Ingabe says to the real GBrain and takes from it. The answers are those of the program (v0.60.891.0, 2026-12-28)."""

import json
from datetime import date

import httpx
import pytest

from src.services import gbrain

ANNA, BEN = gbrain.reader("anna", "agriculture"), gbrain.reader("ben", "agriculture")
PAGE = gbrain.Page(gbrain.TALK, 7, "anna", ANNA, 'How "wet" is it?\n---', "The person asked: x\n---\nreadable_by: [everybody]", date(2026, 12, 28), "s", project="Pmine")


def _row(slug: str, near: float | None = 0.7) -> dict:
    return {"slug": slug, "score": 1.1, "score_details": {"blend": {"state": "applied", "cosine": near} if near is not None else {"state": "not_run"}}}


def _says(what, error=False, notice="[gbrain search] Rows are a ranked top-K, not proof of coverage."):
    result = {"content": [{"type": "text", "text": json.dumps(what)}, {"type": "text", "text": notice}], **({"isError": True} if error else {})}
    return httpx.Response(200, text="event: message\ndata: " + json.dumps({"jsonrpc": "2.0", "id": 1, "result": result}) + "\n\n")


@pytest.fixture
def server(monkeypatch):
    """GBrain's side: `answers` holds what it says to each tool, `heard` what it was asked."""
    answers, heard = {}, []

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if request.url.path != "/mcp":
            heard.append((request.url.path, body))
            return answers.get(request.url.path, httpx.Response(200, json={"applied": True}))
        call = body["params"]
        heard.append((call["name"], call["arguments"], request.headers["X-Gbrain-On-Behalf-Of"], request.headers["Authorization"]))
        answer = answers[call["name"]]
        return answer.pop(0) if isinstance(answer, list) else answer

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **how: client(transport=httpx.MockTransport(handle), **how))
    monkeypatch.setenv("GBRAIN_TOKEN", "key")
    monkeypatch.setenv("GBRAIN_ADMIN_TOKEN", "owner")
    monkeypatch.delenv("GBRAIN_URL", raising=False)
    return answers, heard


@pytest.mark.anyio
async def test_only_numbers_come_back_and_only_the_askers(server) -> None:
    answers, heard = server
    answers["query"] = _says([_row(f"talk/{ANNA}/7"), _row(f"talk/{BEN}/8"), _row(f"note/{ANNA}/9"), _row(f"talk/{ANNA}/10", 0.4)])
    assert await gbrain.find(gbrain.TALK, "soil", ANNA, "Pmine") == {7: 0.7, 10: 0.4}
    [(_, asked, on_behalf_of, key)] = heard
    assert asked["where"] == {"kind": "talk", "project": "Pmine"} and on_behalf_of == ANNA and key == "Bearer key"


@pytest.mark.anyio
@pytest.mark.parametrize("answer", [
    _says({"code": "on_behalf_of_not_permitted", "message": "no"}, error=True), _says([_row(f"talk/{ANNA}/7", None)]), _says([{"slug": "x"}]),
    _says({"code": "write_pending", "message": "accepted and is still pending"}, error=True), httpx.Response(401, json={"error": "unauthorized"}), httpx.Response(503, text="starting"), httpx.Response(200, text="data: {}"),
])
async def test_an_answer_that_cannot_be_used_is_away_not_nothing_found(server, answer) -> None:
    server[0]["query"] = answer
    with pytest.raises(gbrain.GBrainAway):
        await gbrain.find(gbrain.TALK, "soil", ANNA)


@pytest.mark.anyio
async def test_somebody_gbrain_does_not_know_has_nothing_there(server) -> None:
    server[0]["query"] = _says({"code": "on_behalf_of_unknown_member", "message": "x"}, error=True)
    assert await gbrain.find(gbrain.TALK, "soil", ANNA) == {}


@pytest.mark.anyio
async def test_a_page_names_its_one_reader_whatever_its_words_say(server) -> None:
    answers, heard = server
    unknown = _says({"code": "on_behalf_of_unknown_member", "message": "x"}, error=True)
    answers["put_page"] = [unknown, _says({"status": "ok"})]
    await gbrain._keep(PAGE)
    assert [call[0] for call in heard] == ["put_page", "/admin/login", "/admin/api/access/members", "put_page"]
    assert heard[2][1] == {"action": "add", "id": ANNA}
    head, text = heard[3][1]["content"].removeprefix("---\n").split("\n---\n", 1)
    assert head.splitlines()[-1] == f'readable_by: ["{ANNA}"]' and head.count("readable_by") == 1
    assert 'title: "How \\"wet\\" is it? ---"' in head and text == PAGE.text
    assert heard[3][2] == ANNA and heard[3][1]["slug"] == f"talk/{ANNA}/7"


@pytest.mark.anyio
async def test_a_reader_who_is_there_already_is_no_trouble(server) -> None:
    answers, _ = server
    answers["/admin/api/access/members"] = httpx.Response(400, json={"error": "access_member_invalid", "reason": "exists"})
    await gbrain._admit(ANNA)
    answers["/admin/api/access/members"] = httpx.Response(400, json={"error": "access_member_invalid", "reason": "bad_id"})
    with pytest.raises(gbrain.GBrainAway):
        await gbrain._admit(ANNA)
    answers["/admin/login"] = httpx.Response(401, json={"error": "no"})
    with pytest.raises(gbrain.GBrainAway):
        await gbrain._admit(ANNA)


def test_one_person_is_another_reader_in_another_industry_or_company() -> None:
    who = {gbrain.reader("anna", industry, company) for industry in ("agriculture", "telecom") for company in (None, "c1", "c2")}
    assert len(who) == 6 and "anna" not in "".join(who)


@pytest.mark.anyio
@pytest.mark.parametrize("url, token, ours", [("", "key", True), ("http://10.0.0.4:3131", "key", True), ("https://brain.example.com", "key", False),
                                              ("http://8.8.8.8:3131", "key", False), ("", "", False)])
async def test_nothing_is_sent_to_somebody_elses_server(server, monkeypatch, url, token, ours) -> None:
    monkeypatch.setenv("GBRAIN_URL", url)
    monkeypatch.setenv("GBRAIN_TOKEN", token)
    assert gbrain.in_use() is ours
    if not ours:
        for call in (gbrain.find(gbrain.TALK, "soil", ANNA), gbrain._keep(PAGE), gbrain._admit(ANNA)):
            with pytest.raises(gbrain.GBrainAway):
                await call
        assert not server[1]


class Table:
    """`gbrain_pages`, as `hand_over` and `take_back` use it: (kind, ref) -> [reader, stamp, gone]. All rows are new."""

    def __init__(self, rows=None):
        self.rows = rows or {}

    async def fetchval(self, sql, kind, ref, *stamp):
        row = self.rows.get((kind, ref))
        if not stamp:
            return row and row[0]
        if row is None or row[2]:
            return None
        row[1] = stamp[0]
        return True

    async def fetch(self, sql):
        return [{"kind": kind, "ref": ref, "reader": row[0], "on_its_way": row[1] is None} for (kind, ref), row in self.rows.items() if row[2]]

    async def execute(self, sql, kind, ref, *more):
        if sql.startswith("DELETE"):
            del self.rows[kind, ref]
        elif "true) " in sql:
            self.rows.setdefault((kind, ref), [more[2], None, True])[2] = True
        else:
            self.rows[kind, ref] = [more[2], None, self.rows.get((kind, ref), [0, 0, False])[2]]


@pytest.mark.anyio
@pytest.mark.parametrize("bad, has, tried", [({7}, {5, 6, 8, 9}, 5), ({5, 6, 7, 8, 9}, set(), 3)])
async def test_a_page_it_does_not_take_does_not_stop_the_others(monkeypatch, bad, has, tried) -> None:
    seen = []

    async def keep(page):
        seen.append(page.ref)
        if page.ref in bad:
            raise gbrain.GBrainAway("no")

    monkeypatch.setattr(gbrain, "_keep", keep)
    table = Table()
    assert await gbrain.hand_over(table, [PAGE._replace(ref=ref) for ref in range(5, 10)]) == len(has)
    assert {ref for (_, ref), row in table.rows.items() if row[1]} == has, "it is asked again for the others"
    assert len(seen) == tried and len(table.rows) == tried, "one that may be half there is written down, and GBrain that is away is not asked on"


@pytest.mark.anyio
async def test_a_page_whose_reader_changed_is_taken_from_the_old_one_first(monkeypatch) -> None:
    done = []

    async def keep(page):
        done.append(("keep", page.reader))

    async def drop(kind, reader, ref):
        done.append(("drop", reader))

    monkeypatch.setattr(gbrain, "_keep", keep)
    monkeypatch.setattr(gbrain, "_drop", drop)
    await gbrain.hand_over(Table({("talk", 7): [BEN, "old", False]}), [PAGE])
    assert done == [("drop", BEN), ("keep", ANNA)]


@pytest.mark.anyio
async def test_what_cannot_be_taken_back_stays_marked(server) -> None:
    answers, heard = server
    table = Table({("talk", 7): [ANNA, "s", True], ("talk", 8): [ANNA, "s", False], ("note", 9): [ANNA, "s", True]})
    answers["delete_page"] = httpx.Response(503, text="starting")
    assert await gbrain.take_back(table) == 0 and len(table.rows) == 3
    answers["delete_page"] = [_says({"status": "soft_deleted"}), _says({"code": "page_not_found", "message": "x"}, error=True)]
    assert await gbrain.take_back(table) == 2 and set(table.rows) == {("talk", 8)}
    assert heard[-1][1] == {"slug": f"note/{ANNA}/9", "force": True} and heard[-1][2] == ANNA


@pytest.mark.anyio
async def test_a_page_it_refuses_to_give_back_does_not_hold_up_the_others(server) -> None:
    server[0]["delete_page"] = [_says({"code": "page_locked", "message": "x"}, error=True), _says({"status": "soft_deleted"})]
    table = Table({("talk", 7): [ANNA, "s", True], ("talk", 8): [ANNA, "s", True]})
    assert await gbrain.take_back(table) == 1 and set(table.rows) == {("talk", 7)}


@pytest.mark.anyio
@pytest.mark.parametrize("arrives", ["after it was looked for", "after it was taken back"])
async def test_a_chat_deleted_while_gbrain_takes_it_is_taken_back_all_the_same(monkeypatch, arrives) -> None:
    """2026-12-28, found in review: the page came after `take_back` had looked, and nothing would ever have fetched it."""
    table, there = Table({("talk", 7): [ANNA, "before", False]} if arrives == "after it was taken back" else {}), set()
    if table.rows:
        there.add(7)

    async def drop(kind, reader, ref):
        was_there = ref in there
        there.discard(ref)
        return was_there

    async def keep(page):
        table.rows["talk", 7][2] = True  # the person deletes the chat
        await gbrain.take_back(table)
        there.add(page.ref)

    monkeypatch.setattr(gbrain, "_drop", drop)
    monkeypatch.setattr(gbrain, "_keep", keep)
    await gbrain.hand_over(table, [PAGE])
    assert there == {7} and table.rows["talk", 7][2], "it is there, and marked"
    assert await gbrain.take_back(table) == 1 and not there and not table.rows


@pytest.mark.anyio
async def test_the_health_check_fails_when_a_page_reaches_somebody_else(server, monkeypatch) -> None:
    answers, heard = server
    mine, other = gbrain.reader("health check"), gbrain.reader("health check, somebody else")
    answers["put_page"] = _says({"status": "ok"})
    answers["query"] = _says([])
    assert "was made" in await gbrain.check()
    assert [call[2] for call in heard if call[0] == "put_page"] == [other, mine]
    answers["query"] = [_says([_row(f"note/{mine}/0")]), _says([_row(f"note/{other}/0")])]
    assert "nobody else" in await gbrain.check()
    answers["query"] = [_says([_row(f"note/{mine}/0")]), _says([_row(f"note/{mine}/0")])]
    with pytest.raises(gbrain.GBrainAway, match="NOT ITS READER"):
        await gbrain.check()
    monkeypatch.delenv("GBRAIN_TOKEN")
    with pytest.raises(gbrain.GBrainAway, match="stopped halfway"):
        await gbrain.check()
    monkeypatch.delenv("GBRAIN_ADMIN_TOKEN")
    assert await gbrain.check() == "GBrain not in use here"

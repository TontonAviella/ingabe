"""The real GBrain, which finds what a person and Sage said before and what they asked her to remember.

GBrain (github.com/garrytan/gbrain, MIT) is a program of its own. It runs beside the app on our own server: `gbrain` in
docker-compose.yml, one pinned version, set up by scripts/gbrain.sh. It has no key of any AI provider and can look up no name but
those of our own containers. (Roger, 2026-12-28: "bring it new version of GBrain and make it work". Until then Ingabe had a copy of
some of its abilities.)

GBrain finds, and our own tables tell. A page there is a copy for searching, and all that is taken from an answer is the number of
a talk or a note. The words Sage is given are read from our own tables, which ask once more whose they are. Two locks: a page names
its one reader, and a page that a mistake there gave to somebody else would still be dropped here.

Table `gbrain_pages` holds which pages GBrain has (migration a1c7e4d2b9f6). A page whose talk or note is gone is taken back, and
GBrain removes it for good within the hour (deploy/gbrain/start.sh). Everything there can be made again from our tables, so it is
not in the backup. The rules, and what was measured, are in docs/rules/SAGE_MEMORY_RULES.md.
"""

import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import urllib.parse
from datetime import date
from typing import Any, NamedTuple, Optional, Sequence

import asyncpg
import httpx

from src.services import web_tls

logger = logging.getLogger(__name__)

TALK, NOTE = "talk", "note"
_FIND_S = 3.0  # it takes 0.5 s on the server
_KEEP_S = 20.0
_FOUND = 6
_FAILURES_IN_A_ROW = 3  # then GBrain is away: the next round will do


class GBrainAway(Exception):
    """GBrain did not answer, or its answer cannot be used. Whoever asked goes on without it."""


class GBrainRefused(GBrainAway):
    """GBrain answered that it will not do this; `code` is its own word for why."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


class Page(NamedTuple):
    """A talk or a note, as GBrain is given it."""

    kind: str
    ref: int  # the number of the talk's question, or of the note's page
    person: str
    reader: str
    title: str
    text: str
    day: date
    stamp: str  # when this changes, the page is given again
    project: str = ""
    chat: Optional[int] = None


def _ours(url: str) -> bool:
    """True for a server on this machine, in our own containers (a name without a dot) or in a private network."""
    host = urllib.parse.urlsplit(url).hostname or ""
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return bool(host) and ("." not in host or host == "host.docker.internal")


def _address() -> Optional[str]:
    url = (os.environ.get("GBRAIN_URL", "").strip() or "http://gbrain:3131").rstrip("/")
    return url if os.environ.get("GBRAIN_TOKEN", "").strip() and _ours(url) else None


def in_use() -> bool:
    """False where GBrain is not set up, or would be on somebody else's server: a chat is never sent out."""
    return _address() is not None


def reader(person: str, industry: str = "", company: Optional[str] = None) -> str:
    """Who may read a page. Talks: one person in one industry and one company, so that nothing said on a map of one is found from
    another. GBrain is not told who the person is."""
    return "r" + hashlib.sha256(f"{person}|{industry}|{company or ''}".encode()).hexdigest()[:31]


def _answer(reply: httpx.Response) -> dict[str, Any]:
    """The answer to a call, sent as one line of an event stream or as it is."""
    lines = [line.removeprefix("data:") for line in reply.text.splitlines() if line.startswith("data:")]
    answer = json.loads(lines[-1] if lines else reply.text)
    if not isinstance(answer, dict) or not isinstance(answer.get("result"), dict):
        raise GBrainAway(f"HTTP {reply.status_code} without a result")
    return answer["result"]


async def _call(tool: str, arguments: dict[str, Any], reader: str, waits: float) -> Any:
    url = _address()
    if url is None:
        raise GBrainAway("GBrain is not set up here")
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    headers = {"Authorization": f"Bearer {os.environ['GBRAIN_TOKEN'].strip()}", "Accept": "application/json, text/event-stream",
               "X-Gbrain-On-Behalf-Of": reader}
    try:
        async with asyncio.timeout(waits), httpx.AsyncClient(timeout=waits, verify=web_tls.context()) as client:
            result = _answer(await client.post(f"{url}/mcp", json=call, headers=headers))
        said = json.loads(result["content"][0]["text"])
    except (httpx.HTTPError, TimeoutError, ValueError, KeyError, IndexError, TypeError) as error:
        raise GBrainAway(f"{tool}: {type(error).__name__}") from error
    if result.get("isError") and said.get("code") == "write_pending":
        raise GBrainAway(f"{tool}: it is too busy")  # not a refusal: a round stops after a few of these
    if result.get("isError"):
        raise GBrainRefused(str(said.get("code")), str(said.get("message")))
    return said


def _slug(kind: str, reader: str, ref: int) -> str:
    return f"{kind}/{reader}/{ref}"


async def find(kind: str, question: str, reader: str, project: str = "", waits: float = _FIND_S) -> dict[int, float]:
    """The reader's own talks or notes that GBrain finds for a question, by number, each with how close it is in meaning (1 is the
    same). Raises GBrainAway when that cannot be told."""
    where = {"kind": kind, **({"project": project} if project else {})}
    try:
        rows = await _call("query", {"query": question, "limit": _FOUND, "explain": True, "where": where}, reader, waits)
    except GBrainRefused as refused:
        if refused.code == "on_behalf_of_unknown_member":  # nothing of theirs was ever kept
            return {}
        raise
    found: dict[int, float] = {}
    try:
        for row in rows:
            of, whose, ref = row["slug"].split("/")
            if (of, whose) != (kind, reader):
                logger.error("GBrain gave a page that is not the asker's; it was dropped")
                continue
            found[int(ref)] = float(row["score_details"]["blend"]["cosine"])
    except (KeyError, TypeError, ValueError) as error:  # its server for meanings is away: it searched by words only
        raise GBrainAway("no meanings in its answer") from error
    return found


async def _admit(reader: str) -> None:
    """Tell GBrain of a reader it does not know yet."""
    url = _address()
    if url is None:
        raise GBrainAway("GBrain is not set up here")
    try:
        async with httpx.AsyncClient(base_url=url, timeout=_KEEP_S, headers={"Origin": url}, verify=web_tls.context()) as client:
            signed_in = await client.post("/admin/login", json={"token": os.environ.get("GBRAIN_ADMIN_TOKEN", "").strip()})
            signed_in.raise_for_status()
            added = await client.post("/admin/api/access/members", json={"action": "add", "id": reader})
        if added.is_error and added.json().get("reason") != "exists":
            raise GBrainAway(f"a reader could not be added: HTTP {added.status_code}")
    except (httpx.HTTPError, ValueError, AttributeError) as error:
        raise GBrainAway(f"a reader could not be added: {type(error).__name__}") from error


async def _keep(page: Page) -> None:
    head = {"type": "note", "kind": page.kind, "title": " ".join(page.title.split())[:120], "date": page.day.isoformat(),
            "project": page.project, "readable_by": [page.reader]}
    content = "---\n" + "\n".join(f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in head.items()) + f"\n---\n{page.text}"
    call = ("put_page", {"slug": _slug(page.kind, page.reader, page.ref), "content": content, "force": True}, page.reader, _KEEP_S)
    try:
        await _call(*call)
    except GBrainRefused as refused:
        if refused.code != "on_behalf_of_unknown_member":
            raise
        await _admit(page.reader)
        await _call(*call)


async def _drop(kind: str, reader: str, ref: int) -> bool:
    """Take a page back; False when GBrain does not have it."""
    try:
        await _call("delete_page", {"slug": _slug(kind, reader, ref), "force": True}, reader, _KEEP_S)
    except GBrainRefused as refused:
        if refused.code not in ("page_not_found", "on_behalf_of_unknown_member"):
            raise
        return False
    return True


async def hand_over(conn: asyncpg.Connection, pages: Sequence[Page]) -> int:
    """Give GBrain these pages; how many it took. One it does not take is tried again in the next round."""
    given = failures = 0
    for page in pages:
        key = (page.kind, page.ref)
        try:
            before = await conn.fetchval("SELECT reader FROM gbrain_pages WHERE kind = $1 AND ref = $2", *key)
            if before not in (None, page.reader):
                await _drop(page.kind, before, page.ref)
            # Written down first, without its stamp: a page we did not know of could never be taken back.
            await conn.execute("INSERT INTO gbrain_pages (kind, ref, chat_id, owner_uuid, reader) VALUES ($1, $2, $3, $4::uuid, $5) "
                               "ON CONFLICT (kind, ref) DO UPDATE SET reader = EXCLUDED.reader, stamp = NULL, given_at = now()",
                               *key, page.chat, page.person, page.reader)
            await _keep(page)
            if await conn.fetchval("UPDATE gbrain_pages SET stamp = $3 WHERE kind = $1 AND ref = $2 AND NOT gone RETURNING true", *key, page.stamp) is None:
                # Its chat was deleted while GBrain took the page: `take_back` may have looked before it was there.
                await conn.execute("INSERT INTO gbrain_pages (kind, ref, chat_id, owner_uuid, reader, gone) VALUES ($1, $2, $3, $4::uuid, $5, true) "
                                   "ON CONFLICT (kind, ref) DO UPDATE SET gone = true", *key, page.chat, page.person, page.reader)
        except GBrainRefused:
            logger.error("GBrain refuses %s %s", *key, exc_info=True)
        except (GBrainAway, asyncpg.PostgresError):
            failures += 1
            logger.warning("GBrain did not take %s %s", *key, exc_info=True)
            if failures == _FAILURES_IN_A_ROW:
                break
        else:
            given, failures = given + 1, 0
    return given


async def mark_gone(conn: asyncpg.Connection) -> None:
    """Mark the pages whose chat, map or note was deleted, by whatever way. Only for a connection without a user: a person on a farm
    map does not see their own notes of another industry, and those would look deleted."""
    await conn.execute(
        "UPDATE gbrain_pages k SET gone = true WHERE k.kind = $1 AND NOT k.gone AND NOT EXISTS (SELECT 1 FROM chat_completion_messages m "
        "JOIN conversations c ON c.id = m.conversation_id AND c.soft_deleted_at IS NULL "
        "JOIN user_mundiai_projects p ON p.id = c.project_id AND p.soft_deleted_at IS NULL WHERE m.id = k.ref)", TALK)
    await conn.execute("UPDATE gbrain_pages k SET gone = true WHERE k.kind = $1 AND NOT k.gone "
                       "AND NOT EXISTS (SELECT 1 FROM brain_pages p WHERE p.id = k.ref)", NOTE)


async def take_back(conn: asyncpg.Connection) -> int:
    """Take back the pages marked `gone`, those this connection may see; how many. What cannot be taken back now stays marked."""
    taken = 0
    for row in await conn.fetch("SELECT kind, ref, reader, stamp IS NULL AND given_at > now() - interval '10 minutes' AS on_its_way "
                                "FROM gbrain_pages WHERE gone ORDER BY given_at LIMIT 500"):
        try:
            was_there = await _drop(row["kind"], row["reader"], row["ref"])
        except GBrainRefused:
            logger.error("GBrain refuses to give back %s %s", row["kind"], row["ref"], exc_info=True)
            continue
        except GBrainAway:
            logger.warning("GBrain did not give back %s %s", row["kind"], row["ref"], exc_info=True)
            break
        if not was_there and row["on_its_way"]:
            continue  # it may still arrive there: the next round looks again
        await conn.execute("DELETE FROM gbrain_pages WHERE kind = $1 AND ref = $2 AND gone", row["kind"], row["ref"])
        taken += 1
    return taken


async def check() -> str:
    """For the health page: GBrain finds a page for its reader, and does not give it to somebody else. The page is made up."""
    if not in_use():
        if os.environ.get("GBRAIN_ADMIN_TOKEN", "").strip():
            raise GBrainAway("its set-up (scripts/gbrain.sh) stopped halfway: the app has no key, or not the address of our own server")
        return "GBrain not in use here"
    mine, other = reader("health check"), reader("health check, somebody else")
    page = Page(NOTE, 0, "", mine, "Health check", "The blue tractor of the health check stands under the avocado tree.", date(2026, 12, 28), "")
    question = "where is the blue tractor?"
    found = await find(NOTE, question, mine)
    if not found:
        await _keep(page._replace(reader=other, text="The health check has a second reader."))
        await _keep(page)
        return "its page for this check was made"
    if set(found) != {0}:
        raise GBrainAway(f"found {sorted(found)} instead of its page")
    given = await _call("query", {"query": question, "limit": _FOUND}, other, _FIND_S)
    if any(not row["slug"].startswith(f"{NOTE}/{other}/") for row in given):
        raise GBrainAway("GAVE A PAGE TO SOMEBODY WHO IS NOT ITS READER")
    return "finds a page for its reader, and gives it to nobody else"

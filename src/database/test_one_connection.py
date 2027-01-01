"""Nobody holds one database connection while asking for a second: ten chats that did held all ten and waited for an eleventh,
and the whole app stood still (found 2027-01-01)."""

import ast
import asyncio
import collections
import pathlib
from contextlib import asynccontextmanager

import pytest

from src.database import pool

SRC = pathlib.Path(__file__).parents[1]
OPENERS = {"async_conn", "get_async_db_connection", "async_read_conn", "get_async_read_connection"}


class _Code:
    """The app's functions, and which of them open a connection, followed by name through its own modules."""

    def __init__(self, root: pathlib.Path):
        self.functions: dict[tuple[str, str], ast.AST] = {}
        self.imports: dict[str, dict[str, tuple[str, str]]] = {}
        self._opens: dict[tuple[str, str], bool] = {}
        for file in root.rglob("*.py"):
            if file.name.startswith("test_") or "pipelines" in file.parts:  # the night jobs are processes of their own
                continue
            module = ".".join(("src", *file.relative_to(root).with_suffix("").parts))
            names = self.imports[module] = {}
            for node in ast.walk(ast.parse(file.read_text())):
                if isinstance(node, ast.ImportFrom) and node.module:
                    names.update({a.asname or a.name: (node.module, a.name) for a in node.names})
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.functions[(module, node.name)] = node

    def _called(self, module: str, call: ast.Call):
        func, known = call.func, self.imports[module]
        if isinstance(func, ast.Name):
            if func.id in OPENERS:
                return "opens"
            for found in ((module, func.id), known.get(func.id)):
                if found in self.functions:
                    return found
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id in known:
            found = (".".join(known[func.value.id]), func.attr)
            return found if found in self.functions else None
        return None

    @staticmethod
    def _waited_for(node: ast.AST):
        """The calls awaited or entered in here; what is put in the background has a connection of its own in its own time."""
        for n in ast.walk(node):
            if isinstance(n, ast.Await) and isinstance(n.value, ast.Call):
                yield n.value
            elif isinstance(n, ast.AsyncWith):
                yield from (i.context_expr for i in n.items if isinstance(i.context_expr, ast.Call))

    def _opens_one(self, function: tuple[str, str]) -> bool:
        if function not in self._opens:
            self._opens[function] = False  # a function that calls itself
            module = function[0]
            found = [self._called(module, c) for c in self._waited_for(self.functions[function])]
            self._opens[function] = any(f == "opens" or (isinstance(f, tuple) and self._opens_one(f)) for f in found)
        return self._opens[function]

    def second_ones(self) -> list[str]:
        places = collections.OrderedDict()
        for (module, name), function in self.functions.items():
            for held in (n for n in ast.walk(function) if isinstance(n, ast.AsyncWith)):
                if not any(isinstance(i.context_expr, ast.Call) and self._called(module, i.context_expr) == "opens" for i in held.items):
                    continue
                for statement in held.body:
                    for call in self._waited_for(statement):
                        target = self._called(module, call)
                        lent = any(k.arg == "conn" for k in call.keywords)  # it works on the one that is held
                        if target == "opens" or (target is not None and not lent and self._opens_one(target)):
                            places[f"{module}.{name}, line {call.lineno}"] = None
        return list(places)


def test_nothing_that_holds_a_connection_asks_for_another():
    assert _Code(SRC).second_ones() == []


def test_the_look_finds_one(tmp_path):
    (tmp_path / "a.py").write_text(
        "from src.database.pool import async_conn\n"
        "async def save():\n    async with async_conn('b') as c:\n        await c.execute('x')\n"
        "async def chat():\n    async with async_conn('a') as c:\n        await c.fetch('x')\n        await save()\n"
        "async def fine():\n    async with async_conn('a') as c:\n        await c.fetch('x')\n    await save()\n"
    )
    assert _Code(tmp_path).second_ones() == ["src.a.chat, line 8"]


class _Pool:
    """Ten connections, and who has them."""

    def __init__(self, size: int = 10):
        self.free, self.most, self.out, self.said = asyncio.Semaphore(size), 0, 0, []

    @asynccontextmanager
    async def open(self, span=None, user_id=None, partner_id=None, role=None):
        async with self.free:
            self.out += 1
            self.most = max(self.most, self.out)
            try:
                yield _Connection(self, user_id, partner_id)
            finally:
                self.out -= 1


class _Connection:
    def __init__(self, owner: _Pool, user_id, partner_id):
        self.owner, self.who = owner, (user_id, partner_id)

    async def _say(self, what: str):
        await asyncio.sleep(0)
        self.owner.said.append((id(self), self.who, what))
        return what

    async def execute(self, query, *args):
        if query == "broken":
            raise ValueError(query)
        return await self._say(query)

    fetch = fetchrow = fetchval = execute

    @asynccontextmanager
    async def transaction(self):
        await self._say("begin")
        try:
            yield
        except BaseException:
            await self._say("undo")
            raise
        await self._say("keep")


@pytest.fixture
def ten(monkeypatch):
    p = _Pool()
    monkeypatch.setattr(pool, "async_conn", p.open)
    return p


@pytest.mark.anyio
async def test_thirty_chats_on_ten_connections_all_finish(ten):
    async def chat(n: int) -> None:
        conn = pool.BorrowingConnection("tool", user_id=f"u{n}", partner_id="p")
        await conn.fetch("read")
        await asyncio.sleep(0.01)  # the tool asks a satellite
        assert ten.out <= 10
        await conn.execute("write")
        async with ten.open("answer", user_id=f"u{n}") as other:  # and its answer is saved beside it
            await other.execute("answer")

    await asyncio.wait_for(asyncio.gather(*(chat(n) for n in range(30))), timeout=5)
    assert ten.out == 0 and sum(what == "answer" for *_, what in ten.said) == 30
    assert {who for _, who, what in ten.said if what == "read"} == {(f"u{n}", "p") for n in range(30)}


@pytest.mark.anyio
async def test_nothing_is_held_between_two_statements(ten):
    conn = pool.BorrowingConnection()
    await conn.fetchrow("read")
    assert ten.out == 0
    with pytest.raises(ValueError):
        await conn.execute("broken")
    assert ten.out == 0


@pytest.mark.anyio
async def test_a_transaction_keeps_one_connection_and_gives_it_back(ten):
    conn = pool.BorrowingConnection()
    async with conn.transaction():
        await conn.execute("a")
        async with conn.transaction():
            await conn.fetchval("b")
        await conn.execute("c")
        assert ten.out == 1
    assert ten.out == 0 and len({who for who, *_ in ten.said}) == 1
    assert [what for *_, what in ten.said] == ["begin", "a", "begin", "b", "keep", "c", "keep"]
    with pytest.raises(ValueError):
        async with conn.transaction():
            await conn.execute("broken")
    assert ten.out == 0 and ten.said[-1][2] == "undo"
    await conn.execute("after")
    assert ten.out == 0

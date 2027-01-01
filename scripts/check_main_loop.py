#!/usr/bin/env python3
"""No slow work on the app's one loop: while it runs there, nobody gets an answer (CODING_STANDARDS.md).

    python scripts/check_main_loop.py

Reads the code and follows each call an `async def` makes into our own plain functions, until one of them waits for a file, another
machine or a clock. Such a call belongs in `await asyncio.to_thread(...)`. Found 2027-01-01: sixteen such places, the worst of them
the satellite indices of a place, 30 s in which the whole app stood still. What it cannot see: a function handed over as a value,
small files of our own disk, and plain arithmetic that takes long.
"""

from __future__ import annotations

import ast
import collections
import sys
from pathlib import Path
from typing import Iterator, Optional, Union

WAITS = ("urllib.request.urlopen", "requests.get", "requests.post", "requests.request", "requests.Session", "httpx.get", "httpx.post",
         "httpx.Client", "rasterio.open", "time.sleep", "subprocess.run", "subprocess.check_output", "subprocess.check_call",
         "duckdb.connect", "gdal.Open", "gdal.Warp", "gdal.Translate", "ogr.Open", "fiona.open", "geopandas.read_file",
         "pyogrio.read_dataframe", "pyogrio.read_info", "sqlite3.connect", "psycopg2.connect", "PIL.Image.open",
         "raster_process.run", "pystac_client.Client.open")
STORE = ("put_object", "get_object", "head_object", "copy_object", "delete_object", "delete_objects", "list_objects_v2",
         "download_file", "upload_file", "download_fileobj", "upload_fileobj")  # waits, unless it is awaited: our other client does not wait
ALLOWED = {"src/database/migrate.py run_migrations": "before the app answers anybody"}

Function = Union[ast.FunctionDef, ast.AsyncFunctionDef]


def _dotted(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        before = _dotted(node.value)
        return f"{before}.{node.attr}" if before else None
    return None


def _own_calls(function: Function) -> Iterator[tuple[ast.Call, bool]]:
    """(each call this function makes itself, whether it stands in an `await`): not those of functions written inside it."""
    todo: list[tuple[ast.AST, bool]] = [(child, False) for child in ast.iter_child_nodes(function)]
    while todo:
        node, awaited = todo.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        if isinstance(node, ast.Call):
            yield node, awaited
        todo.extend((child, awaited or isinstance(node, ast.Await)) for child in ast.iter_child_nodes(node))


class Code:
    """All our functions, and which of them a call means."""

    def __init__(self, root: Path) -> None:
        self.functions: dict[str, tuple[Function, str, Optional[str]]] = {}  # dotted name -> (it, its module, its class)
        self.files: dict[str, Path] = {}
        self.imports: dict[str, dict[str, str]] = {}
        self.methods: dict[str, list[str]] = collections.defaultdict(list)
        self._known: dict[str, Optional[tuple[str, ...]]] = {}
        for path in sorted((root / "src").rglob("*.py")):
            if path.name.startswith("test_") or path.name == "conftest.py":
                continue
            module = ".".join(path.relative_to(root).with_suffix("").parts)
            self.files[module] = path.relative_to(root)
            tree = ast.parse(path.read_text(encoding="utf-8"))
            self.imports[module] = names = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        names[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    for a in node.names:
                        names[a.asname or a.name] = f"{node.module}.{a.name}"
            self._collect(tree, module, "", None)

    def _collect(self, node: ast.AST, module: str, inside: str, cls: Optional[str]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{module}.{inside}{child.name}"
                self.functions[name] = (child, module, cls)
                if cls:
                    self.methods[child.name].append(name)
                self._collect(child, module, f"{inside}{child.name}.", cls)
            elif isinstance(child, ast.ClassDef):
                self._collect(child, module, f"{inside}{child.name}.", f"{inside}{child.name}")
            else:
                self._collect(child, module, inside, cls)

    def _meant(self, call: ast.Call, by: str) -> Optional[str]:
        """The function of ours this call runs. A method whose object we cannot tell counts when only one class has it."""
        _, module, cls = self.functions[by]
        said = _dotted(call.func)
        if said:
            head, _, rest = said.partition(".")
            places, around = [], by
            while around.startswith(f"{module}."):
                places.append(f"{around}.{said}")
                around = around.rpartition(".")[0]
            places.append(f"{module}.{said}")
            if head in self.imports[module]:
                places.append(f"{self.imports[module][head]}{'.' + rest if rest else ''}")
            if head == "self" and cls:
                places.append(f"{module}.{cls}.{rest}")
            for place in places:
                if place in self.functions:
                    return place
        if isinstance(call.func, ast.Attribute) and call.func.attr not in ("get", "put", "read", "run", "close", "open", "keep"):
            of_that_name = self.methods.get(call.func.attr, [])
            return of_that_name[0] if len(of_that_name) == 1 else None
        return None

    def _waits_itself(self, call: ast.Call, awaited: bool, module: str) -> Optional[str]:
        if isinstance(call.func, ast.Attribute) and call.func.attr in STORE:
            return None if awaited else f"{call.func.attr} of the file store"
        head, _, rest = (_dotted(call.func) or "").partition(".")
        said = f"{self.imports[module].get(head, head)}{'.' + rest if rest else ''}"
        return said if any(said == one or said.endswith(f".{one}") for one in WAITS) else None

    def _way(self, function: str, before: tuple[str, ...] = ()) -> Optional[tuple[str, ...]]:
        """How a plain function comes to wait: the functions on the way to it."""
        if function in self._known or function in before:
            return self._known.get(function)
        node, module, _ = self.functions[function]
        if isinstance(node, ast.AsyncFunctionDef):
            return None  # it is looked at by itself
        way: Optional[tuple[str, ...]] = None
        for call, awaited in _own_calls(node):
            if waits := self._waits_itself(call, awaited, module):
                way = (waits,)
                break
            meant = self._meant(call, function)
            if meant and (further := self._way(meant, (*before, function))):
                way = (meant, *further)
                break
        if way or not before:
            self._known[function] = way
        return way

    def held_up(self) -> list[str]:
        """Each place where an `async def` waits on the loop: "file:line function: the way to it"."""
        found = []
        for name, (node, module, _) in sorted(self.functions.items()):
            if not isinstance(node, ast.AsyncFunctionDef) or f"{self.files[module]} {node.name}" in ALLOWED:
                continue
            for call, awaited in _own_calls(node):
                waits = self._waits_itself(call, awaited, module)
                meant = None if waits else self._meant(call, name)
                further = self._way(meant) if meant else None
                if waits or (meant and further):
                    way = " > ".join((waits,) if waits else (str(meant), *(further or ())))
                    found.append(f"{self.files[module]}:{call.lineno} {node.name}: {way}")
        return found


def main() -> int:
    found = Code(Path(__file__).resolve().parents[1]).held_up()
    for place in found:
        print(place)
    print(f"{len(found)} places do slow work on the app's loop" + ("; put it in `await asyncio.to_thread(...)`" if found else ""))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())

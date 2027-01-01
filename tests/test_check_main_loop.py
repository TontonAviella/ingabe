"""Nothing of ours waits on the app's loop, and the check that says so sees what it must."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("check_main_loop", ROOT / "scripts" / "check_main_loop.py")
assert spec and spec.loader
check = importlib.util.module_from_spec(spec)
sys.modules["check_main_loop"] = check
spec.loader.exec_module(check)


def test_no_slow_work_of_ours_runs_on_the_loop():
    found = check.Code(ROOT).held_up()
    assert not found, "put it in `await asyncio.to_thread(...)`:\n" + "\n".join(found)


FAR = "import urllib.request\ndef read(url):\n    return urllib.request.urlopen(url)\nclass Shop:\n    def prices(self):\n        return self._ask()\n    def _ask(self):\n        return read('x')\n"


@pytest.mark.parametrize("body, held", [
    ("    far.read('x')", True),
    ("    shop.prices()", True),  # a method only one class has
    ("    store.put_object(Key='x')", True),
    ("    with far.read('x') as f:\n        pass", True),
    ("    def inner():\n        return far.read('x')\n    inner()", True),
    ("    await asyncio.to_thread(far.read, 'x')", False),
    ("    await asyncio.to_thread(lambda: far.read('x'))", False),
    ("    def inner():\n        return far.read('x')\n    await asyncio.to_thread(inner)", False),
    ("    await store.put_object(Key='x')", False),
    ("    await retried(store.put_object(Key='x'), 'store')", False),
    ("    await asyncio.sleep(1)", False),
])
def test_it_sees_what_waits_and_not_what_is_moved_aside(tmp_path, body, held):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "far.py").write_text(FAR)
    (tmp_path / "src" / "near.py").write_text(f"import asyncio\nfrom src import far\nasync def answer(shop, store):\n{body}\n")
    assert bool(check.Code(tmp_path).held_up()) is held

#!/usr/bin/env python3
"""The type check: a change may add no type error (CI job `basedpyright` in .github/workflows/lint.yml).

    python scripts/check_types.py                      # what this branch and your unsaved work add to origin/main
    python scripts/check_types.py --base-ref HEAD^1    # what the last merge added (CI on main)

Run it with the project's own Python (`uv run python …` or `.venv/bin/python …`): it reads that one's packages.

The code has many old type errors, and how many a machine finds depends on the packages and stubs it has: 1,441 on GitHub
and 1,436 on a Mac for the same code on 2026-12-22. A list of them kept in the repository was right on one machine only, so
GitHub wrote itself a new list before each check, from the very code it was about to check, and the check could never fail
(from 2026-02-22 to 2026-12-22). No list is kept now. The code a change starts from is checked too, on the same machine and
with the same settings: what is wrong there is known, and what is wrong here beyond it is new.

An error is the same one when its rule and its words are the same, wherever it stands: code may move to another line or file
with the errors it has. New errors in tests are named and do not fail the check: what stands in for a thing is seldom of its
type. The two are counted apart: an error that leaves a test makes no room for one in product code.

Not seen here: errors that a change of packages or of the checker's settings brings into code that stays as it is, since
both sides are checked with those of today.

Exit codes: 0 nothing new in product code, 1 something new, 2 the check could not be made.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SETTINGS = ("pyproject.toml", "pyrightconfig.json")  # the second, when there is one, is the one that counts
_LIST_NAMED = re.compile(r'^[^#\n]*\bbaselineFile"?\s*[=:]', re.M)
_TEST_FILE = re.compile(r"(^|/)(test_|_test_|conftest\b)[^/]*\.py$")


class CannotCheck(RuntimeError):
    """The check could not be made: nothing is known of the change's types."""


@dataclass(frozen=True)
class TypeProblem:
    path: str
    line: int
    rule: str
    words: str

    @property
    def in_a_test(self) -> bool:
        return bool(_TEST_FILE.search(self.path))


def problems_in(folder: Path, checker: str, no_list: Path) -> list[TypeProblem]:
    """Every type error in a folder's code. `no_list` is a file that is not there: the checker takes no error as known."""
    done = subprocess.run([checker, "--outputjson", "--pythonpath", sys.executable, "--baselinefile", str(no_list)],
                          cwd=folder, capture_output=True, text=True)
    try:
        said = json.loads(done.stdout)
        found, files = said["generalDiagnostics"], said["summary"]["filesAnalyzed"]
    except (json.JSONDecodeError, KeyError) as e:
        raise CannotCheck(f"{Path(checker).name} gave no result (exit {done.returncode}): "
                          f"{(done.stderr or done.stdout).strip()[-400:]}") from e
    if not files:  # it calls that "0 errors" and exits 0
        raise CannotCheck(f"{Path(checker).name} found no file to look at in {folder}")
    here = f"{folder.resolve()}{os.sep}"
    return [TypeProblem(Path(one["file"]).resolve().as_posix().removeprefix(here), one["range"]["start"]["line"] + 1,
                        one.get("rule", ""), one["message"].replace(here, ""))
            for one in found if one["severity"] == "error"]


def added(before: list[TypeProblem], now: list[TypeProblem]) -> list[TypeProblem]:
    """The problems of `now` beyond those of `before`. Of each kind (rule and words) as many as there were are known: first
    the ones that are still in their file, then those that moved to another. Product code and tests each have their own."""
    in_file = Counter((p.path, p.rule, p.words) for p in before)
    anywhere = Counter((p.in_a_test, p.rule, p.words) for p in before)
    elsewhere = []
    for p in now:
        if in_file[p.path, p.rule, p.words] > 0:
            in_file[p.path, p.rule, p.words] -= 1
            anywhere[p.in_a_test, p.rule, p.words] -= 1
        else:
            elsewhere.append(p)
    new = []
    for p in elsewhere:
        if anywhere[p.in_a_test, p.rule, p.words] > 0:
            anywhere[p.in_a_test, p.rule, p.words] -= 1
        else:
            new.append(p)
    return new


def _git(root: Path, *args: str) -> bytes:
    done = subprocess.run(["git", *args], cwd=root, capture_output=True)
    if done.returncode != 0:
        raise CannotCheck(f"git {' '.join(args)}: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def lay_out_base(root: Path, base_ref: str, folder: Path) -> str:
    """The code the change starts from (where it left `base_ref`), in `folder`, under the settings of today: returns its commit.
    All its Python, not only what is checked: what the checked code imports from beside it must be found there too, or its
    errors go unseen before and look new now."""
    base = _git(root, "merge-base", base_ref, "HEAD").decode().strip()
    with tarfile.open(fileobj=io.BytesIO(_git(root, "archive", "--format=tar", base, "--", "*.py*"))) as code:
        code.extractall(folder, filter="data")
    for name in _SETTINGS:
        if (root / name).exists():
            settings = (root / name).read_text(encoding="utf-8")
            if _LIST_NAMED.search(settings):  # it is read whatever `--baselinefile` says
                raise CannotCheck(f"{name} names a list of known errors (baselineFile). Take it out: this check keeps none")
            (folder / name).write_text(settings, encoding="utf-8")
    return base


def _line(p: TypeProblem) -> str:
    first, *more = p.words.splitlines() or [""]
    return "\n".join([f"  {p.path}:{p.line}  {first}{f'  ({p.rule})' if p.rule else ''}", *(f"      {line.strip()}" for line in more)])


def check(root: Path, base_ref: str, checker: str) -> int:
    with tempfile.TemporaryDirectory(prefix="types_") as kept:
        before_folder, no_list = Path(kept) / "before", Path(kept) / "no-list.json"
        before_folder.mkdir()
        base = lay_out_base(root, base_ref, before_folder)
        with ThreadPoolExecutor(2) as both:
            before, now = both.map(lambda folder: problems_in(folder, checker, no_list), (before_folder, root))
    new = sorted(added(before, now), key=lambda p: (p.path, p.line))
    in_code, in_tests = [p for p in new if not p.in_a_test], [p for p in new if p.in_a_test]
    if in_tests:
        print(f"New in tests, which do not fail this check ({len(in_tests)}):")
        print("\n".join(_line(p) for p in in_tests))
    if in_code:
        print(f"New type errors ({len(in_code)}). Repair them; the old ones may stay:")
        print("\n".join(_line(p) for p in in_code))
        if os.environ.get("GITHUB_ACTIONS"):  # shown beside the line in the pull request
            for p in in_code:
                words = p.words.replace("%", "%25").replace("\r", "").replace("\n", "%0A")
                print(f"::error file={p.path},line={p.line},title=New type error::{words}")
    print(f"Type check {'failed' if in_code else 'passed'}: {len(in_code)} new in product code, {len(now) - len(new)} known, "
          f"{len(before) - (len(now) - len(new))} of those before are gone (compared with {base[:8]}).")
    return 1 if in_code else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fails when this change adds a type error to product code.")
    parser.add_argument("--base-ref", default="origin/main", help="what the change is compared with (default: origin/main)")
    args = parser.parse_args(argv)
    beside = Path(sys.executable).with_name("basedpyright")
    checker = str(beside) if beside.exists() else shutil.which("basedpyright")
    try:
        if checker is None:
            raise CannotCheck("basedpyright is not installed for this Python: use `uv run python scripts/check_types.py`")
        return check(ROOT, args.base_ref, checker)
    except CannotCheck as e:
        print(f"The type check could not be made: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

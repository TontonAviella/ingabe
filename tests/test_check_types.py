"""Tests for scripts/check_types.py (the CI job `basedpyright`), on a small git repository and a checker that finds what the
code says it should: a line `# type error: <rule>: <words>` is one. That the real one is read as it speaks is seen in CI,
which runs it on this very repository.

Runs without the app stack: `python -m pytest tests/test_check_types.py --noconftest`.
"""

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="the app's image has no git; the CI job `standards` runs these")

_SPEC = importlib.util.spec_from_file_location("check_types", Path(__file__).resolve().parent.parent / "scripts" / "check_types.py")
ct = importlib.util.module_from_spec(_SPEC)
sys.modules["check_types"] = ct  # dataclasses resolve annotations via sys.modules
_SPEC.loader.exec_module(ct)

# As basedpyright 1.39.8 answers: absolute paths, lines counted from 0, exit 1 when there are errors
CHECKER = '''#!{python}
import json, pathlib, sys
here = pathlib.Path.cwd().resolve()
assert not pathlib.Path(sys.argv[sys.argv.index("--baselinefile") + 1]).exists()
assert sys.argv[sys.argv.index("--pythonpath") + 1] == {python!r}
found, files = [], sorted((here / "src").rglob("*.py"))
for file in files:
    for n, line in enumerate(file.read_text().splitlines()):
        kind, _, said = line.partition("type error: ")
        if said:
            rule, _, words = said.partition(": ")
            found.append({{"file": str(file), "severity": "warning" if rule == "warned" else "error", "rule": rule,
                          "message": words.replace("HERE", str(here)), "range": {{"start": {{"line": n, "character": 0}}}}}})
print(json.dumps({{"generalDiagnostics": found, "summary": {{"filesAnalyzed": len(files)}}}}))
sys.exit(1 if any(one["severity"] == "error" for one in found) else 0)
'''

OLD = "x = 1  # type error: reportCallIssue: No such parameter\n"
NEW = "y = 2  # type error: reportArgumentType: None is not assignable to str\n"


@pytest.fixture
def repo(tmp_path):
    """A repository whose `main` holds one old error, with a branch checked out, and the checker."""
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[tool.basedpyright]\ninclude = ["src"]\n')
    (root / "src" / "a.py").write_text(OLD)
    checker = tmp_path / "checker"
    checker.write_text(CHECKER.format(python=sys.executable))
    checker.chmod(0o755)
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "old"], ["switch", "-qc", "change"]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=root, check=True)

    def run(base="main"):
        return ct.check(root, base, str(checker))

    return root, run


def test_an_old_error_is_known_wherever_its_code_moves(repo, capsys):
    root, run = repo
    assert run() == 0
    (root / "src" / "a.py").write_text("import os\n\n\n" + OLD)  # further down
    assert run() == 0
    (root / "src" / "a.py").rename(root / "src" / "b.py")  # in another file
    assert run() == 0
    assert "Type check passed: 0 new in product code, 1 known, 0 of those before are gone" in capsys.readouterr().out


def test_a_new_error_fails_and_is_named_with_its_place(repo, capsys, monkeypatch):
    root, run = repo
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    (root / "src" / "a.py").write_text(OLD + "\n" + NEW)  # not committed: it is checked before that
    assert run() == 1
    said = capsys.readouterr().out
    assert "  src/a.py:3  None is not assignable to str  (reportArgumentType)" in said and "No such parameter" not in said
    assert "::error file=src/a.py,line=3,title=New type error::None is not assignable to str" in said


def test_one_more_of_a_known_kind_is_new_and_the_one_in_the_other_file_is_named(repo, capsys):
    root, run = repo
    (root / "src" / "0.py").write_text(OLD)  # read first
    assert run() == 1
    said = capsys.readouterr().out
    assert "src/0.py:1" in said and "src/a.py" not in said


def test_a_new_error_in_a_test_is_named_and_does_not_fail(repo, capsys):
    root, run = repo
    for name in ("test_a.py", "_test_stand_in.py", "conftest.py"):
        (root / "src" / name).write_text(NEW)
    assert run() == 0
    assert "New in tests, which do not fail this check (3):" in capsys.readouterr().out
    (root / "src" / "testing.py").write_text(NEW)  # product code, whatever its name begins with
    assert run() == 1


def test_what_leaves_a_test_does_not_pay_for_product_code(repo, capsys):
    root, run = repo
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    (root / "src" / "test_z.py").write_text(NEW)
    subprocess.run([*git, "add", "-A"], cwd=root, check=True)
    subprocess.run([*git, "commit", "-qm", "an old error in a test"], cwd=root, check=True)
    (root / "src" / "test_z.py").write_text("")  # gone from the test
    (root / "src" / "b.py").write_text(NEW)  # and the same one, new, in product code
    assert run(base="change") == 1
    assert "New type errors (1)" in capsys.readouterr().out


def test_a_new_error_in_a_test_does_not_use_up_what_product_code_had(repo, capsys):
    root, run = repo
    (root / "src" / "a.py").rename(root / "src" / "z.py")  # the old one moves, and is read last
    (root / "src" / "_test_b.py").write_text(OLD)  # one of the same kind, new, in a test
    assert run() == 0
    said = capsys.readouterr().out
    assert "New in tests, which do not fail this check (1):\n  src/_test_b.py:1" in said


def test_a_warning_is_no_error_and_a_place_on_this_machine_is_no_part_of_the_words(repo):
    root, run = repo
    (root / "src" / "a.py").write_text(OLD + "z = 3  # type error: warned: no stubs\n")
    assert run() == 0
    (root / "src" / "a.py").write_text("x = 1  # type error: reportIndexIssue: HERE/src/b.py has none\n")
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qam", "a path"], cwd=root, check=True)
    assert run(base="change") == 0


def test_the_change_is_compared_with_the_code_it_started_from_under_the_settings_of_today(repo):
    root, run = repo
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "switch", "-q", "main"], cwd=root, check=True)
    (root / "src" / "a.py").write_text("x = 1\n")  # main repairs it after the branch left
    subprocess.run([*git, "commit", "-qam", "repaired"], cwd=root, check=True)
    subprocess.run([*git, "switch", "-q", "change"], cwd=root, check=True)
    assert run() == 0
    (root / "pyproject.toml").write_text('[tool.basedpyright]\ninclude = ["src", "more"]\n')  # a folder that was not there yet
    assert run() == 0


def test_the_python_beside_the_checked_code_is_laid_out_too_and_nothing_else(repo, tmp_path):
    root, _ = repo
    for name in ("test_fixtures/words.py", "test_fixtures/field.tif"):
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_text("")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "add", "-A"], cwd=root, check=True)
    subprocess.run([*git, "commit", "-qm", "fixtures"], cwd=root, check=True)
    laid_out = tmp_path / "laid_out"
    laid_out.mkdir()
    ct.lay_out_base(root, "change", laid_out)
    assert sorted(p.relative_to(laid_out).as_posix() for p in laid_out.rglob("*") if p.is_file()) == [
        "pyproject.toml", "src/a.py", "test_fixtures/words.py"]


def test_a_second_settings_file_is_read_on_both_sides(repo, tmp_path):
    """The checker takes pyrightconfig.json before pyproject.toml: one that only the change had would loosen only its side."""
    root, _ = repo
    laid_out = tmp_path / "laid_out"
    laid_out.mkdir()
    (root / "pyrightconfig.json").write_text('{"typeCheckingMode": "off"}')
    ct.lay_out_base(root, "main", laid_out)
    assert (laid_out / "pyrightconfig.json").read_text() == '{"typeCheckingMode": "off"}'


@pytest.mark.parametrize("name, text", [
    ("pyproject.toml", '[tool.basedpyright]\ninclude = ["src"]\nbaselineFile = "known.json"\n'),
    ("pyrightconfig.json", '{"include": ["src"], "baselineFile": "known.json"}'),
])
def test_settings_that_name_a_list_of_known_errors_are_refused(repo, name, text):
    """The checker reads that list whatever `--baselinefile` says (1.39.8), so what is in it would go unseen."""
    root, run = repo
    (root / name).write_text(text)
    with pytest.raises(ct.CannotCheck, match=f"{name} names a list of known errors"):
        run()


def test_a_check_that_cannot_be_made_is_no_pass(repo, tmp_path, monkeypatch, capsys):
    root, run = repo
    with pytest.raises(ct.CannotCheck, match="no-such-branch"):
        run(base="no-such-branch")
    broken = tmp_path / "broken"
    broken.write_text("#!/bin/sh\necho 'out of memory' >&2\nexit 3\n")
    broken.chmod(0o755)
    with pytest.raises(ct.CannotCheck, match="exit 3.*out of memory"):
        ct.check(root, "main", str(broken))
    (root / "src" / "a.py").unlink()  # nothing to look at: the real one says "0 errors" and exits 0
    with pytest.raises(ct.CannotCheck, match="no file to look at"):
        run()
    monkeypatch.setattr(ct, "ROOT", root)
    monkeypatch.setattr(ct.sys, "executable", str(tmp_path / "nowhere" / "python"))
    monkeypatch.setattr(ct.shutil, "which", lambda name: None)
    assert ct.main([]) == 2
    assert "basedpyright is not installed" in capsys.readouterr().err

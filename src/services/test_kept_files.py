"""Results kept as files: what nobody writes any more goes, and no kind of them fills the disk."""

from __future__ import annotations

import os
import time

import numpy as np
import pytest

from src.services import kept_files


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(kept_files, "ROOT", tmp_path)
    monkeypatch.setattr(kept_files, "_swept", {})
    return tmp_path


def _keep(name: str, days_ago: float = 0, size: int = 10) -> None:
    assert kept_files.keep("kind", name, {"name": name}, 45, values=np.random.default_rng(1).random(size))
    path = kept_files._path("kind", name)
    os.utime(path, (time.time() - days_ago * 86400,) * 2)


def _there(*names: str) -> list[str]:
    return [name for name in names if kept_files.read("kind", name) is not None]


def test_what_is_kept_reads_back_and_what_is_not_there_or_broken_is_none(folder):
    _keep("one")
    facts, arrays = kept_files.read("kind", "one") or ({}, {})
    assert facts == {"name": "one"} and arrays["values"].size == 10 and kept_files.written("kind", "one") is not None
    assert kept_files.read("kind", "two") is None and kept_files.written("kind", "two") is None
    kept_files._path("kind", "one").write_bytes(b"half a file")
    assert kept_files.read("kind", "one") is None


def test_what_cannot_be_kept_is_worked_out_again_next_time_and_stops_nothing(folder, monkeypatch):
    (folder / "a file").write_text("no folder")
    monkeypatch.setattr(kept_files, "ROOT", folder / "a file")
    assert kept_files.keep("kind", "one", {}, 45) is False and kept_files.read("kind", "one") is None


def test_the_folder_is_looked_through_once_a_day_and_not_at_every_write(monkeypatch):
    """Each write read the whole folder: 120 ms with the 20,000 files that a country of parcels makes (2027-01-02)."""
    _keep("old", days_ago=46)
    _keep("new")
    assert _there("old", "new") == ["old", "new"]  # looked through a moment ago
    now = time.monotonic()
    monkeypatch.setattr(kept_files.time, "monotonic", lambda: now + 86_401)
    _keep("newer")
    assert _there("old", "new", "newer") == ["new", "newer"]


def test_a_write_that_never_finished_is_cleared_too(folder):
    (folder / "kind").mkdir()
    left = folder / "kind" / "abc.1-2.part"
    left.write_bytes(b"half")
    os.utime(left, (time.time() - 50 * 86400,) * 2)
    _keep("new")
    assert not left.exists() and _there("new") == ["new"]


def test_the_oldest_go_when_one_kind_takes_more_than_its_share_of_the_disk(monkeypatch):
    for days_ago, name in enumerate("abcde"):
        _keep(name, days_ago, size=1000)
    monkeypatch.setattr(kept_files, "MOST_BYTES", int(kept_files._path("kind", "a").stat().st_size * 3.5))
    monkeypatch.setattr(kept_files, "_swept", {})
    _keep("f", size=1000)
    assert _there(*"abcdef") == ["a", "b", "c", "f"]

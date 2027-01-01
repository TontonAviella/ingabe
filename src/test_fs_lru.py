"""The layer files kept on this server's disk (src/fs_lru.py)."""

from __future__ import annotations

import os

import pytest

from src.fs_lru import FileCache


def test_the_file_not_used_longest_goes_first_and_the_sum_is_right_after_a_restart(tmp_path):
    kept = FileCache(str(tmp_path), 1000)
    kept.set("a", b"x" * 400)
    kept.set("b", b"y" * 400)
    kept.get("a")
    kept.set("c", b"z" * 400)
    assert (kept.has("a"), kept.has("b"), kept.has("c"), kept.total) == (True, False, True, 800)
    kept.set("a", b"w" * 100)  # the same layer again is counted once
    assert kept.total == FileCache(str(tmp_path), 1000).total == 500 and kept.get("a") == b"w" * 100
    kept.invalidate("a")
    assert kept.total == 400 and not (tmp_path / "a").exists()
    with pytest.raises(KeyError):
        kept.get("a")


def test_a_file_in_use_is_not_thrown_away(tmp_path):
    kept = FileCache(str(tmp_path), 500)
    kept.set("a", b"x" * 400)
    kept.lock("a")
    kept.set("b", b"y" * 400)  # both are in use now: one is being read, the other was asked for
    assert os.path.exists(kept.get_path("a")) and kept.get("b") == b"y" * 400
    kept.unlock("a")
    kept.set("b", b"y" * 400)
    assert kept.has("b") and not kept.has("a")


def test_a_file_that_could_not_be_written_in_full_is_not_kept(tmp_path, monkeypatch):
    """A full disk may take half of a file: it was kept as if it were whole."""
    kept = FileCache(str(tmp_path), 10_000)
    monkeypatch.setattr("src.fs_lru.os.fdopen", lambda fd, mode: _HalfWritten(fd))
    with pytest.raises(OSError, match="No space"):
        kept.set("a", b"x" * 400)
    assert not kept.has("a") and [name for name in os.listdir(tmp_path) if name != ".locks"] == []


class _HalfWritten:
    def __init__(self, fd):
        self.fd = fd

    def __enter__(self):
        return self

    def __exit__(self, *_):
        os.close(self.fd)

    def write(self, data):
        os.write(self.fd, data[: len(data) // 2])
        raise OSError(28, "No space left on device")


def test_a_file_larger_than_the_whole_store_is_there_for_who_waits_for_it(tmp_path):
    kept = FileCache(str(tmp_path), 1000)
    kept.set("small", b"s" * 300)
    kept.set("large", b"l" * 5000)
    assert kept.get("large") == b"l" * 5000 and not kept.has("small")
    kept.set("next", b"n" * 300)
    assert kept.has("next") and not kept.has("large") and kept.total == 300

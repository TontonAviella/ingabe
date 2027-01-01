"""A file is taken only when the disk keeps room for the database beside it (src/services/disk_room.py)."""

import random
from collections import namedtuple

import pytest

from src.services import disk_room

GB = 10 ** 9
Disk = namedtuple("Disk", "total used free")


def _disk(monkeypatch, total, free):
    monkeypatch.setattr(disk_room.shutil, "disk_usage", lambda folder: Disk(total, total - free, free))


@pytest.mark.parametrize("free, size, fits", [
    (125 * GB, 20 * GB, True), (125 * GB, 35 * GB, True), (125 * GB, 36 * GB, False), (21 * GB, 0, True), (19 * GB, 0, False),
])
def test_the_servers_disk(monkeypatch, free, size, fits):
    _disk(monkeypatch, 290 * GB, free)
    assert disk_room.fits(size) is fits


def test_whatever_is_taken_leaves_the_room_that_was_promised(monkeypatch):
    chance = random.Random(1)
    for _ in range(5000):
        total = chance.randint(10 * GB, 2000 * GB)
        free, size, copies = chance.randint(0, total), chance.randint(0, 60 * GB), chance.randint(1, 3)
        _disk(monkeypatch, total, free)
        if disk_room.fits(size, copies=copies):
            assert free - copies * size >= min(disk_room.KEEP_FREE, disk_room.KEEP_FREE_SHARE * total)

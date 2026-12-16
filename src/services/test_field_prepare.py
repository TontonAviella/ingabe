"""Every farm photo is prepared for field outlines by itself (src/services/field_prepare.py): windows once, the manifest
last, one photo at a time in its own process, and a plain word when it cannot be done."""

import asyncio
import io
import json
import sys
from types import SimpleNamespace

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from src.services import background_jobs, field_prepare, field_taps

KEY = "cog/layer/Ltest.cog.tif"


class _Store:
    """Object storage as a dict, with the calls prepare() makes; `fails_after` puts then raise."""

    def __init__(self, fails_after=None):
        self.kept, self.order, self.fails_after = {}, [], fails_after

    def get_paginator(self, _name):
        return SimpleNamespace(paginate=lambda Bucket, Prefix: [
            {"Contents": [{"Key": k} for k in self.kept if k.startswith(Prefix)]}])

    def put_object(self, Bucket, Key, Body, **_):
        if self.fails_after is not None and len(self.order) >= self.fails_after:
            raise ConnectionError("storage is away")
        self.kept[Key] = Body
        self.order.append(Key)


@pytest.fixture
def photo(tmp_path):
    """A 230 m photo, like the one nobody could outline a field on, empty in its north-east quarter."""
    path, side = str(tmp_path / "p.tif"), 460
    pixels = np.full((3, side, side), 90, np.uint8)
    pixels[:, : side // 2, side // 2:] = 0
    with rasterio.open(path, "w", driver="GTiff", width=side, height=side, count=3, dtype="uint8", crs="EPSG:3857",
                       transform=from_origin(3_286_570, -246_454, 0.5, 0.5), photometric="RGB") as out:
        out.write(pixels)
    return path


def _encoder(seen):
    def encode(picture):
        assert picture.shape == (field_taps.WINDOW_PX, field_taps.WINDOW_PX, 3) and picture.dtype == np.uint8
        seen.append(1)
        return np.zeros((1, 256, 64, 64), np.float16)

    return encode


def test_a_small_photo_gets_its_windows_and_the_manifest_comes_last(photo):
    store, seen = _Store(), []
    count = field_prepare.prepare(store, "b", KEY, photo, _encoder(seen))
    assert count == len(seen) == len(store.kept) - 1 > 4
    assert store.order[-1] == field_taps.manifest_key(KEY)
    grid = field_taps.grid_of(json.loads(store.kept[field_taps.manifest_key(KEY)]))  # what the taps read
    assert {field_taps.window_key(KEY, w) for w in grid.windows} == set(store.order[:-1])
    assert np.load(io.BytesIO(store.kept[store.order[0]])).shape == (1, 256, 64, 64)


def test_a_stopped_run_carries_on_and_is_not_prepared_before_it_is_whole(photo):
    store, seen = _Store(fails_after=3), []
    with pytest.raises(ConnectionError):
        field_prepare.prepare(store, "b", KEY, photo, _encoder(seen))
    assert field_taps.manifest_key(KEY) not in store.kept and len(store.kept) == 3
    store.fails_after, again = None, []
    count = field_prepare.prepare(store, "b", KEY, photo, _encoder(again))
    assert len(again) == count - 3  # the three stored windows are not made again


def test_a_photo_without_a_place_in_metres_is_refused(tmp_path):
    path = str(tmp_path / "deg.tif")
    with rasterio.open(path, "w", driver="GTiff", width=8, height=8, count=3, dtype="uint8", crs="EPSG:4326",
                       transform=from_origin(30, -2, 1e-5, 1e-5)) as out:
        out.write(np.ones((3, 8, 8), np.uint8))
    with pytest.raises(ValueError, match="metres"):
        field_prepare.prepare(_Store(), "b", KEY, path, _encoder([]))


@pytest.fixture
def jobs(monkeypatch):
    monkeypatch.setattr(background_jobs, "_jobs", {})
    monkeypatch.setattr(field_prepare, "_tries", {})
    monkeypatch.setattr(field_prepare, "_started", set())
    monkeypatch.setattr(field_prepare, "_one_photo", asyncio.Semaphore(1))


def _process(monkeypatch, code):
    """The preparing process, replaced by a short one that says the same lines."""
    real = asyncio.create_subprocess_exec

    async def short(*_args, **options):
        return await real(sys.executable, "-u", "-c", code, stdout=options["stdout"])

    monkeypatch.setattr(field_prepare.asyncio, "create_subprocess_exec", short)


async def _until(done):
    for _ in range(400):
        if done():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("not reached")


def test_one_photo_is_prepared_at_a_time_and_the_screen_sees_how_far(jobs, monkeypatch):
    _process(monkeypatch, "import time; print('window 1 of 4'); time.sleep(.5); print('window 4 of 4')")

    async def run():
        field_prepare.ensure("A", "cog-a")
        field_prepare.ensure("B", "cog-b")
        await _until(lambda: field_prepare.ensure("A", "cog-a")["parts_done"] == 1)
        a, b = field_prepare.ensure("A", "cog-a"), field_prepare.ensure("B", "cog-b")
        assert (a["state"], a["parts_done"], a["parts"]) == ("running", 1, 4) and b["state"] == "waiting"
        await _until(lambda: not background_jobs._jobs)
        assert field_prepare._tries == {}

    asyncio.run(run())


def test_a_failed_photo_is_tried_again_later_but_not_for_ever(jobs, monkeypatch):
    _process(monkeypatch, "raise SystemExit(3)")
    failed = lambda: background_jobs.status(field_prepare._job_key("A")).state == "failed"  # noqa: E731

    async def run():
        field_prepare.ensure("A", "cog-a")
        await _until(failed)
        assert field_prepare.ensure("A", "cog-a")["state"] == "failed" and field_prepare._tries["A"] == 1  # not at once
        monkeypatch.setattr(field_prepare, "RETRY_S", -1)
        for tries in range(2, field_prepare.MAX_TRIES + 1):
            assert field_prepare.ensure("A", "cog-a")["state"] != "failed" and field_prepare._tries["A"] == tries
            await _until(failed)
        assert field_prepare.ensure("A", "cog-a")["state"] == "failed"  # no more tries
        assert field_prepare._tries["A"] == field_prepare.MAX_TRIES

    asyncio.run(run())


def test_a_process_that_stands_still_is_stopped(jobs, monkeypatch):
    monkeypatch.setattr(field_prepare, "STALL_S", 0.2)
    _process(monkeypatch, "import time; time.sleep(60)")

    async def run():
        field_prepare.ensure("A", "cog-a")
        await _until(lambda: background_jobs.status(field_prepare._job_key("A")).state == "failed")

    asyncio.run(run())

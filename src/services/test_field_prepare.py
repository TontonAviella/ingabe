"""Every farm photo is prepared for field outlines by itself (src/services/field_prepare.py): windows once, the manifest
last, one photo at a time in its own process, and a plain word when it cannot be done."""

import asyncio
import io
import json
import re
import sys
from types import SimpleNamespace

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from src.services import background_jobs, field_prepare, field_taps, photo_context

KEY = "cog/layer/Ltest.cog.tif"


class _Store:
    """Object storage as a dict, with the calls prepare() makes; `fails_after` puts then raise."""

    def __init__(self, fails_after=None):
        self.kept, self.order, self.fails_after = {}, [], fails_after
        self.exceptions = SimpleNamespace(NoSuchKey=KeyError)

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.kept[Key])}

    def delete_object(self, Bucket, Key):
        del self.kept[Key]

    def get_paginator(self, _name):
        return SimpleNamespace(paginate=lambda Bucket, Prefix: [
            {"Contents": [{"Key": k} for k in self.kept if k.startswith(Prefix)]}] if any(
                k.startswith(Prefix) for k in self.kept) else [{}])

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


def _windows(store):
    return {k for k in store.kept if "/w_" in k}


def test_a_small_photo_gets_its_windows_and_the_manifest_comes_last(photo):
    store, seen = _Store(), []
    count = field_prepare.prepare(store, "b", KEY, photo, "v1", _encoder(seen))
    assert count == len(seen) == len(_windows(store)) > 4
    assert store.order[-1] == field_taps.manifest_key(KEY)
    grid = field_taps.grid_of(json.loads(store.kept[field_taps.manifest_key(KEY)]))  # what the taps read
    assert {field_taps.window_key(KEY, w) for w in grid.windows} == _windows(store)
    assert np.load(io.BytesIO(store.kept[min(_windows(store))])).shape == (1, 256, 64, 64)


def test_a_stopped_run_carries_on_and_is_not_prepared_before_it_is_whole(photo):
    store, seen = _Store(fails_after=4), []  # the plan and three windows
    with pytest.raises(ConnectionError):
        field_prepare.prepare(store, "b", KEY, photo, "v1", _encoder(seen))
    assert field_taps.manifest_key(KEY) not in store.kept and len(_windows(store)) == 3
    store.fails_after, again = None, []
    count = field_prepare.prepare(store, "b", KEY, photo, "v1", _encoder(again))
    assert len(again) == count - 3  # the three stored windows are not made again


def test_windows_of_another_file_or_other_settings_are_never_used(photo, monkeypatch):
    store, again, third = _Store(fails_after=4), [], []
    with pytest.raises(ConnectionError):
        field_prepare.prepare(store, "b", KEY, photo, "v1", _encoder([]))
    store.fails_after = None
    count = field_prepare.prepare(store, "b", KEY, photo, "v2", _encoder(again))  # the photo's file was made anew
    assert len(again) == count
    monkeypatch.setattr(field_taps, "PREPARE_MODEL", "another")
    field_prepare.prepare(store, "b", KEY, photo, "v2", _encoder(third))
    assert len(third) == count


def test_a_photo_too_large_for_the_server_is_refused(photo, monkeypatch):
    monkeypatch.setattr(field_prepare, "MAX_WINDOWS", 3)
    store = _Store()
    with pytest.raises(ValueError, match="at most 3"):
        field_prepare.prepare(store, "b", KEY, photo, "v1", _encoder([]))
    assert store.kept == {}


def test_the_lines_the_process_says_are_the_ones_the_app_reads(photo, capsys):
    field_prepare.prepare(_Store(), "b", KEY, photo, "v1", _encoder([]))
    lines = capsys.readouterr().out.splitlines()
    assert lines and all(re.fullmatch(r"window \d+ of \d+, (\d+|\?) s left", line) for line in lines)
    assert lines[-1].endswith(", 0 s left")


def test_a_photo_without_a_place_in_metres_is_refused(tmp_path):
    path = str(tmp_path / "deg.tif")
    with rasterio.open(path, "w", driver="GTiff", width=8, height=8, count=3, dtype="uint8", crs="EPSG:4326",
                       transform=from_origin(30, -2, 1e-5, 1e-5)) as out:
        out.write(np.ones((3, 8, 8), np.uint8))
    with pytest.raises(ValueError, match="metres"):
        field_prepare.prepare(_Store(), "b", KEY, path, "v1", _encoder([]))


@pytest.fixture
def jobs(monkeypatch):
    monkeypatch.setattr(background_jobs, "_jobs", {})
    monkeypatch.setattr(field_prepare, "_tries", {})
    monkeypatch.setattr(field_prepare, "_seconds_left", {})
    monkeypatch.setattr(field_prepare, "_failed_at", {})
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
    _process(monkeypatch, "import time; print('window 1 of 4, 360 s left'); time.sleep(.5); print('window 4 of 4, 0 s left')")

    async def run():
        field_prepare.ensure("A", "cog-a")
        field_prepare.ensure("B", "cog-b")
        await _until(lambda: field_prepare.ensure("A", "cog-a")["parts_done"] == 1)
        a, b = field_prepare.ensure("A", "cog-a"), field_prepare.ensure("B", "cog-b")
        assert (a["state"], a["parts_done"], a["parts"]) == ("running", 1, 4) and b["state"] == "waiting"
        assert a["minutes_left"] == 6 and b["minutes_left"] is None
        await _until(lambda: not background_jobs._jobs)
        assert field_prepare._tries == {}

    asyncio.run(run())


def test_a_failed_photo_is_tried_again_later_but_not_for_ever(jobs, monkeypatch):
    _process(monkeypatch, "raise SystemExit(3)")

    def failed():
        return background_jobs.status(field_prepare._job_key("A")).state == "failed"

    async def run():
        field_prepare.ensure("A", "cog-a")
        await _until(failed)
        assert field_prepare.ensure("A", "cog-a")["state"] == "failed" and field_prepare._tries["A"] == 1  # not at once
        monkeypatch.setattr(field_prepare, "RETRY_S", -1)
        for tries in range(2, field_prepare.MAX_TRIES + 1):
            assert field_prepare.ensure("A", "cog-a")["state"] == "waiting" and field_prepare._tries["A"] == tries
            await _until(failed)
        assert field_prepare.ensure("A", "cog-a")["state"] == "gave_up"  # no more tries
        assert field_prepare._tries["A"] == field_prepare.MAX_TRIES

    asyncio.run(run())


def test_a_process_that_stands_still_is_stopped(jobs, monkeypatch):
    monkeypatch.setattr(field_prepare, "STALL_S", 0.2)
    _process(monkeypatch, "import time; time.sleep(60)")
    short, processes = asyncio.create_subprocess_exec, []

    async def kept(*args, **options):
        processes.append(await short(*args, **options))
        return processes[-1]

    monkeypatch.setattr(field_prepare.asyncio, "create_subprocess_exec", kept)

    async def run():
        field_prepare.ensure("A", "cog-a")
        await _until(lambda: background_jobs.status(field_prepare._job_key("A")).state == "failed")
        assert processes[0].returncode == -9 and field_prepare._seconds_left == {}

    asyncio.run(run())


class _Conn:
    def __init__(self, row):
        self.row = row

    async def fetchrow(self, *_):
        return self.row

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


READY = {"cog_status": "ready", "cog_key": "cog/x.tif", "band_count": 3}


@pytest.mark.parametrize("row, prepared, offered, plots, fields", [
    ({"type": "raster", "metadata": json.dumps(READY), "bounds": None}, False, True, 1, 1),
    ({"type": "raster", "metadata": json.dumps(READY), "bounds": None}, True, True, 1, 0),  # already prepared
    ({"type": "raster", "metadata": json.dumps(READY)}, False, False, 0, 0),  # not a farm project
    ({"type": "raster", "metadata": json.dumps({**READY, "cog_status": "failed"})}, False, True, 0, 0),
    ({"type": "raster", "metadata": json.dumps({**READY, "band_count": 1})}, False, True, 0, 0),  # an elevation map
    ({"type": "vector", "metadata": None}, False, True, 0, 0),
    (None, False, True, 0, 0),
])
def test_an_upload_starts_the_work_every_panel_needs(monkeypatch, row, prepared, offered, plots, fields):
    started = {"plots": 0, "fields": 0}

    async def answer(value):
        return value

    async def found_plots(*_, start, retry_failed):
        started["plots"] += start
        return None, None

    def ensure(*_):
        started["fields"] += 1

    monkeypatch.setattr(photo_context, "async_read_conn", lambda *_: _Conn(row))
    monkeypatch.setattr(photo_context, "get_async_s3_client", lambda: answer(None))
    monkeypatch.setattr(photo_context, "get_bucket_name", lambda: "b")
    monkeypatch.setattr(photo_context, "_found_plots", found_plots)
    monkeypatch.setattr(photo_context.industry, "industry_of_layer", lambda *_: answer("agriculture"))
    monkeypatch.setattr(photo_context.industry, "available", lambda *_: offered)
    monkeypatch.setattr(photo_context.field_taps, "grid", lambda *_: answer(object() if prepared else None))
    monkeypatch.setattr(photo_context.field_prepare, "ensure", ensure)
    asyncio.run(photo_context._start_after_upload("L"))
    assert started == {"plots": plots, "fields": fields}

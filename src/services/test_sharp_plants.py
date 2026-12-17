"""The counter for very sharp photos, on a made-up photo of 0.3 cm a pixel: bare soil with a green tuft every 50 cm.
The centre finder is replaced by a stand-in that answers by colour (dark green is crop, light green is grass), so the
tests are about the rest: every tuft seen once, only inside the plot, and what is counted, kept and started by itself."""

from __future__ import annotations

import asyncio
import json

import numpy as np
import pytest
import rasterio
from rasterio.enums import ColorInterp
from rasterio.transform import from_origin
from scipy import ndimage
from shapely.geometry import box

from src.services import background_jobs, plant_finder, sharp_plants
from src.services.test_count_check import Store
from src.services.test_plant_finder import GREEN, SOIL, X0, Y0, _plot

PIXEL_M = 0.003
EVERY = round(0.5 / PIXEL_M)  # a tuft every 50 cm
RADIUS = round(0.09 / PIXEL_M)
GRASS = (120, 200, 70)
SIZE = 3000  # 9 m


class Finder:
    """Marks the middle of every darker green tuft, as the centre finder marks crop plants."""

    def run(self, _, given):
        rgb = given["rgb"][0][:, ::4, ::4]  # one place of the answer is four pixels
        assert given["rgb"].shape == (1, 3, 832, 832)
        tufts, n = ndimage.label((rgb[1] > rgb[0] * 1.3) & (rgb[0] < 95 / 255))
        heat = np.full(rgb.shape[1:], -6.0, np.float32)
        for y, x in ndimage.center_of_mass(tufts > 0, tufts, range(1, n + 1)):
            heat[round(y), round(x)] = 3.0
        return [np.stack([heat, np.full_like(heat, np.log(4.0))])[None]]


def _tufts():
    return [(x, y, (i + j) % 3 != 0) for j, y in enumerate(range(EVERY // 2, SIZE, EVERY))
            for i, x in enumerate(range(EVERY // 2, SIZE, EVERY))]


@pytest.fixture(scope="module")
def sharp(tmp_path_factory):
    rgb = np.empty((4, SIZE, SIZE), dtype="uint8")
    for band, value in enumerate((*SOIL, 255)):
        rgb[band] = value
    yy, xx = np.mgrid[-RADIUS:RADIUS + 1, -RADIUS:RADIUS + 1]
    round_ = yy ** 2 + xx ** 2 <= RADIUS ** 2
    for x, y, crop in _tufts():
        at = slice(y - RADIUS, y + RADIUS + 1), slice(x - RADIUS, x + RADIUS + 1)
        if rgb[0][at].shape != round_.shape:
            continue
        for band, value in enumerate(GREEN if crop else GRASS):
            rgb[band][at][round_] = value
    path = str(tmp_path_factory.mktemp("sharp") / "sharp.tif")
    with rasterio.open(path, "w", driver="GTiff", width=SIZE, height=SIZE, count=4, dtype="uint8", crs="EPSG:32735",
                       transform=from_origin(X0, Y0, PIXEL_M, PIXEL_M), tiled=True) as ds:
        ds.colorinterp = [ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.alpha]
        ds.write(rgb)
    return path


@pytest.fixture(autouse=True)
def stand_in(monkeypatch):
    monkeypatch.setattr(sharp_plants, "load_finder", lambda s3, bucket: Finder())
    monkeypatch.setattr(sharp_plants, "SEEN_TO_STANDING", 1.5)
    monkeypatch.setattr(plant_finder, "_sharp", {})
    monkeypatch.setattr(background_jobs, "_jobs", {})


def _count(path, feature):
    with rasterio.open(path) as ds:
        return plant_finder.find_sharp_plants(ds, feature, Finder())


def _in(corners):
    x0, y0, x1, y1 = corners
    here = [t for t in _tufts() if x0 < t[0] < x1 and y0 < t[1] < y1]
    return sum(1 for t in here if t[2]), sum(1 for t in here if not t[2])


def test_every_tuft_in_the_plot_is_seen_once_and_grass_is_put_aside(sharp):
    corners = (300, 300, 2400, 1900)  # crosses the lines between the 2 m pieces
    found = _count(sharp, _plot(*corners, pixel_m=PIXEL_M))
    crop, grass = _in(corners)
    assert (found.seen, found.other_green) == (crop, grass)
    assert found.plants == round(crop * 1.5) and found.method == sharp_plants.METHOD
    assert found.counted_share == pytest.approx(1.0, abs=0.01) and found.cm_per_px == 0.3
    kinds = [f["properties"]["kind"] for f in found.points["features"]]
    assert kinds.count("plant") == crop and kinds.count("other_green") == grass
    # each point lies on its tuft
    middles = np.array([t[:2] for t in _tufts()])
    with rasterio.open(sharp) as ds:
        from pyproj import Transformer

        to_photo = Transformer.from_crs("EPSG:4326", ds.crs, always_xy=True).transform
        for f in found.points["features"]:
            col, row = ~ds.transform * to_photo(*f["geometry"]["coordinates"])
            assert np.hypot(*(middles - (col, row)).T).min() * PIXEL_M < 0.05


def test_two_plots_side_by_side_share_no_plant(sharp):
    line = EVERY // 2  # a line through a column of tufts: each tuft is in one plot or the other, never in both
    left = _count(sharp, _plot(0, 0, line + EVERY * 4, 2000, pixel_m=PIXEL_M))
    right = _count(sharp, _plot(line + EVERY * 4, 0, 2800, 2000, pixel_m=PIXEL_M))
    both = _count(sharp, _plot(0, 0, 2800, 2000, pixel_m=PIXEL_M))
    assert left.seen + right.seen == both.seen


def test_ground_outside_the_photo_is_said_and_not_counted(sharp):
    found = _count(sharp, _plot(SIZE - 1400, 300, SIZE + 1400, 1900, pixel_m=PIXEL_M))
    assert found.counted_share == pytest.approx(0.5, abs=0.03) and found.squares_unreadable > 0
    assert found.per_ha == pytest.approx(found.plants / found.counted_area_m2 * 10_000, rel=0.02)


def test_a_wide_plot_and_the_hand_check_are_refused_in_plain_words(sharp):
    wide = _plot(0, 0, 2000, 2000, pixel_m=PIXEL_M)
    wide["properties"]["area_ha"] = 2.4
    with pytest.raises(plant_finder.CannotCount, match="up to 0.5 ha"):
        _count(sharp, wide)
    with rasterio.open(sharp) as ds, pytest.raises(plant_finder.CannotCount, match="counted by themselves"):
        plant_finder.layout(ds, _plot(0, 0, 2000, 2000, pixel_m=PIXEL_M))


def test_one_plant_seen_twice_by_the_centre_finder_is_one_plant():
    class Twice(Finder):
        def run(self, names, given):
            answer = super().run(names, given)[0]
            y, x = np.nonzero(answer[0, 0] > 0)
            answer[0, 0][np.minimum(y + 2, 207), x] = 2.0  # a second, less sure top 4 cm away
            return [answer]

    with rasterio.MemoryFile() as memory:
        with memory.open(driver="GTiff", width=700, height=700, count=3, dtype="uint8", crs="EPSG:32735",
                         transform=from_origin(X0, Y0, PIXEL_M, PIXEL_M)) as ds:
            rgb = np.empty((3, 700, 700), np.uint8)
            rgb[:] = np.array(SOIL, np.uint8)[:, None, None]
            rgb[:, 300:360, 300:360] = np.array(GREEN, np.uint8)[:, None, None]
            ds.write(rgb)
        with memory.open() as ds:
            middles = sharp_plants.centres(ds, box(0, 0, 700, 700), 0.01 / PIXEL_M, Twice())
    assert len(middles) == 1 and np.hypot(*(middles[0] - 330)) * PIXEL_M < 0.03


class Signed:
    """The synchronous storage client: its link to the photo is the file itself."""

    def __init__(self, path):
        self.path = path

    def generate_presigned_url(self, *_, **__):
        return self.path


@pytest.fixture
def in_this_process(monkeypatch):
    """The counting process's work, done here: the same answers, one JSON line for each plot."""
    def use(path):
        async def answers(cog_key, features):
            assert cog_key == "cog"
            for feature, said in zip(features, plant_finder.sharp_answers(Signed(path), "b", cog_key, features)):
                await asyncio.sleep(0)
                yield feature, json.loads(json.dumps(said))

        monkeypatch.setattr(plant_finder, "_answers", answers)

    return use


async def _finished(key):
    for _ in range(600):
        job = background_jobs.status(key)
        if job is None or job.state != "running":
            return job
        await asyncio.sleep(0.02)
    raise AssertionError("the count never ended")


@pytest.mark.anyio
async def test_a_sharp_photos_plots_are_counted_by_themselves_once(sharp, monkeypatch, in_this_process):
    in_this_process(sharp)
    store, key = Store(), plant_finder.counting_key("photo")
    plots = [_plot(0, 0, 1400, 1400, pixel_m=PIXEL_M, number=1), _plot(1400, 0, 2800, 1400, pixel_m=PIXEL_M, number=2)]
    assert await plant_finder.counts_by_itself(sharp, "photo")
    job = await plant_finder.ensure_counted(store, "b", "photo", "cog", plots)
    assert job.state == "running"
    assert await plant_finder.ensure_counted(store, "b", "photo", "cog", plots) is not None  # no second run
    assert await _finished(key) is None
    counts = await plant_finder.counted(store, "b", "photo")
    assert sorted(entry["number"] for entry in counts.values()) == [1, 2]
    kept = await plant_finder.load_found(store, "b", "photo", plots[0])
    assert kept.plants == round(kept.seen * 1.5) == counts[plant_finder.answer_key("photo", plots[0])]["plants"]
    # nothing left to count: no job
    assert await plant_finder.ensure_counted(store, "b", "photo", "cog", plots) is None
    # a count made by an older reader is not shown, and is made again
    monkeypatch.setattr(plant_finder, "METHODS", (plant_finder.METHOD, "a newer reader"))
    assert await plant_finder.counted(store, "b", "photo") == {}
    assert await plant_finder.load_found(store, "b", "photo", plots[0]) is None


@pytest.mark.anyio
async def test_one_plot_that_fails_does_not_stop_the_others_and_is_tried_again_later(sharp, monkeypatch, in_this_process):
    in_this_process(sharp)
    store, key = Store(), plant_finder.counting_key("photo")
    plots = [_plot(0, 0, 1400, 1400, pixel_m=PIXEL_M, number=1), _plot(1400, 0, 2800, 1400, pixel_m=PIXEL_M, number=2)]
    count = plant_finder.find_sharp_plants

    def broken(ds, feature, finder):
        if feature["properties"]["number"] == 1:
            raise OSError("the photo could not be read")
        return count(ds, feature, finder)

    monkeypatch.setattr(plant_finder, "find_sharp_plants", broken)
    await plant_finder.ensure_counted(store, "b", "photo", "cog", plots)
    assert (await _finished(key)).state == "failed"
    assert [e["number"] for e in (await plant_finder.counted(store, "b", "photo")).values()] == [2]
    assert (await plant_finder.ensure_counted(store, "b", "photo", "cog", plots)).state == "failed"  # not at once
    monkeypatch.setattr(plant_finder, "find_sharp_plants", count)
    monkeypatch.setattr(plant_finder, "_RETRY_S", 0)
    assert (await plant_finder.ensure_counted(store, "b", "photo", "cog", plots)).state == "running"
    assert await _finished(key) is None
    assert len(await plant_finder.counted(store, "b", "photo")) == 2


@pytest.mark.anyio
async def test_an_ordinary_photo_is_never_counted_unasked(tmp_path):
    from src.services.test_plant_finder import _photo

    assert not await plant_finder.counts_by_itself(_photo(tmp_path), "ordinary")


@pytest.mark.anyio
async def test_a_counting_process_that_ends_early_is_a_failed_count_not_a_wait(monkeypatch):
    """The real process, with nothing to count with: no storage answers here, so it ends without a word."""
    monkeypatch.setenv("S3_ENDPOINT_URL", "http://127.0.0.1:9")
    for name in ("S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY", "S3_BUCKET"):
        monkeypatch.setenv(name, "x")
    with pytest.raises(RuntimeError, match="ended with code"):
        async for _ in plant_finder._answers("cog", [_plot(0, 0, 900, 900, pixel_m=PIXEL_M)]):
            raise AssertionError("no answer can come")

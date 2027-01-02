"""A village, cell, sector or district on a day or over a month: its size decides, and only what was seen sharply counts."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import rasterio
import shapely
from pyproj import Transformer
from rasterio.enums import Resampling
from shapely.ops import transform as shapely_transform

from src.services import background_jobs, clear_days, kept_files, land_maps, land_slope, place_land as pl, raster_process, satellite_season, satellite_view as sv, sentinel_passes

ZONE, OTHER = "EPSG:32735", "EPSG:32736"
WEST, NORTH = 780_000.0, 9_775_400.0
TODAY = date(2026, 12, 24)


def _outline(across_m: float, down_m: float, west: float = WEST, north: float = NORTH):
    """A box on the ground, in longitude and latitude."""
    to_lonlat = Transformer.from_crs(ZONE, "EPSG:4326", always_xy=True).transform
    return shapely_transform(to_lonlat, shapely.box(west, north - down_m, west + across_m, north))


@pytest.fixture(autouse=True)
def cover(tmp_path, monkeypatch):
    """The land map on this disk, read here in place of a raster worker: cropland, and open water where a test puts it. As it comes, in
    two files: one of the zone next door, which holds nothing here."""
    monkeypatch.setattr(kept_files, "ROOT", tmp_path / "kept")
    monkeypatch.setattr(raster_process, "run", lambda work, *args: work(*args))
    files = [str(tmp_path / f"{zone}_cover.tif") for zone in ("36M", "35M")]
    monkeypatch.setattr(pl.worldcover, "newest_year", lambda: 2024)
    monkeypatch.setattr(pl.worldcover, "get_rwanda_tile_urls", lambda year: files)

    def lay(water=()) -> None:
        """`water`: a slice of the 10 m squares of the ground 4 km around the place's corner, which is square 200, 200."""
        classes = np.full((800, 800), pl.worldcover.CROPLAND_CLASS, dtype=np.uint8)
        if water:
            classes[water] = pl.worldcover.WATER_CLASS
        for file, zone, west, data in ((files[0], OTHER, WEST, np.zeros_like(classes)), (files[1], ZONE, WEST - 2000, classes)):
            with rasterio.open(file, "w", driver="GTiff", width=800, height=800, count=1, dtype="uint8", crs=zone, nodata=0,
                               transform=rasterio.Affine(10, 0, west, 0, -10, NORTH + 2000)) as out:
                out.write(data, 1)

    lay()
    lay.files = files  # type: ignore[attr-defined]
    return lay


@pytest.fixture(autouse=True)
def hills(monkeypatch):
    """The heights' file around the place: 10% steep in its west and 30% in the two fifths to the east, in squares of one second of arc."""
    asked: list = []

    def read(bbox):
        asked.append(tuple(bbox))
        west, south, east, north = bbox
        step = 1 / 3600
        left, top = west - 3.3 * step, north + 3.7 * step  # the file's own squares, which begin anywhere
        across, down = int((east - left) / step) + 4, int((top - south) / step) + 4
        percent = np.full((down, across), 10.04, dtype=np.float32)
        percent[:, int((west + 0.6 * (east - west) - left) / step):] = 30.0
        return land_slope.Slope(sv.Grid("EPSG:4326", (step, 0.0, left, 0.0, -step, top), (down, across)), percent)

    monkeypatch.setattr(land_slope, "read", read)
    return asked


@pytest.fixture
def archive(tmp_path, monkeypatch):
    """Scenes on this disk in place of the satellite's archive."""
    scenes: list[dict] = []
    asked: list[tuple[date, date]] = []

    def scene(day: str, ndvi, cloud=None, haze=None, tile="35MQT", zone=ZONE, west=WEST - 2000, north=NORTH + 2000, size=800, water=None) -> None:
        """One scene: ndvi everywhere (or by an array of its 10 m squares), class map 4 but 9 under `cloud`, blue 2,000 under `haze`.
        water: its leaf water (NDMI), everywhere or by an array of its 20 m squares; the two bands of it lie beside the others."""
        folder = tmp_path / f"{tile}-{day}"
        folder.mkdir()
        value = np.broadcast_to(np.asarray(ndvi, dtype=np.float64), (size, size))
        red = np.full((size, size), 1000.0)
        nir = red * (1 + value) / (1 - value)
        blue = np.full((size, size), 500)
        if haze is not None:
            blue[haze] = 2000
        classes = np.full((size // 2, size // 2), 4)
        if cloud is not None:
            classes[cloud] = 9
        bands = [("B04", red.round(), 10), ("B08", nir.round(), 10), ("B02", blue, 10), ("SCL", classes, 20)]
        if water is not None:
            wet = np.broadcast_to(np.asarray(water, dtype=np.float64), (size // 2, size // 2))
            short = np.full((size // 2, size // 2), 1000.0)
            bands += [("B11", short, 20), ("B8A", (short * (1 + wet) / (1 - wet)).round(), 20)]
        for name, data, step in bands:
            with rasterio.open(folder / f"{name}.tif", "w", driver="GTiff", width=data.shape[1], height=data.shape[0], count=1,
                               dtype="uint8" if name == "SCL" else "uint16", crs=zone, transform=rasterio.Affine(step, 0, west, 0, -step, north),
                               tiled=True) as out:
                out.write(data.astype("uint8" if name == "SCL" else "uint16"), 1)
                if name != "SCL":
                    out.build_overviews([2, 4], Resampling.average)
        scenes.append({"id": f"S2A_{tile}_{day}", "datetime": f"{day}T08:00:00Z",
                       "assets": {name: {"href": str(folder / f"{band}.tif")} for name, band in sentinel_passes.NAMES.items()}})

    def search(bbox, since, until):
        asked.append((since, until))
        return [one for one in scenes if since.isoformat() <= one["datetime"][:10] <= until.isoformat()]

    monkeypatch.setattr(satellite_season, "search", search)
    monkeypatch.setattr(sentinel_passes, "_near_items", lambda *asked: [])  # the near archive has none of them
    monkeypatch.setattr(sentinel_passes, "NO_PASS_DAYS", 10_000)  # the days of a test stand alone
    scene.asked = asked  # type: ignore[attr-defined]
    return scene


def _small() -> pl.Place:
    return pl.place("Nursery", _outline(1000, 1000))


def _district() -> pl.Place:
    """Small on the ground here, but drawn as a district is: 40 m squares and months."""
    whole = pl.place("District", _outline(2000, 2000))
    side = 40.0
    grid = sv.Grid(ZONE, (side, 0.0, WEST, 0.0, -side, NORTH), (50, 50))
    return pl.Place(whole.name, whole.outline, grid, np.ones((50, 50), dtype=bool), 990.0)


@pytest.mark.parametrize("km2, side, by_month", [(1.2, 10, False), (6.0, 10, False), (60.0, 20, False), (140.0, 40, False), (990.0, 40, True),
                                                 (1918.0, 40, True)])
def test_the_size_of_a_place_decides_its_squares_and_whether_a_picture_is_a_day_or_a_month(km2, side, by_month):
    across = (km2 * 1e6) ** 0.5
    place = pl.place("Somewhere", _outline(across, across))
    assert (place.side, place.by_month) == (side, by_month) and place.km2 == pytest.approx(km2, rel=0.02)
    assert place.land.sum() * side**2 / 1e6 == pytest.approx(km2, rel=0.02)
    # on whole multiples of the side, where the satellite's own squares lie
    assert place.grid.transform[2] % side == 0 and place.grid.transform[5] % side == 0


def test_a_place_larger_than_a_district_is_refused_with_what_to_ask_instead():
    with pytest.raises(sv.NoPicture, match="one of its districts"):
        pl.place("Province", _outline(80_000, 80_000))


def test_two_places_of_one_name_are_kept_apart_and_one_place_is_the_same_each_time():
    here, there = pl.place("Kabeza", _outline(500, 500)), pl.place("Kabeza", _outline(500, 500, WEST + 3000))
    assert here.key != there.key and here.key == pl.place("Another name", _outline(500, 500)).key


LAKE = np.s_[200:300, 200:240]  # the western 400 m of a place of 1 km by 1 km


def test_a_lake_inside_the_border_is_not_counted_as_bare_land(archive, cover):
    """The border of a district runs into Lake Kivu: 20% of its ground is water, and water reads as bare as sand."""
    cover(LAKE)
    ndvi = np.full((800, 800), 0.6)
    ndvi[:, :240] = -0.1
    archive("2026-12-22", ndvi)
    place = _small()
    assert place.land.sum() == 6000 and place.water == pytest.approx(0.4) and place.km2 == pytest.approx(1.0, rel=0.02)
    seen = pl.for_question(place, TODAY)
    assert "plants" in seen.pictures and seen.pictures["plants"].share == 1.0  # all of its land
    assert seen.pictures["plants"].middle == pytest.approx(0.6, abs=0.001) and np.nanmin(seen.pictures["plants"].values) > 0.59
    land = land_maps.of_place(seen, TODAY)
    told = land_maps.BY_KEY["plants"].told(land)
    assert told is not None and told.facts[-1] == (
        "All its land is counted, forest and towns too; open water, 40% of the ground inside its border, is not.")
    plan = land_maps.BY_KEY["plants"].plan(land, "Nursery")
    hexagons = [one["properties"] for one in plan.draw()["geojson"]["features"]]
    assert hexagons and all(one["land_value"] > 0.59 for one in hexagons)
    assert plan.legend([])["notes"][-1] == {"label": "All its land, forest and towns too; water left out"}


def test_a_wide_square_is_water_when_half_of_it_is(cover):
    cover(np.s_[200:300, 200:206])  # 60 m: the first 40 m square whole, half of the second
    where = _district()
    assert np.flatnonzero(pl.open_water(where.outline, where.grid)[0]).tolist() == [0, 1]


def test_a_place_that_is_a_lake_has_no_plants_to_measure(cover):
    cover(np.s_[:, :])
    with pytest.raises(sv.NoPicture, match="open water"):
        _small()


def test_without_the_land_map_no_figure_is_made_and_once_read_it_is_kept(cover, monkeypatch):
    cover(LAKE)
    files = list(cover.files)
    monkeypatch.setattr(pl.worldcover, "get_rwanda_tile_urls", lambda year: [files[0], files[1] + ".gone"])
    with pytest.raises(sv.NoPicture, match="Where the lakes are could not be read"):
        _small()
    monkeypatch.setattr(pl.worldcover, "get_rwanda_tile_urls", lambda year: files)
    first = _small()
    monkeypatch.setattr(raster_process, "run", lambda *_: pytest.fail("read again"))
    assert (_small().land == first.land).all() and _small().key == first.key


def test_what_was_kept_of_a_place_is_not_laid_on_other_squares_when_its_water_changes(cover, monkeypatch):
    before = _small()
    monkeypatch.setattr(pl.worldcover, "newest_year", lambda: 2025)
    cover(LAKE)
    assert _small().key != before.key


def test_a_day_is_that_days_own_reading_and_a_cloudy_one_is_not_offered(archive):
    cloud = np.zeros((400, 400), dtype=bool)
    cloud[100:130, 100:150] = True  # over the upper part of the place
    archive("2026-12-22", 0.6)
    archive("2026-12-17", 0.3, cloud=cloud)
    archive("2026-10-23", 0.2)
    place = _small()
    days = pl.days_of(place, [(date(2026, 10, 1), TODAY)], TODAY)
    assert pl.offered(place, days) == [date(2026, 12, 22), date(2026, 10, 23)]
    now, before = (pl.picture(place, days, day) for day in pl.offered(place, days))
    assert (round(now.middle, 3), round(before.middle, 3), now.share, now.when) == (0.6, 0.2, 1.0, date(2026, 12, 22))
    assert np.isfinite(now.values).sum() == place.land.sum()  # nothing outside the place


def test_a_day_the_cloud_map_calls_clear_is_not_offered_when_haze_hid_it(archive):
    """17 December 2026 over one village: called clear, five sixths under haze, NDVI 0.48 where the clear day after read 0.62."""
    haze = np.zeros((800, 800), dtype=bool)
    haze[200:290] = True
    archive("2026-12-17", 0.48, haze=haze)
    archive("2026-12-22", 0.62)
    place = _small()
    days = pl.days_of(place, [(date(2026, 12, 1), TODAY)], TODAY)
    assert date(2026, 12, 17) not in days.shares(place)
    assert pl.offered(place, days) == [date(2026, 12, 22)]


def test_a_districts_picture_is_the_middle_of_the_months_clear_looks_square_by_square(archive):
    cloud = np.zeros((400, 400), dtype=bool)
    cloud[:, :150] = True  # the western half
    for day, value, hidden in (("2026-11-02", 0.3, None), ("2026-11-12", 0.5, cloud), ("2026-11-29", 0.4, None)):
        archive(day, value, cloud=hidden)
    archive("2026-12-22", 0.7, cloud=cloud)
    place = _district()
    days = pl.days_of(place, [(date(2026, 11, 1), TODAY)], TODAY)
    assert pl.offered(place, days) == [date(2026, 11, 1)]  # December has seen half of it
    seen = pl.picture(place, days, date(2026, 11, 1))
    assert (seen.month, seen.when, len(seen.days), seen.share) == (True, date(2026, 11, 1), 3, 1.0)
    assert seen.values[0, 0] == pytest.approx(0.35, abs=0.001)  # two looks: 0.3 and 0.4
    assert seen.values[0, 40] == pytest.approx(0.4, abs=0.001)  # three


def test_a_wide_square_is_the_average_of_the_ground_it_covers_wherever_the_tile_begins(archive):
    """Half of the satellite's tiles begin 20 m beside the 40 m squares: the archive's own 40 m averages lie aside there."""
    down = np.repeat(np.linspace(0.1, 0.7, 800)[:, None], 800, axis=1)
    archive("2026-11-02", down, north=NORTH + 2020)
    place = _district()
    seen = pl.picture(place, pl.days_of(place, [(date(2026, 11, 1), TODAY)], TODAY), date(2026, 11, 1))
    red, nir = np.full(4, 1000.0), (1000 * (1 + down[202:206, 0]) / (1 - down[202:206, 0])).round()
    assert seen.values[0, 0] == pytest.approx(float((nir.mean() - red.mean()) / (nir.mean() + red.mean())), abs=0.0005)


def test_a_place_on_the_seam_of_two_map_zones_is_whole(archive):
    """30 degrees east runs through the middle of Rwanda."""
    to_other = Transformer.from_crs(ZONE, OTHER, always_xy=True).transform
    x, y = to_other(WEST, NORTH)
    archive("2026-12-22", 0.6, west=WEST - 7500)  # ends in the middle of the place
    archive("2026-12-22", 0.6, tile="36MTC", zone=OTHER, west=round(x / 20) * 20 - 2000, north=round(y / 20) * 20 + 2000)
    place = _small()
    days = pl.days_of(place, [(date(2026, 12, 1), TODAY)], TODAY)
    assert len(days.scenes) == 2 and pl.offered(place, days) == [date(2026, 12, 22)]
    seen = pl.picture(place, days, date(2026, 12, 22))
    assert seen.share == 1.0 and seen.middle == pytest.approx(0.6, abs=0.001)


def test_only_what_is_missing_is_read_and_the_same_figure_comes_back(archive, monkeypatch):
    archive("2026-12-02", 0.6)
    place = _small()
    first = pl.picture(place, pl.days_of(place, [(date(2026, 11, 20), TODAY)], TODAY), date(2026, 12, 2))
    assert archive.asked == [(date(2026, 11, 20), TODAY)]
    archive("2026-10-23", 0.2)
    days = pl.days_of(place, [(date(2026, 10, 1), date(2026, 12, 25))], date(2026, 12, 25))
    # the last two days again, for a pass that came to the archive late, and the weeks before
    assert set(archive.asked[1:]) == {(date(2026, 12, 23), date(2026, 12, 25)), (date(2026, 10, 1), date(2026, 11, 19))}
    assert pl.offered(place, days) == [date(2026, 12, 2), date(2026, 10, 23)]
    monkeypatch.setattr(pl, "_all_looks", None)  # nothing is read again
    again = pl.picture(place, days, date(2026, 12, 2))
    assert np.array_equal(again.values, first.values, equal_nan=True)


def test_a_question_reads_the_weeks_it_is_about_and_the_rest_later(archive):
    for day, value in (("2026-12-22", 0.6), ("2026-06-10", 0.4), ("2025-12-30", 0.5)):
        archive(day, value)
    place = _small()
    now = pl.for_question(place, TODAY)
    assert archive.asked == [(date(2026, 11, 1), TODAY)]
    assert now.offered == (date(2026, 12, 22),) and not now.whole and "plants" in now.pictures and round(now.pictures["plants"].middle, 2) == 0.6
    ago = pl.for_question(place, TODAY, [date(2025, 12, 22)])
    assert set(archive.asked[1:]) == {(date(2026, 12, 23), TODAY), (date(2025, 11, 7), date(2026, 2, 5))}
    assert ago.offered == (date(2026, 12, 22), date(2025, 12, 30)) and not ago.whole  # June is not looked at yet, and not said to be
    pl.read_rest(place, TODAY)
    kept = pl.ready(place, TODAY, "plants", [date(2026, 12, 22)])
    assert kept.whole and kept.offered == (date(2026, 12, 22), date(2026, 6, 10), date(2025, 12, 30))
    assert "plants" in kept.pictures and kept.pictures["plants"].middle == now.pictures["plants"].middle


@pytest.mark.parametrize("place_of, newest", [(_small, date(2026, 9, 8)), (_district, date(2026, 9, 1))])
def test_the_search_for_the_newest_picture_stops_at_it(archive, place_of, newest):
    """After weeks of cloud a sector waited 25 to 47 s while thirteen months were looked at for a picture of September (2026-12-24)."""
    archive("2026-12-22", 0.6, cloud=np.ones((400, 400), dtype=bool))
    archive("2026-09-08", 0.5)
    archive("2026-06-10", 0.4)
    seen = pl.for_question(place_of(), TODAY)
    assert archive.asked == [(date(2026, 11, 1), TODAY), (date(2026, 10, 1), date(2026, 10, 31)), (date(2026, 9, 1), date(2026, 9, 30))]
    assert seen.offered == (newest,) and round(seen.pictures["plants"].middle, 2) == 0.5
    assert not seen.whole  # June is still to come, and is not said to be missing


def test_a_picture_of_a_day_asked_for_is_not_taken_for_the_newest(archive):
    """The weeks around the day asked for hold a picture, the last weeks none: between the two there is a newer one."""
    archive("2026-09-08", 0.5)
    archive("2026-05-12", 0.4)
    seen = pl.for_question(_small(), TODAY, [date(2026, 5, 10)])
    assert seen.offered == (date(2026, 9, 8), date(2026, 5, 12)) and round(seen.pictures["plants"].middle, 2) == 0.5


def test_a_place_without_one_clear_day_is_looked_at_whole_and_no_further(archive):
    archive("2026-12-22", 0.6, cloud=np.ones((400, 400), dtype=bool))
    seen = pl.for_question(_small(), TODAY)
    assert (seen.offered, dict(seen.pictures), seen.whole) == ((), {}, True) and min(since for since, _ in archive.asked) == pl.first_day(TODAY)


def test_the_nearest_day_is_only_named_when_every_day_around_the_one_asked_for_was_looked_at(archive):
    """The weeks around it held no clear day: the nearest one lies outside them, and only a look at all of them finds it."""
    cloud = np.ones((400, 400), dtype=bool)
    archive("2026-12-22", 0.6)
    archive("2026-06-10", 0.3, cloud=cloud)
    archive("2026-08-05", 0.4)
    there = pl.for_question(_small(), TODAY, [date(2026, 6, 12)])
    assert there.whole and there.offered == (date(2026, 12, 22), date(2026, 8, 5))


def test_a_district_is_asked_for_in_whole_months(archive):
    archive("2026-11-02", 0.3)
    archive("2025-11-20", 0.5)
    place = _district()
    there = pl.for_question(place, TODAY, [date(2025, 11, 1)])
    assert set(archive.asked) == {(date(2026, 11, 1), TODAY), (date(2025, 11, 1), date(2025, 12, 31))}  # nothing is kept of October 2025
    assert there.offered == (date(2026, 11, 1), date(2025, 11, 1))


def test_what_is_kept_is_shown_without_asking_a_satellite(archive, monkeypatch):
    archive("2026-12-22", 0.6)
    place, elsewhere = _small(), pl.place("Elsewhere", _outline(500, 500))
    pl.for_question(place, TODAY)
    monkeypatch.setattr(raster_process, "run", None)
    monkeypatch.setattr(satellite_season, "search", None)
    kept = pl.ready(place, TODAY, "plants", [date(2026, 12, 22)])
    assert kept.offered == (date(2026, 12, 22),) and "plants" in kept.pictures
    # what was kept has gone: the map still knows the day it was drawn on, and offers no other until they are read again
    gone = pl.ready(elsewhere, TODAY, "plants", [date(2026, 12, 22)])
    assert (gone.offered, dict(gone.pictures), gone.whole) == ((date(2026, 12, 22),), {}, False)


@pytest.mark.parametrize("read, wanted, gaps", [
    ((), [(1, 9)], [(1, 9)]), (((3, 5),), [(1, 9)], [(6, 9), (1, 2)]), (((1, 9),), [(3, 5)], []),
    (((1, 2), (6, 7)), [(2, 8)], [(8, 8), (3, 5)]), (((4, 9),), [(1, 2), (3, 5)], [(1, 3)])])
def test_only_the_days_that_were_not_looked_at_are_missing(read, wanted, gaps):
    def days(pairs):
        return [(date(2026, 5, a), date(2026, 5, b)) for a, b in pairs]

    assert pl.missing(days(read), days(wanted)) == days(gaps)


def test_a_pass_that_could_not_be_read_is_tried_again_and_never_taken_for_cloud(archive, tmp_path):
    archive("2026-12-22", 0.6)
    blue, aside = tmp_path / "35MQT-2026-12-22" / "B02.tif", tmp_path / "aside.tif"
    blue.rename(aside)
    place = _small()
    days = pl.days_of(place, [(date(2026, 12, 1), TODAY)], TODAY)
    assert days.unread == (date(2026, 12, 22),) and pl.offered(place, days) == []
    aside.rename(blue)
    days = pl.days_of(place, [(date(2026, 12, 1), TODAY)], TODAY)
    assert days.unread == () and pl.offered(place, days) == [date(2026, 12, 22)]


def test_a_picture_is_read_again_when_more_of_its_day_was_seen(archive):
    """The second scene of a day can reach the archive a day after the first: the month's picture stayed the part it was."""
    hidden = np.zeros((400, 400), dtype=bool)
    hidden[:, 180:] = True
    archive("2026-12-23", 0.6, cloud=hidden)
    place, month = _district(), date(2026, 12, 1)
    before = pl.picture(place, pl.days_of(place, [(month, TODAY)], TODAY), month)
    archive("2026-12-23", 0.3, tile="35MRT")
    after = pl.picture(place, pl.days_of(place, [(month, TODAY)], TODAY), month)
    assert before.days == after.days == (date(2026, 12, 23),)
    assert 0.7 < before.share < 0.85 and after.share == 1.0 and round(float(np.nanmin(after.values)), 2) == 0.3


def test_what_is_kept_is_told_when_the_archive_cannot_be_searched_for_the_last_days(archive, monkeypatch):
    archive("2026-12-20", 0.6)
    place = _small()
    pl.for_question(place, TODAY)

    def down(*_):
        raise sv.NoPicture("The satellite archive could not be searched just now.")

    monkeypatch.setattr(satellite_season, "search", down)
    monkeypatch.setattr(sentinel_passes, "_near_items", down)
    later = pl.for_question(place, date(2026, 12, 26))
    assert later.offered == (date(2026, 12, 20),) and "plants" in later.pictures
    with pytest.raises(sv.NoPicture):  # weeks without a look are not passed over
        pl.for_question(place, date(2027, 1, 20))
    with pytest.raises(sv.NoPicture):
        pl.for_question(place, TODAY, [date(2026, 6, 1)])


def test_a_long_look_back_goes_on_from_where_it_was_stopped(archive, monkeypatch):
    archive("2026-12-22", 0.6)
    place, search = _small(), satellite_season.search

    def stops_in_august(bbox, since, until):
        if since == date(2026, 8, 1):
            raise sv.NoPicture("not now")
        return search(bbox, since, until)

    monkeypatch.setattr(satellite_season, "search", stops_in_august)
    monkeypatch.setattr(sentinel_passes, "_near_items", lambda *asked: stops_in_august(*asked) and [])
    with pytest.raises(sv.NoPicture):
        pl.for_question(place, TODAY, [date(2026, 3, 1)])
    archive.asked.clear()
    monkeypatch.setattr(satellite_season, "search", search)
    monkeypatch.setattr(sentinel_passes, "_near_items", lambda *asked: [])
    assert pl.for_question(place, TODAY, [date(2026, 3, 1)]).whole
    assert not any(date(2026, 9, 1) <= since <= date(2026, 11, 30) for since, _ in archive.asked)  # those months were kept


def test_days_only_one_archive_answered_for_are_used_and_asked_again(archive, monkeypatch):
    """Each archive lacks a pass now and then that the other has: 13 May 2026 the near one, a tile of 4 December the far one."""
    archive("2026-11-20", 0.6)
    place, wanted = _small(), [(date(2026, 11, 1), date(2026, 11, 30))]

    def down(*_):
        raise sv.NoPicture("not now")

    monkeypatch.setattr(sentinel_passes, "_near_items", down)
    assert pl.offered(place, pl.days_of(place, wanted, TODAY)) == [date(2026, 11, 20)]
    monkeypatch.setattr(sentinel_passes, "_near_items", lambda *asked: [])
    archive("2026-11-25", 0.7)
    assert pl.offered(place, pl.days_of(place, wanted, TODAY)) == [date(2026, 11, 25), date(2026, 11, 20)]
    monkeypatch.setattr(satellite_season, "search", down)  # both answered: these days are not asked for again
    assert len(pl.offered(place, pl.days_of(place, wanted, TODAY))) == 2


def test_what_was_looked_at_is_written_oldest_first(archive):
    """Read as it is kept, newest first, two months that were there were read again."""
    place = _small()
    pl.days_of(place, [(date(2026, 5, 10), date(2026, 10, 8)), (date(2026, 11, 1), date(2026, 11, 30))], TODAY)
    kept = pl.kept_days(place).read
    assert list(kept) == sorted(kept) and pl.missing(kept, [(date(2026, 8, 10), date(2026, 11, 20))]) == [(date(2026, 10, 9), date(2026, 10, 31))]


@pytest.mark.parametrize("place_of", [_small, _district])
def test_a_place_reads_the_same_from_the_kept_clear_days_as_from_the_files(archive, tmp_path, monkeypatch, place_of):
    cloud, haze = np.zeros((400, 400), dtype=bool), np.zeros((800, 800), dtype=bool)
    cloud[100:102, 100:140], haze[330:380, 200:300] = True, True
    archive("2026-11-20", 0.5, cloud=cloud)
    archive("2026-12-05", 0.6, haze=haze)
    archive("2026-12-22", 0.7)
    place, wanted = place_of(), [(date(2026, 11, 1), TODAY)]
    read = pl.days_of(place, wanted, TODAY)
    monkeypatch.setattr(kept_files, "ROOT", tmp_path / "another")
    night = clear_days.add(date(2026, 11, 1), TODAY, 60)
    archive.asked.clear()
    kept = pl.days_of(place, wanted, TODAY)
    assert night["made"] == 3 and archive.asked == [(date(2026, 12, 21), TODAY)]  # the archives are asked for the last days only
    assert [one.day for one in kept.scenes] == [one.day for one in read.scenes] and np.array_equal(kept.seen, read.seen)
    assert 0 < read.shares(place)[date(2026, 11, 20)] < 1
    # a kept file that is damaged: that pass is read from its own files, and is made again the next night
    monkeypatch.setattr(pl, "DAYS_KIND", "read-again")
    broken = clear_days.kept(clear_days.known().passes[0])
    Path(broken).write_bytes(b"no picture")
    assert np.array_equal(pl.days_of(place, wanted, TODAY).seen, read.seen) and not Path(broken).exists()


def test_two_pictures_are_compared_over_the_ground_both_saw(archive):
    """Clouds sit on the hills: a month without its green hills is no change of the plants."""
    hills = np.zeros((400, 400), dtype=bool)
    hills[:, 100:140] = True  # the western two fifths
    green = np.full((800, 800), 0.3)
    green[:, 200:280] = 0.8
    archive("2026-10-23", green)
    archive("2026-12-22", green, cloud=hills)
    place = _district()
    days = pl.days_of(place, [(date(2026, 10, 1), TODAY)], TODAY)
    before, now = (pl.picture(place, days, month) for month in (date(2026, 10, 1), date(2026, 12, 1)))
    moved = pl.change(place, before, now)
    assert moved is not None and moved.share == pytest.approx(0.6, abs=0.01) and moved.now == pytest.approx(moved.before, abs=1e-4)
    apart = pl.Picture(now.days, False, np.where(np.isfinite(now.values), np.nan, 0.5).astype(np.float32), 0.4)
    assert pl.change(place, apart, now) is None


def test_a_day_the_clouds_ruled_out_is_not_read_further(archive, tmp_path):
    """Where a picture is one day, a day whose only scene did not see the place whole can be none: its larger file stays unread."""
    clouds = np.zeros((400, 400), dtype=bool)
    clouds[:, 100:120] = True
    archive("2026-12-17", 0.5, cloud=clouds)
    archive("2026-12-22", 0.6)
    (tmp_path / "35MQT-2026-12-17" / "B02.tif").unlink()
    days = pl.days_of(_small(), [(date(2026, 12, 1), TODAY)], TODAY)
    assert days.unread == () and [scene.day.day for scene in days.scenes] == [22]
    archive("2026-12-17", 0.5, tile="36MRT", zone=OTHER, west=WEST - 2000 - 667_000)  # with a second scene the two may see it together
    kept_files.ROOT.rename(tmp_path / "before")
    assert pl.days_of(_small(), [(date(2026, 12, 1), TODAY)], TODAY).unread == (date(2026, 12, 17),)


def test_the_pictures_of_a_comparison_are_read_with_the_newest(archive, monkeypatch):
    for day, value in (("2026-11-23", 0.4), ("2026-12-22", 0.6)):
        archive(day, value)
    place = _small()
    seen = pl.for_question(place, TODAY, [date(2026, 11, 22)])
    assert "plants" in seen.pictures and seen.pictures["plants"].middle == pytest.approx(0.6, abs=1e-3)
    monkeypatch.setattr(raster_process, "run", None)  # what follows reads nothing
    assert pl.picture(place, seen.days, date(2026, 11, 23)).middle == pytest.approx(0.4, abs=1e-3)


def test_a_picture_to_compare_with_that_cannot_be_read_does_not_take_the_newest_away(archive, tmp_path):
    for day, value in (("2026-11-23", 0.4), ("2026-12-22", 0.6)):
        archive(day, value)
    (tmp_path / "35MQT-2026-11-23" / "B04.tif").unlink()
    seen = pl.for_question(_small(), TODAY, [date(2026, 11, 22)])
    assert "plants" in seen.pictures and seen.offered == (date(2026, 12, 22), date(2026, 11, 23))


def test_the_reader_is_a_function_a_worker_can_be_sent():
    import pickle

    assert pickle.loads(pickle.dumps(pl._all_looks)) is pl._all_looks and Path(pl.__file__).exists()


# --- The water in the leaves, and the soil --------------------------------------------------------------------------------


def test_leaf_water_is_read_of_the_same_days_through_the_same_clouds_on_the_same_land(archive, cover, monkeypatch):
    """One map would else count ground another leaves out, and the three would not be of one place."""
    cover(LAKE)
    cloud = np.zeros((400, 400), dtype=bool)
    cloud[100:110, 140:150] = True  # the north-east corner of the place: 200 m by 200 m
    water = np.full((400, 400), 0.28)
    water[:, :120] = -0.5  # the lake
    water[100:110, 140:150] = 0.9  # what a cloud reads
    archive("2026-12-22", 0.6, cloud=cloud, water=water)
    place = _small()
    seen = pl.for_question(place, TODAY)
    both = pl.with_measure(seen, pl.LEAF_WATER, TODAY)
    plants, leaves = both.pictures["plants"], both.pictures["leaf_water"]
    assert np.array_equal(np.isfinite(plants.values), np.isfinite(leaves.values)) and plants.share == leaves.share < 1
    assert leaves.days == plants.days and leaves.middle == pytest.approx(0.28, abs=0.001) and np.nanmin(leaves.values) > 0.27
    # kept, and found again without a satellite; the plants' picture is the same one it was
    monkeypatch.setattr(pl, "_all_looks", None)
    again = pl.with_measure(seen, pl.LEAF_WATER, TODAY).pictures
    assert np.array_equal(again["leaf_water"].values, leaves.values, equal_nan=True) and again["plants"] is seen.pictures["plants"]
    shown = pl.ready(place, TODAY, "plants", [date(2026, 12, 22)])
    assert set(shown.pictures) == {"plants", "leaf_water"} and shown.pictures["leaf_water"].middle == leaves.middle


def test_a_districts_leaf_water_is_the_middle_of_the_months_clear_looks_too(archive):
    for day, water in (("2026-12-02", 0.1), ("2026-12-12", 0.2), ("2026-12-22", 0.4)):
        archive(day, 0.6, water=water)
    seen = pl.for_question(_district(), TODAY, (), pl.LEAF_WATER)  # asked for by itself: its plants need not be read
    assert set(seen.pictures) == {"leaf_water"} and seen.pictures["leaf_water"].month
    assert seen.pictures["leaf_water"].middle == pytest.approx(0.2, abs=0.001) and len(seen.pictures["leaf_water"].days) == 3


@pytest.fixture
def fao(monkeypatch):
    """FAO's soil moisture around the place, 90% over the western 400 m, where the lake is, and 60% elsewhere."""
    asked: list = []

    def soil_of(bbox, today, period=None):
        asked.append((today, period))
        west, south, east, north = bbox
        step = 0.0009765625
        left, top = west - 5 * step, north + 5 * step
        percent = np.full((40, 40), 60.04, dtype=np.float32)
        lon, _ = Transformer.from_crs(ZONE, "EPSG:4326", always_xy=True).transform(WEST + 400, NORTH - 500)
        percent[:, :int((lon - left) / step)] = 90.0
        return sv.Soil(period or "2026-12-D2", percent, left, top, step, period is None, None, None, None)

    monkeypatch.setattr(sv, "soil_of", soil_of)
    return asked


def test_the_soil_of_a_place_is_that_of_its_land_and_not_of_its_lake(fao, cover):
    """Read with the lake, a sector on its shore was 91% wet, and 88% without (2026-12-24)."""
    cover(LAKE)
    place = _small()
    now = pl.soil(place, TODAY)
    assert (now.days, now.month, now.first_estimate, now.share) == ((date(2026, 12, 11),), False, True, 1.0)
    assert np.array_equal(np.isfinite(now.values), place.land)  # each square of the land, and nothing of the lake
    wet = np.nanmean(now.values > 80)
    assert now.middle == pytest.approx(60.0, abs=0.051) and wet < 0.17  # FAO's squares of 100 m reach over the shore by one at most


def test_the_soil_is_asked_for_again_each_day_and_what_is_kept_is_told_when_fao_cannot_be_reached(fao, monkeypatch):
    place = _small()
    first = pl.soil(place, TODAY)
    assert np.array_equal(pl.soil(place, TODAY).values, first.values, equal_nan=True) and len(fao) == 1
    pl.soil(place, date(2026, 12, 25))  # FAO puts its first estimate right, and publishes new ones
    assert len(fao) == 2
    ago = pl.soil(place, TODAY, date(2026, 10, 15))
    assert ago.when == date(2026, 10, 11) and not ago.first_estimate and fao[-1][1] == "2026-10-D2"
    pl.soil(place, date(2026, 12, 25), date(2026, 10, 15))  # final: it does not change any more
    assert len(fao) == 3

    def gone(*_):
        raise sv.NoPicture("FAO's soil moisture could not be read just now.")

    monkeypatch.setattr(sv, "soil_of", gone)
    assert pl.soil(place, date(2026, 12, 27)).when == date(2026, 12, 11)
    with pytest.raises(sv.NoPicture):  # but not for ever
        pl.soil(place, date(2026, 12, 25) + pl.timedelta(days=pl.RECENT_DAYS + 1))
    with pytest.raises(sv.NoPicture):
        pl.soil(pl.place("Elsewhere", _outline(500, 500)), TODAY)


@pytest.mark.parametrize("fault", [RuntimeError("no such column"), ConnectionError("the archive does not answer")])
def test_a_fault_of_ours_in_one_map_keeps_no_other_waiting_and_is_not_begun_again_at_every_look(archive, fao, monkeypatch, fault):
    """Only a picture that could not be had was caught: any other fault in the first map ended the reading of all (2027-01-02)."""
    def broken(place):
        raise fault

    archive("2026-11-22", 0.4, water=0.2)
    archive("2026-12-22", 0.6, water=0.25)
    place = _small()
    monkeypatch.setattr(pl, "slope", broken)
    seen = pl.for_question(place, TODAY)
    pl._read_ground(place, TODAY)
    pl._read_others(seen, TODAY)
    there = pl.ready(place, TODAY, "plants", [date(2026, 12, 22)])
    assert set(there.pictures) == {"plants", "growth", "leaf_water", "soil_moisture"} and pl.why_not(seen, "slope") == pl.NOT_MADE
    at_night, unread = pl.newest(place, TODAY, ["slope", "plants", "soil_moisture"])
    assert unread == ["slope"] and {"plants", "soil_moisture"} <= set(at_night.pictures)
    with pytest.raises(sv.NoPicture, match="could not be made"):
        pl.newest(place, TODAY, ["slope"])


def test_one_measure_that_cannot_be_read_ahead_keeps_no_other_waiting(archive, fao, monkeypatch):
    archive("2026-12-22", 0.6)  # without the two bands of leaf water
    place = _small()
    seen = pl.for_question(place, TODAY)
    pl._read_others(seen, TODAY)
    assert pl.why_not(seen, "growth") == pl.NO_GROWTH and pl.why_not(seen, "soil_moisture") is None
    assert pl.why_not(seen, "leaf_water") == "The satellite's pictures could not be read just now."
    there = pl.ready(place, TODAY, "plants", [date(2026, 12, 22)])
    assert set(there.pictures) == {"plants", "soil_moisture", "slope"} and not there.whole  # the soil came all the same
    pl.read_rest(place, TODAY)
    assert pl.ready(place, TODAY, "plants", [date(2026, 12, 22)]).whole
    # of a layer of the soil, the ten days it was drawn of stay its newest
    monkeypatch.setattr(pl, "_newest_kept", lambda _: ("2027-01-D1", TODAY))
    assert pl.ready(place, TODAY, "soil_moisture", [date(2026, 12, 11)]).pictures["soil_moisture"].when == date(2026, 12, 11)


def test_the_maps_that_take_a_second_are_read_before_those_that_take_ten(archive, fao, monkeypatch):
    """Sage's panel shows a parcel's five figures as they come: its slope and its soil stood at the end of the line (2027-01-02)."""
    for day, ndvi in (("2026-11-22", 0.4), ("2026-12-22", 0.6)):
        archive(day, ndvi, water=0.28)
    read, with_measure = [], pl.with_measure
    monkeypatch.setattr(pl, "with_measure", lambda seen, measure, today: read.append(measure) or with_measure(seen, measure, today))
    place = _small()
    pl._read_others(pl.for_question(place, TODAY), TODAY)
    assert [one for one in read if one != "plants"] == ["slope", "soil_moisture", "leaf_water", "growth"]
    assert sorted(pl._ONE_AFTER_ANOTHER) == sorted(pl.MEASURES)


def test_slope_and_soil_are_there_without_the_archive_of_the_plants(fao, monkeypatch):
    """With that archive away a parcel had none of its five maps (2027-01-02)."""
    monkeypatch.setattr(pl, "days_of", lambda *_: pytest.fail("nobody has to ask for a clear day"))
    place = _small()
    assert not pl.without_plants(place, TODAY).pictures
    pl._read_ground(place, TODAY)
    there = pl.without_plants(place, TODAY)
    assert set(there.pictures) == {"slope", "soil_moisture"} and there.offered == ()
    fao_away = sv.NoPicture("FAO's archive is away.")
    monkeypatch.setattr(pl, "soil", lambda *_: (_ for _ in ()).throw(fao_away))
    other = pl.place("Elsewhere", _outline(500, 500))
    pl._read_ground(other, TODAY)  # one that is away keeps the other from nobody
    assert set(pl.without_plants(other, TODAY).pictures) == {"slope"}


def test_a_reading_that_finds_nothing_to_show_says_why_and_is_not_begun_again_at_once(archive, fao, monkeypatch):
    """The open list asks every few seconds: with no clear day in thirteen months each time began the whole search again (2026-12-24)."""
    place = _small()
    seen = pl.for_question(place, TODAY, (), "soil_moisture")  # the soil's layer, and not one picture of its plants
    of_the_soil = pl.ready(place, TODAY, "soil_moisture", list(seen.pictures["soil_moisture"].days))
    pl._read_others(of_the_soil, TODAY)
    assert "two clear days" in (pl.why_not(of_the_soil, "growth") or "") and pl.why_not(of_the_soil, "soil_moisture") is None
    pl._why_not.clear()
    with monkeypatch.context() as silent:
        silent.setattr(pl, "with_measure", lambda seen, measure, today: seen)  # whatever a measure does instead of saying so
        pl._read_others(of_the_soil, TODAY)
    assert [pl.why_not(of_the_soil, one) for one in ("plants", "growth", "leaf_water")] == [pl.NOT_SEEN] * 3
    pl._why_not.clear()
    archive("2026-12-24", 0.6, water=0.28)
    pl._read_others(of_the_soil, date(2026, 12, 25))
    assert "two clear days" in (pl.why_not(of_the_soil, "growth") or "")  # one picture shows no growth; the others are there
    assert all(pl.why_not(of_the_soil, one) is None for one in ("plants", "leaf_water", "slope"))
    assert set(pl.ready(place, date(2026, 12, 25), "plants", [TODAY]).pictures) == {"plants", "leaf_water", "soil_moisture", "slope"}


def test_a_month_that_lacks_a_day_is_found_by_the_layer_drawn_from_it(archive, tmp_path):
    """It was kept nowhere, so its own layer never found it: the list of a district said "making" for ever (2026-12-24)."""
    for day, ndvi in (("2026-12-02", 0.4), ("2026-12-12", 0.5), ("2026-12-22", 0.6)):
        archive(day, ndvi)
    place = _district()
    days = pl.days_of(place, [(date(2026, 12, 1), TODAY)], TODAY)
    for name in ("B04", "B08"):
        (tmp_path / "35MQT-2026-12-12" / f"{name}.tif").write_bytes(b"")
    drawn = pl.picture(place, days, date(2026, 12, 1))
    assert drawn.days == (date(2026, 12, 2), date(2026, 12, 22))
    again = pl._picture(place, days, date(2026, 12, 1), "plants", None, drawn.days)
    assert again is not None and again.middle == drawn.middle
    assert pl._picture(place, days, date(2026, 12, 1), "plants", None) is None  # the whole month is still read again when somebody asks


def test_a_layer_whose_kept_reading_is_gone_has_it_read_again(archive, fao, monkeypatch):
    archive("2026-11-09", 0.4, water=0.1)
    archive("2026-11-29", 0.5, water=0.2)
    archive("2026-12-22", 0.6, water=0.3)
    place = _small()
    layer = pl.ready(place, TODAY, "plants", [date(2026, 11, 29)])  # nothing is kept of it, and the satellites have passed since
    assert not layer.pictures
    pl._read_others(layer, TODAY)
    again = pl.ready(place, TODAY, "plants", [date(2026, 11, 29)])
    assert set(again.pictures) == set(pl.MEASURES)
    assert again.pictures["growth"].before == (date(2026, 11, 9),)
    assert (again.pictures["plants"].when, again.pictures["leaf_water"].when) == (date(2026, 11, 29),) * 2  # of the layer's own day


def test_what_could_not_be_read_is_named_beside_what_could(archive, fao):
    """A night in which the archive was away moved the soil on and said nothing of the plants (2026-12-24)."""
    seen, unread = pl.newest(_small(), TODAY, ["soil_moisture"])
    assert (set(seen.pictures), unread) == ({"soil_moisture"}, [])
    archive("2026-12-22", 0.6)  # without the two bands of leaf water
    seen, unread = pl.newest(_small(), TODAY, ["plants", "leaf_water", "soil_moisture"])
    assert (set(seen.pictures), unread) == ({"plants", "soil_moisture"}, ["leaf_water"])
    with pytest.raises(sv.NoPicture):
        pl.newest(_small(), TODAY, ["leaf_water"])


@pytest.mark.parametrize("key, figure, level, when", [("plants", "0.60", "Thick plants", "22 Dec"), ("leaf_water", "0.28", "Some water", "22 Dec"),
                                                      ("soil_moisture", "60%", "Moist soil", "11-20 Dec"), ("growth", "+0.20", "Greener", "29 Nov to 22 Dec"),
                                                      ("slope", "10%", "Sloping land", "")])
def test_each_of_a_places_maps_leads_with_the_place_and_its_level(archive, fao, key, figure, level, when):
    archive("2026-11-29", 0.4, water=0.1)
    archive("2026-12-22", 0.6, water=0.28)
    seen, unread = pl.newest(pl.place("Nursery", _outline(900, 1000)), TODAY, pl.MEASURES)
    assert not unread
    land = land_maps.of_place(seen, TODAY)
    plan = land_maps.BY_KEY[key].plan(land, "Nursery")
    drawn = plan.draw()
    legend = plan.legend(drawn["geojson"]["features"])
    assert (legend["land"], legend["value"], legend["word"], legend["scene"]) == ("Nursery", figure, level, key)
    assert legend["name"].startswith(land_maps.BY_KEY[key].name) and legend.get("when", "").startswith(when)
    figures = [f["properties"]["reading"] for f in drawn["geojson"]["features"] if "reading" in f["properties"]]
    assert max(set(figures), key=figures.count) == figure  # its typical hexagon says what the key says
    told = land_maps.BY_KEY[key].told(land)
    assert told is not None and figure.strip("+%") in told.facts[0] and (key in ("growth", "slope") or level.split()[0].lower() in told.facts[0])
    assert [(row["key"], row["ready"]) for row in land_maps.listed(land)] == [(one, True) for one in pl.MEASURES]
    assert plan.more == {"place_days": [day.isoformat() for day in seen.pictures[key].days],
                         **({"place_before": ["2026-11-29"]} if key == "growth" else {})}


def test_growth_is_measured_from_the_nearest_picture_two_weeks_to_two_months_before(archive):
    for day, ndvi in (("2026-10-20", 0.2), ("2026-11-05", 0.3), ("2026-12-05", 0.45), ("2026-12-12", 0.55), ("2026-12-22", 0.6)):
        archive(day, ndvi)  # 20 October is 63 days before, 12 December only ten
    place = _small()
    seen = pl.for_question(place, TODAY, (), "growth")
    grown = seen.pictures["growth"]
    assert (grown.when, grown.before, grown.share) == (date(2026, 12, 22), (date(2026, 12, 5),), 1.0)
    assert grown.middle == pytest.approx(0.15, abs=0.002)
    days = seen.days
    assert pl.growth(place, days, pl.picture(place, days, date(2026, 12, 12)), TODAY)[1].before == (date(2026, 11, 5),)
    # its layer stays on the two days it was drawn of, though a nearer one came to be known
    layer = pl.ready(place, TODAY, "growth", [date(2026, 12, 22)], [date(2026, 11, 5)])
    assert layer.pictures["growth"].before == (date(2026, 11, 5),) and layer.pictures["growth"].middle == pytest.approx(0.3, abs=0.002)
    assert pl.ready(place, TODAY, "plants", [date(2026, 12, 22)]).pictures["growth"].before == (date(2026, 12, 5),)


def test_growth_counts_only_the_ground_both_pictures_saw(archive):
    hidden = np.zeros((400, 400), dtype=bool)
    hidden[:, :104] = True  # clouds over the western 80 m, where the later picture is greenest
    archive("2026-12-01", 0.4, cloud=hidden)
    archive("2026-12-22", np.tile(np.clip(0.9 - 0.4 * (np.arange(800) - 200) / 100, 0.5, 0.9), (800, 1)))
    place = _small()
    grown = pl.for_question(place, TODAY, (), "growth").pictures["growth"]
    assert 0.9 <= grown.share < 1 and np.isnan(grown.values[:, :6]).all()
    # the middle of its 100 columns but the first eight or so; the difference of the two pictures' own figures would be 0.302
    assert grown.middle == pytest.approx(0.286, abs=0.002)


def test_without_an_earlier_picture_growth_is_not_made_up_and_the_night_has_not_failed(archive):
    archive("2026-12-12", 0.5)
    archive("2026-12-22", 0.6)
    with pytest.raises(pl.NothingToShow, match="two weeks to two months apart"):
        pl.for_question(_small(), TODAY, (), "growth")
    seen, unread = pl.newest(_small(), TODAY, ["growth", "slope"])
    assert unread == [] and {"plants", "slope"} == set(seen.pictures)


def test_the_growth_of_a_district_is_from_the_month_before(archive):
    for day, ndvi in (("2026-10-10", 0.3), ("2026-11-15", 0.4), ("2026-12-02", 0.5), ("2026-12-22", 0.7)):
        archive(day, ndvi)
    grown = pl.for_question(_district(), TODAY, (), "growth").pictures["growth"]
    assert (grown.before, grown.days, grown.month) == ((date(2026, 11, 15),), (date(2026, 12, 2), date(2026, 12, 22)), True)
    assert grown.middle == pytest.approx(0.2, abs=0.002)  # of the middle of December's two looks


def test_without_a_clear_day_in_the_month_before_the_growth_of_a_district_is_from_the_one_before_that(archive):
    for day, ndvi in (("2026-10-10", 0.3), ("2026-12-02", 0.5), ("2026-12-22", 0.7)):
        archive(day, ndvi)
    grown = pl.for_question(_district(), TODAY, (), "growth").pictures["growth"]
    assert grown.before == (date(2026, 10, 10),) and grown.middle == pytest.approx(0.3, abs=0.002)


def test_the_slope_is_kept_for_a_year_and_lies_apart_from_what_goes_sooner(hills, cover, tmp_path):
    """Hills do not move. It was kept among the pictures of days and cleared with them after 45 days, then read again (2027-01-02)."""
    pl.slope(_small())
    [kept] = (kept_files.ROOT / pl.SLOPE_KIND).glob("*.npz")
    a_while_ago = time.time() - 300 * 86400
    os.utime(kept, (a_while_ago, a_while_ago))
    kept_files._swept.clear()
    kept_files.keep(pl.PICTURE_KIND, "another", {}, pl.sv.KEEP_DAYS, values=np.zeros(1))
    pl.slope(pl.place("Elsewhere", shapely.affinity.translate(_small().outline, 0.01)))
    assert kept.exists() and len({pl.DAYS_KIND, pl.PICTURE_KIND, pl.WATER_KIND, pl.SLOPE_KIND}) == 4


def test_the_slope_of_a_place_is_read_once_at_the_middle_of_each_of_its_squares(hills, cover):
    cover(LAKE)
    place = _small()
    now = pl.slope(place)
    assert np.array_equal(np.isfinite(now.values), place.land) and not now.days  # of the land, never of the lake, and of no day
    west, east = now.values[:, 45:56], now.values[:, 65:]
    assert np.nanmax(west) == pytest.approx(10.0) and np.nanmin(east) == pytest.approx(30.0)  # each square reads the height square it lies in
    assert pl.slope(place).middle == now.middle and len(hills) == 1


def test_a_places_heights_that_cannot_be_read_are_said(monkeypatch):
    monkeypatch.setattr(land_slope, "read", lambda bbox: None)
    with pytest.raises(sv.NoPicture, match="heights"):
        pl.slope(_small())


# --- A registered parcel: counted as a field of a drone map is -------------------------------------------------------------------------


def _parcel(across_m: float, down_m: float, *, east: float = 0.0, south: float = 0.0) -> pl.Place:
    """A parcel whose corner lies so many metres east and south of a square's corner."""
    return pl.place("Parcel 1/01/01/01/12", _outline(across_m, down_m, WEST + east, NORTH - south), parcel=True)


def _wet_soil(bbox) -> sv.Soil:
    return sv.Soil("2026-12-D2", np.full((9, 9), 70.0, dtype=np.float32), bbox[0] - 0.004, bbox[3] + 0.004, 0.001, True, None, None, None)


def _patchwork(side: int, seed: int) -> np.ndarray:
    """Another value on every square: a figure made of the wrong ones cannot come out right."""
    return np.random.default_rng(seed).uniform(0.1, 0.8, size=(8000 // side, 8000 // side)).round(3)


def _by_ground(values: np.ndarray, side: int, across_m: float, down_m: float, east: float, south: float) -> tuple[float, float]:
    """(the average by the ground a box has in each square, the share of other land in it), one square after the other."""
    total = ground = squared = 0.0
    for row in range(values.shape[0]):
        for col in range(values.shape[1]):
            wide = min((col + 1) * side, 2000 + east + across_m) - max(col * side, 2000 + east)
            tall = min((row + 1) * side, 2000 + south + down_m) - max(row * side, 2000 + south)
            if wide > 0 and tall > 0:
                part = wide * tall / side**2
                total, ground, squared = total + part * values[row, col], ground + part, squared + part * part
    return total / ground, 1 - squared / ground


def test_a_parcel_with_four_squares_of_its_own_is_read_by_those_and_drawn_to_its_edge(archive):
    roofs_next_door = np.full((800, 800), 0.1)
    roofs_next_door[201:205, 201:205] = 0.6  # the 16 squares wholly inside the parcel
    archive("2026-12-22", roofs_next_door)
    parcel = _parcel(46, 46, east=5, south=5)
    seen = pl.for_question(parcel, TODAY)
    now = seen.pictures["plants"]
    assert parcel.counts["plants"].neighbours is None and now.middle == pytest.approx(0.6, abs=0.001) and now.share == 1.0
    assert np.isfinite(now.values).sum() == parcel.land.sum() == 36  # the twenty on its edge are there for the drawing
    assert now.part_where(lambda v: v > 0.5) == 1.0  # and are not counted in what is said of its land either


@pytest.mark.parametrize("box", [(20, 20, 5, 5), (34, 12, 3, 6), (18, 41, 7.5, 2), (24, 26, 12, 9)])
def test_a_smaller_parcel_is_mixed_with_its_neighbours_by_the_ground_it_has_in_each_square(archive, box):
    across, down, east, south = box
    before, after = _patchwork(10, 1), _patchwork(10, 2)
    archive("2026-11-20", before)
    archive("2026-12-22", after)
    parcel = _parcel(across, down, east=east, south=south)
    seen = pl.for_question(parcel, TODAY)
    (was, others), (now, _) = (_by_ground(values, 10, across, down, east, south) for values in (before, after))
    assert parcel.counts["plants"].neighbours == pytest.approx(others, abs=0.002) and others <= sv.MIXED_MOST_NEIGHBOURS
    assert seen.pictures["plants"].middle == pytest.approx(now, abs=0.002)
    grown = pl.with_measure(seen, "growth", TODAY).pictures["growth"]
    assert grown.middle == pytest.approx(now - was, abs=0.01) and grown.share == 1.0  # of the two figures as they are written
    # one body: Fields say the same of the same outline
    to_grid = Transformer.from_crs("EPSG:4326", ZONE, always_xy=True).transform
    of_a_field = sv.field_through(shapely.geometry.mapping(parcel.outline), parcel.grid, seen.pictures["plants"].values[None], to_grid)
    assert seen.pictures["plants"].middle == pytest.approx(float(of_a_field[0]), abs=1e-4)


def _by_hand(values: np.ndarray, grid: sv.Grid, ground) -> float:
    """The average of a map over some ground, by the ground that lies in each square: one square after the other."""
    a, _, c, _, e, f = grid.transform
    total = held = 0.0
    for row in range(grid.shape[0]):
        for col in range(grid.shape[1]):
            part = shapely.box(c + col * a, f + (row + 1) * e, c + (col + 1) * a, f + row * e).intersection(ground).area
            total, held = total + part * values[row, col], held + part
    return total / held


@pytest.mark.parametrize("box", [(46, 46, 205, 5), (20, 20, 5, 5), (24, 26, 12, 9), (90, 150, 2, 8), (260, 40, 3, 7)])
def test_a_parcels_slope_soil_and_growth_are_the_figures_its_farms_card_gives(archive, monkeypatch, box):
    """Of 28 parcels at Murambi the soil was another figure on the parcel's own map than on its farm's card for 23, the slope for 13, by up
    to 3 points, and the growth for 7 (2027-01-02)."""
    archive("2026-11-20", _patchwork(10, 1))
    archive("2026-12-22", _patchwork(10, 2))
    parcel = _parcel(box[0], box[1], east=box[2], south=box[3])
    outline, (west, _, _, north) = shapely.geometry.mapping(parcel.outline), parcel.outline.bounds
    some, step = np.random.default_rng(5), 1 / 3600
    steep = land_slope.Slope(sv.Grid("EPSG:4326", (step, 0.0, west - 3.3 * step, 0.0, -step, north + 2.6 * step), (16, 16)), some.uniform(2, 40, (16, 16)))
    soil = replace(_wet_soil(parcel.outline.bounds), west=west - 0.0023, north=north + 0.0017, percent=some.uniform(40, 95, (9, 9)).astype(np.float32))
    monkeypatch.setattr(land_slope, "read", lambda bbox: steep)
    monkeypatch.setattr(sv, "soil_of", lambda bbox, today, period=None: soil)

    hills = pl.slope(parcel)
    assert hills.middle == pytest.approx(_by_hand(steep.percent, steep.grid, parcel.outline), abs=1e-3)
    assert hills.middle == pytest.approx(land_slope.of_outline(steep, outline), abs=1e-9) and pl.slope(parcel).middle == hills.middle
    wet = pl.soil(parcel, TODAY)
    on_the_card = sv.field_seen(sv.View(parcel.outline.bounds, TODAY, None, None, soil, None), outline)
    assert on_the_card is not None and on_the_card.soil is not None and on_the_card.period == soil.period
    assert wet.middle == pytest.approx(_by_hand(soil.percent, sv.soil_grid(soil), parcel.outline), abs=1e-3)
    assert wet.middle == pytest.approx(on_the_card.soil, abs=1e-9) and pl.soil(parcel, TODAY).middle == wet.middle

    seen = pl.for_question(parcel, TODAY, (), "growth")
    was = pl.picture(parcel, seen.days, date(2026, 11, 20))
    season = satellite_season.Season(parcel.grid, (was.when, TODAY), np.stack([was.values, seen.pictures["plants"].values]), None, None)
    line = satellite_season.lines_of(season, {"it": outline})["it"]
    assert seen.pictures["growth"].middle == satellite_season.growth_of(line, satellite_season.growth(season)) == round(line[1][1] - line[0][1], 2)


@pytest.mark.parametrize("other", ["35MRT", "36MTC"])
def test_where_two_tiles_overlap_a_parcel_is_read_from_the_one_its_farm_is(archive, monkeypatch, other):
    """Two tiles on one grid are about 0.01 apart, and one of the zone next door has other squares altogether: a parcel was 0.55 on its
    farm's card and 0.49 on its own map."""
    ground = _patchwork(10, 6)
    archive("2026-12-22", ground)
    for day in ("2026-12-22", "2026-12-17"):  # and one pass more
        if other == "35MRT":
            archive(day, ground + 0.03, tile=other)
        else:
            x, y = Transformer.from_crs(ZONE, OTHER, always_xy=True).transform(WEST, NORTH)
            archive(day, ground + 0.03, tile=other, zone=OTHER, west=round(x / 20) * 20 - 2000, north=round(y / 20) * 20 + 2000)
    found = satellite_season.search([], date(2026, 1, 1), TODAY)
    monkeypatch.setattr(sv, "STACService", lambda *args, **how: SimpleNamespace(search_imagery=lambda **asked: {"items": found}))
    for size in ((46, 46, 5, 5), (24, 26, 12, 9), (60, 60, 3, 7)):
        parcel = _parcel(size[0], size[1], east=size[2], south=size[3])
        west, south, east, north = parcel.outline.bounds
        farm = (west - 0.001, south - 0.001, east + 0.001, north + 0.001)
        plants = sv.plants_view(farm, TODAY)
        card = sv.field_seen(sv.View(farm, TODAY, plants, None, None, None), shapely.geometry.mapping(parcel.outline))
        own = pl.for_question(parcel, TODAY).pictures["plants"]
        assert plants.tile == ("35MRT" if other == "35MRT" else "35MQT")
        assert card is not None and card.ndvi is not None and f"{card.ndvi:.2f}" == f"{own.middle:.2f}"


def test_the_water_in_a_parcels_leaves_is_counted_by_the_wider_squares_it_is_seen_in(archive):
    wet = _patchwork(20, 3)
    archive("2026-12-22", 0.5, water=wet)
    parcel = _parcel(45, 45, east=5, south=5)  # 16 squares of 10 m lie wholly inside it, and one of 20 m
    figure, others = _by_ground(wet, 20, 45, 45, 5, 5)
    water = pl.for_question(parcel, TODAY, (), "leaf_water").pictures["leaf_water"]
    assert parcel.counts["plants"].neighbours is None and parcel.counts["leaf_water"].neighbours == pytest.approx(others, abs=0.002)
    assert water.middle == pytest.approx(figure, abs=0.002)
    wide = _parcel(64, 64, east=10, south=10)  # from 10 to 74 m: two squares of 20 m each way, each counted once
    of_four = np.median(wet[101:103, 101:103])
    assert wide.counts["leaf_water"].neighbours is None
    assert pl.for_question(wide, TODAY, (), "leaf_water").pictures["leaf_water"].middle == pytest.approx(of_four, abs=0.002)


def test_a_parcel_too_small_or_too_narrow_says_so_and_nothing_is_read(cover, monkeypatch):
    monkeypatch.setattr(pl, "open_water", lambda *asked: pytest.fail("nothing is read for it"))
    with pytest.raises(pl.NothingToShow, match="is too small for the satellite, which sees squares of 10 by 10 m."):
        _parcel(9, 9)
    with pytest.raises(pl.NothingToShow, match="is too narrow for the satellite: most of what its squares of 10 by 10 m see here is the neighbours' land."):
        _parcel(6, 100, east=7)  # three metres in each of two rows of squares


def test_a_line_that_runs_out_of_a_parcel_and_back_is_no_land_of_it(archive):
    """Of 6,593 registered parcels some carry one. What was left of it beside the land stopped the drawing of every map (2027-01-02)."""
    archive("2026-12-22", 0.6)
    to_lonlat = Transformer.from_crs(ZONE, "EPSG:4326", always_xy=True).transform
    for size in (60, 25):
        west, north = WEST + 3, NORTH - 3
        east, south = west + size, north - size
        corners = [(west, north), (east, north), (east, south), (east + 15, south), (east, south), (west, south)]
        line = pl.place("Parcel 1/01/01/01/12", shapely_transform(to_lonlat, shapely.Polygon(corners)), parcel=True)
        plain = _parcel(size, size, east=3, south=3)
        assert line.outline.geom_type == "Polygon" and line.counts["plants"].by.sum() == pytest.approx(plain.counts["plants"].by.sum(), rel=1e-3)
        land = land_maps.of_place(pl.for_question(line, TODAY), TODAY)
        assert land_maps.BY_KEY["plants"].plan(land, "P").draw()["geojson"]["features"]


@pytest.mark.anyio
async def test_a_place_waits_for_its_turn_and_one_whose_reading_failed_is_left_for_a_while(monkeypatch):
    """Every parcel tapped queued its other maps, and the one somebody looked at came after all of them (2027-01-02)."""
    read, go = [], threading.Event()

    def reads(name):
        read.append(name)
        go.wait(5)

    def fails(name):
        read.append(name)
        raise RuntimeError("no")

    async def settled(name):
        for _ in range(300):
            job = background_jobs.status(name)
            if job is None or job.state != "running":
                return
            await asyncio.sleep(0.01)

    with ThreadPoolExecutor(max_workers=1) as threads:
        assert pl._start("turns:a", threads, 1, reads, "a") and pl._start("turns:b", threads, 1, reads, "b")
        assert background_jobs.status("turns:b") is None  # it goes on for whoever looks, and has not begun
        go.set()
        await settled("turns:a")
        assert read == ["a"] and pl._start("turns:b", threads, 1, reads, "b")
        await settled("turns:b")
        assert read == ["a", "b"] and pl._start("turns:c", threads, 1, fails, "c")
        await settled("turns:c")
        assert not pl._start("turns:c", threads, 1, fails, "c") and read == ["a", "b", "c"]
        background_jobs._jobs["turns:c"] = replace(background_jobs._jobs["turns:c"], started=time.time() - pl._RETRY_S - 1)
        assert pl._start("turns:c", threads, 1, fails, "c")
        await settled("turns:c")
    background_jobs._jobs.pop("turns:c", None)
    assert read == ["a", "b", "c", "c"]


def test_of_a_parcel_on_the_shore_only_the_land_counts(cover):
    cover(water=(slice(0, 800), slice(203, 800)))  # the lake begins 30 m in
    shore = _parcel(58, 38, east=1, south=1)
    assert shore.land.sum() == 12 and shore.counts["plants"].neighbours is None and shore.counts["plants"].by.sum() == 4
    cover(water=(slice(0, 800), slice(200, 800)))
    with pytest.raises(pl.NothingToShow, match="water"):
        _parcel(60, 41)


def test_a_parcel_without_leaf_water_has_its_four_other_maps_and_is_not_read_again_for_it(archive, monkeypatch):
    archive("2026-11-20", 0.4)
    archive("2026-12-22", 0.6)
    monkeypatch.setattr(sv, "soil_of", lambda bbox, today, period=None: _wet_soil(bbox))
    corner = _parcel(14, 14, east=13, south=13)  # a quarter in each of four squares of 20 m: 88% of those is other land
    assert set(corner.cannot) == {"leaf_water"} and corner.counts["plants"].neighbours == pytest.approx(0.51, abs=0.01)
    with pytest.raises(pl.NothingToShow, match="leaves in squares of 20 by 20 m"):
        pl.for_question(corner, TODAY, (), "leaf_water")
    seen = pl.for_question(corner, TODAY)
    with pytest.raises(pl.NothingToShow, match="leaves in squares of 20 by 20 m"):
        pl.with_measure(seen, "leaf_water", TODAY)
    pl._read_others(seen, TODAY)  # raises where a map it can have is still missing
    there = pl.ready(corner, TODAY, "plants", [date(2026, 12, 22)])
    assert set(there.pictures) == {"plants", "growth", "soil_moisture", "slope"}
    rows = {row["key"]: row for row in land_maps.listed(land_maps.of_place(there, TODAY))}
    assert rows["leaf_water"]["cannot"] == pl.NO_LEAF_WATER and not rows["leaf_water"]["ready"]
    assert {key for key, row in rows.items() if row.get("mixed")} == {"plants", "growth"}  # soil and slope are seen in wider squares anyway
    assert all("cannot" not in row for key, row in rows.items() if key != "leaf_water")


def test_a_cloud_over_a_part_of_a_parcel_hides_that_day(archive):
    cloud = np.zeros((400, 400), dtype=bool)
    cloud[101, 101] = True  # a square of 20 m in its middle
    archive("2026-12-20", 0.5)
    archive("2026-12-22", 0.7, cloud=cloud)
    for parcel in (_parcel(28, 28, east=9, south=9), _parcel(60, 60, east=5, south=5)):
        seen = pl.for_question(parcel, TODAY)
        assert seen.offered == (date(2026, 12, 20),) and seen.pictures["plants"].middle == pytest.approx(0.5, abs=0.001)


def test_every_map_of_a_parcel_with_a_figure_is_drawn_and_written_on(archive, monkeypatch):
    """Of 647 parcels round Murambi that had a figure 149 came out with an empty slope map and 235 with an empty one of their soil
    (2027-01-02): only the squares wholly inside were drawn, and a hexagon mostly over others was left out."""
    archive("2026-11-20", 0.4, water=0.2)
    archive("2026-12-22", 0.6, water=0.25)
    monkeypatch.setattr(sv, "soil_of", lambda bbox, today, period=None: _wet_soil(bbox))
    for box in ((11, 11, 0, 0), (14, 14, 13, 13), (30, 18, 4, 7), (22, 120, 6, 3), (41, 41, 5, 5), (90, 90, 2, 8)):
        parcel = _parcel(box[0], box[1], east=box[2], south=box[3])
        seen = pl.for_question(parcel, TODAY)
        pl._read_others(seen, TODAY)
        land = land_maps.of_place(pl.ready(parcel, TODAY, "plants", [date(2026, 12, 22)]), TODAY)
        ground = shapely_transform(Transformer.from_crs("EPSG:4326", ZONE, always_xy=True).transform, parcel.outline)
        for one in land_maps.MAPS:
            if one.key in parcel.cannot:
                continue
            drawn = one.plan(land, "Parcel 12").draw()
            shapes = [f for f in drawn["geojson"]["features"] if f["geometry"]["type"] != "Point" and f["properties"]["h3_resolution"] == drawn["sizes"][-1]]
            written = [f for f in drawn["geojson"]["features"] if f["geometry"]["type"] == "Point"]
            covered = sum(shapely_transform(Transformer.from_crs("EPSG:4326", ZONE, always_xy=True).transform, shapely.geometry.shape(f["geometry"])).area for f in shapes)
            assert written and covered == pytest.approx(ground.area, rel=0.001), (box, one.key)
            if len(shapes) == 1:  # one figure on the map, and the same one in the key
                assert written[0]["properties"]["reading"] == one.plan(land, "Parcel 12").legend([])["value"]
            assert len(shapes) == 1 or parcel.counts[one.key].neighbours is None


def test_a_parcel_on_the_shore_is_not_coloured_over_the_water(archive, cover):
    cover(water=(slice(0, 800), slice(203, 800)))  # the lake begins 30 m in
    archive("2026-12-22", 0.6)
    for box in ((58, 38, 1, 1), (40, 18, 1, 1)):  # with four squares of its own, and with fewer
        parcel = _parcel(box[0], box[1], east=box[2], south=box[3])
        land = land_maps.of_place(pl.for_question(parcel, TODAY), TODAY)
        drawn = land_maps.BY_KEY["plants"].plan(land, "Parcel 12").draw()["geojson"]["features"]
        to_grid = Transformer.from_crs("EPSG:4326", ZONE, always_xy=True).transform
        east = [shapely_transform(to_grid, shapely.geometry.shape(f["geometry"])).bounds[2] for f in drawn if f["geometry"]["type"] != "Point"]
        assert max(east) == pytest.approx(WEST + 30, abs=0.1)


def test_what_is_said_of_a_parcel_names_its_neighbours_where_they_are_in_the_figure(archive):
    archive("2026-12-22", 0.6, water=0.25)
    own, small = _parcel(62, 62, east=-1, south=-1), _parcel(26, 18, east=5, south=3)
    said = {}
    for name, parcel in (("own", own), ("small", small)):
        land = land_maps.of_place(pl.with_measure(pl.for_question(parcel, TODAY), "leaf_water", TODAY), TODAY)
        for key in ("plants", "leaf_water"):
            told = land_maps.BY_KEY[key].told(land)
            assert told is not None
            said[name, key] = (told.facts[-1], land_maps.BY_KEY[key].plan(land, "P").legend([])["notes"][-1]["label"])
    assert said["own", "plants"] == ("The figure is of the 36 squares of 10 m that lie wholly inside it: those on its edge hold its neighbours' plants too.",
                                     "The 36 squares of 10 m that lie wholly inside it")
    assert said["own", "leaf_water"][1] == "The 9 squares of 20 m that lie wholly inside it"
    assert said["small", "plants"] == ("The figure is mixed with its neighbours: 28% of it is their land, because the satellite sees squares of 10 m.",
                                       "Mixed with its neighbours: 28% of this figure is their land")
    assert said["small", "leaf_water"][1] == "Mixed with its neighbours: 46% of this figure is their land"
    assert "ground around this parcel" in land_maps.counted(small, "soil_moisture") and "30 m" in land_maps.counted(own, "slope")
    # nothing in one figure is "typical", and no share of it is steep: there is one colour on the map, and one sentence (2027-01-02)
    land = land_maps.of_place(pl.for_question(small, TODAY), TODAY)
    told = land_maps.BY_KEY["plants"].told(land)
    assert told is not None and land_maps.one_figure(small, "plants")
    assert told.facts[0] == f"{small.name} reads 0.60 in greenness (NDVI) on 22 December: thick plants."  # read 0.5999
    assert len(told.facts) == 2 and told.facts[1].startswith("The figure is mixed with its neighbours")

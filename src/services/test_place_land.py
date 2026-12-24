"""A village, cell, sector or district on a day or over a month: its size decides, and only what was seen sharply counts."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pytest
import rasterio
import shapely
from pyproj import Transformer
from rasterio.enums import Resampling
from shapely.ops import transform as shapely_transform

from src.services import clear_days, kept_files, land_maps, place_land as pl, raster_process, satellite_season, satellite_view as sv, sentinel_passes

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


@pytest.fixture
def archive(tmp_path, monkeypatch):
    """Scenes on this disk in place of the satellite's archive."""
    scenes: list[dict] = []
    asked: list[tuple[date, date]] = []

    def scene(day: str, ndvi, cloud=None, haze=None, tile="35MQT", zone=ZONE, west=WEST - 2000, north=NORTH + 2000, size=800) -> None:
        """One scene: ndvi everywhere (or by an array of its 10 m squares), class map 4 but 9 under `cloud`, blue 2,000 under `haze`."""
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
        for name, data, step in (("red", red.round(), 10), ("nir", nir.round(), 10), ("blue", blue, 10), ("scl", classes, 20)):
            with rasterio.open(folder / f"{name}.tif", "w", driver="GTiff", width=data.shape[1], height=data.shape[0], count=1,
                               dtype="uint8" if name == "scl" else "uint16", crs=zone, transform=rasterio.Affine(step, 0, west, 0, -step, north),
                               tiled=True) as out:
                out.write(data.astype("uint8" if name == "scl" else "uint16"), 1)
                if name != "scl":
                    out.build_overviews([2, 4], Resampling.average)
        scenes.append({"id": f"S2A_{tile}_{day}", "datetime": f"{day}T08:00:00Z",
                       "assets": {name: {"href": str(folder / f"{name}.tif")} for name in ("red", "nir", "blue", "scl")}})

    def search(bbox, since, until):
        asked.append((since, until))
        return [one for one in scenes if since.isoformat() <= one["datetime"][:10] <= until.isoformat()]

    monkeypatch.setattr(satellite_season, "search", search)
    monkeypatch.setattr(sentinel_passes, "_near_items", lambda *asked: [])  # the near archive has none of them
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
    assert seen.picture is not None and seen.picture.share == 1.0  # all of its land
    assert seen.picture.middle == pytest.approx(0.6, abs=0.001) and np.nanmin(seen.picture.ndvi) > 0.59
    land = land_maps.of_place(seen, TODAY)
    told = land_maps.BY_KEY["plants"].told(land)
    assert told is not None and told.facts[-1] == (
        "All its land is counted, forest and towns too; open water, 40% of the ground inside its border, is not.")
    plan = land_maps.BY_KEY["plants"].plan(land, "Nursery")
    hexagons = [one["properties"] for one in plan.draw()["geojson"]["features"]]
    assert hexagons and all(one["land_value"] > 0.59 for one in hexagons)
    assert plan.legend([])["notes"][-1] == {"label": "NDVI of all its land, forest and towns too; water left out"}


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
    assert np.isfinite(now.ndvi).sum() == place.land.sum()  # nothing outside the place


def test_a_day_the_cloud_map_calls_clear_is_not_offered_when_haze_hid_it(archive):
    """17 December 2026 over one village: called clear, five sixths under haze, NDVI 0.48 where the clear day after read 0.62."""
    haze = np.zeros((800, 800), dtype=bool)
    haze[200:290] = True
    archive("2026-12-17", 0.48, haze=haze)
    archive("2026-12-22", 0.62)
    place = _small()
    days = pl.days_of(place, [(date(2026, 12, 1), TODAY)], TODAY)
    assert date(2026, 12, 17) not in days.shares(int(place.land.sum()))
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
    assert seen.ndvi[0, 0] == pytest.approx(0.35, abs=0.001)  # two looks: 0.3 and 0.4
    assert seen.ndvi[0, 40] == pytest.approx(0.4, abs=0.001)  # three


def test_a_wide_square_is_the_average_of_the_ground_it_covers_wherever_the_tile_begins(archive):
    """Half of the satellite's tiles begin 20 m beside the 40 m squares: the archive's own 40 m averages lie aside there."""
    down = np.repeat(np.linspace(0.1, 0.7, 800)[:, None], 800, axis=1)
    archive("2026-11-02", down, north=NORTH + 2020)
    place = _district()
    seen = pl.picture(place, pl.days_of(place, [(date(2026, 11, 1), TODAY)], TODAY), date(2026, 11, 1))
    red, nir = np.full(4, 1000.0), (1000 * (1 + down[202:206, 0]) / (1 - down[202:206, 0])).round()
    assert seen.ndvi[0, 0] == pytest.approx(float((nir.mean() - red.mean()) / (nir.mean() + red.mean())), abs=0.0005)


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
    assert np.array_equal(again.ndvi, first.ndvi, equal_nan=True)


def test_a_question_reads_the_weeks_it_is_about_and_the_rest_later(archive):
    for day, value in (("2026-12-22", 0.6), ("2026-06-10", 0.4), ("2025-12-30", 0.5)):
        archive(day, value)
    place = _small()
    now = pl.for_question(place, TODAY)
    assert archive.asked == [(date(2026, 11, 1), TODAY)]
    assert now.offered == (date(2026, 12, 22),) and not now.whole and now.picture is not None and round(now.picture.middle, 2) == 0.6
    ago = pl.for_question(place, TODAY, [date(2025, 12, 22)])
    assert set(archive.asked[1:]) == {(date(2026, 12, 23), TODAY), (date(2025, 11, 7), date(2026, 2, 5))}
    assert ago.offered == (date(2026, 12, 22), date(2025, 12, 30)) and not ago.whole  # June is not looked at yet, and not said to be
    pl.read_rest(place, TODAY)
    kept = pl.ready(place, TODAY, [date(2026, 12, 22)])
    assert kept.whole and kept.offered == (date(2026, 12, 22), date(2026, 6, 10), date(2025, 12, 30))
    assert kept.picture is not None and kept.picture.middle == now.picture.middle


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
    kept = pl.ready(place, TODAY, [date(2026, 12, 22)])
    assert kept.offered == (date(2026, 12, 22),) and kept.picture is not None
    # what was kept has gone: the map still knows the day it was drawn on, and offers no other until they are read again
    gone = pl.ready(elsewhere, TODAY, [date(2026, 12, 22)])
    assert (gone.offered, gone.picture, gone.whole) == ((date(2026, 12, 22),), None, False)


@pytest.mark.parametrize("read, wanted, gaps", [
    ((), [(1, 9)], [(1, 9)]), (((3, 5),), [(1, 9)], [(6, 9), (1, 2)]), (((1, 9),), [(3, 5)], []),
    (((1, 2), (6, 7)), [(2, 8)], [(8, 8), (3, 5)]), (((4, 9),), [(1, 2), (3, 5)], [(1, 3)])])
def test_only_the_days_that_were_not_looked_at_are_missing(read, wanted, gaps):
    def days(pairs):
        return [(date(2026, 5, a), date(2026, 5, b)) for a, b in pairs]

    assert pl.missing(days(read), days(wanted)) == days(gaps)


def test_a_pass_that_could_not_be_read_is_tried_again_and_never_taken_for_cloud(archive, tmp_path):
    archive("2026-12-22", 0.6)
    blue, aside = tmp_path / "35MQT-2026-12-22" / "blue.tif", tmp_path / "aside.tif"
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
    assert 0.7 < before.share < 0.85 and after.share == 1.0 and round(float(np.nanmin(after.ndvi)), 2) == 0.3


def test_what_is_kept_is_told_when_the_archive_cannot_be_searched_for_the_last_days(archive, monkeypatch):
    archive("2026-12-20", 0.6)
    place = _small()
    pl.for_question(place, TODAY)

    def down(*_):
        raise sv.NoPicture("The satellite archive could not be searched just now.")

    monkeypatch.setattr(satellite_season, "search", down)
    monkeypatch.setattr(sentinel_passes, "_near_items", down)
    later = pl.for_question(place, date(2026, 12, 26))
    assert later.offered == (date(2026, 12, 20),) and later.picture is not None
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
    assert 0 < read.shares(int(place.land.sum()))[date(2026, 11, 20)] < 1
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
    apart = pl.Picture(now.days, False, np.where(np.isfinite(now.ndvi), np.nan, 0.5).astype(np.float32), 0.4)
    assert pl.change(place, apart, now) is None


def test_a_day_the_clouds_ruled_out_is_not_read_further(archive, tmp_path):
    """Where a picture is one day, a day whose only scene did not see the place whole can be none: its larger file stays unread."""
    clouds = np.zeros((400, 400), dtype=bool)
    clouds[:, 100:120] = True
    archive("2026-12-17", 0.5, cloud=clouds)
    archive("2026-12-22", 0.6)
    (tmp_path / "35MQT-2026-12-17" / "blue.tif").unlink()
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
    assert seen.picture is not None and seen.picture.middle == pytest.approx(0.6, abs=1e-3)
    monkeypatch.setattr(raster_process, "run", None)  # what follows reads nothing
    assert pl.picture(place, seen.days, date(2026, 11, 23)).middle == pytest.approx(0.4, abs=1e-3)


def test_a_picture_to_compare_with_that_cannot_be_read_does_not_take_the_newest_away(archive, tmp_path):
    for day, value in (("2026-11-23", 0.4), ("2026-12-22", 0.6)):
        archive(day, value)
    (tmp_path / "35MQT-2026-11-23" / "red.tif").unlink()
    seen = pl.for_question(_small(), TODAY, [date(2026, 11, 22)])
    assert seen.picture is not None and seen.offered == (date(2026, 12, 22), date(2026, 11, 23))


def test_the_reader_is_a_function_a_worker_can_be_sent():
    import pickle

    assert pickle.loads(pickle.dumps(pl._all_looks)) is pl._all_looks and Path(pl.__file__).exists()

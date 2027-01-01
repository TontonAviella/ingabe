"""get_agri_stats measures the polygon's own land, and says how much of it was seen clearly (the nightly district NDVI job)."""

from __future__ import annotations

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import transform_bounds

from src.services import deafrica_stac

# Lon 29.95-30.05, lat -1.00 to -1.10: across 30 E, where Rwanda's UTM zones 35S and 36S meet.
WEST, EAST, NORTH, SOUTH = 29.95, 30.05, -1.0, -1.1
BOX = {
    "type": "Polygon",
    "coordinates": [[[WEST, NORTH], [EAST, NORTH], [EAST, SOUTH], [WEST, SOUTH], [WEST, NORTH]]],
}
LEFT_HALF = {
    "type": "Polygon",
    "coordinates": [[[WEST, NORTH], [30.0, NORTH], [30.0, SOUTH], [WEST, SOUTH], [WEST, NORTH]]],
}
CLOUD, VEGETATION, WATER = 9, 4, 6


def _scene(folder, crs, clear_west, clear_east, lake_from=None, nir=4000, haze_from=None):
    """A scene in `crs` at 100 m: clear between two longitudes (about), cloud elsewhere; open water east of `lake_from`, haze that
    the class map calls clear east of `haze_from`."""
    folder.mkdir()
    left, bottom, right, top = transform_bounds("EPSG:4326", crs, WEST - 0.02, SOUTH - 0.02, EAST + 0.02, NORTH + 0.02)
    width, height = int((right - left) / 100), int((top - bottom) / 100)
    clear_left, _, clear_right, _ = transform_bounds("EPSG:4326", crs, clear_west, SOUTH, clear_east, NORTH)
    xs = left + (np.arange(width) + 0.5) * 100
    scl = np.where((xs >= clear_left) & (xs < clear_right), VEGETATION, CLOUD) * np.ones((height, 1), dtype=int)
    bands = {b: np.full((height, width), 1000) for b in ("B03", "B04", "B05", "B11")} | {"B02": np.full((height, width), 400)}
    green = np.full((height, width), nir)
    if lake_from is not None:
        lake = (xs >= transform_bounds("EPSG:4326", crs, lake_from, SOUTH, EAST, NORTH)[0]) * np.ones((height, 1), dtype=bool)
        green[lake], scl[lake & (scl == VEGETATION)] = 500, WATER
    if haze_from is not None:
        haze = (xs >= transform_bounds("EPSG:4326", crs, haze_from, SOUTH, EAST, NORTH)[0]) * np.ones((height, 1), dtype=bool)
        green[haze], bands["B02"][haze] = 1500, 1300
    bands |= {"B08": green, "SCL": scl}
    assets = {}
    for band, data in bands.items():
        path = folder / f"{band}.tif"
        with rasterio.open(path, "w", driver="GTiff", width=width, height=height, count=1, dtype="uint16",
                           crs=crs, transform=from_origin(left, top, 100, 100)) as dst:
            dst.write(data.astype("uint16"), 1)
        assets[band] = {"href": str(path)}
    return {"id": folder.name, "properties": {"datetime": "2026-12-10T08:00:00Z", "eo:cloud_cover": 60}, "assets": assets}


def _stats(monkeypatch, scenes, geometry=BOX):
    monkeypatch.setattr(deafrica_stac, "_search_s2_items", lambda *a, **k: scenes)
    return deafrica_stac.DEAfricaSTACService().get_agri_stats(geometry, "2026-12-08", "2026-12-15")


def test_a_place_seen_twice_counts_once(tmp_path, monkeypatch):
    # The same fifth of the area is clear in both scenes: 20% was seen, though the pixel counts add up to 40%.
    scenes = [_scene(tmp_path / str(i), "EPSG:32736", WEST, WEST + 0.02) for i in range(2)]
    assert _stats(monkeypatch, scenes)["clear_share"] == pytest.approx(0.2, abs=0.02)


def test_scenes_in_two_utm_zones_add_up(tmp_path, monkeypatch):
    west = _scene(tmp_path / "west", "EPSG:32735", WEST, WEST + 0.03)
    east = _scene(tmp_path / "east", "EPSG:32736", EAST - 0.04, EAST)
    assert _stats(monkeypatch, [west, east])["clear_share"] == pytest.approx(0.7, abs=0.03)


def test_the_share_is_of_the_polygon_not_its_box(tmp_path, monkeypatch):
    scenes = [_scene(tmp_path / "a", "EPSG:32736", WEST, 30.0)]
    assert _stats(monkeypatch, scenes, LEFT_HALF)["clear_share"] == pytest.approx(1.0, abs=0.03)
    assert _stats(monkeypatch, scenes, BOX)["clear_share"] == pytest.approx(0.5, abs=0.03)


def test_cloud_everywhere_is_zero_and_no_scene_is_unknown(tmp_path, monkeypatch):
    assert _stats(monkeypatch, [_scene(tmp_path / "a", "EPSG:32736", 0, 0.001)])["clear_share"] == 0.0
    assert _stats(monkeypatch, [])["clear_share"] is None


def test_a_polygon_thinner_than_the_points_still_has_one():
    sliver = {"type": "Polygon", "coordinates": [[[30, -1], [30.1, -1.1], [30.10001, -1.1], [30, -1]]]}
    lons, lats = deafrica_stac._points_inside(sliver)
    assert len(lons) == len(lats) >= 1


def _ndvi(stats):
    return deafrica_stac.over_scenes(stats, "ndvi")[0]


def test_a_lake_inside_the_border_is_not_counted_as_bare_land(tmp_path, monkeypatch):
    """Rutsiro, 15 December 2026: half of the ground inside its border is Lake Kivu, and it read 0.19 instead of 0.48."""
    whole = _stats(monkeypatch, [_scene(tmp_path / "a", "EPSG:32736", WEST - 1, EAST + 1, lake_from=30.0)])
    assert _ndvi(whole) == pytest.approx(0.6, abs=0.001)
    assert whole["clear_share"] == 1.0  # all of its land was seen: the lake is not a part that was missed
    # with the land under cloud the lake alone tells nothing of the plants
    lake = _stats(monkeypatch, [_scene(tmp_path / "b", "EPSG:32736", 30.0, EAST + 1, lake_from=30.0)])
    assert _ndvi(lake) is None or lake["clear_share"] < deafrica_stac.NDVI_MIN_CLEAR


def test_the_land_beside_the_polygon_is_not_counted(tmp_path, monkeypatch):
    """The figure was of the box around a district: its neighbours, and for Rubavu the town across the border."""
    scene = _scene(tmp_path / "a", "EPSG:32736", WEST - 1, EAST + 1)
    with rasterio.open(scene["assets"]["B08"]["href"], "r+") as band:
        data, columns = band.read(1), band.transform.c + (np.arange(band.width) + 0.5) * 100
        beside = columns >= transform_bounds("EPSG:4326", "EPSG:32736", 30.0, SOUTH, EAST, NORTH)[0] + 100
        data[:, beside] = 1000
        band.write(data, 1)
    # The left half and a thin strip to the east: the box around it holds the right half too.
    foot = SOUTH + (NORTH - SOUTH) * 0.02
    boot = {"type": "Polygon", "coordinates": [[[WEST, NORTH], [30.0, NORTH], [30.0, foot], [EAST, foot], [EAST, SOUTH], [WEST, SOUTH], [WEST, NORTH]]]}
    assert _ndvi(_stats(monkeypatch, [scene], boot)) == pytest.approx(0.6, abs=0.02)
    both = _stats(monkeypatch, [scene], BOX)["intervals"][0]["ndvi"]
    assert (both["min"], both["max"]) == (pytest.approx(0.0), pytest.approx(0.6))  # the box holds the other land too


def test_a_scene_that_saw_a_corner_does_not_weigh_as_much_as_one_that_saw_it_all(tmp_path, monkeypatch):
    whole = _scene(tmp_path / "a", "EPSG:32736", WEST - 1, EAST + 1)
    corner = _scene(tmp_path / "b", "EPSG:32736", WEST - 1, WEST + 0.01, nir=1000)
    assert _ndvi(_stats(monkeypatch, [whole, corner])) == pytest.approx(0.6, abs=0.001)
    assert deafrica_stac.over_scenes({"intervals": []}, "ndvi") == (None, None)


def test_haze_that_the_class_map_calls_clear_is_not_counted(tmp_path, monkeypatch):
    """Huye, 29 November 2026: 0.53 with the hazy squares between the clouds, 0.61 without them."""
    stats = _stats(monkeypatch, [_scene(tmp_path / "a", "EPSG:32736", WEST - 1, EAST + 1, haze_from=30.0)])
    assert _ndvi(stats) == pytest.approx(0.6, abs=0.001)
    assert stats["clear_share"] == pytest.approx(0.5, abs=0.06), "the land under haze was not seen"

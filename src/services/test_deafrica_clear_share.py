"""get_agri_stats says how much of the polygon was seen clearly (the nightly district NDVI job's bar)."""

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
CLOUD, VEGETATION = 9, 4


def _scene(folder, crs, clear_west, clear_east):
    """A scene in `crs` at 100 m: clear between two longitudes (about), cloud elsewhere."""
    folder.mkdir()
    left, bottom, right, top = transform_bounds("EPSG:4326", crs, WEST - 0.02, SOUTH - 0.02, EAST + 0.02, NORTH + 0.02)
    width, height = int((right - left) / 100), int((top - bottom) / 100)
    clear_left, _, clear_right, _ = transform_bounds("EPSG:4326", crs, clear_west, SOUTH, clear_east, NORTH)
    xs = left + (np.arange(width) + 0.5) * 100
    scl = np.where((xs >= clear_left) & (xs < clear_right), VEGETATION, CLOUD) * np.ones((height, 1), dtype=int)
    bands = {b: np.full((height, width), 1000) for b in ("B02", "B03", "B04", "B05", "B11")}
    bands |= {"B08": np.full((height, width), 4000), "SCL": scl}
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

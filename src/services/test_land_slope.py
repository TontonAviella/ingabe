"""How steep the land is: read from the heights' own squares, and right on a hillside whose slope is known."""

from __future__ import annotations

import math

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from src.services import kept_files, land_slope as ls, satellite_view

STEP = 1 / 3600
BOX = (29.5, -2.03, 29.504, -2.026)


@pytest.fixture(autouse=True)
def own_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(kept_files, "ROOT", tmp_path / "kept")
    monkeypatch.setattr(satellite_view.raster_process, "run", lambda work, *args: work(*args))


def test_the_files_of_the_world_are_named_by_their_south_west_corner():
    assert ls.tiles((29.5, -2.03, 29.6, -2.02)) == [
        "s3://copernicus-dem-30m/Copernicus_DSM_COG_10_S03_00_E029_00_DEM/Copernicus_DSM_COG_10_S03_00_E029_00_DEM.tif"]
    # a farm on a whole degree lies in two files, or four
    assert len(ls.tiles((29.99, -2.01, 30.01, -1.99))) == 4 and "N00_00_W001" in ls.tiles((-0.5, 0.2, -0.4, 0.3))[0]


def test_a_hillside_of_a_known_slope_measures_that_slope():
    along = np.arange(6) * 30 * 0.25  # 25% up to the east
    assert np.allclose(ls.steepness(np.tile(along, (6, 1)), 30, 30), 25)
    down = np.arange(6)[:, None] * 30 * 0.3
    assert np.allclose(ls.steepness(np.tile(along, (6, 1)) + down * 4 / 3, 30, 30), math.hypot(25, 40))


def _file(path, west: float, north: float, height) -> str:
    """A tile of 200 squares each way whose heights follow `height(lon, lat)`."""
    lon = west + (np.arange(200) + 0.5) * STEP
    lat = north - (np.arange(200) + 0.5) * STEP
    with rasterio.open(path, "w", driver="GTiff", width=200, height=200, count=1, dtype="float32", crs="EPSG:4326",
                       transform=from_origin(west, north, STEP, STEP)) as out:
        out.write(height(*np.meshgrid(lon, lat)).astype(np.float32), 1)
    return str(path)


def test_the_squares_are_the_files_own_and_two_files_join_without_a_step(tmp_path, monkeypatch):
    def height(lon, lat):  # 20% up to the east, everywhere
        return (lon - 29.4) * 111_320 * math.cos(math.radians(2.028)) * 0.2

    edge = 29.5 + 7 * STEP
    files = [_file(tmp_path / "a.tif", edge - 200 * STEP, -2.0, height), _file(tmp_path / "b.tif", edge, -2.0, height)]
    monkeypatch.setattr(ls, "tiles", lambda bbox: files)
    slope = ls.view(BOX)
    assert np.isfinite(slope.percent).all() and np.allclose(slope.percent, 20, atol=0.2)  # no step where the files meet
    # on the grid of the files: joined from the box's corner every height would sit up to 15 m from its place
    assert ((slope.grid.transform[2] - edge) / STEP) % 1 == pytest.approx(0, abs=1e-6) or ((slope.grid.transform[2] - edge) / STEP) % 1 == pytest.approx(1, abs=1e-6)
    monkeypatch.setattr(ls, "tiles", lambda bbox: pytest.fail("the heights do not change: they are read once"))
    assert np.array_equal(ls.view(BOX).percent, slope.percent)
    outline = {"type": "Polygon", "coordinates": [[[29.501, -2.029], [29.502, -2.029], [29.502, -2.028], [29.501, -2.028], [29.501, -2.029]]]}
    assert ls.of_outline(slope, outline) == pytest.approx(20, abs=0.2)


def test_heights_that_cannot_be_read_are_said_to_be_missing_and_not_kept(monkeypatch):
    monkeypatch.setattr(ls, "tiles", lambda bbox: ["/nowhere/at/all.tif"])
    assert ls.view(BOX) is None and ls.ready(BOX) is None


def test_a_field_whose_line_crosses_itself_still_has_its_slope():
    slope = ls.Slope(ls.satellite_view.Grid("EPSG:4326", (STEP, 0, BOX[0], 0, -STEP, BOX[3]), (14, 14)), np.full((14, 14), 12.0))  # type: ignore[arg-type]
    west, south = BOX[0] + 2 * STEP, BOX[3] - 8 * STEP
    bow_tie = [[west, south], [west + 5 * STEP, south + 5 * STEP], [west + 5 * STEP, south], [west, south + 5 * STEP], [west, south]]
    assert ls.of_outline(slope, {"type": "Polygon", "coordinates": [bow_tie]}) == pytest.approx(12)


def test_a_places_height_is_its_own_squares_and_unknown_where_no_file_is(tmp_path, monkeypatch):
    path = _file(tmp_path / "a.tif", 29.5, -2.0, lambda lon, lat: 1500 + np.floor((lon - 29.5) / STEP))  # a metre each square to the east
    monkeypatch.setattr(ls, "tiles", lambda box: [path] if box[0] < 29.6 else [str(tmp_path / "none.tif")])
    assert ls.height(-2.01, 29.5 + 30.5 * STEP) == 1530.0
    assert ls.height(-2.01, 29.7) is None

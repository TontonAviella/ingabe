"""A drone photo's own edge, and small results kept on disk."""

from __future__ import annotations

import os
import time

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point

from src.services import kept_files, photo_shape


@pytest.fixture(autouse=True)
def own_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(kept_files, "ROOT", tmp_path / "kept")
    monkeypatch.setattr(photo_shape.raster_process, "run", lambda work, *args: work(*args))


def _photo(path) -> str:
    """200 m by 200 m whose north-east quarter holds no picture."""
    alpha = np.full((400, 400), 255, dtype=np.uint8)
    alpha[:200, 200:] = 0
    with rasterio.open(path, "w", driver="GTiff", width=400, height=400, count=4, dtype="uint8", crs="EPSG:32735",
                       transform=from_origin(780000, 9775400, 0.5, 0.5), photometric="RGB", alpha="YES") as out:
        for band in (1, 2, 3):
            out.write(np.full((400, 400), 90, dtype=np.uint8), band)
        out.write(alpha, 4)
    return str(path)


def test_the_ground_of_a_photo_is_where_it_has_a_picture_and_is_read_once(tmp_path):
    from pyproj import Transformer

    ground = photo_shape.of_photo("farm.tif", _photo(tmp_path / "farm.tif"))
    at = Transformer.from_crs("EPSG:32735", "EPSG:4326", always_xy=True).transform
    assert ground.contains(Point(*at(780050, 9775250))) and not ground.contains(Point(*at(780150, 9775350)))
    assert photo_shape.of_photo("farm.tif", "/nowhere.tif").equals(ground) and photo_shape.kept("farm.tif").equals(ground)


def test_an_edge_that_cannot_be_read_is_none_so_the_photos_box_is_used_and_it_is_tried_again(tmp_path):
    assert photo_shape.of_photo("gone.tif", "/nowhere.tif") is None and photo_shape.kept("gone.tif") is None


def test_a_kept_file_is_whole_or_not_there_and_old_ones_go(tmp_path, monkeypatch):
    assert kept_files.read("season", "a") is None and kept_files.written("season", "a") is None
    assert kept_files.keep("season", "a", {"day": "2026-12-22"}, 14, ndvi=np.arange(3))
    facts, arrays = kept_files.read("season", "a")
    assert facts == {"day": "2026-12-22"} and arrays["ndvi"].tolist() == [0, 1, 2]
    old = kept_files._path("season", "a")
    os.utime(old, (time.time() - 15 * 86400,) * 2)
    assert kept_files.keep("season", "b", {}, 14) and not old.exists()  # nobody wrote it for two weeks: its photo is gone
    kept_files._path("season", "b").write_bytes(b"half a file")
    assert kept_files.read("season", "b") is None
    monkeypatch.setattr(kept_files, "ROOT", tmp_path / "a file")
    (tmp_path / "a file").write_text("no folder")
    assert kept_files.keep("season", "c", {}, 14) is False

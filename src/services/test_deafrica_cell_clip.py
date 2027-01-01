"""get_field_stats reads the polygon's own land: not its box, not its water (Sage's tool for one field)."""

from __future__ import annotations

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from src.services import deafrica_stac

# A 10 x 10 window over lon 30.00-30.10, lat -1.00 to -1.10 (0.01 degree pixels).
TRANSFORM = from_origin(30.0, -1.0, 0.01, 0.01)
BBOX_POLYGON = {
    "type": "Polygon",
    "coordinates": [[[30.0, -1.0], [30.1, -1.0], [30.1, -1.1], [30.0, -1.1], [30.0, -1.0]]],
}
# The polygon covers only the left half (columns 0-4).
LEFT_HALF = {
    "type": "Polygon",
    "coordinates": [[[30.0, -1.0], [30.05, -1.0], [30.05, -1.1], [30.0, -1.1], [30.0, -1.0]]],
}


def _tif(path, data):
    profile = {
        "driver": "GTiff", "width": 10, "height": 10, "count": 1, "dtype": "uint16",
        "crs": "EPSG:4326", "transform": TRANSFORM,
    }
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(data.astype("uint16"), 1)
    return str(path)


@pytest.fixture
def scene(tmp_path, monkeypatch):
    """Left half NDVI 0.6 (land), right half NDVI -0.5 (water, SCL 6)."""
    red = np.full((10, 10), 1000)
    nir = np.full((10, 10), 4000)  # (4000-1000)/(4000+1000) = 0.6
    red[:, 5:] = 3000
    nir[:, 5:] = 1000  # (1000-3000)/(1000+3000) = -0.5
    scl = np.full((10, 10), 4)  # vegetation
    scl[:, 5:] = deafrica_stac.SCL_WATER
    hrefs = {
        "B02": _tif(tmp_path / "b02.tif", np.full((10, 10), 400)),
        "B03": _tif(tmp_path / "b03.tif", np.full((10, 10), 900)),
        "B04": _tif(tmp_path / "b04.tif", red),
        "B08": _tif(tmp_path / "b08.tif", nir),
        "SCL": _tif(tmp_path / "scl.tif", scl),
    }
    item = {
        "id": "S2_TEST",
        "properties": {"datetime": "2026-10-20T08:00:00Z", "eo:cloud_cover": 5},
        "assets": {band: {"href": href} for band, href in hrefs.items()},
    }
    monkeypatch.setattr(deafrica_stac, "_search_s2_items", lambda *a, **k: [item])
    return item


def _stats(geometry, index="ndvi"):
    return deafrica_stac.DEAfricaSTACService().get_field_stats(geometry, "2026-10-15", "2026-10-22", index=index)


def test_water_inside_the_polygon_is_left_out(scene):
    stats = _stats(BBOX_POLYGON)
    assert stats["intervals"][0]["ndvi"]["valid_pixels"] == 50
    assert stats["middle"] == {"ndvi": pytest.approx(0.6)}


def test_only_pixels_inside_the_polygon_count(scene):
    thin = {"type": "Polygon", "coordinates": [[[30.0, -1.0], [30.02, -1.0], [30.02, -1.1], [30.0, -1.1], [30.0, -1.0]]]}
    assert _stats(LEFT_HALF)["intervals"][0]["ndvi"]["valid_pixels"] == 50
    assert _stats(thin)["intervals"][0]["ndvi"]["valid_pixels"] == 20


def test_all_three_indices_of_multi_are_read(scene):
    """Sage's tool offered "multi" and answered that it did not know it."""
    assert set(_stats(LEFT_HALF, "multi")["middle"]) == {"ndvi", "ndwi", "bsi"}
    assert "Unsupported index" in _stats(LEFT_HALF, "greenness")["error"]


def test_a_scene_whose_clip_fails_is_skipped_not_widened(scene, monkeypatch):
    monkeypatch.setattr(deafrica_stac, "_inside_geometry", lambda *a, **k: None)
    stats = _stats(LEFT_HALF)
    assert stats["error"] == "None of the 1 satellite pictures of these days could be read" and "middle" not in stats

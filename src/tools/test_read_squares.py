"""How many squares of a field were seen, and what is said of a map too large to read in full (src/tools/raster_query.py)."""

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from src.tools.raster_query import _read_squares

LEFT, TOP, SIDE = 500_000.0, 9_780_000.0, 10.0


def _map(tmp_path, values, nodata=None):
    path = tmp_path / "a.tif"
    with rasterio.open(path, "w", driver="GTiff", width=values.shape[1], height=values.shape[0], count=1, dtype=values.dtype, nodata=nodata,
                       crs="EPSG:32735", transform=from_origin(LEFT, TOP, SIDE, SIDE)) as out:
        out.write(values, 1)
    return rasterio.open(path)


def _triangle():
    from rasterio.warp import transform_geom
    corners = [(LEFT, TOP), (LEFT + 1000, TOP - 1000), (LEFT, TOP - 1000), (LEFT, TOP)]
    return transform_geom("EPSG:32735", "EPSG:4326", {"type": "Polygon", "coordinates": [corners]}, precision=9)


def test_a_slanting_field_full_of_values_is_wholly_seen(tmp_path):
    """It said 49 %: the squares of the box around the field were counted with it."""
    with _map(tmp_path, np.full((100, 100), 0.5, "float32")) as ds:
        values, looked_at, note = _read_squares(ds, 1, _triangle())
    assert len(values) == looked_at == pytest.approx(5000, abs=60) and note is None


@pytest.mark.parametrize("empty", [-9999.0, float("nan")])
def test_what_was_not_seen_inside_the_field_is_told(tmp_path, empty):
    values = np.full((100, 100), 0.5, "float32")
    values[50:] = empty  # the lower half: three quarters of this triangle
    with _map(tmp_path, values, nodata=-9999.0) as ds:
        seen, looked_at, _ = _read_squares(ds, 1, _triangle())
        whole, all_squares, note = _read_squares(ds, 1, None)
    assert set(seen) == {0.5} and len(seen) / looked_at == pytest.approx(0.25, abs=0.01)
    assert (len(whole), all_squares, note) == (5000, 10000, None)


def test_a_field_elsewhere_is_an_error(tmp_path):
    with _map(tmp_path, np.zeros((5, 5), "float32")) as ds, pytest.raises(ValueError):
        _read_squares(ds, 1, _triangle() | {"coordinates": [[(10, 10), (11, 10), (11, 11), (10, 10)]]})


def test_rows_of_plants_read_small_say_what_is_lost(tmp_path):
    """Rows of plants and bare soil, each narrower than a square that is read: their spread is not the spread of what was read."""
    rows = np.where(np.arange(4096) % 4 < 2, 0.85, 0.15).astype("float32")
    with _map(tmp_path, np.tile(rows[:, None], (1, 64))) as ds:
        values, _, note = _read_squares(ds, 1, None)
    assert values.mean() == pytest.approx(0.5, abs=0.001) and values.std() < 0.05 < rows.std()
    assert "The mean holds" in note and "closer together" in note and "equivalent" not in note

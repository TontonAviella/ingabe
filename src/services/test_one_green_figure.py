"""One place, one week, one green figure: the weekly tables and Sage's tools tell what the map of the same land tells."""

import random
from datetime import date

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import transform_geom
from scipy.ndimage import gaussian_filter
from shapely.geometry import mapping, shape

from src.services import deafrica_stac, satellite_view

SIDE, WEST, NORTH = 120, 300_000, 9_780_000  # 1.2 km of 10 m squares in Rwanda's zone 36S
GRID = satellite_view.Grid("EPSG:32736", (10.0, 0.0, WEST, 0.0, -10.0, NORTH), (SIDE, SIDE))


def _land(dice):
    """Blue, red, near infrared and the class map of made-up land: fields, bare ground, a lake, cloud, and haze beside it."""
    grain = np.random.default_rng(dice.randrange(1 << 30))
    smooth = gaussian_filter(grain.normal(size=(SIDE, SIDE)), 6)
    smooth = (smooth - smooth.min()) / (smooth.max() - smooth.min())
    red, nir, blue = 1500 - 1000 * smooth, 1800 + 2600 * smooth ** dice.choice((1, 3)), np.full((SIDE, SIDE), 400.0)
    kind = np.full((SIDE, SIDE), 4)
    lake, cloud, haze = (gaussian_filter(grain.normal(size=(SIDE, SIDE)), 12) for _ in range(3))
    kind[lake > np.quantile(lake, dice.choice((0.8, 0.95, 1.0)))] = deafrica_stac.SCL_WATER
    red[kind == deafrica_stac.SCL_WATER], nir[kind == deafrica_stac.SCL_WATER] = 600, 300
    blue[haze > np.quantile(haze, 0.85)] = 2500
    kind[cloud > np.quantile(cloud, dice.choice((0.5, 0.9, 1.0)))] = 9
    return {"B02": blue, "B04": red, "B08": nir, "SCL": kind}


def _place(dice):
    """A cell's border: a polygon with slanting sides that leaves part of the picture out."""
    corners = [(WEST + 10 * x + dice.random(), NORTH - 10 * y + dice.random()) for x, y in
               ((dice.randint(3, 40), dice.randint(3, 40)), (dice.randint(80, 116), dice.randint(3, 40)),
                (dice.randint(80, 116), dice.randint(80, 116)), (dice.randint(3, 40), dice.randint(80, 116)))]
    return transform_geom("EPSG:32736", "EPSG:4326", {"type": "Polygon", "coordinates": [[*corners, corners[0]]]})


def test_the_weekly_figure_is_the_maps_figure_of_the_same_day(tmp_path, monkeypatch):
    dice, gaps, averages = random.Random(11), [], []
    for n in range(40):
        bands, border = _land(dice), _place(dice)
        assets = {}
        for name, data in bands.items():
            path = tmp_path / f"{n}-{name}.tif"
            with rasterio.open(path, "w", driver="GTiff", width=SIDE, height=SIDE, count=1, dtype="uint16", crs="EPSG:32736",
                               transform=from_origin(WEST, NORTH, 10, 10)) as out:
                out.write(data.astype("uint16"), 1)
            assets[name] = {"href": str(path)}
        item = {"properties": {"datetime": "2026-12-20T08:00:00Z"}, "assets": assets}
        monkeypatch.setattr(deafrica_stac, "_search_s2_items", lambda *a, item=item, **k: [item])
        stats = deafrica_stac.DEAfricaSTACService().get_agri_stats(border, "2026-12-14", "2026-12-20", indices=("ndvi",))
        told = deafrica_stac.over_scenes(stats, "ndvi")[0]

        whole = {name: data.astype("uint16") for name, data in bands.items()}
        usable = ~np.isin(whole["SCL"], [*satellite_view.SCL_UNUSABLE, deafrica_stac.SCL_WATER])
        look = satellite_view.look_from_bands(date(2026, 12, 20), whole["B04"], whole["B08"], whole["B02"], usable)
        ground = shape(transform_geom("EPSG:4326", "EPSG:32736", mapping(shape(border))))
        land = satellite_view.field_shares(ground, GRID)
        on_map = satellite_view.middle_of(np.where(look.sharp, look.ndvi, np.nan), land)
        gaps.append(abs(told - on_map))
        averages.append(abs(float(np.average(look.ndvi[look.sharp], weights=land[look.sharp])) - on_map))
    assert max(gaps) < 0.01
    assert max(averages) > 0.03  # the average, told until 2027-01-01, is another figure


@pytest.mark.parametrize("sizes", [(10, 3), (450_000, 7), (200_000, 200_001)])
def test_a_large_scene_counts_for_all_its_pixels(sizes):
    grain = np.random.default_rng(1)
    scenes = [grain.normal(0.3 + 0.3 * n, 0.1, size).astype("float32") for n, size in enumerate(sizes)]
    middle = deafrica_stac._Middle()
    for scene in scenes:
        middle.add(np.append(scene, np.nan))
    assert middle.value() == pytest.approx(float(np.median(np.concatenate(scenes))), abs=0.002)
    assert deafrica_stac._Middle().value() is None

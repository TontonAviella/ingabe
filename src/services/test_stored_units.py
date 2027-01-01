"""The numbers of public map files are unpacked before they are coloured (src/services/stored_units.py, src/routes/cog_tile_router.py)."""

import math

import numpy as np
import pytest

from src.routes import cog_tile_router
from src.services import stored_units
from src.services.isdasoil_service import S3_BASE
from src.tools.display_layer import STYLE_PRESETS

FAO = "https://storage.googleapis.com/fao-gismgr-wapor-3-data/DATA/WAPOR-3/MAPSET/L2-AETI-D/WAPOR-3.L2-AETI-D.2026-11-D1.tif"


def _shade(style, url, stored, scale=1.0, offset=0.0) -> float:
    """Where on its colour scale (0 to 1) a stored number comes out."""
    low, high = map(float, STYLE_PRESETS[style]["rescale"].split(","))
    return float(np.clip((stored_units.real(url, np.float32(stored), scale, offset) - low) / (high - low), 0, 1))


@pytest.mark.parametrize("style, soil, stored, in_real_units", [
    ("soil_nitrogen", "nitrogen_total", 89, math.expm1(0.89)), ("soil_ph", "ph", 55, 5.5), ("soil_phosphorus", "phosphorous_extractable", 23, math.expm1(2.3)),
    ("soil_potassium", "potassium_extractable", 46, math.expm1(4.6)), ("soil_organic_carbon", "carbon_organic", 30, math.expm1(3.0)),
    ("soil_clay", "clay_content", 37, 37.0), ("soil_sand", "sand_content", 41, 41.0)])
def test_a_soil_map_is_coloured_by_what_its_numbers_mean(style, soil, stored, in_real_units):
    url = f"{S3_BASE}/{soil}/{soil}.tif"
    assert stored_units.soil_property(url) == soil
    assert float(stored_units.real(url, np.float32(stored), 1.0, 0.0)) == pytest.approx(in_real_units, rel=1e-5)
    less, here, more = (_shade(style, url, number) for number in (stored * 0.8, stored, stored * 1.2))
    assert 0 < less < here < more <= 1  # before, every place had one and the same colour


def test_any_other_file_says_itself_how_it_is_packed():
    assert stored_units.soil_property(FAO) is None
    assert float(stored_units.real(FAO, np.float32(45), 0.1, 0.0)) == pytest.approx(4.5)
    assert _shade("evapotranspiration", FAO, 12, 0.1) == pytest.approx(0.12) and _shade("evapotranspiration", FAO, 45, 0.1) == pytest.approx(0.45)
    assert _shade("soil_moisture", "x.tif", 588, 0.001) == pytest.approx(0.588)  # 58.8 % of what the soil can hold
    assert float(stored_units.real("mundi-layer:L1", np.float32(0.61), 1.0, 0.0)) == pytest.approx(0.61)


def test_water_is_blue_and_dry_land_red_on_a_water_map():
    assert cog_tile_router.INDEX_COLORMAPS["ndwi"] == STYLE_PRESETS["ndwi"]["colormap"]
    colours = cog_tile_router._colormap_lut(cog_tile_router.INDEX_COLORMAPS["ndwi"])
    dry, water = colours[10].astype(int), colours[245].astype(int)
    assert water[2] > water[0] + 50 and dry[0] > dry[2] + 50

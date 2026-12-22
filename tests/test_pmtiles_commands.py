import json
import math
import shutil
import subprocess

import pytest

from src.postgis_tiles import MVT_LAYER_NAME
from src.upload.pmtiles import (
    _build_flatgeobuf_reproject_command,
    _build_tippecanoe_pmtiles_command,
    _make_tiles,
)


def test_uploaded_vector_pmtiles_commands_force_expected_mvt_layer_name():
    reproject_cmd = _build_flatgeobuf_reproject_command(
        output_path="/tmp/reprojected.fgb",
        ogr_source="/tmp/input.geojson",
        dataset_layer=None,
    )
    tippecanoe_cmd = _build_tippecanoe_pmtiles_command(
        output_path="/tmp/output.pmtiles",
        input_path="/tmp/reprojected.fgb",
    )

    assert reproject_cmd[reproject_cmd.index("-nln") + 1] == MVT_LAYER_NAME
    assert tippecanoe_cmd[tippecanoe_cmd.index("-l") + 1] == MVT_LAYER_NAME


def test_tippecanoe_command_can_force_high_zoom_for_drone_h3_layers():
    tippecanoe_cmd = _build_tippecanoe_pmtiles_command(
        output_path="/tmp/output.pmtiles",
        input_path="/tmp/reprojected.fgb",
        maxzoom=20,
    )

    assert "-zg" not in tippecanoe_cmd
    assert tippecanoe_cmd[tippecanoe_cmd.index("-z") + 1] == "20"


def test_tippecanoe_command_clamps_unbounded_high_zoom():
    tippecanoe_cmd = _build_tippecanoe_pmtiles_command(
        output_path="/tmp/output.pmtiles",
        input_path="/tmp/reprojected.fgb",
        maxzoom=99,
    )

    assert tippecanoe_cmd[tippecanoe_cmd.index("-z") + 1] == "22"


FARM, NEXT_FARM, FAR_FARM = (30.0619, -1.9441), (30.0585, -1.9097), (29.6, -2.5)  # 3.8 km and 80 km from the first


@pytest.mark.skipif(not (shutil.which("tippecanoe") and shutil.which("ogr2ogr")), reason="needs tippecanoe and GDAL")
@pytest.mark.asyncio
@pytest.mark.parametrize("name,places", [
    ("one phone photo", [FARM]), ("two photos of one plant", [FARM, FARM]),
    ("two farms", [FARM, NEXT_FARM]), ("farms in two districts", [FARM, NEXT_FARM, FAR_FARM]),
])
async def test_places_are_drawn_where_they_are(tmp_path, name, places):
    """The dot of one photo stood 158 m off, and those of two farms 70 km apart 3.9 km off (found 2026-12-22)."""
    source, flat, tiles = tmp_path / "places.geojson", tmp_path / "places.fgb", tmp_path / "places.pmtiles"
    source.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"n": i}, "geometry": {"type": "Point", "coordinates": at}} for i, at in enumerate(places)]}))
    subprocess.run(_build_flatgeobuf_reproject_command(output_path=str(flat), ogr_source=str(source)), check=True, capture_output=True)
    await _make_tiles(str(flat), str(tiles))

    drawn = json.loads(subprocess.run(["ogr2ogr", "-f", "GeoJSON", "-t_srs", "EPSG:4326", "-nlt", "PROMOTE_TO_MULTI", "/vsistdout/", str(tiles)],
                                      check=True, capture_output=True, text=True).stdout)["features"]
    assert len(drawn) == len(places)
    for feature in drawn:
        (lon, lat), (true_lon, true_lat) = feature["geometry"]["coordinates"][0], places[int(feature["properties"]["n"])]
        off = math.hypot((lon - true_lon) * 111_320, (lat - true_lat) * 110_574)
        assert off < 1, f"{name}: drawn {off:.0f} m from where it is"


def test_only_places_are_kept_that_close():
    """A shape is in every tile it covers: a country kept at zoom 14 would never finish."""
    shapes = _build_tippecanoe_pmtiles_command(output_path="o", input_path="i")
    assert "-zg" in shapes and not [part for part in shapes if "smallest-maximum-zoom-guess" in part]

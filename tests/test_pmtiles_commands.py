import asyncio
import json
import math
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from src.postgis_tiles import MVT_LAYER_NAME
from src.services import h3_layer_persistence
from src.services.h3_layer_persistence import _for_own_zooms
from src.upload import pmtiles
from src.upload.models import MetadataUpdates
from src.upload.pmtiles import (
    _build_flatgeobuf_reproject_command,
    _build_tippecanoe_pmtiles_command,
    _make_tiles,
    _tiles_of_lines,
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


# Roger, 2026-12-24, of a sector's map that took thirteen seconds: "we need to remove what's slow down the system"
def _hexagons_of(size: int, count: int) -> list[dict]:
    wide = 0.02 / 2 ** (size - 8)
    ring = [[30 + wide * math.cos(math.radians(a)), -2 + wide * math.sin(math.radians(a))] for a in range(0, 361, 60)]
    return [{"type": "Feature", "properties": {"h3_resolution": size, "n": n},
             "geometry": {"type": "Polygon", "coordinates": [[[x + 2 * n * wide, y] for x, y in ring]]}} for n in range(count)]


BANDS = [{"h3_resolution": 8, "minzoom": 0.0, "maxzoom": 11.5}, {"h3_resolution": 9, "minzoom": 11.5, "maxzoom": 13.0},
         {"h3_resolution": 10, "minzoom": 13.0, "maxzoom": 24.0}]


def test_a_hexagon_goes_into_the_tiles_of_the_zooms_it_is_drawn_at_and_one_on_either_side():
    features = [_hexagons_of(size, 1)[0] for size in (8, 9, 10)]
    zooms = [one["tippecanoe"] for one in _for_own_zooms(features, BANDS, 14)]
    assert zooms == [{"minzoom": 0, "maxzoom": 12}, {"minzoom": 10, "maxzoom": 13}, {"minzoom": 12, "maxzoom": 14}]
    assert all("tippecanoe" not in one for one in features)  # what the table is made of stays as it was
    # a size that is drawn only beyond the last tiles lies in the last ones: the map enlarges them
    assert next(_for_own_zooms(features[2:], [{**BANDS[2], "minzoom": 17.5}], 14))["tippecanoe"] == {"minzoom": 14, "maxzoom": 14}


@pytest.mark.skipif(not (shutil.which("tippecanoe") and shutil.which("ogr2ogr")), reason="needs tippecanoe and GDAL")
@pytest.mark.asyncio
async def test_every_hexagon_is_there_at_every_zoom_its_size_is_drawn_at(tmp_path):
    features = [one for size, count in ((8, 4), (9, 8), (10, 16)) for one in _hexagons_of(size, count)]
    lines, tiles = tmp_path / "drawn.geojsonl", tmp_path / "drawn.pmtiles"
    lines.write_text("".join(json.dumps(one) + "\n" for one in _for_own_zooms(features, BANDS, 14)))
    await _tiles_of_lines(str(lines), str(tiles), 14)
    for zoom in range(9, 15):
        drawn = json.loads(subprocess.run(["ogr2ogr", "-f", "GeoJSON", "-t_srs", "EPSG:4326", "-oo", f"ZOOM_LEVEL={zoom}", "/vsistdout/", str(tiles)],
                                          check=True, capture_output=True, text=True).stdout)["features"]
        there = {(int(one["properties"]["h3_resolution"]), int(one["properties"]["n"])) for one in drawn}
        for band in BANDS:
            if band["minzoom"] < zoom + 1 and band["maxzoom"] > zoom:
                size = band["h3_resolution"]
                assert {n for s, n in there if s == size} == set(range({8: 4, 9: 8, 10: 16}[size])), f"size {size} at zoom {zoom}"
    with pytest.raises(Exception, match="tippecanoe command failed"):
        await _tiles_of_lines(str(tmp_path / "missing.geojsonl"), str(tmp_path / "none.pmtiles"), 14)


@pytest.mark.asyncio
@pytest.mark.parametrize("lines_path", [None, "/tmp/drawn.geojsonl"])
async def test_the_table_and_the_tiles_of_a_drawn_map_are_made_together_and_an_upload_one_after_the_other(monkeypatch, lines_path):
    going, most, asked = 0, 0, {}

    async def at_work(result):
        nonlocal going, most
        going += 1
        most = max(most, going)
        await asyncio.sleep(0.02)
        going -= 1
        return result

    async def info(*args, **kwargs):
        return SimpleNamespace(bounds=[0, 0, 1, 1], geometry_type="polygon", feature_count=3, metadata_updates=MetadataUpdates())

    async def table(**kwargs):
        return await at_work(SimpleNamespace(key="k.parquet", size_bytes=1, compression="zstd", crs="EPSG:4326"))

    async def make(*args, **kwargs):
        asked.update(kwargs)
        return await at_work("k.pmtiles")

    monkeypatch.setattr(pmtiles, "get_layer_bounds_and_metadata", info)
    monkeypatch.setattr(pmtiles, "generate_geoparquet_from_ogr_source", table)
    monkeypatch.setattr(pmtiles, "generate_pmtiles_from_ogr_source", make)
    done = await pmtiles.process_vector_layer_common("L1", "/tmp/a.geojson", "Plants", "U1", "P1", tippecanoe_maxzoom=14, lines_path=lines_path)
    assert (done.pmtiles_key, done.metadata.pmtiles_key, done.metadata.geoparquet_key) == ("k.pmtiles", "k.pmtiles", "k.parquet")
    assert asked["lines_path"] == lines_path and most == (2 if lines_path else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("drawn_at", [(), BANDS])
async def test_a_saved_map_hands_on_its_lines_only_when_it_says_which_size_is_drawn_when(monkeypatch, drawn_at):
    handed = {}

    async def process(layer_id, path, *args, lines_path=None, **kwargs):
        with open(path, encoding="utf-8") as table:
            handed["table"] = json.load(table)["features"]
        if lines_path:
            with open(lines_path, encoding="utf-8") as lines:
                handed["lines"] = [json.loads(line) for line in lines]
        return SimpleNamespace(pmtiles_key=None)  # no tiles: nothing is written to the database

    monkeypatch.setattr(h3_layer_persistence, "process_vector_layer_common", process)
    features = [_hexagons_of(size, 1)[0] for size in (8, 9, 10)]
    with pytest.raises(RuntimeError, match="PMTiles generation failed"):
        await h3_layer_persistence.save_analysis_layer(
            feature_collection={"type": "FeatureCollection", "features": features}, user_uuid="U1", map_id="M1", project_id="P1",
            layer_name="Plants", maxzoom=14, metadata={}, style_for=lambda _: [], drawn_at=drawn_at)
    assert handed["table"] == features
    assert ("lines" in handed) == bool(drawn_at)
    if drawn_at:
        assert [one.pop("tippecanoe") for one in handed["lines"]] == [
            {"minzoom": 0, "maxzoom": 12}, {"minzoom": 10, "maxzoom": 13}, {"minzoom": 12, "maxzoom": 14}]
        assert handed["lines"] == features

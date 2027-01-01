"""The fields a person uploaded are measured when asked, by the cards' rule (src/services/uploaded_fields.py)."""

import contextlib
import json
import uuid
from datetime import date

import numpy as np
import pytest

from src.database.pool import async_conn
from src.services import satellite_view, uploaded_fields


def _square(west, south, side=0.002):
    return {"type": "Polygon", "coordinates": [[[west, south], [west + side, south], [west + side, south + side], [west, south + side], [west, south]]]}


FILE = {"type": "FeatureCollection", "features": [
    {"type": "Feature", "properties": {"Name": "Top terrace"}, "geometry": _square(29.50, -2.00)},
    {"type": "Feature", "properties": {"Name": "Valley"}, "geometry": _square(29.505, -2.005)},
    {"type": "Feature", "properties": {"Name": "the well"}, "geometry": {"type": "Point", "coordinates": [29.5, -2.0]}},
    {"type": "Feature", "properties": {}, "geometry": _square(29.508, -2.0)},
]}


@pytest.fixture
async def upload(monkeypatch, tmp_path):
    """One map with one uploaded file of three fields and a well, and somebody else's map with another."""
    (tmp_path / "fields.geojson").write_text(json.dumps(FILE))

    class Files:
        @contextlib.asynccontextmanager
        async def layer_filename(self, layer_id):
            yield str(tmp_path / "fields.geojson")

    monkeypatch.setattr(uploaded_fields, "layer_cache", Files)
    greens = {29.50: 0.71, 29.505: 0.32, 29.508: None}

    def said(bbox, outlines, newest=None):
        out = {}
        for key, outline in outlines.items():
            green = greens[round(outline["coordinates"][0][0][0], 3)]
            out[key] = satellite_view.FieldWords(f"words {green}", None, figure=f"{green:.2f}", day=date(2026, 12, 20)) if green else \
                satellite_view.FieldWords(None, None, note=satellite_view.NOT_ALL_SEEN)
        return out

    asked = []
    monkeypatch.setattr(satellite_view, "view", lambda bbox, today: asked.append(bbox))
    monkeypatch.setattr(satellite_view, "of_fields", said)
    owner = uuid.uuid4()
    async with async_conn("test") as conn:
        for letter in "ab":
            await conn.execute("INSERT INTO user_mundiai_projects (id, owner_uuid, maps, title) VALUES ($1, $2, $3, 'uploaded')", f"Pupload{letter}", owner, [f"Mupload{letter}"])
            await conn.execute("INSERT INTO user_mundiai_maps (id, project_id, owner_uuid, layers, title) VALUES ($1, $2, $3, $4, 'm')",
                               f"Mupload{letter}", f"Pupload{letter}", owner, [f"Lupload{letter}"])
            await conn.execute("INSERT INTO map_layers (layer_id, owner_uuid, name, type, s3_key, metadata) VALUES ($1, $2, $3, 'vector', 'uploads/x.geojson', '{}')",
                               f"Lupload{letter}", owner, f"Farm {letter}")
    yield asked
    async with async_conn("test") as conn:
        for table in ("map_layers", "user_mundiai_maps", "user_mundiai_projects"):
            await conn.execute(f"DELETE FROM {table} WHERE owner_uuid = $1", owner)


async def _told(**asked):
    async with async_conn("test") as conn:
        return json.loads(json.dumps(await uploaded_fields.figures(conn, "Puploada", **asked)))


@pytest.mark.anyio
async def test_each_field_has_its_own_name_size_figure_and_day(upload):
    told = await _told()
    assert [(f["parcel_name"], f["ndvi"], f["seen_on"]) for f in told["parcel_ndvi_stats"]] == [
        ("Top terrace", 0.71, "2026-12-20"), ("Valley", 0.32, "2026-12-20"), ("Field 4", None, None)]
    assert told["parcel_ndvi_stats"][2]["says"] == satellite_view.NOT_ALL_SEEN  # cloudy is said, and is no zero
    assert all(f["area_ha"] == pytest.approx(4.92, abs=0.05) for f in told["parcel_ndvi_stats"])
    assert {f["file"] for f in told["parcel_ndvi_stats"]} == {"Farm a"}


@pytest.mark.anyio
@pytest.mark.parametrize("asked, names", [
    ({"name": "valley"}, ["Valley"]), ({"name": "farm"}, ["Top terrace", "Valley", "Field 4"]), ({"layer_id": "Luploadb"}, []), ({"name": "nowhere"}, []),
])
async def test_a_field_is_found_by_its_name_or_its_files_and_never_on_another_map(upload, asked, names):
    told = await _told(**asked)
    assert [f["parcel_name"] for f in told["parcel_ndvi_stats"]] == names
    assert names or told["message"]


@pytest.mark.anyio
async def test_fields_too_far_apart_are_said(upload, monkeypatch):
    monkeypatch.setattr(satellite_view, "too_wide", lambda bbox: "too wide")
    told = await _told()
    assert not upload and "too far apart" in told["note"] and {f["ndvi"] for f in told["parcel_ndvi_stats"]} == {None}
    assert np.isfinite([f["area_ha"] for f in told["parcel_ndvi_stats"]]).all()

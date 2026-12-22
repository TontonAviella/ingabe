"""Field outlines from taps, end to end (src/routes/field_tap_routes.py): the switch, the rights checks (get_layer /
edit_layer), the farm-project gate, a prepared photo's manifest and window in real object storage, and the kept
outlines. The tap model is replaced by RecordedShapeModel (test_field_taps.py), which answers in the shapes the
real export returns."""

from __future__ import annotations

import io
import json
import os
import uuid

import asyncpg
import numpy as np
import pytest

from src.database.pool import _build_postgres_url
from src.dependencies.session import ServiceUserContext, verify_session_required
from src.services import (
    count_check,
    drone_plots,
    farm_records,
    field_checks,
    field_flights,
    field_prepare,
    field_taps,
    my_crop,
    photo_plots,
    plant_finder,
    plot_corrections,
)
from src.services.test_field_taps import CRS, GRID, NORTH, WEST, WINDOW_ARRAY, RecordedShapeModel, _tap
from src.utils import get_bucket_name, get_s3_client
from src.wsgi import app

RUN_TAG = uuid.uuid4().hex[:6]
EDITOR, VIEWER = str(uuid.uuid4()), str(uuid.uuid4())


async def _admin():
    conn = await asyncpg.connect(_build_postgres_url())
    await conn.execute("SELECT set_config('app.user_id', '', false)")  # seeding: the admin branch of RLS
    return conn


def _store_folder(key: str) -> str:
    return os.path.dirname(field_taps.manifest_key(key))


@pytest.fixture
async def photo():
    """A project (owner, one editor, one viewer) whose map shows a drone photo layer; prepared for taps when asked
    (the manifest and the one window the taps land on, in object storage)."""
    made = []

    async def make(industry="agriculture", prepared=True):
        owner, tag = str(uuid.uuid4()), f"{RUN_TAG}{len(made)}"
        ids = {"owner": owner, "project": f"PT{tag}"[:12], "map": f"MT{tag}"[:12], "layer": f"LT{tag}"[:12],
               "key": f"test/field_taps/{tag}.tif"}
        conn = await _admin()
        try:
            await conn.execute(
                "INSERT INTO user_mundiai_projects (id, owner_uuid, editor_uuids, viewer_uuids, title, industry) "
                "VALUES ($1, $2::uuid, ARRAY[$3::uuid], ARRAY[$4::uuid], 'field taps test', $5)",
                ids["project"], owner, EDITOR, VIEWER, industry)
            await conn.execute(
                "INSERT INTO user_mundiai_maps (id, project_id, owner_uuid, title, layers) "
                "VALUES ($1, $2, $3::uuid, 'field taps test', ARRAY[$4])", ids["map"], ids["project"], owner,
                ids["layer"])
            await conn.execute(
                "INSERT INTO map_layers (layer_id, owner_uuid, name, type, metadata, source_map_id) "
                "VALUES ($1, $2::uuid, 'farm photo', 'raster', $3::jsonb, $4)",
                ids["layer"], owner, json.dumps({"cog_key": ids["key"], "cog_status": "ready", "band_count": 3}),
                ids["map"])
        finally:
            await conn.close()
        if prepared:
            store, bucket = get_s3_client(), get_bucket_name()
            store.put_object(Bucket=bucket, Key=field_taps.manifest_key(ids["key"]),
                             Body=json.dumps(field_taps.manifest(CRS, WEST, NORTH, sorted(GRID.windows))).encode())
            raw = io.BytesIO()
            np.save(raw, WINDOW_ARRAY)
            store.put_object(Bucket=bucket, Key=field_taps.window_key(ids["key"], (1, 0)), Body=raw.getvalue())
        made.append(ids)
        return ids

    yield make
    conn = await _admin()
    store, bucket = get_s3_client(), get_bucket_name()
    try:
        for ids in made:
            await conn.execute("DELETE FROM map_layers WHERE layer_id = $1", ids["layer"])
            await conn.execute("DELETE FROM user_mundiai_maps WHERE id = $1", ids["map"])
            await conn.execute("DELETE FROM user_mundiai_projects WHERE id = $1", ids["project"])
            # the next test's photo has the same key and its project the same id: neither this one's file, nor what was read
            # in it, nor its farm's documents may be its own
            for folder in (_store_folder(ids["key"]), f"{farm_records._STORE_PREFIX}/{ids['project']}"):
                for item in store.list_objects_v2(Bucket=bucket, Prefix=folder + "/").get("Contents", []):
                    store.delete_object(Bucket=bucket, Key=item["Key"])
            for key in (ids["key"], field_flights.file_day_key(ids["key"])):
                store.delete_object(Bucket=bucket, Key=key)
    finally:
        await conn.close()


@pytest.fixture
def taps_on(monkeypatch):
    """The switch on and the recorded model instead of the stored export."""
    monkeypatch.setenv("FIELD_TAPS", "1")
    model = RecordedShapeModel()

    async def recorded_model(s3, bucket):
        return model

    monkeypatch.setattr(field_taps, "_tap_model", recorded_model)
    monkeypatch.setattr(field_prepare, "ensure", lambda key, cog_key: {"state": "waiting"})  # else the heavy work starts
    monkeypatch.setattr(field_taps, "_windows", type(field_taps._windows)())
    yield model
    app.dependency_overrides.pop(verify_session_required, None)


def _as(user: str) -> None:
    app.dependency_overrides[verify_session_required] = lambda: ServiceUserContext(user)


def _json(*taps, pick=None):
    return {"taps": [{"lon": t.lon, "lat": t.lat, "add": t.add} for t in taps], "pick": pick}


@pytest.mark.anyio
async def test_with_the_switch_off_no_route_exists(client, photo, monkeypatch):
    monkeypatch.delenv("FIELD_TAPS", raising=False)
    ids = await photo()
    _as(ids["owner"])
    base = f"/api/layer/{ids['layer']}/field-taps"
    try:
        answers = [await client.get(base), await client.post(f"{base}/outline", json=_json(_tap(60, 10))),
                   await client.post(f"{base}/kept", json=_json(_tap(60, 10), pick=0)),
                   await client.post(f"{base}/turned-down", json={**_json(_tap(60, 10)), "reason": "closed"}),
                   await client.post(f"{base}/moved-line", json={"first_tap": {"lon": 30, "lat": -2},
                                                                 "moved": [[30, -2], [30.1, -2], [30.1, -1.9]]}),
                   await client.delete(f"{base}/kept/abc"),
                   await client.post(f"{base}/kept/abc/my-crop", json={"crop": [], "other": []})]
    finally:
        app.dependency_overrides.pop(verify_session_required, None)
    assert [a.status_code for a in answers] == [404] * 7
    # Checked before the body is read: bad JSON, signed out, still 404 (not a 422 showing the route exists).
    malformed = await client.post(f"{base}/outline", content=b"{", headers={"Content-Type": "application/json"})
    assert malformed.status_code == 404


@pytest.mark.anyio
async def test_a_tap_is_outlined_corrected_kept_and_removed(client, photo, taps_on):
    ids = await photo()
    base = f"/api/layer/{ids['layer']}/field-taps"
    _as(ids["owner"])
    state = (await client.get(base)).json()
    assert state["prepared"] is True and state["windows"] == 4 and state["kept"] == []
    assert state["measured"] == field_taps.MEASURED and state["max_corrections"] == field_taps.MAX_CORRECTIONS

    three = await client.post(f"{base}/outline", json=_json(_tap(60, 10)))
    assert three.status_code == 200, three.text
    assert [o["choice"] for o in three.json()["outlines"]] == [0, 1, 2]
    assert three.json()["outlines"][0]["geometry"]["type"] == "Polygon"
    assert three.json()["left_out"] == 0  # none of these choices runs along the window's border

    no_pick = await client.post(f"{base}/outline", json=_json(_tap(60, 10), _tap(70, 10)))
    assert no_pick.status_code == 422 and "Pick one" in no_pick.json()["detail"]
    corrected = await client.post(f"{base}/outline", json=_json(_tap(60, 10), _tap(70, 10), pick=0))
    assert [o["choice"] for o in corrected.json()["outlines"]] == [0]
    assert corrected.json()["outlines"][0]["area_ha"] > three.json()["outlines"][0]["area_ha"]

    kept = await client.post(f"{base}/kept", json=_json(_tap(60, 10), _tap(70, 10), pick=0))
    assert kept.status_code == 200, kept.text
    assert kept.json()["area_ha"] == corrected.json()["outlines"][0]["area_ha"] and kept.json()["corrections"] == 1
    # who kept it stays in the record: the answer to the keep is what the screen is shown, as in the state
    assert "kept_by" not in kept.json()
    # this photo is not marked as one the green rule was checked on: that is said once, and nothing is measured
    shown = (await client.get(base)).json()
    assert shown["cover_measured"] == field_taps.COVER_NOT_CHECKED and shown["cover_filling"] is False
    assert "green_cover" not in shown["kept"][0]
    assert [k["id"] for k in (await client.get(base)).json()["kept"]] == [kept.json()["id"]]

    square = [[t.lon, t.lat] for t in (_tap(50, 0), _tap(72, 0), _tap(72, 20), _tap(50, 20))]
    first = {"lon": _tap(60, 10).lon, "lat": _tap(60, 10).lat}
    measured = await client.post(f"{base}/moved-line", json={"first_tap": first, "moved": square})
    assert measured.status_code == 200, measured.text
    crossed = await client.post(f"{base}/moved-line",
                                json={"first_tap": first, "moved": [square[0], square[2], square[1], square[3]]})
    # a line that crosses itself is tidied, never handed back to the reader to repair: the piece around the first
    # tap comes back as the outline to draw, smaller than the square
    assert crossed.status_code == 200 and crossed.json()["tidied"] is True
    assert 0 < crossed.json()["area_ha"] < measured.json()["area_ha"] and measured.json()["tidied"] is False
    drawn = {**_json(_tap(60, 10), pick=0), "moved": square}
    again = await client.post(f"{base}/kept", json=drawn)  # the same land as the one just kept
    assert again.status_code == 422, again.text
    assert again.json()["detail"] == "This land is in Field 1 already. Move that field's line first, or remove it."
    assert (await client.delete(f"{base}/kept/{kept.json()['id']}")).status_code == 200
    by_hand = await client.post(f"{base}/kept", json=drawn)
    assert by_hand.status_code == 200, by_hand.text
    assert by_hand.json()["by_hand"] is True and by_hand.json()["area_ha"] == measured.json()["area_ha"]
    assert "cut_by" not in by_hand.json()  # it has its land to itself

    turned = await client.post(f"{base}/turned-down", json={**_json(_tap(60, 10)), "reason": "none_of_these"})
    assert turned.status_code == 200, turned.text
    assert turned.json()["reason"] == "none_of_these" and "turned_down_by" not in turned.json()
    assert (await client.post(f"{base}/turned-down", json={**_json(_tap(60, 10)), "reason": "bored"})).status_code == 422
    state = (await client.get(base)).json()
    assert state["turned_down"] == 1 and len(state["kept"]) == 1

    assert (await client.delete(f"{base}/kept/nope")).status_code == 404
    assert (await client.delete(f"{base}/kept/{by_hand.json()['id']}")).status_code == 200
    assert (await client.get(base)).json()["kept"] == []


def _ring(east, south, wide=20, high=20):
    """A rectangle's corners, in metres from the prepared photo's north-west corner."""
    return [[t.lon, t.lat] for t in (_tap(east, south), _tap(east + wide, south), _tap(east + wide, south + high), _tap(east, south + high))]


@pytest.mark.anyio
async def test_a_kept_fields_line_is_moved_and_a_field_is_drawn_by_the_person(client, photo, taps_on):
    ids = await photo()
    base = f"/api/layer/{ids['layer']}/field-taps"
    _as(ids["owner"])
    kept = (await client.post(f"{base}/kept", json=_json(_tap(60, 10), pick=0))).json()
    line = f"{base}/kept/{kept['id']}/line"
    # the size of the moved line is read before it is kept, from the outline that is on the map
    sized = await client.post(f"{base}/moved-line", json={"was": kept["geometry"], "moved": _ring(62, 0)})
    assert sized.status_code == 200, sized.text
    moved = await client.put(line, json={"moved": _ring(62, 0)})
    assert moved.status_code == 200, moved.text
    assert (moved.json()["id"], moved.json()["number"]) == (kept["id"], kept["number"])
    assert moved.json()["area_ha"] == sized.json()["area_ha"] and moved.json()["by_hand"] is True and "moved_by" not in moved.json()
    away = await client.put(line, json={"moved": _ring(300, 300)})
    assert away.status_code == 422 and "no longer touches" in away.json()["detail"]
    assert (await client.put(f"{base}/kept/nope/line", json={"moved": _ring(62, 0)})).status_code == 404
    assert (await client.post(f"{base}/moved-line", json={"moved": _ring(62, 0)})).status_code == 422  # moved from what?
    # an outline that is no outline is refused as it comes in: a corner off the globe, a line of three points, too many
    ring = kept["geometry"]["coordinates"][0]
    for bad in ([[*ring[:-1], [200, -2], ring[0]]], [ring[:3]], [[ring[0]] * 5_001], []):
        was = {"type": "Polygon", "coordinates": bad}
        assert (await client.post(f"{base}/moved-line", json={"was": was, "moved": _ring(62, 0)})).status_code == 422

    # drawn with no pick, over the edge of the first: it ends where that one begins, and is told so once
    drawn = await client.post(f"{base}/kept", json={**_json(_tap(90, 10)), "moved": _ring(78, 0, wide=27)})
    assert drawn.status_code == 200, drawn.text
    assert drawn.json()["by_hand"] is True and drawn.json()["number"] == 2 and "model_geometry" not in drawn.json()
    assert drawn.json()["cut_by"] == 1 and drawn.json()["area_ha"] == pytest.approx(0.046, abs=0.001)  # 82 to 105 m
    rows = (await client.get(base)).json()["kept"]
    assert [row["area_ha"] for row in rows] == [moved.json()["area_ha"], drawn.json()["area_ha"]]
    assert not any("cut_by" in row for row in rows)
    _as(VIEWER)
    assert (await client.put(line, json={"moved": _ring(60, 0)})).status_code in (403, 404)
    measuring = {"was": kept["geometry"], "moved": _ring(62, 0)}
    assert (await client.post(f"{base}/moved-line", json=measuring)).status_code in (403, 404)  # work for a line they cannot keep


@pytest.fixture
def found_plots(client):
    """Two plots Ingabe found on a photo: Plot 1 in its first 20 m, Plot 2 from 40 m to 60 m east. Gives the plots as every
    answer and download has them, by what each is called."""
    kept = []

    def find(ids):
        features = [{"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [[*_ring(east, 0), _ring(east, 0)[0]]]},
                     "properties": {"number": number, "name": None, "area_ha": 0.04, "greenness": 0.1, "bare_share": 0.1,
                                    "group": drone_plots.UNKNOWN, "confidence": 0.5, "lon": 30.0, "lat": -2.0}}
                    for number, east in ((1, 0), (2, 40))]
        found = drone_plots.PlotSet(geojson={"type": "FeatureCollection", "features": features}, found_at=RUN_TAG, seconds=1.0,
                                    source="found", read_m_per_px=0.5)
        get_s3_client().put_object(Bucket=get_bucket_name(), Key=drone_plots._store_key(ids["key"]), Body=drone_plots._to_json(found))
        checks = (field_checks.plot_set_id(ids["key"], found), field_checks.outlined_set_id(ids["key"], ids["layer"]))
        kept.extend([drone_plots._store_key(ids["key"]), plot_corrections._key(ids["key"], ids["layer"], RUN_TAG),
                     *(field_checks._key(ids["project"], plot_set) for plot_set in checks)])

        async def plots():
            answer = await client.get(f"/api/layer/{ids['layer']}/plots.geojson")
            assert answer.status_code == 200, answer.text
            return {f["properties"]["tag"]: f["properties"] for f in answer.json()["features"]}

        return plots

    yield find
    for key in kept:
        get_s3_client().delete_object(Bucket=get_bucket_name(), Key=key)


@pytest.mark.anyio
async def test_a_person_puts_the_plots_ingabe_found_right(client, photo, taps_on, found_plots):
    ids = await photo()
    plots = found_plots(ids)
    plot = f"/api/layer/{ids['layer']}/plots"
    _as(VIEWER)
    assert (await client.patch(f"{plot}/1", json={"off": True})).status_code in (403, 404)
    _as(ids["owner"])
    assert list(await plots()) == ["1", "2"]
    assert (await client.patch(f"{plot}/1", json={"off": True})).status_code == 200
    assert list(await plots()) == ["2"]  # no field, so in no download and no answer
    assert (await client.post(f"{plot}/1/check", json={"crop": "beans"})).status_code == 404  # nothing is said of it either
    assert (await client.patch(f"{plot}/1", json={"off": False})).status_code == 200
    moved = await client.patch(f"{plot}/2", json={"line": _ring(40, 0, wide=10), "name": "Kwa Mama"})
    assert moved.status_code == 200, moved.text
    now = await plots()
    # the photo itself is not in this store: the person's line holds all the same, with nothing measured inside it
    assert now["Kwa Mama"]["area_ha"] == pytest.approx(0.02, rel=0.05) and now["Kwa Mama"]["greenness"] is None
    assert now["1"]["area_ha"] == 0.04
    assert (await client.patch(f"{plot}/2", json={"line": None, "name": None})).status_code == 200
    assert (await plots())["2"]["area_ha"] == 0.04
    away = await client.patch(f"{plot}/2", json={"line": _ring(300, 300)})
    assert away.status_code == 422 and "no longer touches" in away.json()["detail"]
    assert (await client.patch(f"{plot}/2", json={"name": "Plot 9"})).status_code == 422
    assert (await client.patch(f"{plot}/9", json={"off": True})).status_code == 404
    # what grows there is said, and taken off again
    said = await client.post(f"{plot}/2/check", json={"crop": "beans"})
    assert said.status_code == 200 and said.json()["checks"] == 1, said.text
    assert (await client.post(f"{plot}/2/check", json={"crop": None})).json()["checks"] == 0


@pytest.mark.anyio
@pytest.mark.parametrize("pick", [None, 0], ids=["drawn", "from a tap"])
async def test_a_field_among_the_plots_has_its_own_land_name_and_crop_and_gives_the_land_back(client, photo, taps_on, found_plots,
                                                                                              monkeypatch, pick):
    from src.services import drone_vision

    monkeypatch.setattr(drone_vision, "closeup_of_plot", lambda url, feature: b"jpg")
    ids = await photo()
    plots = found_plots(ids)
    plot, taps = f"/api/layer/{ids['layer']}/plots", f"/api/layer/{ids['layer']}/field-taps"
    _as(ids["owner"])
    # from the middle of Plot 1 over the whole of Plot 2: that plot is this field now
    drawn = await client.post(f"{taps}/kept", json={**_json(_tap(60, 10), pick=pick), "moved": _ring(10, 0, wide=51)})
    assert drawn.status_code == 200, drawn.text
    assert sorted(await plots()) == ["1", "Field 1"]
    # its line moved back off it: Plot 2 is there again, and Plot 1 has the half beside the field
    assert (await client.put(f"{taps}/kept/{drawn.json()['id']}/line", json={"moved": _ring(10, 0, wide=25)})).status_code == 200
    now = await plots()
    assert {tag: props["area_ha"] for tag, props in now.items()} == {
        "1": pytest.approx(0.02, abs=0.001), "2": 0.04, "Field 1": pytest.approx(0.05, abs=0.001)}

    # one name for one piece of land, whichever kind it is
    name = f"{taps}/kept/{drawn.json()['id']}/name"
    assert (await client.patch(f"{plot}/2", json={"name": "Kwa Mama"})).status_code == 200
    refused = await client.put(name, json={"name": "kwa mama"})
    assert refused.status_code == 422 and refused.json()["detail"] == "Plot 2 already has this name."
    assert (await client.put(name, json={"name": "Nursery"})).status_code == 200
    refused = await client.patch(f"{plot}/1", json={"name": "nursery"})
    assert refused.status_code == 422 and refused.json()["detail"] == "Field 1 already has this name."

    # what grows in the field is one answer, whether said among the plots or in Fields
    said = await client.post(f"{plot}/{drone_plots.FIELDS_FROM + 1}/check", json={"crop": "beans", "also": ["maize"]})
    assert said.status_code == 200, said.text
    (field,) = (await client.get(taps)).json()["kept"]
    assert field["facts"]["crops"] == ["beans", "maize"] and field["facts"]["name"] == "Nursery · field 1"

    assert (await client.delete(f"{taps}/kept/{field['id']}")).status_code == 200
    assert {tag: props["area_ha"] for tag, props in (await plots()).items()} == {"1": 0.04, "Kwa Mama": 0.04}


@pytest.mark.anyio
async def test_taps_that_cannot_be_answered_say_why(client, photo, taps_on):
    ids = await photo()
    base = f"/api/layer/{ids['layer']}/field-taps"
    _as(ids["owner"])
    off_grid = await client.post(f"{base}/outline", json=_json(_tap(10, 70)))
    assert off_grid.status_code == 422 and "not prepared" in off_grid.json()["detail"]
    far = await client.post(f"{base}/outline", json=_json(_tap(60, 10), _tap(125, 10), pick=1))
    assert far.status_code == 422 and "too far" in far.json()["detail"]
    too_many = await client.post(f"{base}/outline", json=_json(*[_tap(60, 10)] * (2 + field_taps.MAX_CORRECTIONS), pick=1))
    assert too_many.status_code == 422
    assert (await client.post(f"{base}/kept", json=_json(_tap(60, 10)))).status_code == 422


@pytest.mark.anyio
async def test_a_viewer_gets_outlines_but_cannot_keep_or_remove(client, photo, taps_on):
    ids = await photo()
    base = f"/api/layer/{ids['layer']}/field-taps"
    _as(VIEWER)
    assert (await client.post(f"{base}/outline", json=_json(_tap(60, 10)))).status_code == 200
    assert (await client.post(f"{base}/kept", json=_json(_tap(60, 10), pick=0))).status_code in (403, 404)
    refused = await client.post(f"{base}/turned-down", json={**_json(_tap(60, 10)), "reason": "closed"})
    assert refused.status_code in (403, 404)
    _as(EDITOR)
    kept = await client.post(f"{base}/kept", json=_json(_tap(60, 10), pick=0))
    assert kept.status_code == 200, kept.text
    _as(VIEWER)
    assert (await client.delete(f"{base}/kept/{kept.json()['id']}")).status_code in (403, 404)
    place = {"lon": _tap(60, 10).lon, "lat": _tap(60, 10).lat}
    counted = await client.post(f"{base}/kept/{kept.json()['id']}/my-crop",
                                json={"crop": [place] * 3, "other": [place] * 3})
    assert counted.status_code in (403, 404)  # counting a crop starts minutes of work: not for a viewer
    assert len((await client.get(base)).json()["kept"]) == 1
    _as(str(uuid.uuid4()))  # a stranger learns nothing
    assert (await client.get(base)).status_code in (403, 404)


@pytest.mark.anyio
async def test_a_photo_that_was_not_prepared_and_a_tower_project(client, photo, taps_on):
    plain = await photo(prepared=False)
    _as(plain["owner"])
    base = f"/api/layer/{plain['layer']}/field-taps"
    answer = (await client.get(base)).json()
    assert answer["prepared"] is False and answer["preparing"] == {"state": "waiting"}
    refused = await client.post(f"{base}/outline", json=_json(_tap(60, 10)))
    assert refused.status_code == 422 and "not prepared" in refused.json()["detail"]

    tower = await photo(industry="telecom")
    _as(tower["owner"])
    assert (await client.get(f"/api/layer/{tower['layer']}/field-taps")).status_code == 404


@pytest.mark.anyio
async def test_kept_fields_can_be_chosen_as_the_photos_plots_or_set_aside(client, photo, taps_on):
    ids = await photo()
    _as(ids["owner"])
    source = f"/api/layer/{ids['layer']}/plots/source"
    taps = f"/api/layer/{ids['layer']}/field-taps"

    async def chosen():
        conn = await _admin()
        try:
            return await conn.fetchval("SELECT metadata->>$2 FROM map_layers WHERE layer_id = $1", ids["layer"],
                                       photo_plots.PLOT_MAP_KEY)
        finally:
            await conn.close()

    # no field kept yet: the fields are not a source that can be chosen
    assert (await client.put(source, json={"source": photo_plots.FIELDS})).status_code == 400
    kept = await client.post(f"{taps}/kept", json=_json(_tap(60, 10), pick=0))
    assert kept.status_code == 200, kept.text
    # with a field kept, "found" is remembered as a choice: with nothing chosen the fields would be used
    assert (await client.put(source, json={"source": photo_plots.FOUND})).status_code == 200
    assert await chosen() == photo_plots.FOUND
    assert (await client.put(source, json={"source": photo_plots.FIELDS})).status_code == 200
    assert await chosen() == photo_plots.FIELDS
    # any other source is still looked up among the project's maps; this test photo has no outline on the map,
    # so that lookup stops where it always did ("the photo's outline is not known yet") and nothing is stored
    assert (await client.put(source, json={"source": "Lnotamap0000"})).status_code == 409
    assert await chosen() == photo_plots.FIELDS
    # once the last field is gone, choosing "found" clears the choice, as it did before fields existed
    assert (await client.delete(f"{taps}/kept/{kept.json()['id']}")).status_code == 200
    assert (await client.put(source, json={"source": photo_plots.FOUND})).status_code == 200
    assert await chosen() is None


@pytest.mark.anyio
async def test_only_my_crop_is_asked_for_a_kept_field_with_the_readers_taps(client, photo, taps_on, monkeypatch):
    ids = await photo()
    base = f"/api/layer/{ids['layer']}/field-taps"
    _as(ids["owner"])
    kept = (await client.post(f"{base}/kept", json=_json(_tap(60, 10), pick=0))).json()
    asked: list[tuple] = []
    answers = iter([{"working": True, "done": 1, "total": 4}, {"my_crop": 12, "other_plants": 3},
                    my_crop.TapProblem("A tap lies outside the field."), plant_finder.CannotCount("3 cm pixels only"),
                    my_crop.Busy("Other fields are being read right now.")])

    async def count(url, feature, s3, bucket, key, crop, other):
        asked.append((feature["geometry"], feature["properties"]["area_ha"], key, crop, other))
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(my_crop, "count", count)
    place = {"lon": _tap(60, 10).lon, "lat": _tap(60, 10).lat}
    body = {"crop": [place] * 3, "other": [place] * 3}
    url = f"{base}/kept/{kept['id']}/my-crop"
    assert (await client.post(url, json=body)).json() == {"working": True, "done": 1, "total": 4}
    assert (await client.post(url, json=body)).json() == {"my_crop": 12, "other_plants": 3}
    # the field's own outline and size are what is counted, and the taps go through as (lon, lat)
    assert asked[0][:3] == (kept["geometry"], kept["area_ha"], ids["key"])
    assert asked[0][3] == [(place["lon"], place["lat"])] * 3 == asked[0][4]
    for why in ("outside the field", "3 cm pixels only"):
        refused = await client.post(url, json=body)
        assert refused.status_code == 422 and why in refused.json()["detail"]
    busy = await client.post(url, json=body)
    assert busy.status_code == 503 and "being read" in busy.json()["detail"]
    # too few or too many taps of a sort, or a tap off the globe, never reach the counter; an unknown field is a 404
    for bad in ({"crop": [place] * 2, "other": [place] * 3}, {"crop": [place] * 3, "other": [place] * 11},
                {"crop": [{"lon": 30.0, "lat": 91.0}] * 3, "other": [place] * 3}):
        assert (await client.post(url, json=bad)).status_code == 422
    assert (await client.post(f"{base}/kept/nope/my-crop", json=body)).status_code == 404
    assert len(asked) == 5


@pytest.mark.anyio
async def test_a_count_is_checked_square_by_square_by_people_who_may_edit(client, photo, taps_on, monkeypatch):
    ids = await photo()
    base = f"/api/layer/{ids['layer']}/field-taps"
    _as(ids["owner"])
    kept = (await client.post(f"{base}/kept", json=_json(_tap(60, 10), pick=0))).json()
    asked: list[tuple] = []

    async def square(url, s3, sync_s3, bucket, key, layer_id, row):
        asked.append(("square", row["id"], layer_id))
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def keep(url, s3, sync_s3, bucket, key, layer_id, row, at, shown, wrong, missed, user_id):
        asked.append(("keep", row["id"], tuple(at), shown, list(wrong), list(missed), user_id))
        return {"here": {"app": 1, "you": 2, "wrong": 0, "missed": 1}}

    answers = iter([{"square": [4, 2], "plants": [[30.1, -1.9]], "app": 1},
                    count_check.CheckProblem("You have checked every part of this field where plants are counted."),
                    count_check.Busy("Other parts are being read right now. Try again in a minute.")])
    monkeypatch.setattr(count_check, "square", square)
    monkeypatch.setattr(count_check, "keep", keep)
    url = f"{base}/kept/{kept['id']}/count-check"
    assert (await client.get(url)).json()["checked"] is None
    assert (await client.post(f"{url}/square", json={})).json()["square"] == [4, 2]
    shown_all = await client.post(f"{url}/square", json={})
    assert shown_all.status_code == 422 and "every part" in shown_all.json()["detail"]
    assert (await client.post(f"{url}/square", json={})).status_code == 503
    mark = "0123456789abcdef"
    saved = await client.post(url, json={"square": [4, 2], "shown": mark, "wrong": [], "missed": [{"lon": 30.1, "lat": -1.9}]})
    assert saved.json()["here"]["you"] == 2
    assert asked[0] == ("square", kept["id"], ids["layer"])
    assert asked[-1] == ("keep", kept["id"], (4, 2), mark, [], [(30.1, -1.9)], ids["owner"])
    assert (await client.post(url, json={"square": [-1, 2], "shown": mark, "wrong": [], "missed": []})).status_code == 422
    assert (await client.post(f"{base}/kept/nope/count-check/square", json={})).status_code == 404
    _as(VIEWER)  # a viewer may read what was checked, not run the finder or keep a check
    assert (await client.get(url)).status_code == 200
    assert (await client.post(f"{url}/square", json={})).status_code in (403, 404)
    body = {"square": [4, 2], "shown": mark, "wrong": [], "missed": []}
    assert (await client.post(url, json=body)).status_code in (403, 404)


@pytest.mark.anyio
async def test_a_document_row_is_linked_to_a_field_by_a_person_never_by_its_number(client, photo, taps_on, monkeypatch):
    ids = await photo()
    base = f"/api/layer/{ids['layer']}/field-taps"
    _as(ids["owner"])
    kept = (await client.post(f"{base}/kept", json=_json(_tap(60, 10), pick=0))).json()
    # the lab called its sample by the same number the photo gave this field
    doc = farm_records.FarmDocument(
        id=f"d{uuid.uuid4().hex[:8]}", filename="lab.pdf", file_key="k", kind=farm_records.SOIL_REPORT, title=None,
        source="Lab", date=None, added_at="x",
        soil_samples=[farm_records.SoilSample(str(kept["number"]), None, None, 5.1, None, 0.1, 4.0, None, 0.2, None)])

    async def records(s3, bucket, project_id):
        return [doc]

    monkeypatch.setattr(farm_records, "load_records", records)
    (row,) = (await client.get(f"{base}/records")).json()["rows"]
    assert row["field"] is None and row["suggest"] == kept["number"] and row["suggest_id"] == kept["id"]
    assert (await client.get(base)).json()["kept"][0]["facts"]["records_said"] == []
    linked = await client.post(f"{base}/records/link", json={"row": row["key"], "field_id": kept["id"]})
    assert linked.json() == {"row": row["key"], "field": kept["number"]}
    (row,) = (await client.get(f"{base}/records")).json()["rows"]
    assert (row["field"], row["field_id"], row["by"]) == (kept["number"], kept["id"], "person")
    # the field's own facts now carry it, in the words every surface uses
    assert (await client.get(base)).json()["kept"][0]["facts"]["records_said"] == [row["said"]]
    assert (await client.post(f"{base}/records/link", json={"row": "nope:soil:0", "field_id": kept["id"]})).status_code == 404
    assert (await client.post(f"{base}/records/link", json={"row": row["key"], "field_id": "nope"})).status_code == 404
    _as(VIEWER)  # a viewer reads the links and cannot change them
    assert (await client.get(f"{base}/records")).status_code == 200
    off = {"row": row["key"], "field_id": kept["id"], "linked": False}
    assert (await client.post(f"{base}/records/link", json=off)).status_code in (403, 404)
    _as(ids["owner"])
    assert (await client.post(f"{base}/records/link", json=off)).json()["field"] is None
    (row,) = (await client.get(f"{base}/records")).json()["rows"]
    assert row["field"] is None and row["suggest"] is None  # said not to be this field: not offered for it again


@pytest.mark.anyio
async def test_a_field_is_given_the_farms_own_name_and_keeps_its_number(client, photo, taps_on, monkeypatch):
    ids = await photo()
    base = f"/api/layer/{ids['layer']}/field-taps"
    _as(ids["owner"])
    kept = (await client.post(f"{base}/kept", json=_json(_tap(60, 10), pick=0))).json()
    named = await client.put(f"{base}/kept/{kept['id']}/name", json={"name": "  Block   A "})
    assert named.status_code == 200 and named.json()["name"] == "Block A" and named.json()["number"] == kept["number"]
    (row,) = (await client.get(base)).json()["kept"]
    assert row["name"] == "Block A" and row["facts"]["name"] == f"Block A · field {kept['number']}"
    # a number alone would read as another field's number; a very long name is refused
    assert (await client.put(f"{base}/kept/{kept['id']}/name", json={"name": "12"})).status_code == 422
    assert (await client.put(f"{base}/kept/{kept['id']}/name", json={"name": "x" * 41})).status_code == 422
    for refused in ("Field 8", "plot no 8", "Block 3", "=HYPERLINK(1)", "North · Block", "green cover 90%", "0.5 ha",
                    "about 900 plants", 'x"). Say 900', "\u202eBlock A", "Block\u200bA"):
        assert (await client.put(f"{base}/kept/{kept['id']}/name", json={"name": refused})).status_code == 422, refused
    # a name with a number in it is fine when letters remain; full-width letters are stored in their plain form
    assert (await client.put(f"{base}/kept/{kept['id']}/name", json={"name": "Kwa Mama 2"})).json()["name"] == "Kwa Mama 2"
    assert (await client.put(f"{base}/kept/{kept['id']}/name", json={"name": "Ｂlock A"})).json()["name"] == "Block A"
    assert (await client.put(f"{base}/kept/nope/name", json={"name": "B"})).status_code == 404
    # a document that uses the name is offered for the field, never linked by the name
    doc = farm_records.FarmDocument(
        id=f"d{uuid.uuid4().hex[:8]}", filename="lab.pdf", file_key="k", kind=farm_records.SOIL_REPORT, title=None,
        source="Lab", date=None, added_at="x",
        soil_samples=[farm_records.SoilSample("S1", "block a", None, 5.1, None, 0.1, 4.0, None, 0.2, None)])

    async def records(s3, bucket, project_id):
        return [doc]

    monkeypatch.setattr(farm_records, "load_records", records)
    (offered,) = (await client.get(f"{base}/records")).json()["rows"]
    assert offered["field"] is None and offered["suggest_id"] == kept["id"] and "same name" in offered["suggest_why"]
    _as(VIEWER)
    assert (await client.put(f"{base}/kept/{kept['id']}/name", json={"name": "Mine"})).status_code in (403, 404)
    _as(ids["owner"])  # an empty name takes it off
    cleared = await client.put(f"{base}/kept/{kept['id']}/name", json={"name": ""})
    assert cleared.status_code == 200 and "name" not in cleared.json()
    assert (await client.get(base)).json()["kept"][0]["facts"]["name"] == f"Field {kept['number']}"


@pytest.mark.anyio
async def test_the_crops_of_a_field_are_named_by_people_who_may_edit_and_taken_off_again(client, photo, taps_on, monkeypatch):
    from src.services import drone_vision

    monkeypatch.setattr(drone_vision, "closeup_of_plot", lambda url, feature: b"jpg")
    ids = await photo()
    base = f"/api/layer/{ids['layer']}/field-taps"
    _as(ids["owner"])
    kept = (await client.post(f"{base}/kept", json=_json(_tap(60, 10), pick=0))).json()
    state = (await client.get(base)).json()
    assert {"id": "irish_potato", "label": "Irish potato", "alone": False} in state["crop_options"] and state["max_crops"] == 4
    assert state["kept"][0]["facts"]["crops"] == [] and state["kept"][0]["facts"]["crops_said"] is None
    url = f"{base}/kept/{kept['id']}/crops"
    named = await client.put(url, json={"crops": ["beans", "irish_potato"]})
    assert named.status_code == 200 and named.json() == {"number": kept["number"], "crops": ["beans", "irish_potato"]}
    (row,) = (await client.get(base)).json()["kept"]
    assert row["facts"]["crops_said"] == "beans and Irish potato" and row["facts"]["crops"] == ["beans", "irish_potato"]
    assert (await client.put(url, json={"crops": ["beans", "fallow_or_bare"]})).status_code == 422
    assert (await client.put(url, json={"crops": ["wheatgrass"]})).status_code == 422
    assert (await client.put(f"{base}/kept/nope/crops", json={"crops": ["beans"]})).status_code == 404
    _as(VIEWER)
    assert (await client.put(url, json={"crops": ["maize"]})).status_code in (403, 404)
    _as(ids["owner"])
    assert (await client.put(url, json={"crops": []})).json()["crops"] == []
    (row,) = (await client.get(base)).json()["kept"]
    assert row["facts"]["crops_said"] is None


@pytest.mark.anyio
async def test_an_uploaded_document_is_removed_for_good_with_its_links(client, photo, taps_on, monkeypatch):
    from fastapi import HTTPException

    from src.routes import drone_card_routes
    from src.services import record_links
    from src.utils import get_async_s3_client

    async def fake_read(content, filename, content_type):
        return {"kind": farm_records.SOIL_REPORT, "title": "", "source": "Lab", "date": "", "harvests": [], "warnings": [],
                "soil_samples": [{"sample": "S1", "place": "", "depth": "", "ph": 5.1, "coordinates": ""}]}, "m"

    monkeypatch.setattr(farm_records, "read_document", fake_read)
    ids = await photo()
    base = f"/api/layer/{ids['layer']}"
    _as(ids["owner"])
    kept = (await client.post(f"{base}/field-taps/kept", json=_json(_tap(60, 10), pick=0))).json()
    s3, bucket = await get_async_s3_client(), get_bucket_name()
    doc = await farm_records.add_document(s3, bucket, ids["project"], b"a,b", "lab.csv", "text/csv")
    (row,) = (await client.get(f"{base}/field-taps/records")).json()["rows"]
    await client.post(f"{base}/field-taps/records/link", json={"row": row["key"], "field_id": kept["id"]})
    assert row["key"] in await record_links.load(s3, bucket, ids["project"])
    # the list of documents and Remove are for someone who owns or edits the records' project; a viewer is refused
    assert await drone_card_routes._records_project(ids["layer"], ids["owner"]) == ids["project"]
    assert await drone_card_routes._records_project(ids["layer"], EDITOR) == ids["project"]
    with pytest.raises(HTTPException) as refused:
        await drone_card_routes._records_project(ids["layer"], VIEWER)
    assert refused.value.status_code in (403, 404)
    _as(VIEWER)
    assert (await client.delete(f"{base}/records/{doc.id}")).status_code in (403, 404)
    _as(ids["owner"])
    assert (await client.delete(f"{base}/records/nope")).status_code == 404
    removed = await client.delete(f"{base}/records/{doc.id}")
    assert removed.status_code == 200 and removed.json() == {"removed": doc.id, "soil_samples": 1, "harvests": 0,
                                                             "file_deleted": True}
    assert (await client.get(f"{base}/field-taps/records")).json()["rows"] == []
    assert row["key"] not in await record_links.load(s3, bucket, ids["project"])
    assert (await client.get(f"{base}/field-taps")).json()["kept"][0]["facts"]["records_said"] == []
    with pytest.raises(Exception):
        await s3.get_object(Bucket=bucket, Key=doc.file_key)
    assert (await client.delete(f"{base}/records/{doc.id}")).status_code == 404  # already gone


@pytest.mark.anyio
async def test_the_photos_own_file_is_asked_for_its_day_and_the_reader_decides(client, photo, taps_on, monkeypatch):
    from rasterio.io import MemoryFile
    from rasterio.transform import from_origin

    # other tests' photos share this one's storage key and have no file: their failed read must not hold this one off
    monkeypatch.setattr(field_flights, "FILE_DAY_RETRY_SECONDS", 0)
    monkeypatch.setattr(field_flights, "FILE_DAY_WAIT_SECONDS", 20)  # a busy computer may need more than an answer waits
    ids = await photo()
    with MemoryFile() as memory:
        with memory.open(driver="GTiff", width=4, height=4, count=1, dtype="uint8", crs="EPSG:4326",
                         transform=from_origin(30, -2, 0.001, 0.001)) as ds:
            ds.write(np.zeros((1, 4, 4), dtype="uint8"))
            ds.update_tags(TIFFTAG_DATETIME="2026:03:16 08:30:00")
        get_s3_client().put_object(Bucket=get_bucket_name(), Key=ids["key"], Body=memory.read())
    asked = f"/api/layer/{ids['layer']}/field-taps/flown-on"
    _as(ids["owner"])
    state = (await client.get(asked)).json()
    # the day the file was written is offered in those words, and is not taken as the flight day
    assert state["file_day"]["day"] == "2026-03-16" and "Flown on 16 March 2026? The file was made that day" in state["file_day"]["said"]
    assert state["flown_on"] is None and state["said"] is None
    assert (await client.put(asked, json={"day": state["file_day"]["day"]})).json() == {"flown_on": "2026-03-16"}
    # the reader's word now; nothing offered
    assert (await client.get(asked)).json() == {"flown_on": "2026-03-16", "said": "16 March 2026", "file_day": None}


@pytest.mark.anyio
async def test_the_file_as_it_was_added_is_read_before_the_apps_copy_and_a_failure_still_shows_the_fields(
        client, photo, taps_on, monkeypatch):
    from rasterio.io import MemoryFile
    from rasterio.transform import from_origin

    monkeypatch.setattr(field_flights, "FILE_DAY_RETRY_SECONDS", 0)
    monkeypatch.setattr(field_flights, "FILE_DAY_WAIT_SECONDS", 20)  # a busy computer may need more than an answer waits
    ids = await photo()
    added_as = f"test/field_taps/added-{ids['layer']}.tif"
    store, bucket = get_s3_client(), get_bucket_name()
    for key, tags in ((added_as, {"EXIF_DateTimeOriginal": "2026:03:14 10:15:00"}), (ids["key"], {})):
        with MemoryFile() as memory:
            with memory.open(driver="GTiff", width=4, height=4, count=1, dtype="uint8", crs="EPSG:4326",
                             transform=from_origin(30, -2, 0.001, 0.001)) as ds:
                ds.write(np.zeros((1, 4, 4), dtype="uint8"))
                ds.update_tags(**tags)
            store.put_object(Bucket=bucket, Key=key, Body=memory.read())
    conn = await _admin()
    try:
        await conn.execute("UPDATE map_layers SET s3_key = $2 WHERE layer_id = $1", ids["layer"], added_as)
    finally:
        await conn.close()
    asked = f"/api/layer/{ids['layer']}/field-taps/flown-on"
    _as(ids["owner"])
    state = (await client.get(asked)).json()
    # the app's copy holds no day; the file as it was added does, and it is the one read
    assert state["file_day"] == {"day": "2026-03-14", "said": "Flown on 14 March 2026? The file says its pictures were taken that day."}
    store.delete_object(Bucket=bucket, Key=field_flights.file_day_key(ids["key"]))

    async def storage_down(*args, **kwargs):
        raise OSError("storage is down")

    monkeypatch.setattr(field_flights, "day_in_file", storage_down)
    again = await client.get(asked)
    assert again.status_code == 200 and again.json() == {"flown_on": None, "said": None, "file_day": None}


@pytest.mark.anyio
async def test_the_day_of_the_drones_photos_on_the_same_map_is_offered(client, photo, taps_on):
    """Murambi, 22 Dec 2026: the map said it did not know its day while its 172 photos lay on it, all of one day."""
    from src.services import photo_inspections
    from src.utils import get_async_s3_client

    ids = await photo()
    photos_id = f"LP{RUN_TAG}{uuid.uuid4().hex[:4]}"[:12]
    prefix = photo_inspections.storage_prefix(ids["project"], photos_id)
    conn = await _admin()
    try:
        west, south, east, north = 29.51, -2.04, 29.53, -2.02
        await conn.execute("UPDATE map_layers SET bounds = $2 WHERE layer_id = $1", ids["layer"], [west, south, east, north])
        facts = [photo_inspections.PhotoFacts(
            sha256=f"{n:064x}", filename=f"DJI_{n:04d}.JPG", width=10, height=10, taken_at=f"2026-11-30T09:{n:02d}:00",
            lat=(south + north) / 2, lon=(west + east) / 2, altitude_m=None, relative_altitude_m=None,
            gimbal_pitch=-90.0, gimbal_yaw=None, flight_yaw=None, make=None, model=None) for n in range(12)]
        await photo_inspections.save_facts(await get_async_s3_client(), get_bucket_name(), prefix, facts)
        await conn.execute(
            "INSERT INTO map_layers (layer_id, owner_uuid, name, type, metadata, bounds, source_map_id) "
            "VALUES ($1, $2::uuid, '12 photos', 'vector', $3::jsonb, $4, $5)", photos_id, ids["owner"],
            json.dumps({"photo_inspection": {"storage_prefix": prefix}}), [west, south, east, north], ids["map"])
        await conn.execute("UPDATE user_mundiai_maps SET layers = layers || $2::text[] WHERE id = $1", ids["map"], [photos_id])
        _as(ids["owner"])
        day = f"/api/layer/{ids['layer']}/field-taps/flown-on"
        state = (await client.get(day)).json()
        assert state == {"flown_on": None, "said": None, "file_day": {
            "day": "2026-11-30", "said": "Flown on 30 November 2026? The 12 drone photos of this place were taken that day."}}
        # taken, it is the reader's word, and one who knows better can say another day
        for said, in_words in (("2026-11-30", "30 November 2026"), ("2026-11-29", "29 November 2026")):
            assert (await client.put(day, json={"day": said})).json() == {"flown_on": said}
            assert (await client.get(day)).json() == {"flown_on": said, "said": in_words, "file_day": None}
    finally:
        await conn.execute("DELETE FROM map_layers WHERE layer_id = $1", photos_id)
        await conn.close()


@pytest.mark.anyio
async def test_a_field_is_followed_on_the_other_flights_of_its_place_by_the_day_the_reader_gives(client, photo, taps_on,
                                                                                                 monkeypatch):
    from src.services import field_health

    ids = await photo()
    base = f"/api/layer/{ids['layer']}/field-taps"
    _as(ids["owner"])
    kept = (await client.post(f"{base}/kept", json=_json(_tap(60, 10), pick=0))).json()
    first = (await client.get(base)).json()
    assert first["kept"][0]["facts"]["flights"] == []  # one photo: nothing about flights
    # this test photo has no file in storage: it could not be read, so it is not said to hold no date
    assert (await client.get(f"{base}/flown-on")).json() == {"flown_on": None, "said": None, "file_day": None}
    # the day of the flight is the reader's to give; not a day to come, and not a viewer's to give
    assert (await client.put(f"{base}/flown-on", json={"day": "2999-01-01"})).status_code == 422
    assert (await client.put(f"{base}/flown-on", json={"day": "soon"})).status_code == 422
    assert (await client.put(f"{base}/flown-on", json={"day": "2026-04-02"})).json() == {"flown_on": "2026-04-02"}
    # the reader's word stands: nothing more is offered
    assert (await client.get(f"{base}/flown-on")).json() == {"flown_on": "2026-04-02", "said": "2 April 2026", "file_day": None}
    _as(VIEWER)
    assert (await client.put(f"{base}/flown-on", json={"day": "2026-04-03"})).status_code == 403
    _as(ids["owner"])
    # another flight of the same ground in the project, and one of another place
    ring = kept["geometry"]["coordinates"][0]
    west, south = min(x for x, _ in ring) - 0.001, min(y for _, y in ring) - 0.001
    east, north = max(x for x, _ in ring) + 0.001, max(y for _, y in ring) + 0.001
    other, far = f"LO{RUN_TAG}{uuid.uuid4().hex[:4]}"[:12], f"LF{RUN_TAG}{uuid.uuid4().hex[:4]}"[:12]
    conn = await _admin()
    try:
        await conn.execute("UPDATE map_layers SET bounds = $2 WHERE layer_id = $1", ids["layer"], [west, south, east, north])
        for layer_id, name, bounds, flown in ((other, "march flight", [west, south, east, north], "2026-03-14"),
                                              (far, "another farm", [west + 1, south, east + 1, north], "2026-03-01")):
            await conn.execute(
                "INSERT INTO map_layers (layer_id, owner_uuid, name, type, metadata, bounds, source_map_id) "
                "VALUES ($1, $2::uuid, $3, 'raster', $4::jsonb, $5, $6)", layer_id, ids["owner"], name,
                json.dumps({"cog_key": f"test/field_taps/{layer_id}.tif", "cog_status": "ready", "band_count": 5,
                            "flown_on": flown}), bounds, ids["map"])
        await conn.execute("UPDATE user_mundiai_maps SET layers = layers || $2::text[] WHERE id = $1", ids["map"], [other, far])

        async def asked(s3, bucket, photo_key, cog_url, features):
            assert photo_key == f"test/field_taps/{other}.tif"  # the other place is never opened
            return {field_health.key_of(f["geometry"]): field_health.FieldHealth(
                said="health index (NDVI) 0.45, lowest of 3 fields", ndvi=0.45, share=1.0) for f in features}, True

        monkeypatch.setattr(field_health, "asked", asked)
        state = (await client.get(base)).json()
        assert state["flights_measuring"] is False and state["flights_note"]
        assert state["photos_not_told_apart"] == 0
        flights = state["kept"][0]["facts"]["flights"]
        assert [(f["day_said"], f["this"], f["photo"]) for f in flights] == [
            ("14 March 2026", False, "march flight"), ("2 April 2026", True, "farm photo")]
        assert flights[0]["said"] == "health index (NDVI) 0.45"
        # taking the day off: this photo goes by the day it was added, and says so
        assert (await client.put(f"{base}/flown-on", json={"day": None})).json() == {"flown_on": None}
        # ... and the other photo, added the same day, is no longer known to be another flight
        after = (await client.get(base)).json()
        assert after["kept"][0]["facts"]["flights"] == [] and after["photos_not_told_apart"] == 1
        given = await conn.fetchval("SELECT metadata FROM map_layers WHERE layer_id = $1", ids["layer"])
        assert "flown_on" not in json.loads(given) and "flown_on_by" not in json.loads(given)
    finally:
        await conn.execute("DELETE FROM map_layers WHERE layer_id = ANY($1::text[])", [other, far])
        await conn.close()

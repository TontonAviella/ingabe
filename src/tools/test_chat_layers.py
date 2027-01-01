"""Which layers Sage may read for a person (chat_layers): asked of a real database, as each of the people a map can have."""

import json
import uuid
from types import SimpleNamespace

import pytest

from src.structures import get_async_db_connection
from src.tools import chat_layers, raster_h3_context, raster_interpret, raster_object_candidates, raster_query, rgb_visual

pytestmark = pytest.mark.anyio


@pytest.fixture
async def land():
    """A map with a photo the owner uploaded and one the editor did, the owner's photo that is on no map, and a stranger's own map."""
    n = uuid.uuid4().hex[:8]
    who = {name: str(uuid.uuid4()) for name in ("owner", "editor", "viewer", "stranger")}
    ids = {"project": f"PC{n}", "map": f"MC{n}", "photo": f"LC{n}", "theirs": f"LE{n}", "lonely": f"LL{n}",
           "other_project": f"PO{n}", "other_map": f"MO{n}"}
    async with get_async_db_connection() as conn:
        await conn.execute("INSERT INTO user_mundiai_projects (id, owner_uuid, editor_uuids, viewer_uuids, maps) "
                           "VALUES ($1, $2::uuid, ARRAY[$3]::uuid[], ARRAY[$4]::uuid[], ARRAY[$5])",
                           ids["project"], who["owner"], who["editor"], who["viewer"], ids["map"])
        await conn.execute("INSERT INTO user_mundiai_projects (id, owner_uuid, editor_uuids, viewer_uuids, maps) "
                           "VALUES ($1, $2::uuid, '{}', '{}', ARRAY[$3])", ids["other_project"], who["stranger"], ids["other_map"])
        await conn.execute("INSERT INTO user_mundiai_maps (id, project_id, owner_uuid, layers) VALUES ($1, $2, $3::uuid, $4), ($5, $6, $7::uuid, '{}')",
                           ids["map"], ids["project"], who["owner"], [ids["photo"], ids["theirs"]],
                           ids["other_map"], ids["other_project"], who["stranger"])
        for layer, uploader in (("photo", "owner"), ("theirs", "editor"), ("lonely", "owner")):
            await conn.execute("INSERT INTO map_layers (layer_id, owner_uuid, name, type, metadata, s3_key) "
                               "VALUES ($1, $2::uuid, $3, 'raster', $4, $5)", ids[layer], who[uploader], layer,
                               json.dumps({"cog_key": f"{layer}.tif"}), f"{layer}.tif")
    yield SimpleNamespace(who=who, **ids)
    async with get_async_db_connection() as conn:
        await conn.execute("DELETE FROM map_layers WHERE layer_id = ANY($1)", [ids["photo"], ids["theirs"], ids["lonely"]])
        await conn.execute("DELETE FROM user_mundiai_maps WHERE id = ANY($1)", [ids["map"], ids["other_map"]])
        await conn.execute("DELETE FROM user_mundiai_projects WHERE id = ANY($1)", [ids["project"], ids["other_project"]])


async def _reads(land, name, *layers, on=None) -> set[str]:
    meta = SimpleNamespace(user_uuid=land.who[name], map_id=on or land.map)
    return set(await chat_layers.read(meta, *(layers or (land.photo, land.theirs, land.lonely))))  # type: ignore[arg-type]


async def test_whoever_may_work_on_a_map_has_every_photo_on_it_read(land):
    assert await _reads(land, "owner") == {land.photo, land.theirs, land.lonely}  # the last is the owner's own, on no map
    assert await _reads(land, "editor") == {land.photo, land.theirs}


async def test_a_viewer_and_a_stranger_have_nothing_read(land):
    assert await _reads(land, "viewer") == set()  # a viewer has no chat with Sage either (conversation_routes)
    assert await _reads(land, "stranger") == set()
    assert await _reads(land, "stranger", on=land.other_map) == set()  # nor by asking from a map of their own


async def test_another_persons_photo_is_read_only_from_the_map_it_lies_on(land):
    assert await _reads(land, "editor", on=land.other_map) == {land.theirs}


async def test_an_editor_who_is_taken_off_and_a_deleted_map_or_project_end_it(land):
    async def after(sql: str) -> set[str]:
        async with get_async_db_connection() as conn:
            await conn.execute(sql, land.project)
        return await _reads(land, "editor", land.photo)

    assert await after("UPDATE user_mundiai_maps SET soft_deleted_at = now() WHERE project_id = $1") == set()
    assert await after("UPDATE user_mundiai_maps SET soft_deleted_at = NULL WHERE project_id = $1") == {land.photo}
    assert await after("UPDATE user_mundiai_projects SET soft_deleted_at = now() WHERE id = $1") == set()
    assert await after("UPDATE user_mundiai_projects SET soft_deleted_at = NULL WHERE id = $1") == {land.photo}
    assert await after("UPDATE user_mundiai_projects SET editor_uuids = '{}' WHERE id = $1") == set()
    # a version of the map that the editor made is no way around it, for the project is not theirs
    assert await after("UPDATE user_mundiai_maps SET owner_uuid = (SELECT owner_uuid FROM map_layers WHERE name = 'theirs' "
                       "AND layer_id = ANY(layers)) WHERE project_id = $1") == set()


async def test_the_rows_say_whether_the_asker_uploaded_the_photo(land):
    rows = await chat_layers.read(SimpleNamespace(user_uuid=land.who["editor"], map_id=land.map), land.photo, land.theirs)  # type: ignore[arg-type]
    assert {layer: row["uploaded_it"] for layer, row in rows.items()} == {land.photo: False, land.theirs: True}


async def test_a_call_that_names_no_person_reads_nothing(land):
    with pytest.raises(PermissionError):
        await chat_layers.read(SimpleNamespace(user_uuid="", map_id=land.map), land.photo)  # type: ignore[arg-type]


_CALLS = [
    (raster_query.describe_user_raster, raster_query.DescribeUserRasterArgs), (raster_query.compute_zonal_stats, raster_query.ComputeZonalStatsArgs),
    (raster_query.read_pixel_at, raster_query.ReadPixelAtArgs), (raster_query.get_value_distribution, raster_query.GetValueDistributionArgs),
    (raster_h3_context.create_raster_h3_context_layer, raster_h3_context.CreateRasterH3ContextLayerArgs), (rgb_visual.analyze_rgb_field, rgb_visual.AnalyzeRgbFieldArgs),
    (raster_interpret.interpret_raster_health, raster_interpret.InterpretRasterHealthArgs), (raster_interpret.find_stress_zones, raster_interpret.FindStressZonesArgs),
    (raster_interpret.compare_rasters, raster_interpret.CompareRastersArgs), (raster_interpret.evaluate_insurance_trigger, raster_interpret.EvaluateInsuranceTriggerArgs),
    (raster_object_candidates.analyze_raster_object_candidates, raster_object_candidates.AnalyzeRasterObjectCandidatesArgs)]


@pytest.mark.parametrize("tool, args", _CALLS, ids=[tool.__name__ for tool, _ in _CALLS])
async def test_every_tool_that_opens_a_file_stops_at_a_layer_that_may_not_be_read(monkeypatch, tool, args):
    async def nothing(meta, *layer_ids):
        return {}

    async def opened(*_, **__):
        raise AssertionError("a file was asked for")

    monkeypatch.setattr(chat_layers, "read", nothing)
    monkeypatch.setattr("src.utils.get_async_s3_client", opened)
    given = {name: 0 for name in args.model_fields} | {name: f"L{name}" for name in args.model_fields if name.startswith("layer_id")} | {"crop": "maize"}
    said = await tool(args.model_construct(**given), SimpleNamespace(user_uuid=str(uuid.uuid4()), map_id="M1", project_id="P1", conversation_id=1))
    assert "is not on this map, or not yours to read." in json.dumps(said)


async def test_one_flight_is_no_before_and_after(monkeypatch):
    async def ndvi(args, meta):
        return {"raster_type": "ndvi"}

    monkeypatch.setattr(raster_interpret, "describe_user_raster", ndvi)
    monkeypatch.setattr(chat_layers, "read", None)  # not reached
    said = await raster_interpret.evaluate_insurance_trigger(
        raster_interpret.EvaluateInsuranceTriggerArgs.model_construct(layer_id_before="L1", layer_id_after="L1", band=1, crop="maize", polygon_geojson=None),
        SimpleNamespace(user_uuid="x", map_id="M1"))  # type: ignore[arg-type]
    assert "Two flights are needed" in said["error"] and "triggered" not in said


def test_an_error_does_not_say_where_the_file_lies():
    said = chat_layers.why(OSError("'/vsicurl/https://store.example/b/uploads/3f2a/P1/L1.tif?X-Amz-Signature=abc' not recognized as a supported file format"))
    assert said == "OSError: the file not recognized as a supported file format"
    assert chat_layers.why(OSError("uploads/3f2a/P1/L1.tif: No such file")) == "OSError: the file No such file"
    assert len(chat_layers.why(ValueError("x" * 900))) == 200


def test_a_layer_that_is_not_there_and_one_that_is_kept_from_you_are_refused_alike():
    assert chat_layers.is_refused(chat_layers.refused("Lany")) and not chat_layers.is_refused("The photo is still being processed.")
    assert not chat_layers.is_refused(None)

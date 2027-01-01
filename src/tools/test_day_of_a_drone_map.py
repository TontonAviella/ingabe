"""Every tool that measures a drone map says which day its figures are of (7 of 60 real answers gave none, all about a drone map)."""

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src.dependencies.layer_describer import DefaultLayerDescriber
from src.dependencies.pydantic_tools import get_pydantic_tool_calls
from src.tools import chat_layers

ADDED = datetime(2026, 12, 27, 23, 30, tzinfo=timezone.utc)  # 28 December in Kigali
# A satellite picture over the map has a day of its own, and each photo of a tower the one its camera wrote.
WITH_A_DAY_OF_THEIR_OWN = {"show_plants_and_soil_from_satellite", "describe_user_raster", "get_tower_inspection_findings",
                           "tower_photos_needing_review"}


def row(**metadata):
    return {"layer_id": "L1", "name": "Map", "type": "raster", "metadata": json.dumps(metadata), "created_on": ADDED}


@pytest.fixture
def one_map(monkeypatch):
    def holds(kept):
        async def read(meta, *layer_ids):
            return {"L1": kept} if kept else {}

        monkeypatch.setattr(chat_layers, "read", read)

    return holds


@pytest.mark.anyio
@pytest.mark.parametrize("kept, day", [
    (row(flown_on="2026-11-19"), "flown 19 November 2026"),
    (row(), "added 28 December 2026; the day it was flown is not known"),
    (row(flown_on="soon"), "added 28 December 2026; the day it was flown is not known"),
])
async def test_the_day_stands_before_the_figures(one_map, kept, day):
    one_map(kept)

    @chat_layers.tells_the_day
    async def measured(args, meta):
        return {"status": "success", "mean": 0.5}

    assert list((await measured(SimpleNamespace(layer_id="L1"), None)).items()) == [("day", day), ("status", "success"), ("mean", 0.5)]


@pytest.mark.anyio
@pytest.mark.parametrize("answer", [{"status": "error", "error": "No such map."}, {"day": "flown 1 May 2026", "mean": 0.4}])
async def test_a_reason_and_a_day_already_told_stay_as_they_are(one_map, answer):
    one_map(row(flown_on="2026-11-19"))

    @chat_layers.tells_the_day
    async def measured(args, meta):
        return dict(answer)

    assert await measured(SimpleNamespace(layer_id="L1"), None) == answer


def test_no_tool_for_one_drone_map_is_left_out():
    """A tool whose input is a raster layer either says the day or is named above with the day it has."""
    for name, (tool, args, _) in get_pydantic_tool_calls().items():
        said = args.model_fields.get("layer_id")
        if said is None or name in WITH_A_DAY_OF_THEIR_OWN or "raster" not in f"{said.description} {tool.__doc__}".lower():
            continue
        assert hasattr(tool, "__wrapped__"), f"{name} measures a drone map and does not say its day"


@pytest.mark.anyio
async def test_the_description_sage_always_has_gives_the_day():
    layer = {"name": "Map", "type": "raster", "bounds": None, "s3_key": "uploads/a.tif", "remote_url": None,
             "metadata": {"flown_on": "2026-11-19"}, "created_on": ADDED, "last_edited": None, "feature_count": None, "geometry_type": None}
    assert "Day: flown 19 November 2026" in "\n".join(await DefaultLayerDescriber().describe_raster_layer(layer))
    satellite = {**layer, "s3_key": None, "remote_url": "https://example.test/a.tif"}
    assert "Day:" not in "\n".join(await DefaultLayerDescriber().describe_raster_layer(satellite))

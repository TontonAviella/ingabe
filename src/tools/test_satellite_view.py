"""Sage's satellite view tool: whose photo it may read, what it puts on the map, and the words it answers with."""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date
from typing import Any, Optional

import numpy as np
import pytest

from src.dependencies.sage_routing import build_project_fast_tool_call
from src.services import land_days, land_maps, satellite_layers, satellite_season, satellite_view as sv
from src.tools import satellite_view as tool
from src.tools.pyd import IngabeToolCallMetaArgs, tool_from

META = IngabeToolCallMetaArgs(user_uuid="user-1", conversation_id=1, map_id="M1", project_id="P1", session=None)
BOX = [30.41749, -1.7009, 30.43148, -1.69289]
TODAY = date(2026, 11, 23)


def _view(plants: bool = True, soil: bool = True, soil_missing: Optional[str] = None) -> sv.View:
    seen = np.full((4, 4), date(2026, 11, 19).toordinal(), dtype=np.int32)
    the_plants = sv.Plants(sv.Grid("EPSG:32736", (10.0, 0.0, 212650.0, 0.0, -10.0, 9812700.0), (4, 4)),
                           np.full((4, 4), 0.55, dtype=np.float32), seen, np.zeros((4, 4), bool),
                           sv.Change(date(2026, 11, 19), date(2026, 10, 8), 0.24, 16), 5)
    the_soil = sv.Soil(period="2026-11-D1", percent=np.array([[62.0, 68.0]], dtype=np.float32), west=30.417, north=-1.692,
                       step=0.0009765625, first_estimate=True, centre=69.0, year_low=40.0, year_high=75.0)
    return sv.View(bbox=tuple(BOX), today=TODAY, plants=the_plants if plants else None, plants_missing=None,  # type: ignore[arg-type]
                   soil=the_soil if soil else None, soil_missing=soil_missing)


@pytest.fixture
def world(monkeypatch):
    """The photo's row, the view the satellites give, the layers put on the map and what the map was told."""
    state: dict[str, Any] = {
        "row": {"layer_id": "Lphoto", "name": "Cyampirita_Orthophoto", "type": "raster", "bounds": BOX,
                "metadata": '{"cog_status": "ready", "cog_key": "photo.tif"}'},
        "view": _view(), "asked": [], "told": [], "reused": False, "drawn": True, "season": None, "slope": None,
    }

    async def read(meta, *layer_ids):
        return {layer_id: state["row"] for layer_id in layer_ids if state["row"]}

    def view(bounds, today):
        state["asked"].append(bounds)
        if isinstance(state["view"], Exception):
            raise state["view"]
        return state["view"]

    async def put(keys, land, **kwargs):
        state["put"] = (list(keys), kwargs)
        shown = [land_maps.BY_KEY[key] for key in keys if land_maps.BY_KEY[key].told(land)]
        return [satellite_layers.OnMap(f"L{one.key}", f"{one.name} - Cyampirita_Orthophoto", one.kind, state["reused"], BOX)
                for one in shown] if state["drawn"] else []

    async def s3():
        return "s3"

    async def stored(_s3, _bucket, metadata):
        return "photo.tif", "link to the photo"

    @asynccontextmanager
    async def action(conversation_id, description, layer_id=None, update_style_json=False, bounds=None, show_land_map=None):
        state["told"].append((description, layer_id, update_style_json, bounds, show_land_map))
        yield None

    class Today(date):
        @classmethod
        def today(cls):
            return TODAY

    monkeypatch.setattr(tool, "date", Today)
    monkeypatch.setattr(land_days, "_read", type(land_days._read)(maxsize=8, ttl=60))
    monkeypatch.setattr(tool.chat_layers, "read", read)
    monkeypatch.setattr(land_maps.satellite_view, "view", view)
    monkeypatch.setattr(land_maps.satellite_view, "ready", lambda bounds: None)
    monkeypatch.setattr(land_maps.satellite_season, "ready", lambda bounds: state["season"])
    monkeypatch.setattr(land_maps.land_slope, "ready", lambda bounds: state["slope"])
    monkeypatch.setattr(land_maps.photo_shape, "kept", lambda key: None)
    monkeypatch.setattr(land_maps, "put", put)
    monkeypatch.setattr(tool, "get_async_s3_client", s3)
    monkeypatch.setattr(tool, "get_bucket_name", lambda: "bucket")
    monkeypatch.setattr(tool.photo_context, "stored_photo", stored)
    monkeypatch.setattr(tool, "kue_ephemeral_action", action)
    return state


async def _ask(**asked: Any) -> dict[str, Any]:
    whole_photo = {"layer_id": "Lphoto", "show": "plants", "plot_number": None, "outlined_field": False, "months_back": None, "day": None}
    return await tool.show_plants_and_soil_from_satellite(tool.ShowPlantsAndSoilFromSatelliteArgs(**{**whole_photo, **asked}), META)


@pytest.mark.anyio
@pytest.mark.parametrize("asked, shown", [("Is the soil wet enough under this photo?", "soil_moisture"), ("Are my crops healthy in this photo?", "plants")])
async def test_a_question_answered_with_no_model_gives_the_tool_every_input(world, monkeypatch, asked, shown):
    """As message_routes puts them together: the route's own inputs, and those that name the field."""
    async def none_named(*args):
        return None

    monkeypatch.setattr(tool.photo_plots, "named_in", none_named)
    fast = build_project_fast_tool_call(asked, "agriculture")
    assert fast is not None
    args = tool.ShowPlantsAndSoilFromSatelliteArgs(layer_id="Lphoto", **fast.arguments, **await tool.one_field_named(asked, "Lphoto", {}))
    assert (args.show, args.plot_number, args.outlined_field) == (shown, None, False)


def test_sage_can_be_given_this_tool():
    """An input with a default is refused where the tools are built (pyd.tool_from), and then no question at all is answered."""
    made = tool_from(tool.show_plants_and_soil_from_satellite, tool.ShowPlantsAndSoilFromSatelliteArgs)
    assert set(made["function"]["parameters"]["required"]) == {"layer_id", "show", "plot_number", "outlined_field", "months_back", "day"}


PLANTS_SHOWN = {"photo": "Lphoto", "kind": satellite_layers.PLANTS_KIND}
ONE_TAP_AWAY = "Growth, leaf water, soil moisture and slope are one tap away."


@pytest.mark.anyio
async def test_one_map_goes_on_the_photo_and_the_answer_says_plants_soil_and_the_two_together(world):
    """Roger, 2026-12-23: "how those four are going to appear on map at the same time when we ask NDVI": one at a time."""
    result = await _ask()
    assert result["status"] == "success" and world["asked"] == [tuple(BOX)]
    keys, where = world["put"]
    assert keys == ["plants"] and where == {
        "photo_layer_id": "Lphoto", "photo_name": "Cyampirita_Orthophoto", "photo_key": "photo.tif", "photo_url": "link to the photo",
        "user_uuid": "user-1", "map_id": "M1", "project_id": "P1"}
    assert world["told"] == [("Showing Plants", "Lplants", True, BOX, PLANTS_SHOWN)]
    assert result["together"] == ("The plants are filling in and the soil is close to its wettest of the past year: the rains are "
                                  "carrying the crop.")
    # the answer: what the two say together first, three short points, the sources; in the view's own numbers
    assert tool.reply(result) == (
        "**The plants are filling in and the soil is close to its wettest of the past year: the rains are carrying the crop.**\n\n"
        "- **Plants:** All of this land is green with crops or other plants. Greenness (NDVI) is 0.55 on a typical square; it "
        "rose by 0.24 since 8 Oct.\n"
        "- **Soil moisture:** 65% for 1-10 Nov, from 62% to 68% across the photo; close to its wettest of the past year.\n"
        "- **Read with care:** Soil moisture is a first estimate: read it as how wet the season is, not as an exact figure.\n\n"
        f"The map shows plants: tap a hexagon to read it. {ONE_TAP_AWAY}\n\n"
        "Sources: Sentinel-2, 10 m squares · FAO WaPOR, 100 m squares")


@pytest.mark.anyio
async def test_a_question_about_the_soil_shows_the_soil_and_not_the_plants(world):
    result = await _ask(show="soil_moisture")
    assert world["put"][0] == ["soil_moisture"] and world["told"][0][4]["kind"] == satellite_layers.SOIL_KIND
    assert "The map shows soil moisture: tap a hexagon to read it. Plants, growth, leaf water and slope" in tool.reply(result)


def _season(water: bool = True) -> satellite_season.Season:
    grid = sv.Grid("EPSG:32736", (10.0, 0.0, 212650.0, 0.0, -10.0, 9812700.0), (4, 4))
    days = (date(2026, 5, 21), date(2026, 10, 23), date(2026, 11, 19))
    ndvi = np.stack([np.full((4, 4), value, dtype=np.float32) for value in (0.6, 0.2, 0.55)])
    return satellite_season.Season(grid, days, ndvi, days[-1], satellite_season.Water(days[-1], np.full((4, 4), 0.25)) if water else None)


@pytest.mark.anyio
async def test_growth_is_told_in_its_own_words_with_no_view_read(world):
    world["season"] = _season()
    result = await _ask(show="growth")
    assert world["asked"] == [] and world["put"][0] == ["growth"] and result["plants"] is None
    assert result["sources"] == ["Growth: Sentinel-2 satellite, 10 m squares, two clear days compared."]
    said = tool.reply(result)
    assert said.startswith("**At a typical place greenness (NDVI) went up by 0.35 from 23 October to 19 November.**\n\n- It went up by 0.10 or more on 100%")
    assert "The map shows growth" in said and said.endswith("Sources: Sentinel-2 satellite, 10 m squares, two clear days compared")


@pytest.mark.anyio
async def test_growth_with_one_clear_day_shows_how_green_the_plants_are_and_says_why(world):
    one_day = _season()
    world["season"] = satellite_season.Season(one_day.grid, one_day.days[-1:], one_day.ndvi[-1:], one_day.newest_pass, None)
    result = await _ask(show="growth")
    assert result["status"] == "success" and world["put"][0] == ["plants"] and world["told"][0][4] == PLANTS_SHOWN
    said = tool.reply(result)
    assert land_maps.BY_KEY["growth"].missing in said and "The map shows plants" in said


@pytest.mark.anyio
async def test_an_earlier_time_is_answered_beside_now_and_the_map_shows_that_day(world, monkeypatch):
    """Roger, 2026-12-24: "could those map change based on users questions for example want to know soil moisture of last year or last
    month , NDVI of last three month to compare of things in Sage message"."""
    world["season"] = _season()
    monkeypatch.setattr(sv, "soil_on", lambda bbox, period, today: replace(_view().soil, period=period, percent=np.full((1, 2), 40.0)))
    result = await _ask(months_back=[1])
    assert "plants" not in result and "together" not in result  # today's words alone would answer another question
    assert world["told"][0][4] == {**PLANTS_SHOWN, "day": "2026-10-23"} and result["map_shows"] == "23 Oct"
    assert tool.reply(result) == (
        "**The whole farm read 0.20 on 23 Oct and reads 0.55 on 19 Nov: greener.**\n\n"
        "- **Soil moisture:** The whole farm read 40% for 1-10 Oct and reads 65% for 1-10 Nov: wetter.\n\n"
        "The map shows plants, 23 Oct: tap the date on its key for other days.\n\n"
        "Sources: Sentinel-2 satellite, 10 m squares, each square's newest clear look · FAO WaPOR v3 estimate, 100 m squares, one value "
        "every 10 days")
    # the soil asked for: its finding first, and its map
    wet = await _ask(show="soil_moisture", day=date(2026, 10, 5))
    assert tool.reply(wet).startswith("**The whole farm read 40% for 1-10 Oct") and world["told"][-1][4]["day"] == "2026-10-01"


@pytest.mark.anyio
async def test_an_archive_that_cannot_be_read_is_said_and_the_rest_still_told(world, monkeypatch):
    world["season"] = _season()

    def closed(bbox, period, today):
        raise sv.NoPicture("FAO's soil moisture file could not be read just now.")

    monkeypatch.setattr(sv, "soil_on", closed)
    said = tool.reply(await _ask(months_back=[1]))
    assert said.startswith("**The whole farm read 0.20 on 23 Oct") and "FAO's soil moisture file could not be read just now." in said


@pytest.mark.anyio
async def test_one_field_is_answered_with_its_own_figures_and_the_map_goes_there(world, monkeypatch):
    """Roger, 2026-12-23: "and what if user only want to ask about one specific field ?"."""
    outline = {"type": "Polygon", "coordinates": [[[30.42, -1.70], [30.421, -1.70], [30.421, -1.699], [30.42, -1.70]]]}
    asked = {}

    async def asked_for(s3, bucket, layer_id, metadata, url, number, outlined_field):
        asked.update(number=number, outlined_field=outlined_field, metadata=metadata)
        if number == 9:
            return tool.photo_plots.Asked(None, why_not="The person outlined no Field 9 on this photo (their fields: 1, 2).")
        return tool.photo_plots.Asked({"geometry": outline, "properties": {"number": number, "field_name": "Nursery"}}, None, None)

    monkeypatch.setattr(tool.photo_plots, "asked_for", asked_for)
    monkeypatch.setattr(tool.photo_plots.field_facts, "outlined", lambda plots: True)
    monkeypatch.setattr(land_maps, "field_told", lambda bounds, geometry, today: {
        "now": "thick plants on 19 Nov (satellite NDVI 0.73, mixed with its neighbours)", "soil": "74% for 1-10 Nov", "why_not": None,
        "sentences": ["Its greenness (NDVI) went up by 0.37 from 23 October (0.36) to 19 November (0.73)."], "slope": "17%"})
    result = await _ask(plot_number=2, outlined_field=True)
    assert asked == {"number": 2, "outlined_field": True, "metadata": {"cog_status": "ready", "cog_key": "photo.tif"}}
    assert world["told"][0][3] == [30.42, -1.70, 30.421, -1.699]  # the field, not the farm
    assert "plants" not in result and "together" not in result  # the whole photo's figures are not this field's
    said = tool.reply(result)
    assert "Nursery" in said.split("\n")[0] and "0.73, mixed with its neighbours" in said.split("\n")[0]
    assert "- Its greenness (NDVI) went up by 0.37" in said and "- **Slope:** 17%" in said and "- **Soil moisture around it:** 74%" in said
    # already on the map: it still goes to the field
    world["reused"] = True
    await _ask(plot_number=2, outlined_field=True)
    assert world["told"][-1][2:4] == (False, [30.42, -1.70, 30.421, -1.699])
    assert (await _ask(plot_number=9, outlined_field=True))["error"].startswith("The person outlined no Field 9")


@pytest.mark.anyio
async def test_a_field_with_no_figure_says_why(world):
    said = tool.reply({"status": "success", "photo": "x", "missing": [], "layers": [], "sources": [], "field": {
        "name": "Plot 3", "now": None, "soil": None, "sentences": [], "slope": None, "why_not": "Too small or narrow for the satellite"}})
    assert said == "**Plot 3 has no satellite figure of its own. Too small or narrow for the satellite.**"


def test_the_short_answer_is_a_fraction_of_every_sentence_and_keeps_what_must_not_be_missed():
    """Roger, 2026-11-23: three dense paragraphs lost the reader."""
    said = sv.words(_view())
    result = {"status": "success", "photo": "Cyampirita_Orthophoto", **said, "layers": [], "not_drawn": []}
    everything = " ".join(said["plants"]["sentences"] + said["soil"]["sentences"] + [said["together"]])  # the first answer
    assert len(tool.reply(result).split()) < 0.75 * len(everything.split())
    # a look weeks older and a hazy corner: said still, in the view's own sentences
    said["plants"]["care"] = ["34% of the photo was last seen earlier and is drawn in grey: clouds hid it on 19 Nov. Do not "
                              "compare it with the rest.", "2% of the photo was seen only through haze and may look less green than it is."]
    answer = tool.reply(result)
    points = answer.split("\n\n")[1].split("\n")
    assert [point.split(":**")[0] for point in points] == ["- **Plants", "- **Soil moisture", "- **Read with care"]
    assert "- **Read with care:** 34% of the photo was last seen earlier and is drawn in grey" in answer
    assert "2% of the photo was seen only through haze and may look less green than it is." in answer
    # with nothing said together, the first line is still a finding, not a greeting
    result["together"] = None
    assert tool.reply(result).startswith("**All of this land is green with crops or other plants.**\n\n- **Plants:**")
    result["plants"] = None
    assert tool.reply(result).startswith("**Soil moisture under Cyampirita_Orthophoto reads 65%.**\n\n- **Soil moisture:**")
    assert tool.reply(result).endswith("Sources: FAO WaPOR, 100 m squares")


@pytest.mark.anyio
async def test_a_map_that_is_there_already_is_shown_again_without_moving_the_reader(world):
    world["reused"] = True
    result = await _ask()
    assert world["told"] == [("Showing Plants", "Lplants", False, None, PLANTS_SHOWN)] and result["layers"][0]["already_on_map"]


@pytest.mark.anyio
async def test_one_missing_part_is_said_in_plain_words_and_the_other_still_comes(world):
    world["view"] = _view(soil=False, soil_missing="FAO's soil moisture file could not be read just now.")
    result = await _ask()
    assert result["status"] == "success" and result["soil"] is None and result["together"] is None
    said = tool.reply(result)
    assert "- **Read with care:** FAO's soil moisture file could not be read just now." in said
    assert "**Soil moisture:**" not in said
    assert said.endswith(f"The map shows plants: tap a hexagon to read it. {ONE_TAP_AWAY}\n\nSources: Sentinel-2, 10 m squares")


@pytest.mark.anyio
async def test_a_layer_that_could_not_be_drawn_is_owned_up_to_and_the_numbers_still_told(world):
    world["drawn"] = False
    result = await _ask()
    assert result["not_drawn"] == ["the plants map"] and result["showing"] is None and world["told"] == []
    assert "I could not draw the plants map just now; the numbers above still hold." in tool.reply(result)


@pytest.mark.anyio
@pytest.mark.parametrize("change, error", [
    ({"type": "vector"}, "Layer Lphoto is type 'vector', not a drone photo."),
    ({"bounds": None}, "This photo has no place on the map yet, so the satellite cannot be matched to it."),
])
async def test_only_a_drone_photo_with_a_place_is_read(world, change, error):
    world["row"] = {**world["row"], **change}
    assert await _ask() == {"status": "error", "error": error}
    assert world["asked"] == []


@pytest.mark.anyio
async def test_a_photo_the_asker_may_not_read_is_refused_before_anything_is_looked_at(world):
    world["row"] = None  # chat_layers.read gave nothing (src/tools/test_chat_layers.py)
    assert await _ask() == {"status": "error", "error": "Layer Lphoto is not on this map, or not yours to read."}
    assert world["asked"] == []


@pytest.mark.anyio
async def test_a_failure_is_told_in_plain_words_never_as_raw_error_text(world):
    world["view"] = RuntimeError("CPLE_OpenFailedError: '/vsicurl/https://...' not recognized")
    result = await _ask()
    assert result == {"status": "error", "error": "The satellite view could not be made just now. Nothing was added to the map."}
    assert tool.reply(result) == "The satellite view could not be made just now. Nothing was added to the map."
    world["view"] = sv.View(bbox=tuple(BOX), today=TODAY, plants=None, plants_missing="No satellite pass saw this ground clearly "  # type: ignore[arg-type]
                            "in the last 180 days.", soil=None, soil_missing="FAO has not published soil moisture for the last weeks.")
    assert (await _ask())["error"] == ("No satellite pass saw this ground clearly in the last 180 days. "
                                       "FAO has not published soil moisture for the last weeks.")

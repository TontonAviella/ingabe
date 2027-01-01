"""How a plant count is said and drawn (src/tools/drone_photo_tools.py): to two figures, and plants alone unless
the person asked for the other green."""

from __future__ import annotations

import contextlib
import dataclasses
from pathlib import Path
import types
import re
import pytest

from src.services import count_check, field_taps
from src.tools import chat_layers
from src.tools import drone_photo_tools as tools


def test_a_count_is_said_to_two_figures_because_the_test_put_it_within_18_percent():
    said = {count: tools.plants_about(count) for count in (0, 7, 95, 99, 100, 163, 702, 745, 4987, 12345)}
    assert said == {0: 0, 7: 7, 95: 95, 99: 99, 100: 100, 163: 160, 702: 700, 745: 740, 4987: 5000, 12345: 12000}


def test_the_map_gets_the_plants_alone_unless_the_other_green_was_asked_for():
    def point(code):
        return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [30.0, -2.0]},
                "properties": {"kind": "plant" if code == 0 else "other_green", "kind_code": code}}

    found = {"type": "FeatureCollection", "features": [point(0), point(1), point(0), point(1), point(1)]}
    alone = tools.points_drawn(found, show_other_green=False)
    assert [f["properties"]["kind_code"] for f in alone["features"]] == [0, 0]
    assert tools.points_drawn(found, show_other_green=True) is found
    assert len(found["features"]) == 5  # the kept answer itself is not changed
    # the choice is always stated (every tool argument is required), and its description says when to say yes
    assert "ONLY when the person asks" in tools.CountPlantsArgs.model_fields["show_other_green"].description


@pytest.mark.anyio
async def test_a_count_carries_the_persons_own_check_only_for_the_field_they_checked(monkeypatch):
    square = {"type": "Polygon", "coordinates": [[[30, -2], [30.001, -2], [30.001, -1.999], [30, -1.999], [30, -2]]]}
    other = {"type": "Polygon", "coordinates": [[[31, -2], [31.001, -2], [31.001, -1.999], [31, -1.999], [31, -2]]]}
    rows = [{"id": "a", "number": 3, "geometry": square}]

    async def kept(s3, bucket, key, layer_id):
        return rows

    async def summary(s3, bucket, key, layer_id, row):
        return {"said": "In the 1 part you checked, the app counted 38 plants and you counted 41."} if row["id"] == "a" else None

    monkeypatch.setattr(field_taps, "enabled", lambda: True)
    monkeypatch.setattr(field_taps, "kept", kept)
    monkeypatch.setattr(count_check, "summary", summary)

    def plot(number, geometry):
        return {"type": "Feature", "geometry": geometry, "properties": {"number": number}}

    assert "you counted 41" in await tools._checked_by_a_person(None, "b", "photo", "L1", plot(3, square))
    # a plot with the same number but another shape is not the field that was checked (Ingabe's own plots)
    assert await tools._checked_by_a_person(None, "b", "photo", "L1", plot(3, other)) is None
    assert await tools._checked_by_a_person(None, "b", "photo", "L1", plot(4, square)) is None
    monkeypatch.setattr(field_taps, "enabled", lambda: False)
    assert await tools._checked_by_a_person(None, "b", "photo", "L1", plot(3, square)) is None


def test_a_count_must_say_whether_the_number_is_a_field_or_a_plot():
    """Field 7 (outlined by the person) and Plot 7 (found by Ingabe) are different pieces of land: the tool cannot be
    called without saying which, so a number is never looked up in the wrong set by default."""
    import pydantic
    import pytest

    from src.tools.drone_photo_tools import CountPlantsArgs

    assert CountPlantsArgs.model_fields["outlined_field"].is_required()
    with pytest.raises(pydantic.ValidationError):
        CountPlantsArgs(layer_id="L1", plot_number=7, show_other_green=False)  # type: ignore[call-arg]
    assert CountPlantsArgs(layer_id="L1", plot_number=7, show_other_green=False, outlined_field=True).outlined_field is True


def _field(number, area_ha):
    return types.SimpleNamespace(name=f"Plot {number}", area_ha=area_ha, measured_ha=None)


def test_sage_is_given_sizes_it_cannot_rank_wrongly():
    """Given "480 m²" and "0.10 ha", Sage called the first the largest plot (Murambi, 2026-12-16)."""
    told = tools._sizes([_field(8, 0.048), _field(2, 0.102), _field(15, 0.028)])
    assert told == {"largest": "Plot 2, 1,020 m² (0.10 ha)", "smallest": "Plot 15, 280 m²",
                    "largest_first": ["Plot 2", "Plot 8", "Plot 15"], "total": "1,780 m² (0.18 ha)"}
    # a parcel of 0.60 ha with 0.36 ha of it on the photo: its size is the register's, the total is of what the photo shows
    cut = types.SimpleNamespace(name="Parcel 13", area_ha=0.60, measured_ha=0.36)
    told = tools._sizes([_field(8, 0.048), cut])
    assert told is not None and told["largest"].startswith("Parcel 13, 6,000 m²") and "total" not in told
    assert told["total_on_the_photo"] == "4,080 m² (0.41 ha)"
    assert tools._sizes([]) is None


@pytest.mark.parametrize("cm, camera, starts", [
    (3.2, "colour", "Yes, for one plot at a time"), (0.3, "colour", "Yes: every plot is counted by itself"),
    (8.0, "colour", "No: it is 8.0 cm a pixel"), (1.0, "colour", "No: it is 1.0 cm a pixel"),
    (3.2, "multispectral", "No: Ingabe's plant counters read normal colour photos only"), (None, "colour", "No:")])
def test_sage_knows_before_offering_whether_plants_can_be_counted(cm, camera, starts):
    analysis = types.SimpleNamespace(camera=camera, look=types.SimpleNamespace(resolution_cm=cm))
    said = tools._plant_counts(analysis)
    assert said.startswith(starts)
    assert said.startswith("Yes") or "Do not offer a count" in said


def test_sage_is_told_what_a_close_look_would_have_checked_as_something_to_check():
    """Six things to check at Murambi were kept since 16 December and neither the map nor Sage ever said them."""
    from src.services import close_look, drone_cards

    look = close_look.FieldLook("ready", {"field": {"worth_a_look": ["the track is worn"], "cannot_tell": []}, "squares": []})
    told = tools._to_check(drone_cards.Here(look=look))
    assert told is not None and told["things"] == ["The track is worn."]
    assert "never as found" in told["how_to_say_it"] and "You, an AI, read these" in told["how_to_say_it"]
    for nothing in (None, close_look.FieldLook("none"),
                    close_look.FieldLook("ready", {"field": {"worth_a_look": [], "cannot_tell": []}, "squares": []})):
        assert tools._to_check(drone_cards.Here(look=nothing)) is None


def test_no_answer_tells_anyone_to_fly():
    """Roger, 2026-10-11: Ingabe works with the photo it has; how and when to fly is not its business."""
    root = Path(tools.__file__).parents[1]
    files = ["services/drone_cards.py", "services/drone_first_look.py", "services/plant_finder.py",
             "tools/drone_photo_tools.py", "tools/raster_interpret.py"]
    for name in files:
        said = re.findall(r"(?i)\bre-?fly\b|\bfly (?:again|a|the|lower|higher|with)\b|nearer to midday", (root / name).read_text())
        assert not said, f"{name}: {said}"


@pytest.mark.anyio
@pytest.mark.parametrize("green", [False, True])
async def test_sage_gives_no_number_where_most_of_the_green_is_not_known_to_be_crop(monkeypatch, green):
    """Plot 6 of the Murambi photo: 184 crop plants known among 3,468 green things on ground 98% bare. The count says
    "221", and about ten times as many seedlings stood there (2026-12-21)."""
    from src.services import photo_context, photo_plots, plant_finder, sharp_plants

    feature = {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [[[29, -2], [29.0002, -2], [29.0002, -1.9998], [29, -2]]]},
               "properties": {"number": 6, "area_ha": 0.033, "bare_share": 0.982}}
    plots = types.SimpleNamespace(source="found", count=1, geojson={"features": [feature]})
    points = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [29.0001, -1.99995]}, "properties": {"kind_code": k}} for k in (0, 1)]}
    found = plant_finder.PlantsFound(
        plot=6, plants=221, other_green=3284, plot_area_m2=332.0, counted_area_m2=332.0, counted_share=1.0, per_ha=6660, squares=9,
        squares_counted=9, squares_refused=0, squares_unreadable=0, cm_per_px=0.3, method=sharp_plants.METHOD, done_at="", points=points, seen=184)
    drawn = []

    def answers(value):
        async def answer(*_, **__):
            return value
        return answer

    @contextlib.asynccontextmanager
    async def action(_, words, bounds=None):
        payload = types.SimpleNamespace(updates={})
        yield payload
        drawn.append((words, payload.updates["add_geojson_layer"]))

    monkeypatch.setattr(tools, "_photo", answers(({"metadata": {"cog_key": "cog"}, "layer_id": "L1", "bounds": None}, None)))
    monkeypatch.setattr(tools, "get_async_s3_client", answers(None))
    monkeypatch.setattr(tools, "get_bucket_name", lambda: "b")
    monkeypatch.setattr(photo_context, "cog_url", answers("url"))
    monkeypatch.setattr(photo_plots, "outlined_plots", answers(None))
    monkeypatch.setattr(photo_plots, "current_plots", answers(plots))
    monkeypatch.setattr(plant_finder, "load_found", answers(found))
    monkeypatch.setattr(plant_finder, "note_counted", answers(None))
    monkeypatch.setattr(tools, "_crop_seen", answers(None))
    monkeypatch.setattr(tools, "_checked_by_a_person", answers(None))
    monkeypatch.setattr(tools, "kue_ephemeral_action", action)
    monkeypatch.setattr(chat_layers, "read", answers({}))
    meta = types.SimpleNamespace(user_uuid="u", session=None, project_id="P", conversation_id=1)
    said = await tools.count_plants_in_plot(
        tools.CountPlantsArgs(layer_id="L1", plot_number=6, outlined_field=False, show_other_green=green), meta)
    assert said["say_it_as"] == "plants too small to count yet"
    assert "221" not in str(said) and "184" not in str({k: v for k, v in said.items() if k != "plants_ringed"})
    if not green:
        assert said["status"] == "no_number" and "under about 10 cm wide" in said["why"] and drawn == []
        return
    # asked where the weeds are: the green is drawn, still with no number of plants
    assert said["status"] == "success" and said["plants_about"] is None and said["plants_per_ha_in_counted_part"] is None
    words, layer = drawn[0]
    assert words == "Drawing the green seen in Plot 6" and "plants too small to count yet" in str(layer)


@pytest.mark.anyio
async def test_sage_follows_the_person_on_which_plots_there_are(monkeypatch):
    """A plot the person took off is no plot, and their own fields, once among the plots, are not told a second time."""
    from src.services import drone_plots, photo_context, photo_plots

    def feature(number, **more):
        return {"type": "Feature", "geometry": None, "properties": {"number": number, "area_ha": 0.1, **more}}

    plots = drone_plots.PlotSet(
        geojson={"features": [feature(1), feature(3), feature(drone_plots.FIELDS_FROM + 1, field=1)]}, found_at="t",
        seconds=0, source="found", read_m_per_px=0.5, version="v1", taken_off=(2,))

    def answers(value):
        async def answer(*_, **__):
            return value
        return answer

    monkeypatch.setattr(tools, "_photo", answers(({"metadata": {"cog_key": "cog"}, "layer_id": "L1", "bounds": None}, None)))
    monkeypatch.setattr(tools, "get_async_s3_client", answers(None))
    monkeypatch.setattr(tools, "get_bucket_name", lambda: "b")
    monkeypatch.setattr(photo_context, "cog_url", answers("url"))
    monkeypatch.setattr(photo_plots, "outlined_plots", answers(None))
    monkeypatch.setattr(photo_plots, "current_plots", answers(plots))
    monkeypatch.setattr(chat_layers, "read", answers({}))
    meta = types.SimpleNamespace(user_uuid="u", session=None, project_id="P", conversation_id=1)

    async def asked(number):
        return (await tools.count_plants_in_plot(
            tools.CountPlantsArgs(layer_id="L1", plot_number=number, outlined_field=False, show_other_green=False), meta))["error"]

    assert await asked(2) == "Plot 2 is taken off: a person said it is no field. It can be put back in Fields."
    assert await asked(9) == "No plot 9 on this photo (plots 1-3)."  # never the number a joined field has inside Ingabe
    here = types.SimpleNamespace(plots=plots)
    assert await tools._own_fields_apart({"metadata": {}, "layer_id": "L1"}, meta, here) is None

    none_left = dataclasses.replace(plots, geojson={"features": []}, taken_off=(1, 2, 3))
    monkeypatch.setattr(photo_plots, "current_plots", answers(none_left))
    assert await asked(3) == "Plot 3 is taken off: a person said it is no field. It can be put back in Fields."
    assert await asked(9) == "No plot 9 on this photo (it has no plot)."


@pytest.mark.anyio
async def test_a_card_is_answered_in_the_chat_with_what_the_page_needs_to_bring_it_up(monkeypatch):
    """Roger, 2026-12-24: the chat brings the card up "instead of burning tokens looking for the same things"."""
    from src.services import drone_cards, farm_records
    from src.services.field_facts import FieldFacts

    def answers(value):
        async def answer(*_, **__):
            return value
        return answer

    report = types.SimpleNamespace(kind=farm_records.SOIL_REPORT)
    here = types.SimpleNamespace(fields=(FieldFacts(5, "Plot 5", 0.062, "620 m²", plants_said="about 3,400 plants"),), records=(report,), plots=None)
    asked = []

    def card(card_id, analysis, given):
        asked.append((card_id, analysis, given))
        if card_id == "fertilizer":
            raise KeyError(card_id)
        return {"id": card_id, "status": "cant_tell" if card_id == "weeds" else "ready", "must_ask": False, "items": [], "look": None,
                "what": "A finding. More of it.", "todo": "A step. Another.", "how_sure": {"label": "Low", "because": ["One reason"]}}

    monkeypatch.setattr(tools, "_photo", answers(({"layer_id": "L1"}, None)))
    monkeypatch.setattr(tools, "_context", answers(types.SimpleNamespace(here=here, analysis="analysis")))
    monkeypatch.setattr(drone_cards, "answer_card", card)

    async def told_of(card_id, land=None):
        return await tools.answer_from_card("L1", card_id, land, types.SimpleNamespace())  # type: ignore[arg-type]

    told = await told_of("plots_green")
    assert told == ("**A finding.**\n\nMore of it.\n\n**Next:** A step.\n\n**How sure:** low. One reason.\n\nSources: drone photo",
                    {"layer_id": "L1", "card_id": "plots_green", "plot": None})
    assert asked == [("plots_green", "analysis", here)]
    assert str((await told_of("soil") or [""])[0]).endswith("Sources: your lab report")
    of_plot = await told_of("plant_count", "Plot 5")
    assert of_plot is not None and of_plot[0].startswith("**Plot 5: about 3,400 plants, counted from the photo.**") and of_plot[1]["plot"] == 5
    # no answer on this photo, no such card, no such plot, nothing known of that plot's crop: the model's
    for card_id, land in (("weeds", None), ("fertilizer", None), ("plant_count", "Plot 6"), ("crop_types", "Plot 5")):
        assert await told_of(card_id, land) is None
    monkeypatch.setattr(tools, "_photo", answers((None, {"status": "error"})))  # not this person's photo
    assert await told_of("plots_green") is None

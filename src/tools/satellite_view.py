"""Sage's tool for what the satellites say of the land on a drone photo: one map of it at a time, and in words.

The maps and their words are land_maps', the drawing satellite_layers'; this handler checks the photo is the asker's, puts the
map the question asks for on the map and hands back the facts. `reply` turns those facts into the answer the fast path gives
without a model, so the same sentences are said either way.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field
from shapely.geometry import shape

from src.routes.websocket import kue_ephemeral_action
from src.services import field_facts, land_days, land_maps, photo_context, photo_plots, satellite_view
from src.structures import get_async_read_connection
from src.tools.pyd import IngabeToolCallMetaArgs
from src.utils import get_async_s3_client, get_bucket_name

logger = logging.getLogger(__name__)

TOOL_NAME = "show_plants_and_soil_from_satellite"
SOURCES = ("Plants: Sentinel-2 satellite, 10 m squares, each square's newest clear look.",
           "Soil moisture: FAO WaPOR v3 estimate, 100 m squares, one value every 10 days.")
_SOURCES = {"plants": SOURCES, "soil_moisture": SOURCES,
            "growth": ("Growth: Sentinel-2 satellite, 10 m squares, two clear days compared.",),
            "leaf_water": ("Leaf water: Sentinel-2 satellite, near and short-wave infrared, 20 m squares.",),
            "slope": ("Slope: Copernicus GLO-30 heights, 30 m squares.",)}
Shown = Literal["plants", "growth", "leaf_water", "soil_moisture", "slope"]


class ShowPlantsAndSoilFromSatelliteArgs(BaseModel):
    layer_id: str = Field(
        ...,
        description="The layer_id of the drone photo (orthophoto raster) whose crops or plants the question is about.",
    )
    show: Shown = Field(
        ...,
        description="The one map the question asks for: plants (NDVI, crop health; also when it asks for no map in particular), growth (how much greener each place became in "
                    "the last weeks), leaf_water (water in the leaves), soil_moisture, or slope (how steep the land is).",
    )
    plot_number: Optional[int] = Field(
        ...,
        description="Only when the question is about ONE field or plot: its number, as get_drone_photo_findings gives it. The map "
                    "then goes there and the answer is that field's own. Pass null for the whole photo.",
    )
    outlined_field: bool = Field(
        ..., description="With plot_number: true for a field the person outlined ('Field 7'), false for a plot ('Plot 7') or when "
                         "plot_number is null.")
    months_back: Optional[list[int]] = Field(
        ..., description="When the question asks about an earlier time or a change over time: how many months back, each as a number. Last "
                         "month or a month ago is [1], the last three months [3], last year or this time last year [12], last month and last "
                         "year [1, 12]. Up to 13. Pass null when it asks how things are now.")
    day: Optional[date] = Field(
        ..., description="When the question names an earlier date instead: that date as YYYY-MM-DD, the 15th for a month (\"in October\"). "
                         "Pass null otherwise.")


async def show_plants_and_soil_from_satellite(
    args: ShowPlantsAndSoilFromSatelliteArgs, meta: IngabeToolCallMetaArgs
) -> dict[str, Any]:
    """What the satellites say of the land on a farm's drone photo. Puts ONE map on the photo, the one the question
    asks for (`show`), in place of the one shown before, and returns what it says. The others stay one tap away in
    Layers. plants: NDVI on every 10 m square, each square's newest clear look with its date; growth: how much NDVI
    rose or fell between two clear days; leaf_water: the water in the leaves, for the whole farm; soil_moisture: FAO's
    estimate in 100 m squares for the newest ten days; slope: from heights 30 m apart. With plants or soil_moisture
    both of these are told, and what they show together. With `plot_number` the answer is one field's own (`field`): how
    green it is now, how that changed, its best of the last year, its soil moisture and slope; say when its figure is
    mixed with its neighbours, and never give the whole photo's figures as that field's. With `months_back` or `day` the answer
    is `compared`: that time beside the newest reading, for plants and soil moisture together or for the one map asked for,
    and the map shows the earlier day.

    WHEN TO USE: crop health, plant condition, greenness, NDVI, growth in the last weeks, dry leaves, soil moisture or
    slope on an uploaded drone photo, now or at any time in the last 13 months ("how did the NDVI change since last month",
    "is the soil wetter than last year", "are my plants healthy", "show NDVI on my photo", "where did the crop grow
    most", "is the soil wet enough here", "how steep is my land"), and as the satellite half of "how is my crop doing"
    after get_drone_photo_findings. A colour drone photo has no near-infrared band, so its NDVI comes from here.
    WHEN NOT TO USE: what is in each plot, plant counts or plot sizes (get_drone_photo_findings,
    count_plants_in_plot); greenness of a district, sector or cell, or a history longer than 13 months (the NDVI and
    field-health tools); a drone file that already holds NDVI values (find_stress_zones, interpret_raster_health);
    when the user names GRVI or asks for the drone photo's own colours (analyze_rgb_field).
    Say the returned sentences in plain words and add no numbers of your own; keep the dates, and say when part
    of the photo carries an older look."""
    async with get_async_read_connection() as conn:
        row = await conn.fetchrow(
            "SELECT layer_id, name, type, bounds, owner_uuid, metadata FROM map_layers WHERE layer_id = $1", args.layer_id)
    if not row:
        return {"status": "error", "error": f"Layer {args.layer_id} not found."}
    if str(row["owner_uuid"]) != str(meta.user_uuid):
        return {"status": "error", "error": f"Layer {args.layer_id} is not owned by you."}
    if row["type"] != "raster":
        return {"status": "error", "error": f"Layer {args.layer_id} is type '{row['type']}', not a drone photo."}
    if not row["bounds"]:
        return {"status": "error", "error": "This photo has no place on the map yet, so the satellite cannot be matched to it."}
    bounds = [float(v) for v in row["bounds"]]
    name = str(row["name"] or "this photo")
    s3, bucket = await get_async_s3_client(), get_bucket_name()
    photo_key, photo_url = await photo_context.stored_photo(s3, bucket, row["metadata"])
    asked = None
    if args.plot_number is not None:
        if not photo_url:
            return {"status": "error", "error": "The photo is still being processed, so its fields are not known yet."}
        asked = await photo_plots.asked_for(s3, bucket, args.layer_id, photo_context.known_metadata(row["metadata"]), photo_url,
                                            args.plot_number, args.outlined_field)
        if asked.feature is None:
            return {"status": "error", "error": asked.why_not}

    show, instead = args.show, []
    try:
        land = await asyncio.to_thread(land_maps.make, bounds, date.today(), show, photo_key, photo_url)
        if show == "growth" and land_maps.BY_KEY[show].told(land) is None:
            # one clear day says how green the plants are, though not how they changed: that is shown, and why
            show, instead = "plants", [land_maps.BY_KEY["growth"].missing]
            land = await asyncio.to_thread(land_maps.make, bounds, date.today(), show, photo_key, photo_url)
    except satellite_view.NoPicture as why:
        return {"status": "error", "error": str(why)}
    except Exception:  # noqa: BLE001 - told to the reader in plain words; the cause is in the log
        logger.exception("land map %s failed for layer %s", show, args.layer_id)
        return {"status": "error", "error": "The satellite view could not be made just now. Nothing was added to the map."}
    one = land_maps.BY_KEY[show]
    with_view = show in ("plants", "soil_moisture")
    said = satellite_view.words(land.view) if with_view and land.view else {"plants": None, "soil": None, "together": None, "missing": []}
    said["missing"] = [*instead, *said["missing"]]
    told = one.told(land)
    if told is None and not (said["plants"] or said["soil"]):
        return {"status": "error", "error": " ".join(said["missing"]) or one.missing}

    whole, outline = ("The whole farm", None) if asked is None or asked.feature is None else (asked.name, asked.feature["geometry"])
    compared: list[dict[str, Any]] = []
    for key in ((show, "soil_moisture" if show == "plants" else "plants") if with_view else (show,)) if args.months_back or args.day else ():
        wanted = [day for months in args.months_back or [] if months > 0 and (day := land_days.months_before(land, key, months))]
        # leaf water is measured for a whole farm, never for one field
        of = ("The whole farm", None) if key == "leaf_water" else (whole, outline)
        try:
            one_compared = await land_days.apart(land_days.compared, land, key, [*wanted, *([args.day] if args.day else [])], *of,
                                                 args.months_back or [])
        except satellite_view.NoPicture as why:
            said["missing"].append(str(why))
            continue
        if one_compared:
            compared.append({"key": key, **one_compared})
    beside = next((one for one in compared if one["key"] == show), None)
    then = beside["shown"] if beside else None

    layers = await land_maps.put([show], land, photo_layer_id=args.layer_id, photo_name=name, photo_key=photo_key,
                                 photo_url=photo_url, user_uuid=meta.user_uuid, map_id=meta.map_id, project_id=meta.project_id)
    field = None
    if asked is not None and asked.feature is not None:
        outline = asked.feature["geometry"]
        field = {"name": asked.name, **await asyncio.to_thread(land_maps.field_told, bounds, field_facts.from_above(asked.feature), date.today())}
        go_to: Optional[list[float]] = list(shape(outline).bounds)
    else:
        go_to = bounds
    for layer in layers:
        async with kue_ephemeral_action(meta.conversation_id, f"Showing {one.name}", layer_id=layer.layer_id,
                                        update_style_json=not layer.reused, bounds=None if layer.reused and field is None else go_to,
                                        show_land_map={"photo": args.layer_id, "kind": layer.kind, **({"day": then["day"]} if then else {})}):
            await asyncio.sleep(0.2)

    return {
        "status": "success",
        "photo": name,
        "showing": one.name if layers else None,
        "one_tap_away": [other.name for other in land_maps.MAPS if other.key != show],
        # an earlier time beside now; else one field's own words, in place of the whole photo's
        **({"compared": compared, "map_shows": (then or beside["now"])["when"] if beside else "the newest reading", "missing": said["missing"]}
           if any(one["then"] or one["care"] for one in compared) else
           {**({"field": field, "missing": instead} if field else said),
            **({"map": {"says": told.says, "facts": list(told.facts)}} if told and not with_view and not field else {})}),
        "layers": [{"layer_id": layer.layer_id, "name": layer.name, "kind": layer.kind, "already_on_map": layer.reused}
                   for layer in layers],
        "not_drawn": [] if layers or told is None else [f"the {one.name.lower()} map"],
        "sources": list(_SOURCES[show]),
    }


async def one_field_named(text: str, layer_id: str, metadata: Any) -> dict[str, Any]:
    """"Is the soil wet in Nursery?" is about that field: the arguments that say so, for a question answered with no model. No
    number when the words name no field of this photo by the farm's own name; the question is then the whole photo's."""
    s3, bucket = await get_async_s3_client(), get_bucket_name()
    _, photo_url = await photo_context.stored_photo(s3, bucket, metadata)
    named = await photo_plots.named_in(text, s3, bucket, layer_id, photo_context.known_metadata(metadata), photo_url) if photo_url else None
    number, outlined = named or (None, False)
    return {"plot_number": number, "outlined_field": outlined}


# What each part of the answer is read from, for the line of sources under it.
# No brackets: the app shows each source as a chip and drops them (sageReplyText.ts).
_SOURCE_OF = {"plants": "Sentinel-2, 10 m squares", "soil": "FAO WaPOR, 100 m squares", "slope": "Copernicus heights, 30 m squares"}


def _reply_compared(result: dict[str, Any]) -> str:
    """An earlier time beside now: the finding first, then what else was read, each with its two dates."""
    said = [(one["what"], sentence) for one in result["compared"] for sentence in one["sentences"]]
    care = [*(line for one in result["compared"] for line in one["care"]), *result["missing"]]
    if not said:
        return " ".join(care)
    points = [f"- **{what}:** {sentence}" for what, sentence in said[1:]]
    if care:
        points.append("- **Read with care:** " + " ".join(dict.fromkeys(care)))
    parts = [f"**{said[0][1]}**", *(["\n".join(points)] if points else [])]
    if result.get("showing"):
        parts.append(f"The map shows {result['showing'].lower()}, {result['map_shows']}: tap the date on its key for other days.")
    parts.append("Sources: " + " · ".join(str(source).split(": ", 1)[1].rstrip(".") for source in result["sources"]))
    return "\n\n".join(parts)


def reply(result: dict[str, Any]) -> str:
    """The answer in words, from the tool's own sentences, in the shape of Sage's other answers (AnswerStyle in
    system_prompt.py): one bold line that says the finding, a few short points, the sources.

    Roger, 2026-11-23: the first answer said every sentence the view holds, three dense paragraphs, and lost the
    reader. This one leads with what plants and soil say together and keeps, of the rest, what the reader came
    for (how green, which way it is going, how wet) and what must not be missed (an older look, haze, an
    estimate). The days each square was seen and the soil's fuller caveats are on the map's key, on a tap of a
    hexagon, and in the satellite question card, which says every sentence."""
    if result.get("status") != "success":
        return str(result.get("says") or result.get("error") or "The satellite view could not be made just now.")
    if result.get("compared"):
        return _reply_compared(result)
    plants, soil, field, shown = result.get("plants"), result.get("soil"), result.get("field"), result.get("map")
    if field:
        head = f"{field['name']}: {field['now']}." if field["now"] else (
            f"{field['name']} has no satellite figure of its own. {field['why_not'] or 'The satellite has not been read for it yet'}.")
    elif shown:
        head = shown["facts"][0].rstrip(".") + "."
    elif result.get("together"):
        head = result["together"]
    elif plants:
        head = plants["parts"]["green"]
    else:
        head = f"Soil moisture under {result['photo']} reads {soil['median']:.0f}%." if soil else "Here is what the satellites show."
    points = [f"- {sentence}" for sentence in (field["sentences"] if field else shown["facts"][1:] if shown else [])]
    if field and field["soil"]:
        points.append(f"- **Soil moisture around it:** {field['soil']}")
    if field and field["slope"]:
        points.append(f"- **Slope:** {field['slope']}")
    if plants:
        points.append("- **Plants:** " + plants["short"])
    if soil:
        points.append("- **Soil moisture:** " + soil["short"])
    care = [*(plants["care"] if plants else []), *([soil["care"]] if soil else []), *(result.get("missing") or [])]
    if care:
        points.append("- **Read with care:** " + " ".join(care))
    parts = [f"**{head}**", *(["\n".join(points)] if points else [])]
    if result.get("showing"):
        others = [name.lower() for name in result["one_tap_away"]]
        parts.append(f"The map shows {result['showing'].lower()}: tap a hexagon to read it." + (
            f" {', '.join(others[:-1]).capitalize()} and {others[-1]} are one tap away." if others else ""))
    if result.get("not_drawn"):
        parts.append(f"I could not draw {' or '.join(result['not_drawn'])} just now; the numbers above still hold.")
    read = [_SOURCE_OF[name] for name, part in (("plants", plants or (field and field["now"])), ("soil", soil or (field and field["soil"])),
                                                ("slope", field and field["slope"])) if part]
    if shown:
        read = [str(source).split(": ", 1)[1].rstrip(".") for source in result["sources"]]
    if read:
        parts.append("Sources: " + " · ".join(read))
    return "\n\n".join(parts)

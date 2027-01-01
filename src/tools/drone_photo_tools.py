"""Sage's tools for a drone photo on the map: what the question cards found, and the plants in one plot.

Both read the same facts the cards use (src/services/photo_context.py), so Sage and the cards agree.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import uuid
from typing import Any, Optional, Sequence

from pydantic import BaseModel, Field
from shapely.geometry import shape

from src.dependencies.redis_client import get_async_redis
from src.routes.websocket import kue_ephemeral_action
from src.services import (
    card_questions,
    close_look,
    count_check,
    drone_cards,
    drone_plots,
    drone_vision,
    farm_records,
    field_checks,
    field_facts,
    field_flights,
    field_health,
    field_taps,
    photo_context,
    photo_plots,
    plant_finder,
    record_links,
    satellite_view,
    sharp_plants,
)
from src.structures import async_read_conn
from src.tools import chat_layers
from src.tools.geojson_transport import geojson_layer_update
from src.tools.pyd import IngabeToolCallMetaArgs
from src.utils import get_async_s3_client, get_bucket_name, get_s3_client

logger = logging.getLogger(__name__)

# The cards Sage reads for an overview, in this order: plots, crops, problems, stage, weeds, bare ground.
FINDING_CARDS = ("field_outlines", "crop_types", "plot_problems", "plot_stage", "weeds", "bare_ground", "plots_green")
FROM_SATELLITE_NOTE = (
    f"'from_satellite' is Sentinel-2's NDVI on the {satellite_view.SQUARE_M} m squares lying wholly inside the field "
    "that had a clear look on the day named: not a reading of the drone photo, and not always of the whole field. A "
    f"field with fewer than {satellite_view.FIELD_SQUARES} such squares has a figure '{satellite_view.MIXED_SAID}': part of the "
    "land in it is not the field's, so say that with it, and do not call a small difference between such fields a real one. "
    "Do not rank fields seen on different days against each other.")
RECORD_CARDS = ("soil", "history")  # added when the project has a lab report or harvest records
MAX_FIELDS_ACROSS_FLIGHTS = 10  # fields whose other flights are listed too: each adds several lines to the answer
MAX_FIELDS_TOLD = 60  # fields listed one by one in Sage's findings; more are counted, not listed
SPOT_COLOUR = "#FFFFFF"  # a white ring around each plant counted (Roger, 18 Dec 2026: as the helpers marked them)
OTHER_GREEN_COLOUR = "#2F80ED"  # green that is not a crop plant: weed, grass or bush

_LAYER_ON_MAP_SQL = """
SELECT l.layer_id, l.name, l.bounds, l.metadata
  FROM map_layers l
  JOIN user_mundiai_maps m ON m.id = $2 AND l.layer_id = ANY(m.layers)
 WHERE l.layer_id = $1 AND l.type = 'raster'
"""


class DronePhotoArgs(BaseModel):
    layer_id: str = Field(..., description="The layer_id of the drone photo (a raster layer on the map).")


class CountPlantsArgs(BaseModel):
    layer_id: str = Field(..., description="The layer_id of the drone photo (a raster layer on the map).")
    plot_number: int = Field(..., description=("The number of the plot as shown on the photo and in Answers, "
                                               "or of the field when outlined_field is true. On a photo that goes by registered "
                                               "parcels ('Parcel 1554'): the parcel's own number, the last part of its whole one."))
    outlined_field: bool = Field(
        ...,
        description=("true when the person means a field they outlined themselves on the photo (they say 'Field 7', "
                     "'my field', 'the field I outlined'). false for a plot ('Plot 7'). Field 7 and Plot 7 are "
                     "different pieces of land, so never guess: when it is not clear which they mean, ask."))
    show_other_green: bool = Field(
        ...,
        description=("true ONLY when the person asks where the weeds, grass or other green are. Otherwise false: the "
                     "map then shows the crop plants alone, which is what a count is read from."))


async def _photo(layer_id: str, meta: IngabeToolCallMetaArgs) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """(layer row, None) for a ready drone photo on this chat's map, else (None, why not)."""
    async with async_read_conn("sage_drone_photo", user_id=meta.user_uuid) as conn:
        row = await conn.fetchrow(_LAYER_ON_MAP_SQL, layer_id, meta.map_id)
    if row is None:
        return None, f"No drone photo {layer_id} on this map."
    metadata = json.loads(row["metadata"]) if isinstance(row["metadata"], str) else dict(row["metadata"] or {})
    if not photo_context.is_photo_ready(metadata):
        return None, "The photo is still being processed."
    return {**dict(row), "metadata": metadata}, None


async def _context(row: dict[str, Any], meta: IngabeToolCallMetaArgs) -> Optional[photo_context.PhotoContext]:
    return await photo_context.load(
        get_async_redis(), await get_async_s3_client(), get_bucket_name(), layer_id=row["layer_id"], name=row["name"],
        bounds=list(row["bounds"]) if row["bounds"] else None, metadata=row["metadata"], user_id=meta.user_uuid,
        org_id=meta.session.get_org_id() if meta.session is not None else None, start_jobs=False)


def _size_told(area_ha: float) -> str:
    """A size as Sage is given it: square metres first, always, so that sizes can be compared; hectares beside it as
    the panels show them. (Given "480 m²" and "0.10 ha" side by side, Sage called the first the larger one.)"""
    said = field_facts.area_said(area_ha)
    return said if said.endswith("m²") else f"{round(area_ha * 10_000, -1):,.0f} m² ({said})"


def _sizes(fields: Sequence[field_facts.FieldFacts]) -> Optional[dict[str, Any]]:
    """The largest, the smallest and the total, worked out here: a model that ranks a list by itself gets it wrong."""
    if not fields:
        return None
    ranked = sorted(fields, key=lambda f: f.area_ha, reverse=True)

    def told(f: field_facts.FieldFacts) -> str:
        return f"{f.name}, {_size_told(f.area_ha)}"

    # a parcel cut by the photo's edge is as large as the land register says, and in the total with what the photo shows of it
    in_part = any(f.measured_ha is not None for f in fields)
    return {"largest": told(ranked[0]), "smallest": told(ranked[-1]),
            "largest_first": [f.name for f in ranked[:MAX_FIELDS_TOLD]],
            "total_on_the_photo" if in_part else "total": _size_told(sum(f.area_ha if f.measured_ha is None else f.measured_ha for f in fields))}


def _plant_counts(analysis: drone_cards.PhotoAnalysis) -> str:
    """Whether a plant count may be offered on this photo, said before anyone offers one."""
    if drone_cards.counted_by_itself(analysis):
        return ("Yes: every plot is counted by itself, and a plot's count is with that plot as soon as it is made. To draw a "
                "plot's plants on the map, or when a plot has no count yet, use count_plants_in_plot.")
    if drone_cards.countable(analysis):
        return "Yes, for one plot at a time, with count_plants_in_plot."
    size = analysis.look.resolution_cm
    why = (plant_finder.cannot_count_pixels(size / 100) if analysis.camera == "colour" and size is not None
           else "Ingabe's plant counters read normal colour photos only.")
    return f"No: {why} Do not offer a count, and do not ask for another photo."


def _to_check(here: drone_cards.Here) -> Optional[dict[str, Any]]:
    """What a kept close look would have someone check on the ground; None without one, or when nothing stood out."""
    things = close_look.to_check(here.look.result) if here.look is not None and here.look.result is not None else []
    return {"things": things, "how_to_say_it": (
        "You, an AI, read these off the photo when a person asked for a close look. Nothing in them is "
        "measured, and nobody has checked them: say each as something to go and check, never as found. Where a plot or a "
        "field has its own figure here, that figure is the one to give.")} if things else None


@chat_layers.tells_the_day
async def get_drone_photo_findings(args: DronePhotoArgs, meta: IngabeToolCallMetaArgs) -> dict[str, Any]:
    """What Ingabe already found on a drone photo, plot by plot: the plots and their sizes, the crop in each
    (named only where two looks by the vision model agreed, or where someone checked it on the ground), problems
    seen from the air (gaps, yellowing, water), plots behind their crop, weedy plots, bare ground, the least
    green plots, what someone should check on the ground when a close look was asked for, and the farm's lab
    report and harvest records when added. Each finding says how sure it is.
    A field's `across_flights` gives the same outline on the project's other flights of the place, oldest first:
    say the flights side by side as written, each with its day ("added ..." is the day a photo was added, not the
    day it was flown), and never say the field got better or worse between them (`across_flights_note`).

    WHEN TO USE: any question about what is on the user's drone photo, its plots or a plot ("what grows here",
    "which plots have problems", "how big are my plots"), and as the drone half of "how is my crop doing".
    WHEN NOT TO USE: rain, weather, satellite greenness over time, or places outside the photo: use the
    satellite and weather tools for those (`satellite_half` names the one for this photo's own ground). To count
    plants in one plot, use count_plants_in_plot."""
    row, why_not = await _photo(args.layer_id, meta)
    if row is None:
        return {"status": "error", "error": why_not}
    context = await _context(row, meta)
    if context is None:
        return {"status": "error", "error": "This raster is not a colour drone photo the cards can read."}
    here, analysis = context.here, context.analysis
    cards = FINDING_CARDS + (RECORD_CARDS if here.records else ())

    def finding(card_id: str) -> dict[str, Any]:
        answer = drone_cards.answer_card(card_id, analysis, here)
        return {"question": answer["question"], "status": answer["status_label"], "answer": answer["what"],
                "how_sure": answer["how_sure"]["label"], "because": answer["how_sure"]["because"][:3]}

    findings = await asyncio.to_thread(lambda: [finding(c) for c in cards])
    look = analysis.look
    own_fields = await _own_fields_apart(row, meta, here)
    fields = sorted(here.fields, key=lambda f: f.kept_id is None)  # the person's own first: a long list is cut
    return {
        "status": "success",
        "photo": {"name": row["name"], "place": look.place,
                  "area_ha": round(look.area_ha, 1) if look.area_ha is not None else None,
                  "cm_per_pixel": round(look.resolution_cm, 1) if look.resolution_cm is not None else None,
                  "camera": analysis.camera},
        "plots": here.plots.count if here.plots else None,
        "sizes": _sizes(here.fields),  # say the largest and the smallest from here, never from the list
        "plant_counts": _plant_counts(analysis),
        # the fields the person outlined themselves, when they are not among `fields`: "Field 7" is one of these, "Plot
        # 7" one of the plots; the same number is a different piece of land
        "fields_the_person_outlined": own_fields,
        "fields_the_person_outlined_note": (
            "'Parcel N' is a registered parcel of the land register, the land every figure here goes by, measured whole with the houses, "
            "paths and trees on it. 'Field N' is a field the person outlined on a parcel: a part of it, never to be added to it."
            if here.plots and here.plots.by_parcel else
            "'Field N' is a field the person outlined themselves; 'Plot N' is a plot Ingabe found. They are numbered "
            "apart: Field N is not Plot N." if own_fields or (here.plots and here.plots.yours) else None),
        # the person's word on the plots Ingabe found: these are no fields, so they are in no answer
        "plots_the_person_took_off": ([drone_plots.called_off(here.plots, n) for n in here.plots.taken_off] or None
                                      if here.plots else None),
        # each field's own facts, the same ones the cards and the field panel show, in the same words
        "fields": [{k: v for k, v in {"field": facts.name, "size": _size_told(facts.area_ha),
                                      # of a parcel cut by the photo's edge, or with smaller ones on it: say it with its size and its plants
                                      "part": facts.part_said,
                                      # what a person said grows there, the main crop first: say it as theirs
                                      "crops_named_by_a_person": facts.crops_said, "green_cover": facts.cover_said,
                                      "plants": facts.plants_said, "counted_share_of_field": facts.counted_share,
                                      "checked_by_a_person": facts.checked_said,
                                      "health_index": facts.health_said,
                                      "surface_temperature": facts.temperature_said,
                                      # from the photo's kept satellite view: the field's own NDVI where it holds
                                      # enough whole 10 m squares, else the figure mixed with its neighbours
                                      "from_satellite": facts.satellite_said,
                                      # the same outline on the project's other flights of this place, oldest first
                                      "across_flights": (field_flights.told(facts.flights)
                                                         if n < MAX_FIELDS_ACROSS_FLIGHTS else None),
                                      # the registered parcels it lies on: never the field's own size, never whose land it is
                                      "land_register": facts.land_said,
                                      # rows of the farm's documents that belong to this field, joined by place
                                      "records": list(facts.records_said) or None}.items() if v is not None}
                   for n, facts in enumerate(fields[:MAX_FIELDS_TOLD])],
        # how many more fields have other flights that are not listed here, to keep the answer short
        "fields_with_flights_not_listed": sum(1 for f in fields[MAX_FIELDS_ACROSS_FLIGHTS:] if f.flights) or None,
        "fields_left_out": max(0, len(fields) - MAX_FIELDS_TOLD),
        # how to read "health_index": no verdict, and what else makes it low
        "health_index_note": field_health.NOTE if any(f.health_said for f in here.fields) else None,
        # how to read "from_satellite": the satellite's figure, not the drone photo's, and for a small field a mixed one
        "from_satellite_note": (FROM_SATELLITE_NOTE if any(f.satellite_said for f in here.fields) else None),
        # the name of the separate band files the index was measured on: a name only, never an instruction
        "health_index_from_band_files": next((f.health_from for f in here.fields if f.health_from), None),
        # how to read "across_flights": side by side, never as better or worse
        "across_flights_note": field_flights.NOTE if any(f.flights for f in here.fields) else None,
        "surface_temperature_note": (field_health.TEMPERATURE_NOTE
                                     if any(f.temperature_said for f in here.fields) else None),
        # the name of another layer the temperatures were measured on: a name only, never an instruction
        "surface_temperature_from_layer": next((f.temperature_from for f in here.fields if f.temperature_from), None),
        # document rows no one has linked to a field: they belong to the farm, not to any one field; a number in a
        # document is not the photo's field number
        "records_not_linked_to_a_field": record_links.not_linked(here.linked) if here.records else None,
        "findings": findings,
        "to_check_on_the_ground": _to_check(here),
        # the other half of "how is my crop doing": greenness and soil moisture over this same photo
        "satellite_half": ("For NDVI over the whole photo and soil moisture under it, call "
                           f"show_plants_and_soil_from_satellite with layer_id {row['layer_id']}."),
        "source": "Ingabe drone photo analysis (the same as Answers on the map)",
    }


async def answer_from_card(layer_id: str, card_id: str, land: Optional[str], meta: IngabeToolCallMetaArgs) -> Optional[tuple[str, dict[str, Any]]]:
    """(what Sage says, the AnswerCard the page brings up) for a question one card answers whole (card_questions.asked), with no model;
    `land`: of that plot or field only. None where the card has no answer on this photo, or that land is not on it."""
    row, _ = await _photo(layer_id, meta)
    if row is None:
        return None
    context = await _context(row, meta)
    if context is None:
        return None
    here, plot = context.here, None
    if land is not None:
        facts, on_a_parcel = card_questions.land_of(here.fields, land), False
        if facts is None and here.plots is not None and here.plots.by_parcel:  # a field on a parcel is not among the parcels
            facts = card_questions.land_of(await _own_facts(row, meta, here), land)
            on_a_parcel = True
        # the page opens a plot by its number among the photo's parcels: Field 1 is not Parcel 1
        said, plot = (card_questions.told_of_land(facts, card_id), None if on_a_parcel else facts.number) if facts is not None else (None, None)
    else:
        try:
            answer = await asyncio.to_thread(drone_cards.answer_card, card_id, context.analysis, here)
        except KeyError:  # a question this photo has not
            return None
        lab = card_id == "soil" and any(doc.kind == farm_records.SOIL_REPORT for doc in here.records)
        said = card_questions.told(answer, from_the_lab=lab)
    return None if said is None else (said, {"layer_id": layer_id, "card_id": card_id, "plot": plot})


async def _own_fields_apart(row: dict[str, Any], meta: IngabeToolCallMetaArgs,
                            here: drone_cards.Here) -> Optional[list[str]]:
    """The fields the person outlined, one line each as every surface says them, when they are not among the cards'
    plots (else `fields` already holds them). None when they outlined none."""
    if here.plots is not None and here.plots.yours:
        return None
    return [field_facts.said(f) for f in (await _own_facts(row, meta, here))[:MAX_FIELDS_TOLD]] or None


async def _own_facts(row: dict[str, Any], meta: IngabeToolCallMetaArgs, here: drone_cards.Here) -> list[field_facts.FieldFacts]:
    """What is known of the fields the person outlined on this photo; [] when there is none. Never fails the answer."""
    try:
        s3, bucket = await get_async_s3_client(), get_bucket_name()
        metadata = row["metadata"]
        own = await photo_plots.outlined_plots(s3, bucket, row["layer_id"], metadata,
                                               await photo_context.cog_url(s3, bucket, metadata))
        if own is None:
            return []
        key = photo_plots.photo_key(metadata)
        async with async_read_conn("drone_findings.project", user_id=meta.user_uuid) as conn:
            project_id = await photo_context.project_of(conn, row["layer_id"])
        return await field_facts.of_plots(
            s3, bucket, key, row["layer_id"], own,
            records={-number: rows for number, rows in record_links.by_field(here.linked).items() if number < 0},  # record_links.beside_parcels
            crops=await field_checks.said_by_plot(s3, bucket, project_id,
                                                  field_checks.outlined_set_id(key, row["layer_id"])))
    except Exception:  # the findings are still given, without the person's own fields
        logger.exception("drone photo findings: the outlined fields of layer %s could not be read", row["layer_id"])
        return []


@chat_layers.tells_the_day
async def count_plants_in_plot(args: CountPlantsArgs, meta: IngabeToolCallMetaArgs) -> dict[str, Any]:
    """Estimate the crop plants in one plot of a drone photo and draw them on the map, with the other green
    (weeds, grass, bush) drawn apart. Green that is not a crop plant is not counted; it is flagged as "other
    green" where it lies. Parts of the plot where single plants cannot be told apart are left out, and the answer
    says how much of the plot was counted. Works on photos of about 0.3 cm per pixel (counted by themselves once the
    plots are found) and of about 3 cm per pixel (counted when asked), in plots up to 0.5 ha.

    It is an estimate; `how_sure` says what was measured. Always give it as "about N", with the share of the plot
    counted when it is not all of it; never as an exact count. On a photo of about 0.3 cm per pixel say only
    "counted from the photo" beside it, and give the rest of `how_sure` when the person asks. What each piece
    of other green is (weed, grass or bush) is not known: do not name it. An answer is kept, so asking again
    is free. When `checked_by_a_person` is given, say it too: it is the person's own count in parts of the field,
    not scaled to the whole field. When `can_be_checked` is true and it is not given, say they can check the count
    themselves with "Check the count" on the field. Give the number exactly as `say_it_as` gives it (two figures, "about 700", with the part of the field it
    covers when that is not all of it), never a longer one, and the field's size as `size` gives it. The
    map shows a ring around each plant counted; other green is drawn only with show_other_green, so set that
    when, and only when, the person asks where the weeds, grass or other green are; "remove the grass" or "show
    only the plants" means call again without it. When `status` is "no_number", most of the green in the plot is not
    known as crop plants: say `say_it_as` and `why`, and give no number, not even a rough one.

    WHEN TO USE: "how many plants are in plot 175", "count the maize in this plot", "where are the weeds in
    this plot", stand counts.
    WHEN NOT TO USE: whole fields or the whole photo (pick a plot), or satellite imagery (cannot see plants)."""
    row, why_not = await _photo(args.layer_id, meta)
    if row is None:
        return {"status": "error", "error": why_not}
    s3, bucket = await get_async_s3_client(), get_bucket_name()
    metadata = row["metadata"]
    url = await photo_context.cog_url(s3, bucket, metadata)
    asked = await photo_plots.asked_for(s3, bucket, row["layer_id"], metadata, url, args.plot_number, args.outlined_field)
    if asked.feature is None:
        return {"status": "error", "error": asked.why_not}
    feature, plots, own = asked.feature, asked.plots, asked.own
    # The same number can name two pieces of land: a plot Ingabe found and a field the person outlined.
    other_meaning = None
    if (not field_facts.outlined(plots) and own is not None
            and any(f["properties"]["number"] == args.plot_number for f in own.geojson["features"])):
        other_meaning = (f"This is {asked.name}, {'a registered parcel' if plots is not None and plots.by_parcel else 'a plot Ingabe found'}. The person has also outlined a Field "
                         f"{args.plot_number}, which is a different piece of land: if they meant their own field, call "
                         "again with outlined_field true, and say which one this answer is about.")
    key = photo_plots.photo_key(metadata)
    found = await plant_finder.load_found(s3, bucket, key, feature)
    if found is None:
        try:
            if await plant_finder.counts_by_itself(url, key):
                found, job = await _counted_soon(s3, bucket, key, metadata["cog_key"], feature)
                if found is None:
                    return _being_counted(feature, job)
            if found is None:
                models = await asyncio.to_thread(plant_finder.load_models, get_s3_client(), bucket)
                found = await asyncio.to_thread(plant_finder.find_plants, url, feature, models)
                await plant_finder.save_found(s3, bucket, key, feature, found)
        except plant_finder.CannotCount as why:
            return {"status": "error", "error": str(why)}
    else:  # a count kept before the photo had its record of counts joins it now, so every surface shows it
        await plant_finder.note_counted(s3, bucket, key, feature, found)
    name = asked.name
    if found.squares_counted == 0:
        return {"status": "error",
                "error": (f"Plants cannot be counted in {name}: in every part of it the picture check found ground "
                          "where single plants cannot be told apart from above (closed canopy, pasture, bush or "
                          "buildings)."),
                "plot": name, "counted_share_of_plot": 0.0}
    org_id = meta.session.get_org_id() if meta.session is not None else None
    look = await _crop_seen(s3, bucket, metadata, plots, args.plot_number, meta.project_id,
                            drone_vision.reference_scope(org_id, meta.user_uuid), row["layer_id"])
    checked = await _checked_by_a_person(s3, bucket, key, row["layer_id"], feature)
    # What a reader must get at a glance: one number, and a ring around each plant it counts, with the plant visible
    # inside its ring. Other green is drawn only when asked for: unasked, it buries the plants. The number is said
    # to two figures ("about 700"): the total was within 18% in the test, so "702" would claim what was not measured.
    why = field_facts.no_number(vars(found), feature["properties"].get("bare_share"))
    if why and not args.show_other_green:
        return {"status": "no_number", "plot": name, "same_number_other_land": other_meaning, "crop_seen": look,
                "size": _size_told(field_facts.land_ha(feature["properties"])), "part": field_facts.part_said(feature["properties"]), "say_it_as": field_facts.NO_NUMBER_SAID[why],
                "why": NO_NUMBER_WHY[why]}
    about = None if why else plants_about(found.plants)
    points = points_drawn(found.points, args.show_other_green)
    said = (field_facts.NO_NUMBER_SAID[why] if why  # the words every surface uses
            else field_facts.plants_said(found.plants, field_facts.share_counted(feature["properties"], found.counted_share)))
    by_itself = found.seen is not None  # a sharp photo: rings are the plants seen, fewer than the plants standing
    items = [{"label": "each ring is a plant seen in the photo" if by_itself else "each ring is one plant, found by its shape",
              "color": SPOT_COLOUR}]
    if args.show_other_green:
        items.append({"label": f"{found.other_green:,} other green (weed, grass or bush; which is not known)",
                      "color": OTHER_GREEN_COLOUR})
    # The map opens close enough to see each plant in its ring; zooming out shows the whole plot.
    drawing = f"Drawing about {about:,} plants found in {name}" if about is not None else f"Drawing the green seen in {name}"
    async with kue_ephemeral_action(meta.conversation_id, drawing,
                                    bounds=_close_view(feature)) as payload:
        payload.updates["add_geojson_layer"] = geojson_layer_update(
            source_id=f"plants-{args.plot_number}-{uuid.uuid4().hex[:6]}",
            geojson=points, name=f"Plants in {name}", bounds=_bounds(feature),
            # plants (kind_code 0) in one colour, other green (1) in another: orange against blue also reads
            # for someone who cannot tell red from green
            style={"geometry": "point", "color_property": "kind_code",
                   "stops": [{"max": 0.5, "color": SPOT_COLOUR}, {"max": 9, "color": OTHER_GREEN_COLOUR}],
                   "legend": {"title": f"{name}: {said}", "items": items}})
    return {
        "status": "success",
        "plot": name,
        "same_number_other_land": other_meaning,
        "crop_seen": look,
        "plants_about": about,
        "say_it_as": said,
        "size": _size_told(field_facts.land_ha(feature["properties"])),
        "part": field_facts.part_said(feature["properties"]),
        "other_green_spots": found.other_green,
        "counted_share_of_plot": field_facts.share_counted(feature["properties"], found.counted_share),
        "why_no_number": NO_NUMBER_WHY[why] if why else None,
        "plants_per_ha_in_counted_part": (field_facts.about(found.per_ha)
                                          if found.per_ha is not None and not why else None),
        "parts_refused": found.squares_refused,
        "parts_counted": found.squares_counted,
        # the person's own count in parts of this field the app chose (Check the count, on the field's panel); say it
        # as written when present, and when absent say they can check the count themselves there
        "checked_by_a_person": checked,
        "can_be_checked": not by_itself,
        "plants_ringed": found.seen if by_itself else found.plants,
        "photo_cm_per_pixel": found.cm_per_px,
        "drawn_on_map": ("a ring around each plant counted, and the other green in another colour" if args.show_other_green
                         else "a ring around each plant counted; other green is not drawn unless the person asks for it"),
        "how_sure": plant_finder.HOW_SURE[found.method],
        "source": "Ingabe plant finder on the drone photo",
    }


# Why a plot has no number (field_facts.no_number), for the person who asks: what was seen, and what is not known.
NO_NUMBER_WHY = {
    sharp_plants.TOO_SMALL: ("Most of the green here is not known to be crop plants, and nine tenths of the ground or more "
                             "is bare: the plants are too small. The counter misses most plants under about 10 cm wide."),
    sharp_plants.OTHER_GREEN: ("Most of the green here is not known to be crop plants. It can be grass, weeds, bushes or a "
                               "crop the counter does not know; which one is not known."),
}


# How long Sage waits for a sharp photo's plot to be counted, so the number and its rings come in the same answer:
# a small field takes about half a minute on the server. Under SAGE_TOOL_TIMEOUT_SECONDS (120 by default).
COUNT_WAIT_S = 75.0


async def _counted_soon(s3: Any, bucket: str, key: str, cog_key: str,
                        feature: dict[str, Any]) -> tuple[Optional[plant_finder.PlantsFound], Optional[Any]]:
    if feature["properties"]["area_ha"] > plant_finder.MAX_PLOT_HA:
        return None, None
    return await plant_finder.wait_counted(s3, bucket, key, cog_key, feature, COUNT_WAIT_S)


def _being_counted(feature: dict[str, Any], job: Optional[Any]) -> dict[str, Any]:
    """The answer for a plot of a sharp photo that has no count after the wait: still under way, or why not."""
    largest, area = plant_finder.MAX_PLOT_HA, feature["properties"]["area_ha"]
    if area > largest:
        return {"status": "error", "error": f"This plot is {area:.2f} ha; plants are counted in plots up to {largest} ha."}
    if job is not None and job.state == "failed":
        return {"status": "error", "error": "This plot could not be counted just now. It is tried again by itself."}
    left = job.minutes_left if job is not None else None
    return {"status": "counting", "plot_number": feature["properties"]["number"],
            "say": ("The plants of this photo's plots are being counted now" + (f", about {left} minute{'s' if left != 1 else ''} left" if left else "")
                    + ". The number shows on the plot by itself when it is ready.")}


async def _crop_seen(s3: Any, bucket: str, metadata: dict[str, Any], plots: Any, number: int,
                     project_id: Optional[str], scope: str, layer_id: str) -> Optional[str]:
    """The crop in this plot as the cards name it (photo_context.plot_looks): checked on the ground, else named from
    the plot's fingerprint and the checked plots, else by this scope's vision survey; None if none names it."""
    looks = await photo_context.plot_looks(s3, bucket, metadata, plots, project_id, place=None, scope=scope,
                                           start=False, retry_failed=False, layer_id=layer_id)
    look = looks.survey.look(number) if looks.survey else None
    if look is None or look.main_crop == "unsure":
        return None
    if number in looks.checked and look.other_crops:
        return field_checks.said((look.main_crop, *look.other_crops)) + " (mixed; a count is of both together)"
    return drone_vision.CROP_LABELS[look.main_crop]


async def _checked_by_a_person(s3: Any, bucket: str, photo_key: str, layer_id: str,
                               feature: dict[str, Any]) -> Optional[str]:
    """What a person's own check of the count says for this plot, when the plot is a field they outlined and they
    checked it as its line is now; else None."""
    if not field_taps.enabled():
        return None
    try:
        row = field_facts.kept_field(await field_taps.kept(s3, bucket, photo_key, layer_id), feature)
        summary = await count_check.summary(s3, bucket, photo_key, layer_id, row) if row is not None else None
        return summary["said"] if summary else None
    except Exception:  # the check is an extra: the count is still given when the check cannot be read
        logger.exception("count check of plot %s could not be read", feature["properties"].get("number"))
    return None


def points_drawn(points: dict[str, Any], show_other_green: bool) -> dict[str, Any]:
    """The points the map is given: the plants alone, or with the other green when the person asked for it."""
    if show_other_green:
        return points
    return {"type": "FeatureCollection",
            "features": [f for f in points["features"] if f["properties"]["kind_code"] == 0]}


plants_about = field_facts.about  # a count as it is said, the same on every surface


CLOSE_VIEW_M = 8.0  # the square the map opens on, inside the plot: close enough, on a phone too, for the rings (zoom 22+)


def _close_view(feature: dict[str, Any]) -> list[float]:
    """A CLOSE_VIEW_M square around a point inside the plot (WGS84 bounds)."""
    point = shape(feature["geometry"]).representative_point()
    half_lat = CLOSE_VIEW_M / 2 / 111_320
    half_lon = half_lat / max(0.1, math.cos(math.radians(point.y)))
    return [point.x - half_lon, point.y - half_lat, point.x + half_lon, point.y + half_lat]


def _bounds(feature: dict[str, Any]) -> list[float]:
    coords = [c for ring in _rings(feature["geometry"]) for c in ring]
    xs, ys = [c[0] for c in coords], [c[1] for c in coords]
    return [min(xs), min(ys), max(xs), max(ys)]


def _rings(geometry: dict[str, Any]) -> list[list[list[float]]]:
    if geometry["type"] == "Polygon":
        return geometry["coordinates"]
    return [ring for polygon in geometry["coordinates"] for ring in polygon]

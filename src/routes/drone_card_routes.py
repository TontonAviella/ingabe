"""Drone question cards for a photo layer. The rules and the words live in src/services/drone_cards.py,
the plots in src/services/drone_plots.py."""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
import os
import shutil
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
import re
from typing import Any, Optional, cast

import rasterio
from PIL import Image
from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field

from src.database.models import LAYER_TYPE_RASTER, MapLayer
from src.dependencies.dag import edit_layer, get_layer
from src.dependencies.redis_client import get_async_redis
from src.dependencies.sage_allowed import question_left, sage_on
from src.dependencies.session import UserContext, verify_session_required
from src.routes.field_tap_routes import HandLine
from src.services import (
    band_names,
    asked_questions,
    background_jobs,
    card_memory,
    close_look,
    crop_calendar,
    drone_cards,
    drone_first_look,
    drone_plots,
    drone_vision,
    example_finder_pictures,
    farm_records,
    field_checks,
    field_taps,
    industry,
    photo_context,
    photo_inspections,
    photo_plots,
    place_readings,
    plot_corrections,
    record_links,
    satellite_view,
    tower_inspection,
)
from src.structures import async_read_conn, get_async_db_connection
from src.services.gdal_http import GDAL_HTTP_TIMEOUTS
from src.tile_cache import tile_cache
from src.utils import get_async_s3_client, get_bucket_name, get_s3_client

logger = logging.getLogger(__name__)



async def _agriculture_project(layer: MapLayer = Depends(get_layer)) -> None:
    """The cards (plots, crops, bare ground, the crop survey) are an agriculture capability: a photo in a Telecom
    project gets a 404 (the panel shows nothing; 409 already means "still processing, ask again").
    Runs after the layer access check (get_layer), so it never tells a stranger anything about a layer (R1-21)."""
    async with async_read_conn("drone_cards.industry") as conn:
        project_industry = await industry.industry_of_layer(conn, layer.layer_id)
    if not industry.available("drone_cards", project_industry):
        label = industry.INDUSTRIES[project_industry]["label"] if project_industry else "not a farm project"
        raise HTTPException(404, f"No question cards here: they are for farm photos, and this project is {label}.")


router = APIRouter(dependencies=[Depends(_agriculture_project)])



def _photo_ready(layer: MapLayer) -> dict[str, Any]:
    if layer.type != LAYER_TYPE_RASTER:
        raise HTTPException(400, "Question cards are for drone photos")
    metadata = layer.metadata_dict or {}
    if not photo_context.is_photo_ready(metadata):
        raise HTTPException(409, "The photo is still being processed")
    return metadata


_LONG_URL_SECONDS = 3600  # measuring spots in a few hundred plots reads the photo for minutes


async def _cog_url(s3: Any, metadata: dict[str, Any], seconds: int = 900) -> str:
    return await photo_context.cog_url(s3, get_bucket_name(), metadata, seconds)


async def _photo(layer: MapLayer, session: UserContext, *, retry_plots: bool = False,
                 seed: int = 0) -> tuple[Any, drone_cards.Here]:
    metadata = _photo_ready(layer)
    context = await photo_context.load(
        get_async_redis(), await get_async_s3_client(), get_bucket_name(), layer_id=layer.layer_id, name=layer.name, bounds=layer.bounds,
        metadata=metadata, user_id=session.get_user_id(), org_id=session.get_org_id(),
        retry_failed=retry_plots, seed=seed)
    if context is None:
        raise HTTPException(422, "Question cards need a colour photo, or a multispectral photo whose file names its bands")
    return context.analysis, context.here


SATELLITE_RETRY_MINUTES = 15  # a making that failed is not started again by the deck sooner than this
_failure_told: set[str] = set()  # failed makings whose card has said so once; the next opening of the card tries again


def _warm_satellite_view(layer: MapLayer, asked: bool = False) -> None:
    """The reader has this photo's questions open: start making its satellite view (plants and soil moisture) now,
    so its card fills in and Sage has it when they ask about their crops. The night's run makes these ahead
    (satellite_ahead); this is for a photo it has not reached yet, such as one uploaded today. A first view took 30
    seconds to 2 minutes of remote reads in the local containers (2026-11-23) and takes nothing while fresh
    (satellite_view.FRESH_HOURS). A view with a part missing is not kept, so the job fails and the card says so;
    the deck (asked again every 15 seconds while any card works) then leaves it for SATELLITE_RETRY_MINUTES. The
    satellite card itself (`asked`) also asks again by itself while it works, so the first ask after a failure only
    lets the card say so (it then stops asking), and the opening after that tries again."""
    bounds = [float(v) for v in layer.bounds] if layer.bounds else None
    if bounds is None or satellite_view.fresh(bounds) or satellite_view.too_wide(bounds):
        return
    key = photo_context.satellite_job_key(layer.layer_id)
    last = background_jobs.status(key)
    if last is not None and last.state == "failed":
        if asked and key not in _failure_told:
            _failure_told.add(key)  # the open card asks again by itself while it works: it is told of the failure first
            return
        if not asked and time.time() - last.started < SATELLITE_RETRY_MINUTES * 60:
            return
    _failure_told.discard(key)

    async def work(progress: Any) -> None:
        seen = await asyncio.to_thread(satellite_view.view, bounds, date.today())
        if seen.plants is None or seen.soil is None:
            raise RuntimeError(f"satellite view not whole: {seen.plants_missing or seen.soil_missing}")

    background_jobs.start(key, work)


def _warm_place_readings(layer_id: str, centre: tuple[float, float], readings: place_readings.Readings) -> Optional[background_jobs.Job]:
    """Read what the open sources say of the photo's place while its questions are being listed, so that the list gives
    the figures by its next asking: some seconds of remote reads, once. After a failure the list leaves it for
    SATELLITE_RETRY_MINUTES, and an answer that is opened asks by itself."""
    key = photo_context.readings_job_key(layer_id)
    last = background_jobs.status(key)
    if readings.whole or (last is not None and last.state == "failed" and time.time() - last.started < SATELLITE_RETRY_MINUTES * 60):
        return last

    async def work(progress: Any) -> None:
        await asyncio.to_thread(place_readings.refresh, *centre, date.today())

    return background_jobs.start(key, work)


@router.get("/layer/{layer_id}/cards", operation_id="get_drone_cards")
async def get_drone_cards(
    seed: int = 0,
    layer: MapLayer = Depends(get_layer),
    session: UserContext = Depends(verify_session_required),
) -> dict[str, Any]:
    """The questions for a drone photo: its summary, the cards to show first, and every card by service. Seed 0 gives
    the day's set (the same all day, new tomorrow); another seed another wording and mix. The season's moment, what
    changed since the reader last looked and what they opened today order the cards (src/services/card_memory.py)."""
    reader_id = session.get_user_id() or "anonymous"
    seed = seed or card_memory.daily_seed(reader_id, layer.layer_id)
    analysis, here = await _photo(layer, session, seed=seed)
    here = dataclasses.replace(here, readings_job=_warm_place_readings(layer.layer_id, analysis.centre, here.readings))
    redis = get_async_redis()
    seen, before = await card_memory.recall(redis, reader_id, layer.layer_id)
    now = await asyncio.to_thread(drone_cards.statuses, analysis, here)
    here = dataclasses.replace(here, moment=crop_calendar.season_moment(), seen=seen,
                               changed=card_memory.changed(before, now))
    deck = await asyncio.to_thread(drone_cards.build_deck, analysis, here)
    await card_memory.remember_deck(redis, reader_id, layer.layer_id, now)
    _warm_satellite_view(layer)
    return deck


@router.get("/layer/{layer_id}/cards/{card_id}", operation_id="get_drone_card_answer")
async def get_drone_card_answer(
    card_id: str,
    seed: int = 0,
    layer: MapLayer = Depends(get_layer),
    session: UserContext = Depends(verify_session_required),
) -> dict[str, Any]:
    """One card's answer: what and where, why it matters, what to do, how sure, and the outline to draw."""
    reader_id = session.get_user_id() or "anonymous"
    seed = seed or card_memory.daily_seed(reader_id, layer.layer_id)  # the same wording as the day's deck
    analysis, here = await _photo(layer, session, retry_plots=True, seed=seed)
    spot_plots = drone_cards.plots_to_measure_spots(card_id, here)
    if spot_plots and here.plots is not None:
        metadata = _photo_ready(layer)
        s3, bucket = await get_async_s3_client(), get_bucket_name()
        # Bare spots come from pixels alone, so every reader of this photo and plot set shares them.
        key = (f"{photo_plots.photo_key(metadata)}|{here.plots.outlines_id}|"
               f"{','.join(str(f['properties']['number']) for f in spot_plots)}")
        spots = await drone_plots.kept_spots(s3, bucket, key)
        job = drone_plots.spots_job(key)
        if spots is None and (job is None or job.state == "failed"):
            job = drone_plots.start_spots(s3, bucket, key, await _cog_url(s3, metadata, _LONG_URL_SECONDS), spot_plots)
        here = dataclasses.replace(here, spots=spots, spots_job=None if spots is not None else job)
    if card_id == "satellite" and here.satellite is None:  # opened before the view is made, or after it failed
        _warm_satellite_view(layer, asked=True)
        here = dataclasses.replace(here, satellite_job=background_jobs.status(photo_context.satellite_job_key(layer.layer_id)))
    try:
        answer = await asyncio.to_thread(drone_cards.answer_card, card_id, analysis, here)
    except KeyError:
        raise HTTPException(404, f"No card {card_id}") from None
    await card_memory.remember_opened(get_async_redis(), reader_id, layer.layer_id, card_id, answer.get("status"))
    listed = drone_cards.documents(card_id, analysis, here)
    if listed:  # only for someone who may remove a document; a viewer gets no file names and no Remove
        try:
            await _records_project(layer.layer_id, session.get_user_id())
            answer["documents"] = listed
        except HTTPException:
            pass
    return answer


async def _records_project(layer_id: str, user_id: str) -> str:
    """The project whose records this photo reads, for someone who owns or edits that very project (edit_layer
    passes for an editor of any project the layer is in); 404 or 403 otherwise. A deleted project is no one's."""
    async with async_read_conn("farm_records", user_id=user_id) as conn:
        project_id = await photo_context.project_of(conn, layer_id)
        if not project_id:
            raise HTTPException(404, "This photo is not in a project")
        row = await conn.fetchrow("SELECT owner_uuid, editor_uuids FROM user_mundiai_projects "
                                  "WHERE id = $1 AND soft_deleted_at IS NULL", project_id)
    editors = [str(u) for u in (row["editor_uuids"] or [])] if row else []
    if row is None or user_id not in [str(row["owner_uuid"]), *editors]:
        raise HTTPException(403, "You do not have edit access to this farm's records")
    return project_id


class AskedQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=asked_questions.QUESTION_CHARS)


@router.post("/layer/{layer_id}/asked", status_code=202, operation_id="record_drone_photo_question",
             dependencies=[Depends(question_left)])  # a model reads it
async def record_drone_photo_question(
    body: AskedQuestion,
    background: BackgroundTasks,
    layer: MapLayer = Depends(get_layer),
    session: UserContext = Depends(verify_session_required),
) -> dict[str, Any]:
    """A question the reader asked Sage about this photo, kept to learn what people ask (asked_questions): read by
    the model after the reply is sent."""
    asked_id = await asked_questions.record(user_id=session.get_user_id(), org_id=session.get_org_id(), industry="agriculture",
                                            layer_id=layer.layer_id, question=body.question)
    if asked_id is not None:
        background.add_task(asked_questions.learn, asked_id)
    return {"kept": asked_id is not None}


@router.get("/layer/{layer_id}/asked", operation_id="get_drone_photo_questions_others_asked")
async def get_drone_photo_questions_others_asked(
    layer: MapLayer = Depends(get_layer),
    session: UserContext = Depends(verify_session_required),
) -> dict[str, Any]:
    """Questions other people in farming asked Sage, in general words, a few offered today (asked_questions)."""
    reader = session.get_user_id() or "anonymous"
    return {"questions": await asked_questions.offered("agriculture", reader, layer.layer_id)}


@router.get("/layer/{layer_id}/plots/{number}/picture.jpg", operation_id="drone_plot_picture")
async def drone_plot_picture(
    number: int,
    layer: MapLayer = Depends(get_layer),
    session: UserContext = Depends(verify_session_required),
) -> Response:
    """The picture of one plot that the vision model is shown: the plot outlined in white, a few metres around it."""
    metadata = _photo_ready(layer)
    s3 = await get_async_s3_client()
    plots = await photo_plots.current_plots(s3, get_bucket_name(), layer.layer_id, metadata, await _cog_url(s3, metadata))
    feature = next((f for f in (plots.geojson["features"] if plots else []) if f["properties"]["number"] == number), None)
    if feature is None:
        raise HTTPException(404, f"No plot {number} on this photo")
    picture = await asyncio.to_thread(drone_vision.picture_of_plot, await _cog_url(s3, metadata), feature)
    return Response(content=picture, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


def _cog_key(metadata: dict[str, Any]) -> str:
    key = metadata.get("cog_key")
    if not key:
        raise HTTPException(409, "The photo is still being processed")
    return str(key)


def _place(layer: MapLayer) -> str:
    """The field's name as a person says it: the layer's name without "Orthophoto" and file-like endings."""
    name = re.sub(r"(?i)[_ -]*ortho(photo|mosaic)?[_ -]*\d*", " ", layer.name or "").replace("_", " ").strip()
    return re.sub(r"\s+", " ", name) or "the field"


async def _project_of(layer: MapLayer, user_id: str) -> Optional[str]:
    async with async_read_conn("drone_look.project", user_id=user_id) as conn:
        return await photo_context.project_of(conn, layer.layer_id)


@router.post("/layer/{layer_id}/close-look", operation_id="start_field_close_look", dependencies=[Depends(sage_on)])
async def start_field_close_look(layer: MapLayer = Depends(edit_layer),
                                 session: UserContext = Depends(verify_session_required)) -> dict[str, str]:
    """A person asks for the close look at a drone photo (taken once: a kept look is not asked again). Returns how it
    stands; what it saw is the answer to one of the photo's questions (drone_cards, "close_look")."""
    metadata, bucket = _photo_ready(layer), get_bucket_name()
    redis, s3, key = get_async_redis(), await get_async_s3_client(), _cog_key(metadata)
    project_id = await _project_of(layer, session.get_user_id())
    look = await close_look.of_raster(redis, s3, bucket, key, project_id)
    if look.state in ("none", "failed"):
        url = await _cog_url(s3, metadata, _LONG_URL_SECONDS)
        plots = await photo_plots.current_plots(s3, bucket, layer.layer_id, metadata, url)
        said = (field_checks.said_of(await field_checks.of_plots(
            s3, bucket, project_id, photo_plots.photo_key(metadata), plots, layer.layer_id)) if plots else {})
        crops = sorted(set(said.values()))
        await close_look.ensure_raster(redis, s3, bucket, key, url, _place(layer), project_id if crops else None, crops)
        look = await close_look.of_raster(redis, s3, bucket, key, project_id)
    return {"state": look.state}


# --- A close look at a photo taken on the ground (a phone photo of a farm photo inspection) -------------------------

async def _ground_photo(layer: MapLayer, sha256: str) -> photo_inspections.PhotoFacts:
    """The facts of a photo taken on the ground in this photo inspection; 404 while ground looks are switched off,
    and for a photo taken from a drone (its look is the field's)."""
    if not close_look.ground_enabled() or not photo_inspections.enabled():
        raise HTTPException(404, "Close looks at phone photos are switched off")
    if not photo_inspections.is_sha256(sha256):
        raise HTTPException(400, "A photo is named by its SHA-256: 64 lower-case hexadecimal characters")
    prefix = photo_inspections.stored_prefix(layer.metadata_dict or {}, cast(str, layer.layer_id))
    if prefix is None:
        raise HTTPException(404, "This layer is not a photo inspection")
    photos = await tower_inspection.inspection_photos(await get_async_s3_client(), get_bucket_name(), prefix)
    photo = tower_inspection.photo_named(photos or (), sha256)
    if photo is None:
        raise HTTPException(404, "No such photo in this inspection")
    if not photo_inspections.on_ground(photo):
        raise HTTPException(404, "This photo was taken from a drone: its close look is the field's")
    return photo


async def _place_of(photo: photo_inspections.PhotoFacts) -> str:
    """Where the photo was taken, in words for the question (close_look.ground_place): the Rwandan cell, sector and
    district its position falls in, looked up only for a position worth naming."""
    lat, lon, named = photo.lat, photo.lon, None
    if lat is not None and lon is not None and close_look.known_position(lat, lon):
        async with async_read_conn("ground_look.place") as conn:
            named = await drone_first_look.place_at(conn, lat, lon)
    return close_look.ground_place(lat, lon, named)


@router.get("/layer/{layer_id}/photos/{sha256}/close-look", operation_id="get_ground_photo_close_look")
async def get_ground_photo_close_look(sha256: str, layer: MapLayer = Depends(get_layer)) -> dict[str, Any]:
    """The close look kept for a photo taken on the ground, or how things stand without one (close_look.of_ground_photo)."""
    await _ground_photo(layer, sha256)
    return await close_look.of_ground_photo(get_async_redis(), await get_async_s3_client(), get_bucket_name(),
                                            cast(str, layer.layer_id), sha256)


@router.post("/layer/{layer_id}/photos/{sha256}/close-look", operation_id="start_ground_photo_close_look",
             dependencies=[Depends(sage_on)])
async def start_ground_photo_close_look(sha256: str, layer: MapLayer = Depends(edit_layer)) -> dict[str, Any]:
    """Start the close look at one photo taken on the ground, asked for by a person (once: a kept look is not asked
    again). It sends this photo to Claude. Returns how it stands."""
    photo = await _ground_photo(layer, sha256)
    redis, s3, bucket, layer_id = get_async_redis(), await get_async_s3_client(), get_bucket_name(), cast(str, layer.layer_id)

    async def read() -> Image.Image:
        data = await example_finder_pictures.stored_inspection_photo(s3, bucket, layer_id, layer.metadata_dict or {}, sha256)
        return await asyncio.to_thread(lambda: Image.fromarray(example_finder_pictures.decode_photo(data)))

    if await close_look.spent_today(redis) < close_look.daily_usd():
        await close_look.ensure_ground_photo(redis, s3, bucket, layer_id, sha256, read,
                                             close_look.ground_facts(photo), lambda: _place_of(photo))
    return await close_look.of_ground_photo(redis, s3, bucket, layer_id, sha256)


@router.get("/layer/{layer_id}/close-look/squares/{number}.jpg", operation_id="field_close_look_square")
async def field_close_look_square(number: int, layer: MapLayer = Depends(get_layer),
                                  session: UserContext = Depends(verify_session_required)) -> Response:
    """The picture of one square the close look was shown."""
    s3, key = await get_async_s3_client(), _cog_key(_photo_ready(layer))
    look = await close_look.of_raster(get_async_redis(), s3, get_bucket_name(), key,
                                      await _project_of(layer, session.get_user_id()))
    try:
        obj = await s3.get_object(Bucket=get_bucket_name(),
                                  Key=f"{close_look.raster_key(key, look.project_id)}/square{number}.jpg")
    except s3.exceptions.NoSuchKey:
        raise HTTPException(404, f"No square {number} looked at on this photo") from None
    async with obj["Body"] as body:
        picture = await body.read()
    return Response(content=picture, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@router.post("/layer/{layer_id}/records", operation_id="add_farm_record", dependencies=[Depends(sage_on)])
async def add_farm_record(
    file: UploadFile = File(...),
    layer: MapLayer = Depends(edit_layer),
    session: UserContext = Depends(verify_session_required),
) -> dict[str, Any]:
    """Read a soil lab report or harvest records (PDF, photo or spreadsheet) into the photo's project records."""
    async with async_read_conn("farm_records", user_id=session.get_user_id()) as conn:
        project_id = await photo_context.project_of(conn, layer.layer_id)
    if not project_id:
        raise HTTPException(404, "This photo is not in a project")
    content = await file.read()
    s3 = await get_async_s3_client()
    try:
        document = await farm_records.add_document(s3, get_bucket_name(), project_id, content, file.filename or "document",
                                                   file.content_type or "")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return {"id": document.id, "kind": document.kind, "title": document.title,
            "soil_samples": len(document.soil_samples), "harvests": len(document.harvests), "warnings": document.warnings}


@router.delete("/layer/{layer_id}/records/{document_id}", operation_id="remove_farm_record")
async def remove_farm_record(
    document_id: str,
    layer: MapLayer = Depends(edit_layer),
    session: UserContext = Depends(verify_session_required),
) -> dict[str, Any]:
    """Take a soil lab report or harvest records out of the photo's project records, for good: its rows leave the
    cards, Sage's findings and the fields they were linked to. Only an owner or editor of that project may."""
    project_id = await _records_project(layer.layer_id, session.get_user_id())
    s3, bucket = await get_async_s3_client(), get_bucket_name()
    removed = await farm_records.remove_document(s3, bucket, project_id, document_id)
    if removed is None:
        raise HTTPException(404, "No such document in this farm's records")
    gone, file_deleted = removed
    try:
        await record_links.forget(s3, bucket, project_id, gone)
    except Exception:  # the rows are gone, so a link left behind points at nothing and is read by nothing
        logger.exception("farm document %s: its links could not be dropped", document_id)
    # file_deleted False: the document is out of every card, but its file is still in storage (logged for clean-up)
    return {"removed": document_id, "soil_samples": len(gone.soil_samples), "harvests": len(gone.harvests),
            "file_deleted": file_deleted}


class PutRight(BaseModel):
    """What a person says of a plot Ingabe found. Only what is sent changes; null takes their word back."""

    line: Optional[HandLine] = None  # its line, moved by hand to the true edge
    off: Optional[bool] = None  # true: it is no field; false puts it back
    name: Optional[str] = Field(default=None, max_length=200)  # the farm's own name for it


def _of_parcel(request: Request) -> bool:
    """Whether the page that asks shows registered parcels: Plot 3 and Parcel 3 are two pieces of land, so each has its own address."""
    return "/parcels/" in request.url.path


@router.patch("/layer/{layer_id}/parcels/{number}", operation_id="say_of_registered_parcel")
@router.patch("/layer/{layer_id}/plots/{number}", operation_id="put_right_drone_plot")
async def put_right_drone_plot(
    number: int,
    body: PutRight,
    of_parcel: bool = Depends(_of_parcel),
    layer: MapLayer = Depends(edit_layer),
    session: UserContext = Depends(verify_session_required),
) -> dict[str, Any]:
    """Put a plot Ingabe found right: move its line, take it off when it is no field, or give it the farm's own name.
    Every answer, Sage and the downloads then follow the person. What Ingabe found is kept, so each can be taken back."""
    metadata = _photo_ready(layer)
    s3 = await get_async_s3_client()
    try:
        done = await plot_corrections.put_right(
            s3, get_bucket_name(), photo_plots.photo_key(metadata), layer.layer_id, await _cog_url(s3, metadata), number,
            body.model_dump(exclude_unset=True), session.get_user_id(), of_parcel)
    except field_taps.TapError as exc:
        raise HTTPException(422, str(exc)) from None
    except plot_corrections.OtherLand as exc:
        raise HTTPException(409, str(exc)) from None
    if not done:
        raise HTTPException(404, f"No plot {number} on this photo")
    return {"number": number}


class FieldCheck(BaseModel):
    crop: Optional[str] = None  # the main crop; none takes the answer off
    also: list[str] = Field(default_factory=list, max_length=field_checks.MAX_CROPS - 1)  # crops grown among it


@router.post("/layer/{layer_id}/parcels/{number}/check", operation_id="check_registered_parcel")
@router.post("/layer/{layer_id}/plots/{number}/check", operation_id="check_drone_plot")
async def check_drone_plot(
    number: int,
    check: FieldCheck,
    of_parcel: bool = Depends(_of_parcel),
    layer: MapLayer = Depends(edit_layer),
    session: UserContext = Depends(verify_session_required),
) -> dict[str, Any]:
    """Record the crop, or the mixed crops, someone found in a plot on the ground, or take that off again. It replaces the
    model's answer in every card, and a plot of one crop also counts toward how often the model is right and gives a
    reference square for later surveys."""
    metadata = _photo_ready(layer)
    s3 = await get_async_s3_client()
    plots = await photo_plots.current_plots(s3, get_bucket_name(), layer.layer_id, metadata, await _cog_url(s3, metadata))
    if plots is not None and plots.by_parcel != of_parcel:
        raise HTTPException(409, plot_corrections.NOW_BY[plots.by_parcel])
    feature = next((f for f in (plots.geojson["features"] if plots else []) if f["properties"]["number"] == number), None)
    if feature is None:
        raise HTTPException(404, f"No plot {number} on this photo")
    # The check belongs to this project (never to the photo, which identical uploads share across partners).
    project_id = await _project_of(layer, session.get_user_id())
    if not project_id:
        raise HTTPException(404, "This photo is not in a project")
    plot_set, kept_as = field_checks.kept_under(photo_plots.photo_key(metadata), plots, layer.layer_id, feature["properties"])
    if check.crop is None:
        checks = await field_checks.remove_check(s3, get_bucket_name(), project_id, plot_set, kept_as)
        return {"number": number, "crop": None, "also": [], "checks": len(checks)}
    try:
        checks = await field_checks.keep(
            s3, get_bucket_name(), project_id, plot_set,
            {**feature, "properties": {**feature["properties"], "number": kept_as}}, (check.crop, *check.also),
            drone_vision.reference_scope(session.get_org_id(), session.get_user_id()), await _cog_url(s3, metadata))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return {"number": number, "crop": check.crop, "also": check.also, "checks": len(checks)}


_EXPORTS = {
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "zip": "application/zip",
    "geojson": "application/geo+json",
}


class BandsIn(BaseModel):
    order: list[str] = Field(min_length=1, max_length=64)  # one of band_names.ROLES for each band, in file order
    thermal_unit: Optional[str] = None  # "celsius" or "kelvin", for a thermal band


NAMING_HOURS = 2  # a rewrite that started longer ago than this has stopped: the reader may start another
MAX_NAMED_BYTES = 8 * 1024 ** 3  # a larger photo is not rewritten by this route


async def _save_layer_details(layer_id: str, put: dict[str, Any], drop: tuple[str, ...] = ()) -> None:
    """Change some of a layer's stored details. They are how every worker knows a rewrite is running or failed."""
    async with get_async_db_connection() as conn:
        row = await conn.fetchrow("SELECT metadata FROM map_layers WHERE layer_id = $1", layer_id)
        metadata: dict[str, Any] = {}
        if row and row["metadata"]:
            metadata = json.loads(row["metadata"]) if isinstance(row["metadata"], str) else dict(row["metadata"])
        metadata.update(put)
        for key in drop:
            metadata.pop(key, None)
        await conn.execute("UPDATE map_layers SET metadata = $1, last_edited = CURRENT_TIMESTAMP WHERE layer_id = $2",
                           json.dumps(metadata), layer_id)


def _naming_now(metadata: dict[str, Any]) -> bool:
    started = (metadata.get("bands_naming") or {}).get("at")
    try:
        return bool(started) and datetime.now(timezone.utc) - datetime.fromisoformat(started) < timedelta(hours=NAMING_HOURS)
    except (TypeError, ValueError):
        return False


def _unnamed_key(metadata: dict[str, Any]) -> str:
    """The photo as it was uploaded and processed, before any reader named its bands. It is never written over."""
    return metadata.get("cog_key_before_names") or metadata["cog_key"]


async def _bands_state(key: str, order: Optional[list[str]] = None) -> dict[str, Any]:
    """What the stored photo at `key` says of its bands; with `order`, also whether a band the reader calls thermal
    could hold temperatures."""
    url = await _cog_url(await get_async_s3_client(), {"cog_key": key})

    def read() -> dict[str, Any]:
        with rasterio.Env(**GDAL_HTTP_TIMEOUTS), rasterio.open(url) as ds:
            state = band_names.state(ds)
            if order is not None and len(order) == state["band_count"]:
                state["thermal_believable"] = band_names.thermal_is_believable(ds, order)
            return state

    try:
        return await asyncio.wait_for(asyncio.to_thread(read), timeout=60)
    except asyncio.TimeoutError:
        raise HTTPException(503, "The photo could not be opened in time. Try again.") from None


@router.get("/layer/{layer_id}/bands", operation_id="get_drone_photo_bands")
async def get_drone_photo_bands(
    layer: MapLayer = Depends(get_layer),
    session: UserContext = Depends(verify_session_required),
) -> dict[str, Any]:
    """What the photo's file says of its bands, whether the reader has to say which band is which, and what a
    reader said before (which they may change: the photo as uploaded is kept)."""
    metadata = _photo_ready(layer)
    state = await _bands_state(metadata["cog_key"])
    said = metadata.get("bands_said") or None
    state["said"] = {"order": said.get("order"), "thermal_unit": said.get("thermal_unit"), "at": said.get("at")} if said else None
    state["can_change"] = bool(metadata.get("cog_key_before_names"))
    if state["can_change"]:
        state["presets"] = band_names.PRESETS.get(state["band_count"], [])
    state["working"] = _naming_now(metadata)
    state["failed"] = bool(metadata.get("bands_naming_failed")) and not state["working"]
    return state


@router.put("/layer/{layer_id}/bands", status_code=202, operation_id="say_drone_photo_bands")
async def say_drone_photo_bands(
    body: BandsIn,
    layer: MapLayer = Depends(edit_layer),
    session: UserContext = Depends(verify_session_required),
) -> dict[str, Any]:
    """The reader says which band is which, for a photo whose file does not. A copy of the photo is written with
    those names beside the request (minutes for a large photo) and this layer is pointed at it. The photo as it
    was uploaded is kept, so the reader can say otherwise later, and no other layer of that photo changes."""
    metadata = _photo_ready(layer)
    if _naming_now(metadata):
        raise HTTPException(409, "The band names are already being written for this photo")
    source_key = _unnamed_key(metadata)
    state = await _bands_state(source_key, body.order)
    if not state["needs_names"]:
        raise HTTPException(409, "This photo's file says which band is which itself")
    try:
        band_names.check(body.order, state["band_count"], body.thermal_unit)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    if not state.get("thermal_believable", True):
        raise HTTPException(422, "The values of that band cannot be temperatures. A height map is one band too: "
                                 "it is not a thermal photo.")
    bucket, layer_id, user_id = get_bucket_name(), layer.layer_id, session.get_user_id()
    size = int((await (await get_async_s3_client()).head_object(Bucket=bucket, Key=source_key)).get("ContentLength") or 0)
    if size > MAX_NAMED_BYTES or shutil.disk_usage(tempfile.gettempdir()).free < 3 * size:
        raise HTTPException(413, "This photo is too large to be written again with band names here")
    now = datetime.now(timezone.utc).isoformat()
    await _save_layer_details(layer_id, {"bands_naming": {"at": now, "by": user_id}}, drop=("bands_naming_failed",))
    stamp = hashlib.sha256(f"{layer_id}|{'|'.join(body.order)}|{body.thermal_unit}|{now}".encode()).hexdigest()[:16]
    named_key = f"{source_key}.named-{stamp}.tif"

    async def work(progress: background_jobs.Progress) -> None:
        def rewrite() -> None:
            client = get_s3_client()
            with tempfile.TemporaryDirectory() as folder:
                source, target = os.path.join(folder, "photo.tif"), os.path.join(folder, "named.tif")
                client.download_file(bucket, source_key, source)
                band_names.rewrite(source, target, body.order, body.thermal_unit, folder)
                client.upload_file(target, bucket, named_key, ExtraArgs={"ContentType": "image/tiff"})

        try:
            await asyncio.to_thread(rewrite)
        except Exception:
            await _save_layer_details(layer_id, {"bands_naming_failed": datetime.now(timezone.utc).isoformat()},
                                      drop=("bands_naming",))
            raise
        # only this layer now reads the named copy; everything kept by photo starts afresh under its new key
        await _save_layer_details(
            layer_id,
            {"cog_key": named_key, "cog_key_before_names": source_key,
             "bands_said": {"order": body.order, "thermal_unit": body.thermal_unit, "by": user_id, "at": now}},
            drop=("bands_naming",))
        await tile_cache.invalidate_layer(layer_id)

    background_jobs.start(f"band-names:{layer_id}", work)
    return {"working": True}


@router.get("/layer/{layer_id}/zones.geojson", operation_id="download_drone_field_zones")
async def download_drone_field_zones(
    layer: MapLayer = Depends(get_layer),
    session: UserContext = Depends(verify_session_required),
) -> Response:
    """The zones inside the photo's fields, for the agronomist: one feature per zone, with an empty rate."""
    _, here = await _photo(layer, session)
    if here.zones is None or not here.zones["geojson"]["features"]:
        raise HTTPException(409, "This photo has no field zones yet")
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", layer.name or layer.layer_id).strip("_")[:60] + "_zones"
    features = [{**f, "properties": {k: v for k, v in f["properties"].items() if k != "group"}}  # "group" is the
                for f in here.zones["geojson"]["features"]]  # map's colour key, not a fact about the zone
    return Response(content=json.dumps({"type": "FeatureCollection", "features": features}),
                    media_type="application/geo+json",
                    headers={"Content-Disposition": f'attachment; filename="{stem}.geojson"',
                             "Cache-Control": "private, no-store"})


@router.get("/layer/{layer_id}/plots.{fmt}", operation_id="download_drone_plots")
async def download_drone_plots(
    fmt: str,
    layer: MapLayer = Depends(get_layer),
    session: UserContext = Depends(verify_session_required),
) -> Response:
    """The photo's plots with their measurements: an Excel table, a zipped Shapefile, or GeoJSON."""
    if fmt not in _EXPORTS:
        raise HTTPException(404, "Plots download as xlsx, zip (Shapefile) or geojson")
    metadata = _photo_ready(layer)
    s3 = await get_async_s3_client()
    plots = await photo_plots.current_plots(s3, get_bucket_name(), layer.layer_id, metadata, await _cog_url(s3, metadata))
    if plots is None:
        raise HTTPException(409, "The plots of this photo are not found yet")
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", layer.name or layer.layer_id).strip("_")[:60] + "_plots"
    if fmt == "xlsx":
        body = await asyncio.to_thread(drone_plots.to_xlsx, plots, layer.name or layer.layer_id)
    elif fmt == "zip":
        body = await asyncio.to_thread(drone_plots.to_shapefile_zip, plots, stem)
    else:
        body = drone_plots.to_geojson(plots)
    return Response(content=body, media_type=_EXPORTS[fmt],
                    headers={"Content-Disposition": f'attachment; filename="{stem}.{fmt}"'})

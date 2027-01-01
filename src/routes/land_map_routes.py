"""The satellite's maps of the land on a drone photo: which there are, putting one on the map, and one field through the
year. An adapter only: the maps and their words live in src/services/land_maps.py, a field's year in satellite_season.py."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import date
from typing import Any, Optional, cast

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from shapely.geometry import shape

from src.database.models import LAYER_TYPE_RASTER, MapLayer, MundiMap
from src.dependencies.dag import edit_map, get_layer
from src.dependencies.session import UserContext, verify_session_required
from src.routes.field_tap_routes import OutlineIn
from src.services import (admin_boundaries, background_jobs, field_health, industry, land_days, land_maps, photo_context, photo_plots, place_land,
                          satellite_view)
from src.structures import async_read_conn
from src.utils import get_async_s3_client, get_bucket_name

logger = logging.getLogger(__name__)


async def _in_agriculture(layer: MapLayer, capability: str = "land_maps") -> bool:
    async with async_read_conn(f"{capability}.industry") as conn:  # no user: get_layer has let them in
        return industry.available(capability, await industry.industry_of_layer(conn, str(layer.layer_id)))


async def farm_photo(layer: MapLayer, capability: str = "land_maps",
                     none: str = "No satellite maps here: they are for drone photos of farms") -> list[float]:
    """The photo's place, when it is a drone photo of a farm that has this capability; 404 otherwise. Runs after the layer's own
    access check."""
    metadata = layer.metadata_dict or {}
    if (not await _in_agriculture(layer, capability) or layer.type != LAYER_TYPE_RASTER
            or not photo_context.is_photo_ready(metadata) or not photo_context.is_georeferenced(metadata, layer.bounds)):
        raise HTTPException(404, none)
    bounds = [float(v) for v in cast(list[float], layer.bounds)]
    if satellite_view.too_wide(bounds):
        raise HTTPException(404, "This photo is wider than one farm")
    return bounds


async def _place(layer: MapLayer, key: Optional[str] = None) -> Optional[land_maps.Land]:
    """The village, cell, sector or district this layer is a map of (tools/place_view.py), as the layer shows it; None for any other
    layer. Its dates go by the layer, not by the place: what this map shows stays its newest, whoever asks about the place later.
    `key`: the map of it that is asked for."""
    metadata = layer.metadata_dict or {}
    names, days = admin_boundaries.unit_names(str(metadata.get("source_layer_id") or "")), metadata.get("place_days")
    shows = land_maps.BY_KIND.get(str(metadata.get("analysis_kind")))
    if not names or not days or shows is None:
        return None
    if key not in (None, *land_maps.PLACE_KEYS) or not await _in_agriculture(layer):
        raise HTTPException(404, "No such map")
    unit = await admin_boundaries.resolve_admin_geometry(**names)
    if unit["status"] != "success":
        raise HTTPException(503, unit["error"]) if unit.get("away") else HTTPException(404, "This place is no longer known")

    def as_drawn() -> land_maps.Land:
        place = place_land.of_unit(unit)
        return land_maps.of_place(place_land.ready(place, date.today(), shows.key, [date.fromisoformat(day) for day in days]), date.today())

    try:
        return await asyncio.to_thread(as_drawn)
    except satellite_view.NoPicture as why:
        raise HTTPException(503, str(why)) from why


router = APIRouter()


RETRY_MINUTES = 15  # a reading that failed is not started again by an open list sooner than this


def _job(layer_id: str, key: str) -> str:
    """One piece of work for the maps made from one reading; the view's is the one the question cards start too."""
    work = land_maps.WORK_OF[key]
    return photo_context.satellite_job_key(layer_id) if work == "view" else f"land-map:{layer_id}:{work}"


def _start(layer_id: str, key: str, bounds: list[float], photo_key: str) -> None:
    """Have what this map needs read, beside the request: minutes, for a photo the night has not reached yet."""
    async def work(progress: Any) -> None:
        await asyncio.to_thread(land_maps.make, bounds, date.today(), key, photo_key)
        if not land_maps.is_read(await asyncio.to_thread(land_maps.ready, bounds, date.today(), photo_key), key):
            raise RuntimeError(f"nothing was kept for the {key} map")  # else the open list would start it again every time it asks

    background_jobs.start(_job(layer_id, key), work)


@router.get("/layer/{layer_id}/land-maps", operation_id="land_maps_of_photo")
async def land_maps_of_photo(layer: MapLayer = Depends(get_layer), session: UserContext = Depends(verify_session_required)) -> dict[str, Any]:
    """Every map of the photo's land with its sentence: `ready`, or `making` while the satellites are read, or `cannot` with
    the reason. Asking starts what is missing; ask again while one is making. Of a place of the country, asked for by one of its own
    layers, the three it has."""
    if (here := await _place(layer)) is not None:
        return {"maps": await _listed_of_place(here)}
    bounds = await farm_photo(layer)
    photo_key = (layer.metadata_dict or {})["cog_key"]
    listed = land_maps.listed(await asyncio.to_thread(land_maps.ready, bounds, date.today(), photo_key))
    for row in listed:
        if row["ready"]:
            continue
        job = background_jobs.status(_job(str(layer.layer_id), row["key"]))
        failed = job is not None and job.state == "failed"
        if not row.get("cannot") and (job is None or (failed and time.time() - job.started > RETRY_MINUTES * 60)):
            _start(str(layer.layer_id), row["key"], bounds, photo_key)
        elif failed:
            row["cannot"] = land_maps.BY_KEY[row["key"]].missing
        row["making"] = not row.get("cannot")
    return {"maps": listed}


async def _listed_of_place(here: land_maps.Land) -> list[dict[str, Any]]:
    assert here.place is not None
    listed = await asyncio.to_thread(land_maps.listed, here)
    going = all(row["ready"] for row in listed) or place_land.start_reading_more(here.place, here.today)
    return [row if row["ready"] else {**row, "making": True} if going else {**row, "cannot": land_maps.BY_KEY[row["key"]].missing} for row in listed]


def _map_of(kind: str) -> str:
    if kind not in land_maps.BY_KIND:
        raise HTTPException(404, "No such map")
    return land_maps.BY_KIND[kind].key


@router.get("/layer/{layer_id}/land-maps/{kind}/days", operation_id="days_of_land_map")
async def days_of_land_map(kind: str, layer: MapLayer = Depends(get_layer),
                           session: UserContext = Depends(verify_session_required)) -> dict[str, Any]:
    """The earlier days this map can show here, from what is kept. A place whose months were not all looked at yet has that done
    beside the answer (`reading`): ask again."""
    key = _map_of(kind)
    if here := await _place(layer, key):
        listed = await asyncio.to_thread(land_days.listed, here, key)
        assert here.place is not None
        if listed.get("reading"):
            listed["reading"] = place_land.start_reading_more(here.place, date.today())
        return listed
    bounds = await farm_photo(layer)
    land = await asyncio.to_thread(land_maps.ready, bounds, date.today(), (layer.metadata_dict or {})["cog_key"])
    return await asyncio.to_thread(land_days.listed, land, key)


@router.get("/layer/{layer_id}/land-maps/{kind}/days/{day}", operation_id="land_map_on_a_day")
async def land_map_on_a_day(kind: str, day: date, layer: MapLayer = Depends(get_layer),
                            session: UserContext = Depends(verify_session_required)) -> dict[str, Any]:
    """This map as that day's reading gives it, for the asker's screen alone: nothing is saved."""
    key = _map_of(kind)
    outlines: dict[str, dict[str, Any]] = {}
    here = await _place(layer, key)
    if here:
        land = here
    else:
        bounds = await farm_photo(layer)
        s3, bucket = await get_async_s3_client(), get_bucket_name()
        photo_key, photo_url = await photo_context.stored_photo(s3, bucket, layer.metadata_dict)
        land = await asyncio.to_thread(land_maps.ready, bounds, date.today(), photo_key)
        try:
            outlines = await photo_plots.outlines(s3, bucket, str(layer.layer_id), layer.metadata_dict or {}, photo_url or "")
        except Exception:  # the map of that day is still shown, its fields by name alone
            logger.exception("land maps: the fields of %s could not be read for an earlier day", layer.layer_id)
    try:
        return await land_days.apart(land_days.shown, land, key, day, outlines)
    except land_days.NotThatDay as why:
        raise HTTPException(404, f"The satellite has no clear picture of {'this place' if here else 'this farm'} on that day.") from why
    except satellite_view.NoPicture as why:
        raise HTTPException(503, str(why)) from why


class ShowIn(BaseModel):
    layer_id: str = Field(min_length=1, max_length=64, description="the drone photo's layer, or a layer of the same place of the country")
    key: str = Field(min_length=1, max_length=32)


@router.post("/maps/{map_id}/land-maps", operation_id="put_land_map_on_map")
async def put_land_map_on_map(body: ShowIn, map_: MundiMap = Depends(edit_map),
                              session: UserContext = Depends(verify_session_required)) -> dict[str, Any]:
    """Put one of these maps on the map, or give the layer that is there. 409 while it is still being made."""
    if body.key not in land_maps.BY_KEY:
        raise HTTPException(404, "No such map")
    if body.layer_id not in (map_.layers or []):
        raise HTTPException(404, "That photo is not on this map")
    photo = await get_layer(body.layer_id, session)
    if (here := await _place(photo, body.key)) is not None:
        return await _put_of_place(here, body.key, str((photo.metadata_dict or {})["source_layer_id"]), map_, session)
    bounds = await farm_photo(photo)
    photo_key, photo_url = await photo_context.stored_photo(await get_async_s3_client(), get_bucket_name(), photo.metadata_dict)
    land = await asyncio.to_thread(land_maps.ready, bounds, date.today(), photo_key)
    if land_maps.BY_KEY[body.key].told(land) is None:
        raise HTTPException(409, "This map is still being prepared")
    made = await land_maps.put([body.key], land, photo_layer_id=str(photo.layer_id), photo_name=str(photo.name),
                               photo_key=photo_key, photo_url=photo_url, user_uuid=session.get_user_id(),
                               map_id=str(map_.id), project_id=str(map_.project_id))
    if not made:
        raise HTTPException(503, "This map could not be drawn just now. Try again in a minute.")
    return {"layer_id": made[0].layer_id, "kind": made[0].kind}


async def _put_of_place(here: land_maps.Land, key: str, code: str, map_: MundiMap, session: UserContext) -> dict[str, Any]:
    """One map of a village, a cell, a sector or a district on the map; what it is made from is read now where it is not kept."""
    assert here.place is not None
    try:
        land = land_maps.of_place(await land_days.apart(place_land.with_measure, here.place, key, here.today), here.today)
    except satellite_view.NoPicture as why:
        raise HTTPException(503, str(why)) from why
    made = await land_maps.put([key], land, photo_layer_id=code, photo_name=here.place.place.full_name, photo_key=None, photo_url=None,
                               user_uuid=session.get_user_id(), map_id=str(map_.id), project_id=str(map_.project_id))
    if not made:
        raise HTTPException(503, "This map could not be drawn just now. Try again in a minute.")
    return {"layer_id": made[0].layer_id, "kind": made[0].kind}


@router.post("/layer/{layer_id}/field-year", operation_id="field_through_the_year")
async def field_through_the_year(outline: OutlineIn, layer: MapLayer = Depends(get_layer),
                                 session: UserContext = Depends(verify_session_required)) -> dict[str, Any]:
    """One field through the year, and its slope, from what is kept: nothing is read from a satellite and nothing is written.
    Both are null until the night, or the list of maps, has made them."""
    bounds, asked = await farm_photo(layer), outline.model_dump()
    try:
        s3, bucket = await get_async_s3_client(), get_bucket_name()
        _, photo_url = await photo_context.stored_photo(s3, bucket, layer.metadata_dict)
        known = await photo_plots.outlines(s3, bucket, str(layer.layer_id), layer.metadata_dict or {}, photo_url or "")
        asked = known.get(field_health.key_of(asked), asked)  # a parcel at the photo's edge, whole
    except Exception:  # its line through the year still shows, of the outline that was sent
        logger.exception("land maps: the plots of %s could not be read for a field's year", layer.layer_id)
    return await asyncio.to_thread(land_maps.of_field, bounds, asked)

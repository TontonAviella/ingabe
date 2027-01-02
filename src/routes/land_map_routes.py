"""The satellite's maps of the land on a drone photo: which there are, putting one on the map, and one field through the
year. An adapter only: the maps and their words live in src/services/land_maps.py, a field's year in satellite_season.py."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from datetime import date
from typing import Any, Callable, Optional, cast

from cachetools import TTLCache
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from shapely.geometry import shape

from src.database.models import LAYER_TYPE_RASTER, MapLayer, MundiMap
from src.dependencies.dag import edit_map, get_layer
from src.dependencies.session import UserContext, verify_session_required
from src.routes.field_tap_routes import OutlineIn
from src.services import (admin_boundaries, background_jobs, field_health, industry, land_days, land_maps, photo_context, photo_plots, place_land,
                          raster_process, satellite_view)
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


async def _place(layer: MapLayer) -> Optional[land_maps.Land]:
    found = await _drawn(layer)
    return found[0] if found else None


async def _drawn(layer: MapLayer) -> Optional[tuple[land_maps.Land, str, dict[str, Any]]]:
    """(the parcel, village, cell, sector or district this layer is a map of (tools/place_view.py), as the layer shows it; its code; the
    place); None for any other layer. Its dates go by the layer, not by the place: what this map shows stays its newest, whoever asks about
    the place later."""
    metadata = layer.metadata_dict or {}
    names, days = admin_boundaries.unit_names(str(metadata.get("source_layer_id") or "")), metadata.get("place_days")
    shows = land_maps.BY_KIND.get(str(metadata.get("analysis_kind")))
    if not names or days is None or shows is None:  # a slope is of no day, and has an empty list of them
        return None
    if not await _in_agriculture(layer):
        raise HTTPException(404, "No such map")
    unit = await admin_boundaries.resolve_admin_geometry(**names)
    if unit["status"] != "success":
        raise HTTPException(503, unit["error"]) if unit.get("away") else HTTPException(404, "This place is no longer known")

    def as_drawn() -> land_maps.Land:
        place = place_land.of_unit(unit)
        drawn, before = ([date.fromisoformat(day) for day in those] for those in (days, metadata.get("place_before") or []))
        return land_maps.of_place(place_land.ready(place, date.today(), shows.key, drawn, before), date.today())

    try:
        return await asyncio.to_thread(as_drawn), str(metadata["source_layer_id"]), unit
    except satellite_view.NoPicture as why:
        raise HTTPException(503, str(why)) from why


def _without_a_day(here: land_maps.Land) -> bool:
    """Whether the layer is of its slope or its soil, which say nothing of a day of its plants: those beside it are its newest, looked for
    when they are asked for. What somebody happened to ask for last could be weeks old (2027-01-02)."""
    return here.place is not None and here.place.layer is not None and here.place.layer[0] in place_land.GROUND


router = APIRouter()


RETRY_MINUTES = 15  # a reading that failed is not started again by an open list sooner than this


def _job(layer_id: str, key: str) -> str:
    """One piece of work for the maps made from one reading; the view's is the one the question cards start too."""
    work = land_maps.WORK_OF[key]
    return photo_context.satellite_job_key(layer_id) if work == "view" else f"land-map:{layer_id}:{work}"


def _start(layer: MapLayer, key: str, bounds: list[float]) -> None:
    """Have what this map needs read, beside the request: minutes, for a photo the night has not reached yet. The photo's own outline
    comes first (land_maps.make), or its first figure would be of the box around it, and another one a minute later."""
    layer_id = str(layer.layer_id)

    async def work(progress: Any) -> None:
        photo_key, photo_url = await photo_context.stored_photo(await get_async_s3_client(), get_bucket_name(), layer.metadata_dict)
        await asyncio.to_thread(land_maps.make, bounds, date.today(), key, photo_key, photo_url)
        if not land_maps.is_read(await asyncio.to_thread(land_maps.ready, bounds, date.today(), photo_key), key):
            raise RuntimeError(f"nothing was kept for the {key} map")  # else the open list would start it again every time it asks

    background_jobs.start(_job(layer_id, key), work)


@router.get("/layer/{layer_id}/land-maps", operation_id="land_maps_of_photo")
async def land_maps_of_photo(layer: MapLayer = Depends(get_layer), session: UserContext = Depends(verify_session_required)) -> dict[str, Any]:
    """Every map of the photo's land with its sentence: `ready`, or `making` while the satellites are read, or `cannot` with
    the reason. Asking starts what is missing; ask again while one is making. Of a place of the country, asked for by one of its own
    layers, its own five."""
    if (found := await _drawn(layer)) is not None:
        here, code, unit = found
        return {"maps": await (_listed_beside_its_ground(here, code, unit) if _without_a_day(here) else _listed_of_place(here))}
    bounds = await farm_photo(layer)
    photo_key = (layer.metadata_dict or {})["cog_key"]
    listed = land_maps.listed(await asyncio.to_thread(land_maps.ready, bounds, date.today(), photo_key))
    for row in listed:
        if row["ready"]:
            continue
        job = background_jobs.status(_job(str(layer.layer_id), row["key"]))
        failed = job is not None and job.state == "failed"
        if not row.get("cannot") and (job is None or (failed and time.time() - job.started > RETRY_MINUTES * 60)):
            _start(layer, row["key"], bounds)
        elif failed:
            row["cannot"] = land_maps.BY_KEY[row["key"]].missing
        row["making"] = not row.get("cannot")
    return {"maps": listed}


async def _listed_of_place(here: land_maps.Land) -> list[dict[str, Any]]:
    assert here.place is not None
    rows = await asyncio.to_thread(land_maps.listed, here)
    for row in rows:  # tried a moment ago, and did not come
        if not row["ready"] and "cannot" not in row and (why := place_land.why_not(here.place, row["key"])) is not None:
            row["cannot"] = why
    settled = [row["ready"] or "cannot" in row for row in rows]
    going = all(settled) or place_land.start_reading_others(here.place, here.today)
    return [row if done else {**row, "making": True} if going else {**row, "cannot": land_maps.BY_KEY[row["key"]].missing}
            for row, done in zip(rows, settled)]


async def _listed_beside_its_ground(here: land_maps.Land, code: str, unit: dict[str, Any]) -> list[dict[str, Any]]:
    """The list of a place that is shown by its slope or its soil: that one as it is drawn, the others for its newest clear day."""
    assert here.place is not None and here.place.layer is not None
    its_own = {measure: one for measure, one in here.place.pictures.items() if measure == here.place.layer[0]}
    try:
        seen = await _newest_of(code, unit, LIST_WAIT_S)
    except background_jobs.StillRunning:
        ground = {measure: one for measure, one in here.place.pictures.items() if measure in place_land.GROUND}
        return _still_read(replace(here, place=replace(here.place, pictures=ground, offered=())))
    except satellite_view.NoPicture:  # the archive is away: what is kept says its day
        return await _listed_of_place(here)
    return await _listed_of_place(land_maps.of_place(replace(seen, pictures={**seen.pictures, **its_own}), here.today))


def _still_read(so_far: land_maps.Land) -> list[dict[str, Any]]:
    return [row if row["ready"] or "cannot" in row else {**row, "making": True} for row in land_maps.listed(so_far)]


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
    if here := await _place(layer):
        listed = await asyncio.to_thread(land_days.listed, here, key)
        assert here.place is not None
        if listed.get("reading"):
            listed["reading"] = place_land.start_reading_months(here.place.place, date.today())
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
    here = await _place(layer)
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


PLACE_WAIT_S = 45.0  # as long as somebody is left waiting for a place nobody asked about before; the reading then goes on without them
LIST_WAIT_S = 1.5  # a list says at once what is there, and that the rest is being read
PLACES_AT_ONCE = max(1, raster_process.WORKERS - 1)  # read for the first time: one of the days' threads is left for the farms and for Sage
STILL_READ = "The satellite's pictures of this land are still being read. Try again in a minute."


class ShowIn(BaseModel):
    layer_id: Optional[str] = Field(None, min_length=1, max_length=64, description="the drone photo's layer, or a layer of the same place of the country")
    place: Optional[str] = Field(None, min_length=3, max_length=200, description="instead: a parcel or a place that has no map here yet, by its code "
                                 "(admin_boundaries.unit_code)")
    key: str = Field(min_length=1, max_length=32)


@router.post("/maps/{map_id}/land-maps", operation_id="put_land_map_on_map")
async def put_land_map_on_map(body: ShowIn, map_: MundiMap = Depends(edit_map),
                              session: UserContext = Depends(verify_session_required)) -> dict[str, Any]:
    """Put one of these maps on the map, or give the layer that is there. 409 while it is still being made."""
    if body.key not in land_maps.BY_KEY:
        raise HTTPException(404, "No such map")
    if body.place is not None:
        code, unit = await _unit_of(body.place, map_)
        return await _put_of_place(await _new_place(code, unit, body.key), body.key, code, map_, session)
    if body.layer_id is None or body.layer_id not in (map_.layers or []):
        raise HTTPException(404, "That photo is not on this map")
    photo = await get_layer(body.layer_id, session)
    if (found := await _drawn(photo)) is not None:
        here, code, unit = found
        if _without_a_day(here) and body.key not in place_land.GROUND:
            here = await _new_place(code, unit, body.key)
        return await _put_of_place(here, body.key, code, map_, session)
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


@router.get("/maps/{map_id}/land-maps", operation_id="land_maps_of_a_place")
async def land_maps_of_a_place(place: str = Query(min_length=3, max_length=200, description="its code (admin_boundaries.unit_code)"),
                               map_: MundiMap = Depends(edit_map), session: UserContext = Depends(verify_session_required)) -> dict[str, Any]:
    """The five maps of a parcel or a place that has none on this map yet, each with its own reading, as land_maps_of_photo gives a farm's:
    they stand on a parcel's card and in Sage's panel. Asking starts what is missing; ask again while one is making. 422 with the
    reason where it can have none (a parcel too small for the satellite)."""
    today, (code, unit) = date.today(), await _unit_of(place, map_)
    try:
        if (gone := _away.get(code)) is not None:
            raise satellite_view.NoPicture(gone)
        seen = await _newest_of(code, unit, LIST_WAIT_S)
    except background_jobs.StillRunning:
        so_far = await _ground_of(code) or land_maps.Land((0.0, 0.0, 0.0, 0.0), today, None, None, None)
        return {"maps": _still_read(so_far)}
    except satellite_view.NoPicture as why:
        if (so_far := await _ground_of(code)) is None:
            raise _refused(why) from why
        return {"maps": await _listed_of_place(so_far)}  # only the archive of its plants is away
    if place_land.PLANTS not in seen.pictures:  # no clear day in all these months: its slope and its soil wait for none
        ground = await asyncio.to_thread(place_land.without_plants, seen.place, today)
        seen = replace(seen, pictures={**ground.pictures, **seen.pictures})
    return {"maps": await _listed_of_place(land_maps.of_place(seen, today))}


# (a place's code, today) -> the days its newest picture is of: an open list asks every few seconds, and a button follows the list, and
# each search for a newer one takes a second or two
_looked_for: TTLCache = TTLCache(maxsize=512, ttl=600)
_known: TTLCache = TTLCache(maxsize=128, ttl=600)  # a place's code, its pictures being looked for -> place_land.Place
_away: TTLCache = TTLCache(maxsize=512, ttl=60)  # a place's code -> why it could not be read: an open list would ask again in two seconds


async def _unit_of(code: str, map_: MundiMap) -> tuple[str, dict[str, Any]]:
    """(the one code of this place, the place): names are matched whatever their capitals, and what is read, kept and put on a map goes
    by the code."""
    async with async_read_conn("land_maps.industry") as conn:  # no user: edit_map has let them in
        if not industry.available("land_maps", await industry.industry_of_map(conn, str(map_.id))):
            raise HTTPException(404, "No such map")
    names = admin_boundaries.unit_names(code)
    if names is None or any(name.lower() in admin_boundaries.ALL_UNITS for name in names.values()):
        raise HTTPException(404, "No such place")
    unit = await admin_boundaries.resolve_admin_geometry(**names)
    if unit["status"] != "success":
        raise HTTPException(503, unit["error"]) if unit.get("away") else HTTPException(404, "This place is not known")
    return admin_boundaries.unit_code(unit["admin_level"], unit["admin_name"], unit["within"]), unit


async def _ground_of(code: str) -> Optional[land_maps.Land]:
    """What there is to show of a place before its newest clear day is known: its slope and its soil."""
    if (place := _known.get(code)) is None:
        return None
    return land_maps.of_place(await asyncio.to_thread(place_land.without_plants, place, date.today()), date.today())


def _refused(why: satellite_view.NoPicture) -> HTTPException:
    return HTTPException(422 if isinstance(why, place_land.NothingToShow) else 503, str(why))


async def _newest_of(code: str, unit: dict[str, Any], wait_s: float) -> place_land.Seen:
    """A place by its code as the newest clear picture of its plants shows it, read now where it is not kept, with what is kept of its other
    maps for that time. Raises background_jobs.StillRunning after `wait_s`: the reading goes on, or has not had its turn yet, and who
    asks next finds it further on; and satellite_view.NoPicture."""
    today = date.today()

    async def read() -> place_land.Seen:  # what it finds is noted here: who asked may have stopped waiting, and asks again
        try:
            place = _known[code] = await land_days.apart(place_land.of_unit, unit)
            place_land.start_reading_ground(place, today)
            found = await land_days.apart(place_land.for_question, place, today)
        except place_land.NothingToShow:
            raise
        except satellite_view.NoPicture as gone:
            _away[code] = str(gone)
            raise
        if place_land.PLANTS in found.pictures:
            _looked_for[code, today] = found.pictures[place_land.PLANTS].days
        return found

    if (days := _looked_for.get((code, today))) is None:
        seen = await background_jobs.shared(f"place-map:{code}:{today}", read, wait_s=wait_s, most=PLACES_AT_ONCE)
        if place_land.PLANTS not in seen.pictures:
            return seen
        days = seen.pictures[place_land.PLANTS].days
    return await asyncio.to_thread(lambda: place_land.ready(place_land.of_unit(unit), today, place_land.PLANTS, days))


async def _in_turn(code: str, key: str, read: Callable[[], place_land.Seen]) -> place_land.Seen:
    """One map of a place that somebody pressed for: read once for however many press, a few places at a time, and nobody waits for ever."""
    return await background_jobs.shared(f"place-map:{code}:{date.today()}:{key}", lambda: land_days.apart(read), wait_s=PLACE_WAIT_S,
                                        most=PLACES_AT_ONCE)


async def _new_place(code: str, unit: dict[str, Any], key: str) -> land_maps.Land:
    """A place that has no map here yet, to put this one of: a parcel somebody opened (Roger, 2027-01-02: its five maps are as near as the
    farm's). Seconds, half a minute where nobody asked about it before."""
    today = date.today()
    try:
        if key in place_land.GROUND:
            seen = await _in_turn(code, key, lambda: place_land.for_question(place_land.of_unit(unit), today, (), key))
        else:
            seen = await _newest_of(code, unit, PLACE_WAIT_S)
    except background_jobs.StillRunning as why:
        raise HTTPException(409, STILL_READ) from why
    except satellite_view.NoPicture as why:
        raise _refused(why) from why
    if not seen.pictures:
        raise HTTPException(422, f"The satellite has not seen enough of {seen.place.name} without clouds in the last {place_land.MONTHS} months.")
    place_land.start_reading_others(seen, today)
    return land_maps.of_place(seen, today)


async def _put_of_place(here: land_maps.Land, key: str, code: str, map_: MundiMap, session: UserContext) -> dict[str, Any]:
    """One map of a parcel, a village, a cell, a sector or a district on the map; what it is made from is read now where it is not kept."""
    before = here.place
    assert before is not None
    seen = before
    if key not in before.pictures or key == place_land.SOIL:  # FAO's newest is asked for each day
        try:
            seen = await _in_turn(code, f"{key}:{before.layer}", lambda: place_land.with_measure(before, key, here.today))
        except background_jobs.StillRunning as why:
            raise HTTPException(409, STILL_READ) from why
        except satellite_view.NoPicture as why:
            raise _refused(why) from why
    land = land_maps.of_place(seen, here.today)
    made = await land_maps.put([key], land, photo_layer_id=code, photo_name=before.place.full_name, photo_key=None, photo_url=None,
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

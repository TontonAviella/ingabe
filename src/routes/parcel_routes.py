"""The registered parcels, the smallest level of places: a square of the map at a time, one by its number, and the ones a field on a
drone photo lies on. An adapter only: the parcels and their words live in src/services/registered_parcels.py. Switch
REGISTERED_PARCELS (off: every route here answers 404)."""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Annotated, Any, Iterable, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from shapely.geometry import shape

from src.database.models import MapLayer
from src.dependencies.dag import get_layer
from src.dependencies.session import UserContext, verify_session_required
from src.routes.field_tap_routes import OutlineIn, Spot
from src.routes.land_map_routes import farm_photo
from src.routes.switched_routes import switched_route
from src.services import admin_boundaries, background_jobs, field_facts, photo_context, photo_plots, registered_parcels
from src.structures import async_read_conn
from src.utils import get_async_s3_client, get_bucket_name

logger = logging.getLogger(__name__)

router = APIRouter(route_class=switched_route(registered_parcels.enabled))

NO_PHOTO = "No parcels here: they are for drone photos of farms"
_at_once = asyncio.Semaphore(2)  # questions to the land register's map: a public service, and one view is up to a dozen squares


class PiecesIn(BaseModel):
    """A plot that a field was drawn across, in pieces (a GeoJSON multipolygon)."""

    type: Literal["MultiPolygon"]
    coordinates: list[Annotated[list[Annotated[list[Spot], Field(min_length=4, max_length=5_000)]], Field(min_length=1, max_length=50)]] = (
        Field(min_length=1, max_length=50))


async def _square(square: registered_parcels.Square) -> registered_parcels.Parcels:
    """The parcels of one square: what is kept, or read now, once for however many ask."""
    today = date.today()
    before = await asyncio.to_thread(registered_parcels.kept, square)
    if before is not None and registered_parcels.fresh(before, today):
        return before

    async def work() -> registered_parcels.Parcels:
        async with async_read_conn("registered_parcels.district") as conn:
            districts = await admin_boundaries.districts_in(conn, registered_parcels.bounds_of(square))
        async with _at_once:
            return await asyncio.to_thread(registered_parcels.refresh, square, districts, today)

    try:
        return await background_jobs.shared(f"registered-parcels:{square}", work)
    except registered_parcels.NotRead as why:
        logger.warning("registered parcels of square %s: %s", square, why)
        raise HTTPException(503, registered_parcels.NOT_NOW) from why


async def _within(bounds: Iterable[float]) -> registered_parcels.Parcels:
    squares = registered_parcels.squares(list(bounds))
    if len(squares) > registered_parcels.MAX_SQUARES:
        raise HTTPException(404, "This is wider than one farm")
    return registered_parcels.joined(await asyncio.gather(*(_square(square) for square in squares)))


@router.get("/rwanda/parcels", operation_id="registered_parcels_about")
async def about(session: UserContext = Depends(verify_session_required)) -> dict[str, Any]:
    """Whether there are registered parcels here (404: there are none), whose map they are, and how the squares are numbered."""
    return {"source": registered_parcels.SOURCE, "lines_m": registered_parcels.LINES_M,
            "squares_a_degree": registered_parcels.SQUARES_A_DEGREE}


@router.get("/rwanda/parcels/by-number", operation_id="registered_parcel_by_number")
async def by_number(upi: str = Query(max_length=60), session: UserContext = Depends(verify_session_required)) -> dict[str, Any]:
    """The one parcel with this number, wherever in the country it lies."""
    number = next(iter(registered_parcels.numbers_in(upi)), None)
    if number is None:
        raise HTTPException(422, registered_parcels.NO_NUMBER)
    try:
        async with _at_once:
            found = await asyncio.to_thread(registered_parcels.find, number, date.today())
    except registered_parcels.NotRead as why:
        logger.warning("registered parcel by its number: %s", why)
        raise HTTPException(503, registered_parcels.NOT_NOW) from why
    if found is None:
        raise HTTPException(404, registered_parcels.NO_SUCH.format(number))
    return registered_parcels.told(found)


@router.get("/rwanda/parcels/{x}/{y}", operation_id="registered_parcels_of_square")
async def of_square(x: int, y: int, response: Response, session: UserContext = Depends(verify_session_required)) -> dict[str, Any]:
    """The registered parcels that touch one square of the map, with the day they were read from the public parcel map."""
    if not (-180 <= x / registered_parcels.SQUARES_A_DEGREE < 180 and -90 <= y / registered_parcels.SQUARES_A_DEGREE < 90):
        raise HTTPException(404, "No such place")
    parcels = await _square((x, y))
    response.headers["Cache-Control"] = "private, max-age=3600"
    return registered_parcels.told(parcels)


def _called(props: dict[str, Any], of_outlined: bool) -> dict[str, Any]:
    """A field by what its row in Fields is found by ("Plot 12"), and by the name it has everywhere."""
    field = props.get("field")
    return {"called": field_facts.name(field or props["number"], of_outlined or field is not None),
            "name": field_facts.name_of(props, of_outlined)}


@router.get("/layer/{layer_id}/parcels/fields", operation_id="fields_by_registered_parcel")
async def fields_by_parcel(layer: MapLayer = Depends(get_layer)) -> dict[str, list[dict[str, Any]]]:
    """The parcels that this photo's fields lie on, each with its fields: the list in Fields goes by the land."""
    bounds = await farm_photo(layer, "registered_parcels", NO_PHOTO)
    s3, bucket, metadata = await get_async_s3_client(), get_bucket_name(), layer.metadata_dict or {}
    photo_url = await photo_context.cog_url(s3, bucket, metadata)
    plots: Optional[Any] = (await photo_plots.current_plots(s3, bucket, str(layer.layer_id), metadata, photo_url)
                            or await photo_plots.outlined_plots(s3, bucket, str(layer.layer_id), metadata, photo_url))
    if plots is None:
        return {"parcels": []}
    of_outlined = field_facts.outlined(plots)
    # the reader's own fields first, as everywhere in Fields
    features = sorted(plots.geojson["features"], key=lambda f: f["properties"].get("field") is None)
    fields = [(_called(f["properties"], of_outlined), f["geometry"]) for f in features]
    return {"parcels": await asyncio.to_thread(registered_parcels.by_parcel, await _within(bounds), fields)}


@router.post("/layer/{layer_id}/field-parcels", operation_id="registered_parcels_of_field")
async def parcels_of_field(outline: OutlineIn | PiecesIn, layer: MapLayer = Depends(get_layer)) -> dict[str, Any]:
    """The registered parcels one field lies on, and what its card says of them. Nothing of the field is kept or sent anywhere."""
    await farm_photo(layer, "registered_parcels", NO_PHOTO)
    field = outline.model_dump()
    return await asyncio.to_thread(registered_parcels.of_field, await _within(shape(field).bounds), field)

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
from src.services import field_facts, photo_context, photo_parcels, photo_plots, registered_parcels
from src.utils import get_async_s3_client, get_bucket_name

logger = logging.getLogger(__name__)

router = APIRouter(route_class=switched_route(registered_parcels.enabled))

NO_PHOTO = "No parcels here: they are for drone photos of farms"


class PiecesIn(BaseModel):
    """A plot that a field was drawn across, in pieces (a GeoJSON multipolygon)."""

    type: Literal["MultiPolygon"]
    coordinates: list[Annotated[list[Annotated[list[Spot], Field(min_length=4, max_length=5_000)]], Field(min_length=1, max_length=50)]] = (
        Field(min_length=1, max_length=50))


async def _read(squares: list[registered_parcels.Square]) -> registered_parcels.Parcels:
    try:
        return await photo_parcels.read_squares(squares)
    except registered_parcels.NotRead as why:
        logger.warning("registered parcels of squares %s: %s", squares, why)
        raise HTTPException(503, registered_parcels.NOT_NOW) from why


async def _within(bounds: Iterable[float]) -> registered_parcels.Parcels:
    squares = registered_parcels.squares(list(bounds))
    if squares is None:
        raise HTTPException(404, "This is wider than one farm")
    return await _read(squares)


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
        found = await registered_parcels.find(number, date.today())
    except registered_parcels.NotRead as why:
        logger.warning("registered parcel by its number: %s", why)
        raise HTTPException(503, registered_parcels.NOT_NOW) from why
    if found is None:
        raise HTTPException(404, registered_parcels.NO_SUCH.format(number))
    return registered_parcels.told(found)


@router.get("/rwanda/parcels/{x}/{y}", operation_id="registered_parcels_of_square")
async def of_square(x: int, y: int, response: Response, session: UserContext = Depends(verify_session_required)) -> dict[str, Any]:
    """The registered parcels that touch one square of the map, with the day they were read from the public parcel map."""
    if not registered_parcels.on_earth((x, y)):
        raise HTTPException(404, "No such place")
    parcels = await _read([(x, y)])
    response.headers["Cache-Control"] = "private, max-age=3600"
    return registered_parcels.told(parcels)


def _called(props: dict[str, Any], of_outlined: bool) -> dict[str, Any]:
    """A field by what its row in Fields is found by ("Plot 12"), and by the name it has everywhere; `itself`: the parcel that it is."""
    if props.get("parcel"):
        return {"called": f"Parcel {props['parcel_name']}", "name": field_facts.name_of(props), "itself": props["parcel"]}
    field = props.get("field")
    return {"called": field_facts.name(field or props["number"], of_outlined or field is not None),
            "name": field_facts.name_of(props, of_outlined)}


@router.get("/layer/{layer_id}/parcels/fields", operation_id="fields_by_registered_parcel")
async def fields_by_parcel(layer: MapLayer = Depends(get_layer)) -> dict[str, list[dict[str, Any]]]:
    """The parcels that this photo's fields lie on, each with its fields: the list in Fields goes by the land."""
    bounds = await farm_photo(layer, "registered_parcels", NO_PHOTO)
    s3, bucket, metadata = await get_async_s3_client(), get_bucket_name(), layer.metadata_dict or {}
    photo_url = await photo_context.cog_url(s3, bucket, metadata)
    plots: Optional[Any] = await photo_plots.current_plots(s3, bucket, str(layer.layer_id), metadata, photo_url)
    own = (await photo_plots.outlined_plots(s3, bucket, str(layer.layer_id), metadata, photo_url)
           if plots is None or plots.by_parcel else None)  # else they are among the plots
    # the reader's own fields first, as everywhere in Fields; where the photo goes by its parcels, those are the list
    features = sorted(plots.geojson["features"] if plots else [], key=lambda f: f["properties"].get("field") is None)
    fields = [*((_called(f["properties"], False), f["geometry"]) for f in features),
              *((_called(f["properties"], True), f["geometry"]) for f in (own.geojson["features"] if own else []))]
    if not fields:
        return {"parcels": []}
    return {"parcels": await asyncio.to_thread(registered_parcels.by_parcel, await _within(bounds), fields)}


@router.post("/layer/{layer_id}/field-parcels", operation_id="registered_parcels_of_field")
async def parcels_of_field(outline: OutlineIn | PiecesIn, layer: MapLayer = Depends(get_layer)) -> dict[str, Any]:
    """The registered parcels one field lies on, and what its card says of them. Nothing of the field is kept or sent anywhere."""
    await farm_photo(layer, "registered_parcels", NO_PHOTO)
    field = outline.model_dump()
    return await asyncio.to_thread(registered_parcels.of_field, await _within(shape(field).bounds), field)

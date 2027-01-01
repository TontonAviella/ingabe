import asyncio
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, status, Depends
from src.dependencies.dag import get_layer
from src.database.models import LAYER_TYPE_POSTGIS, LAYER_TYPE_VECTOR, MapLayer
from src.dependencies.session import verify_session_required, UserContext

logger = logging.getLogger(__name__)

attribute_table_router = APIRouter()


@attribute_table_router.get(
    "/layer/{layer_id}/attributes",
    operation_id="get_layer_attributes",
)
async def get_layer_attributes(
    offset: int = 0,
    limit: int = 100,
    layer: MapLayer = Depends(get_layer),
    session: UserContext = Depends(verify_session_required),
):
    if offset < 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Offset must be non-negative",
        )

    if limit <= 0 or limit > 100:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Limit must be between 1 and 100",
        )

    if layer.type not in (LAYER_TYPE_VECTOR, LAYER_TYPE_POSTGIS):  # a drone map was opened as a table and the app answered 500
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This layer has no table: it is not made of shapes.")
    async with await layer.get_ogr_source() as ogr_source:
        try:
            return await asyncio.to_thread(_page_of_table, str(ogr_source), offset, limit)
        except RuntimeError:
            logger.exception("The table of layer %s could not be read", layer.layer_id)
            raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "This layer's table could not be read.")


def _page_of_table(source: str, offset: int, limit: int) -> dict[str, Any]:
    """`limit` shapes from the `offset`-th one on, with what is written on them. GDAL's errors are RuntimeErrors."""
    from osgeo import gdal, ogr  # lazy: GDAL's own bindings

    gdal.UseExceptions()
    opened = ogr.Open(source)
    table = opened.GetLayer(0) if opened else None
    if table is None:
        raise RuntimeError("nothing to read in the source")
    count = table.GetFeatureCount()
    about = table.GetLayerDefn()
    names = [about.GetFieldDefn(n).GetName() for n in range(about.GetFieldCount())]
    table.ResetReading()
    for _ in range(offset):
        if table.GetNextFeature() is None:
            break
    shapes: list[dict[str, Any]] = []
    while len(shapes) < limit and (shape := table.GetNextFeature()) is not None:
        shapes.append({"id": str(shape.GetFID()), "attributes": {name: shape.GetField(name) for name in names}})
    return {
        "data": shapes,
        "offset": offset,
        "limit": limit,
        "has_more": len(shapes) == limit and table.GetNextFeature() is not None,
        "total_count": count if count >= 0 else None,
        "field_names": names,
    }

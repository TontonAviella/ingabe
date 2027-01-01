import asyncio
import datetime
import logging
import math

import aiohttp

from botocore.exceptions import ClientError
from fastapi import APIRouter, HTTPException, status, Depends, Query
from fastapi.responses import Response
from starlette.responses import JSONResponse as StarletteJSONResponse

from src.dependencies.base_map import BaseMapProvider, get_base_map_provider
from src.utils import get_async_s3_client, get_bucket_name
from src.services.map_service import render_map_internal

logger = logging.getLogger(__name__)

# Create router for basemap endpoints
basemap_router = APIRouter()


@basemap_router.get(
    "/available",
    operation_id="get_available_basemaps",
    response_class=StarletteJSONResponse,
)
async def get_available_basemaps(
    base_map: BaseMapProvider = Depends(get_base_map_provider),
):
    """Get list of available basemap styles."""
    return {
        "styles": base_map.get_available_styles(),
        "display_names": base_map.get_style_display_names(),
    }


@basemap_router.get(
    "/{name}/style.json",
    operation_id="get_basemap_style",
    response_class=StarletteJSONResponse,
)
async def get_basemap_style(
    name: str,
    base_map: BaseMapProvider = Depends(get_base_map_provider),
):
    """Return the MapLibre GL style JSON for a single basemap (sources + layers only).

    Used by the frontend to swap basemaps client-side without a full
    map.setStyle() call, which would destroy all overlay layers.
    """
    available = base_map.get_available_styles()
    if name not in available:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid basemap '{name}'. Available: {available}",
        )
    style = await base_map.get_base_style(name)
    return style


# What the small pictures of the backgrounds show: Kigali and the hills around it, the country the maps are of.
_PREVIEW_BBOX = "29.96,-2.04,30.16,-1.84"


@basemap_router.get("/render.png", operation_id="render_basemap")
async def render_basemap(
    basemap: str = Query(...),
    base_map: BaseMapProvider = Depends(get_base_map_provider),
):
    available_basemaps = base_map.get_available_styles()
    if basemap not in available_basemaps:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid basemap '{basemap}'. Available options: {available_basemaps}",
        )

    s3_key = f"basemap-previews/kigali/{basemap}.png"
    s3 = await get_async_s3_client()
    bucket = get_bucket_name()

    try:
        head_response = await s3.head_object(Bucket=bucket, Key=s3_key)
        last_modified = head_response["LastModified"]

        # Check if cache is less than 24 hours old
        now = datetime.datetime.now(datetime.timezone.utc)
        age = now - last_modified

        if age.total_seconds() < 86400:  # 24 hours = 86400 seconds
            response = await s3.get_object(Bucket=bucket, Key=s3_key)
            cached_image = await response["Body"].read()
            return Response(content=cached_image, media_type="image/png")
    except ClientError as e:
        error_code = e.response.get("Error", {}).get("Code", "")
        if error_code in ("404", "NoSuchKey"):
            logger.debug("S3 cache miss for basemap thumbnail %s", basemap)
        else:
            logger.warning("S3 error fetching basemap thumbnail %s: %s", basemap, e)
    except Exception as e:
        logger.warning("Unexpected error fetching basemap thumbnail %s: %s", basemap, e)

    style_json = await base_map.get_base_style(basemap)

    try:
        response, _ = await render_map_internal(
            map_id=f"basemap_{basemap}",
            bbox=_PREVIEW_BBOX,
            width=256,
            height=256,
            renderer="mbgl",
            bgcolor="white",
            style_json=style_json,
        )
    except Exception as e:
        logger.warning("Basemap render failed for %s (falling back to placeholder): %s", basemap, e)
        # 1x1 transparent PNG — prevents 502 cascade on resource-limited hosts
        return Response(
            content=b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
                    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx"
                    b"\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n\xb4\x00\x00\x00\x00IEND\xaeB`\x82",
            media_type="image/png",
            # A stand-in is kept by no one: this address is public data, which a CDN may otherwise keep for an hour
            headers={"Cache-Control": "no-cache"},
        )

    try:
        await s3.put_object(Bucket=bucket, Key=s3_key, Body=response.body)
    except ClientError as e:
        logger.warning("S3 error caching basemap thumbnail: %s", e)
    except Exception as e:
        logger.warning("Unexpected error caching basemap thumbnail: %s", e)

    return response


# --- 3D terrain -----------------------------------------------------------------------
# Elevation tiles for MapLibre's 3D terrain (terrarium encoding: height = R*256 + G + B/256 - 32768 m).
# Source: AWS Open Data "Terrain Tiles" (Mapzen; SRTM, GMTED, ETOPO...), free, no key. Each tile is fetched
# once and kept in object storage, so everyone after the first viewer gets it from us. Tiles over Rwanda and its
# neighbours are kept; tiles elsewhere are passed through without keeping, so the store cannot grow worldwide.

TERRAIN_SOURCE = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
TERRAIN_MAX_ZOOM = 15
_TERRAIN_PREFIX = "terrain/terrarium/v1"
_KEEP_REGION = (28.0, -4.0, 32.0, 0.0)  # west, south, east, north: Rwanda with a margin
_TERRAIN_HEADERS = {"Cache-Control": "public, max-age=31536000, immutable"}  # wsgi CacheControl sets the same


def _tile_bounds(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    n = 2**z

    def lat(row: int) -> float:
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * row / n))))

    return x / n * 360 - 180, lat(y + 1), (x + 1) / n * 360 - 180, lat(y)


def keeps_terrain_tile(z: int, x: int, y: int) -> bool:
    west, south, east, north = _tile_bounds(z, x, y)
    kw, ks, ke, kn = _KEEP_REGION
    return west < ke and east > kw and south < kn and north > ks


async def fetch_terrain_tile(z: int, x: int, y: int) -> bytes:
    """The tile from the source; 502 when the source fails."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
            async with session.get(TERRAIN_SOURCE.format(z=z, x=x, y=y)) as upstream:
                if upstream.status == 200:
                    return await upstream.read()
                logger.warning("terrain source answered %s for %s/%s/%s", upstream.status, z, x, y)
    except (aiohttp.ClientError, asyncio.TimeoutError) as e:  # the 20 seconds running out is no ClientError
        logger.warning("terrain tile fetch failed for %s/%s/%s: %s", z, x, y, e)
    raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Terrain source unavailable")


@basemap_router.get("/terrain/{z}/{x}/{y}.png", operation_id="get_terrain_tile")
async def get_terrain_tile(z: int, x: int, y: int):
    """One elevation tile for 3D terrain, from our store or fetched once from AWS Open Data."""
    if not (0 <= z <= TERRAIN_MAX_ZOOM and 0 <= x < 2**z and 0 <= y < 2**z):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No terrain tile there")
    key = f"{_TERRAIN_PREFIX}/{z}/{x}/{y}.png"
    keep = keeps_terrain_tile(z, x, y)
    s3 = await get_async_s3_client()
    bucket = get_bucket_name()
    if keep:
        try:
            kept = await s3.get_object(Bucket=bucket, Key=key)
            async with kept["Body"] as body:
                return Response(content=await body.read(), media_type="image/png", headers=_TERRAIN_HEADERS)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code", "") not in ("404", "NoSuchKey"):
                logger.warning("terrain tile read failed for %s: %s", key, e)
    tile = await fetch_terrain_tile(z, x, y)
    if keep:
        try:
            await s3.put_object(Bucket=bucket, Key=key, Body=tile, ContentType="image/png")
        except Exception as e:  # noqa: BLE001 - keeping is a saving, never a reason to fail the tile
            logger.warning("terrain tile write failed for %s: %s", key, e)
    return Response(content=tile, media_type="image/png", headers=_TERRAIN_HEADERS)

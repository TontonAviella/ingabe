import os
import json
import asyncpg
import gzip
from datetime import datetime
from typing import Any, cast
from fastapi import (
    APIRouter,
    HTTPException,
    status,
    Request,
    Depends,
)
from fastapi.responses import StreamingResponse, Response, RedirectResponse
from src.dependencies.db_pool import get_pooled_connection
from src.dependencies.dag import edit_layer, edit_map, get_layer
from pydantic import BaseModel, Field
from src.database.models import MapLayer, LAYER_TYPE_RASTER, LAYER_TYPE_VECTOR, LAYER_TYPE_POINT_CLOUD, LAYER_TYPE_POSTGIS
from src.dependencies.session import (
    verify_session_required,
    session_user_id,
    UserContext,
)
import logging
import re
from src.dependencies.redis_client import get_redis_client
from src.time_limit import within
import tempfile
import asyncio
import io

from src.utils import (
    get_bucket_name,
    get_async_s3_client,
    s3_op,
)
import subprocess

# Heavy libraries (GDAL, rio-tiler, PIL, dask) are lazy-loaded inside the
# functions that need them to keep startup memory under ~250 MB.
# On a 512 MB Render instance, eager imports push baseline to ~420 MB and
# cause frequent OOM kills.
_rio_tiler_loaded = False
_Reader = None
_TileOutsideBounds = None
_Image = None
_DASK_AVAILABLE = None
_RasterPipeline = None


def _ensure_rio_tiler():
    """Lazy-load rio-tiler (+ GDAL/rasterio) on first raster tile request."""
    global _rio_tiler_loaded, _Reader, _TileOutsideBounds, _Image
    if _rio_tiler_loaded:
        return
    from PIL import Image as _PILImage
    from rio_tiler.io import Reader as _RioReader
    from rio_tiler.errors import TileOutsideBounds as _RioTileOOB
    _Image = _PILImage
    _Reader = _RioReader
    _TileOutsideBounds = _RioTileOOB
    _rio_tiler_loaded = True


def _ensure_pil():
    """Lazy-load PIL for transparent tile generation."""
    global _Image
    if _Image is not None:
        return
    from PIL import Image as _PILImage
    _Image = _PILImage


def _get_empty_tile() -> bytes:
    """Return a pre-generated transparent 256x256 PNG tile."""
    global _EMPTY_TILE_PNG
    if _EMPTY_TILE_PNG is None:
        _ensure_pil()
        buf = io.BytesIO()
        _Image.new("RGBA", (256, 256), (0, 0, 0, 0)).save(buf, format="PNG")
        _EMPTY_TILE_PNG = buf.getvalue()
    return _EMPTY_TILE_PNG


import time as _time


async def _get_presigned_url(s3_key: str) -> str:
    """Return a presigned URL for a raster object, reusing cached URLs when possible."""
    now = _time.monotonic()
    cached = _presigned_url_cache.get(s3_key)
    if cached and (now - cached[0]) < _PRESIGNED_URL_TTL:
        return cached[1]

    bucket = get_bucket_name()
    s3 = await get_async_s3_client(signature_version="s3v4")
    url = await s3_op(
        s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": s3_key}, ExpiresIn=180),
        "presigned URL", f"raster tile {s3_key}",
    )
    _presigned_url_cache[s3_key] = (now, url)
    return url


def _get_raster_engine_timeout() -> float:
    try:
        return max(1.0, float(os.environ.get("RASTER_TILE_ENGINE_TIMEOUT", "30.0")))
    except ValueError:
        return 30.0


def _get_raster_engine_concurrency() -> int:
    try:
        return max(1, int(os.environ.get("RASTER_TILE_ENGINE_CONCURRENCY", "1")))
    except ValueError:
        return 1


def _raw_raster_tiles_available(s3_key: str | None, metadata: dict, bounds) -> bool:
    """Raw upload tiles are live when rasterd can place and render the source."""
    return bool(
        s3_key
        and _get_raster_engine_url()
        and not raster_display.colour_ramped(metadata)
        and bounds
        and len(bounds) == 4
    )


def _get_raster_engine_client():
    """Return a pooled HTTP client for the optional Rust raster sidecar."""
    global _raster_engine_client
    if _raster_engine_client is None:
        import httpx
        timeout_s = _get_raster_engine_timeout()
        concurrency = _get_raster_engine_concurrency()
        _raster_engine_client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_s, connect=min(timeout_s, 2.0)),
            limits=httpx.Limits(
                max_connections=concurrency,
                max_keepalive_connections=concurrency,
            ),
            verify=web_tls.context(),
        )
    return _raster_engine_client


async def _try_raster_engine_tile(
    *,
    layer_id: str,
    asset_url: str,
    optimized: bool,
    metadata: dict,
    z: int,
    x: int,
    y: int,
) -> bytes | None:
    """Delegate plain RGB/grayscale raster tiles to the optional Rust sidecar."""
    engine_url = _get_raster_engine_url()
    if not engine_url:
        return None
    if raster_display.colour_ramped(metadata):
        return None
    bands = raster_display.engine_bands(metadata, optimized=optimized)

    try:
        client = _get_raster_engine_client()
        async with RASTER_ENGINE_SEMAPHORE:
            resp = await client.get(
                f"{engine_url}/tiles/{z}/{x}/{y}.png",
                params={"url": asset_url, "layer_id": layer_id, "bands": bands},
            )
    except Exception as exc:
        logger.warning(
            "Rust raster engine unavailable for layer=%s z=%s x=%s y=%s: %s %r",
            layer_id, z, x, y, type(exc).__name__, exc,
        )
        return None

    if resp.status_code == 200 and resp.content:
        return resp.content
    if resp.status_code in {204, 400, 404, 422, 501}:
        return None

    logger.warning(
        "Rust raster engine failed for layer=%s z=%s x=%s y=%s status=%s",
        layer_id, z, x, y, resp.status_code,
    )
    return None


def _get_dask():
    """Lazy-load dask raster pipeline on first COG generation."""
    global _DASK_AVAILABLE, _RasterPipeline
    if _DASK_AVAILABLE is not None:
        return _DASK_AVAILABLE, _RasterPipeline
    from src.upload.dask_raster import DASK_AVAILABLE as _DA, RasterPipeline as _RP
    _DASK_AVAILABLE = _DA
    _RasterPipeline = _RP
    return _DASK_AVAILABLE, _RasterPipeline


from src.tile_cache import EMPTY_MVT_TTL, MVT_FMT, layer_version, tile_cache
from src.structures import get_async_db_connection, async_conn
from src.postgis_tiles import fetch_mvt_tile, MVT_LAYER_NAME
from src.dependencies.layer_describer import LayerDescriber, get_layer_describer
from src.services.raster_zoom import DEEPEST_ZOOM, raster_source_minzoom
from src.services import layer_facts, photo_inspections, raster_display, web_tls
from src.services.raster_engine import asset_url as _get_raster_engine_asset_url, url as _get_raster_engine_url
from opentelemetry import trace
from src.dependencies.base_map import get_base_map_provider
from src.utils import generate_id
from boto3.s3.transfer import TransferConfig

one_shot_config = TransferConfig(multipart_threshold=5 * 1024**3)  # 5 GiB

# Global semaphore to limit concurrent social image renderings
# This prevents OOM issues when many maps load simultaneously
SOCIAL_RENDER_SEMAPHORE = asyncio.Semaphore(2)  # Max 2 concurrent renders

# Semaphore for raster tile rendering — prevents event-loop starvation
# when MapLibre fires 20-50 concurrent tile requests on zoom/pan.
# Local workstation default: allow more concurrent reads than the old limit of 6.
RASTER_TILE_SEMAPHORE = asyncio.Semaphore(int(os.environ.get("RASTER_TILE_CONCURRENCY", "12")))
RASTER_ENGINE_SEMAPHORE = asyncio.Semaphore(_get_raster_engine_concurrency())
# How long a browser keeps a raster tile whose address names its version: as long as the tile cache does (src/tile_cache.py).
_VERSIONED_TILE_KEPT_S = 604800
_RASTER_TILE_INFLIGHT_LOCKS: dict[str, asyncio.Lock] = {}
_RASTER_TILE_INFLIGHT_GUARD = asyncio.Lock()


async def _get_raster_tile_inflight_lock(layer_id: str, z: int, x: int, y: int) -> tuple[str, asyncio.Lock]:
    """Return a per-tile lock so duplicate browser requests share one render."""
    key = f"{layer_id}:{z}:{x}:{y}"
    async with _RASTER_TILE_INFLIGHT_GUARD:
        lock = _RASTER_TILE_INFLIGHT_LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _RASTER_TILE_INFLIGHT_LOCKS[key] = lock
        return key, lock


async def _release_raster_tile_inflight_lock(key: str, lock: asyncio.Lock) -> None:
    async with _RASTER_TILE_INFLIGHT_GUARD:
        if _RASTER_TILE_INFLIGHT_LOCKS.get(key) is lock:
            _RASTER_TILE_INFLIGHT_LOCKS.pop(key, None)

# Cache presigned URLs per raster object key to avoid regenerating on every tile request.
# Presigned URLs are valid for 180s; we cache for 120s to avoid edge-case expiry.
_presigned_url_cache: dict[str, tuple[float, str]] = {}
_PRESIGNED_URL_TTL = 120  # seconds
_raster_engine_client = None

# Pre-generated transparent 256x256 PNG tile (avoids PIL per empty tile)
_EMPTY_TILE_PNG: bytes | None = None

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)

redis = get_redis_client()


layer_router = APIRouter()


@layer_router.get(
    "/layer/{layer_id}/render-status",
    operation_id="get_layer_render_status",
)
async def get_layer_render_status(
    layer_id: str,
):
    """Return whether a layer has enough assets to render quickly."""
    async with async_conn("render_status") as conn:  # no user: shared links ask it; it tells only whether a picture is ready
        row = await conn.fetchrow(
            "SELECT layer_id, type, metadata, bounds, s3_key FROM map_layers WHERE layer_id = $1",
            layer_id,
        )
    if not row:
        raise HTTPException(404, f"Layer {layer_id} not found")

    layer_type = row["type"]
    if layer_type != LAYER_TYPE_RASTER:
        return {"ready": True, "status": "ready", "type": layer_type}

    metadata = row["metadata"] or {}
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
    cog_key = metadata.get("cog_key") if isinstance(metadata, dict) else None
    raw_tiles_ready = _raw_raster_tiles_available(row["s3_key"], metadata, row["bounds"])
    cog_status = metadata.get("cog_status") if isinstance(metadata, dict) else None
    if not cog_key:
        if raw_tiles_ready:
            detail = metadata.get("cog_status_detail") or "Raw raster tiles ready; optimized tiles continue in background"
            if cog_status == "failed":
                detail = "Raw raster tiles ready; optimized COG generation failed"
            return {
                "ready": True,
                "status": "ready_raw",
                "type": layer_type,
                "optimized_ready": False,
                "detail": detail,
                "updated_at": metadata.get("cog_status_updated_at"),
                "tile_url": raster_display.tile_url(layer_id),
                "minzoom": raster_source_minzoom(metadata, row["bounds"]),
            }
        if cog_status == "failed":
            return {
                "ready": False,
                "status": "cog_failed",
                "type": layer_type,
                "detail": metadata.get("cog_error") or metadata.get("cog_status_detail") or "Raster tile optimization failed",
                "updated_at": metadata.get("cog_status_updated_at"),
            }
        if cog_status == "generating":
            return {
                "ready": False,
                "status": "generating_cog",
                "type": layer_type,
                "detail": metadata.get("cog_status_detail") or "Optimizing raster tiles",
                "updated_at": metadata.get("cog_status_updated_at"),
            }
        return {
            "ready": False,
            "status": "pending_cog",
            "type": layer_type,
            "detail": "Optimizing raster tiles",
        }

    try:
        s3 = await get_async_s3_client(signature_version="s3v4")
        await s3_op(
            s3.head_object(Bucket=get_bucket_name(), Key=cog_key),
            "head_object",
            f"COG status {cog_key}",
        )
    except Exception:
        if raw_tiles_ready:
            return {
                "ready": True,
                "status": "ready_raw",
                "type": layer_type,
                "optimized_ready": False,
                "detail": "Raw raster tiles ready; waiting for optimized raster file",
                "updated_at": metadata.get("cog_status_updated_at") if isinstance(metadata, dict) else None,
                "tile_url": raster_display.tile_url(layer_id),
                "minzoom": raster_source_minzoom(metadata, row["bounds"]),
            }
        return {
            "ready": False,
            "status": "missing_cog_object",
            "type": layer_type,
            "detail": "Waiting for optimized raster file",
            "updated_at": metadata.get("cog_status_updated_at") if isinstance(metadata, dict) else None,
        }

    # No cog_key here: this route is public (shared project links poll it), and since identical uploads share an
    # optimised photo the key would name another uploader's object (audit R1-22).
    return {
        "ready": True,
        "status": "ready",
        "type": layer_type,
        "optimized_ready": True,
        "tile_url": raster_display.tile_url(layer_id),
        "minzoom": raster_source_minzoom(metadata, row["bounds"]),
    }


@layer_router.get(
    "/layer/{layer_id}.cog.tif",
    operation_id="view_layer_as_cog_tif",
)
async def get_layer_cog_tif(
    request: Request,
    layer: MapLayer = Depends(get_layer),
):
    # Check if layer is a raster type
    if layer.type != LAYER_TYPE_RASTER:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Layer is not a raster type. COG can only be generated from raster data.",
        )

    if layer.remote_url and layer.remote_url.endswith(".tif"):
        return RedirectResponse(url=layer.remote_url, status_code=302)

    async with get_async_db_connection() as conn:  # no user: get_layer has let them in
        bucket_name = get_bucket_name()

        # Check if metadata has cog_key
        cog_key = layer.metadata_dict.get("cog_key")

        # Set up MinIO/S3 client
        s3_client = await get_async_s3_client()

        if not cog_key:
            lock_key = f"lock:cog:{layer.layer_id}"
            lock = redis.lock(lock_key, timeout=600, blocking_timeout=30)
            loop = asyncio.get_running_loop()
            acquired = await loop.run_in_executor(None, lambda: lock.acquire(blocking=True))
            if not acquired:
                raise HTTPException(
                    status_code=423,
                    detail="COG generation in progress. Please refresh in a moment. This will take 2-3 minutes.",
                )
            try:
                row = await conn.fetchrow(
                    "SELECT metadata FROM map_layers WHERE layer_id = $1",
                    layer.layer_id,
                )
                if (
                    row
                    and isinstance(row["metadata"], dict)
                    and row["metadata"].get("cog_key")
                ):
                    cog_key = row["metadata"]["cog_key"]
                else:
                    with tempfile.TemporaryDirectory() as temp_dir:
                        # Download the raster file from S3
                        s3_key: str = str(layer.s3_key or "")
                        file_extension = os.path.splitext(s3_key)[1] if s3_key else ""
                        local_input_file = os.path.join(
                            temp_dir, f"layer_{layer.layer_id}{file_extension}"
                        )
                        s3 = await get_async_s3_client()
                        await s3_op(s3.download_file(bucket_name, s3_key, local_input_file),
                                    "download", f"layer {layer.layer_id}")

                        local_cog_file = os.path.join(
                            temp_dir, f"layer_{layer.layer_id}.cog.tif"
                        )

                        # Try Dask pipeline first, fall back to GDAL subprocess
                        _dask_ok, _RP = _get_dask()
                        if _dask_ok:
                            try:
                                loop = asyncio.get_running_loop()
                                await loop.run_in_executor(
                                    None,
                                    _RP.create_cog,
                                    local_input_file,
                                    local_cog_file,
                                )
                                logger.info(
                                    "COG generated via Dask pipeline for %s",
                                    layer.layer_id,
                                )
                            except Exception as dask_err:
                                logger.warning(
                                    "Dask COG generation failed for %s, falling back to gdalwarp: %s",
                                    layer.layer_id,
                                    dask_err,
                                )
                                await _generate_cog_subprocess(
                                    local_input_file,
                                    local_cog_file,
                                    temp_dir,
                                    layer,
                                )
                        else:
                            await _generate_cog_subprocess(
                                local_input_file,
                                local_cog_file,
                                temp_dir,
                                layer,
                            )

                        # Upload the COG file to S3
                        cog_key = f"cog/layer/{layer.layer_id}.cog.tif"
                        s3 = await get_async_s3_client()
                        await s3_op(s3.upload_file(local_cog_file, bucket_name, cog_key, Config=one_shot_config),
                                    "COG upload", f"layer {layer.layer_id}")

                        # Update the database, and the layer's version with it: tiles drawn from the raw upload (the
                        # tile engine draws it without its transparency band) are not read again
                        await layer_facts.change(conn, str(layer.layer_id), {"cog_key": cog_key})

                        # Invalidate cached tiles — the COG has changed
                        await tile_cache.invalidate_layer(layer.layer_id)
            finally:
                try:
                    lock.release()
                except Exception:
                    logger.debug("Failed to release COG generation lock", exc_info=True)

        # Ensure cog_key is available if it was just generated
        if not cog_key:
            _meta = layer.metadata_dict or {}
            cog_key = _meta.get("cog_key") if isinstance(_meta, dict) else None
            if not cog_key:
                # This case should ideally not be reached if generation logic is sound
                raise HTTPException(
                    status_code=500, detail="COG key missing after generation attempt."
                )

        # Get the file size first to handle range requests
        s3_head = await s3_op(s3_client.head_object(Bucket=bucket_name, Key=cog_key),
                             "head_object", f"COG {cog_key}")
        file_size = s3_head["ContentLength"]

        # Check for Range header to support byte serving
        range_header = request.headers.get("range", None) if request else None
        start_byte = 0
        end_byte = file_size - 1

        # Parse the Range header if present
        if range_header:
            range_match = re.search(r"bytes=(\d+)-(\d*)", range_header)
            if range_match:
                start_byte = int(range_match.group(1))
                end_group = range_match.group(2)
                if end_group:
                    end_byte = min(int(end_group), file_size - 1)
                else:
                    end_byte = file_size - 1

            # Calculate content length for the range
            content_length = end_byte - start_byte + 1

            # Get the specified range from S3
            s3_response = await s3_op(
                s3_client.get_object(Bucket=bucket_name, Key=cog_key, Range=f"bytes={start_byte}-{end_byte}"),
                "get_object (range)", f"COG {cog_key}",
            )

            # Set response status and headers for partial content
            status_code = 206  # Partial Content
            headers = {
                "Content-Range": f"bytes {start_byte}-{end_byte}/{file_size}",
                "Accept-Ranges": "bytes",
                "Content-Length": str(content_length),
                "Content-Type": "image/tiff",
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "GET, OPTIONS",
                "Access-Control-Allow-Headers": "Range, Content-Type",
            }
        else:
            # Get the entire file
            s3_response = await s3_op(s3_client.get_object(Bucket=bucket_name, Key=cog_key),
                                      "get_object", f"COG {cog_key}")
            status_code = 200
            headers = {
                "Content-Length": str(file_size),
                "Content-Type": "image/tiff",
                "Accept-Ranges": "bytes",
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "GET, OPTIONS",
                "Access-Control-Allow-Headers": "Range, Content-Type",
            }

        # Create an async generator to stream the file
        async def stream_s3_file():
            # Get the body of the S3 object (this is a stream)
            body = s3_response["Body"]

            # Stream the content in chunks
            chunk_size = 8192  # 8KB chunks
            while True:
                chunk = await body.read(chunk_size)
                if not chunk:
                    break
                yield chunk

            # Close the body
            body.close()

        # Return a streaming response with the appropriate status and headers
        return StreamingResponse(
            stream_s3_file(), status_code=status_code, headers=headers
        )


async def _generate_cog_subprocess(
    local_input_file: str,
    local_cog_file: str,
    temp_dir: str,
    layer: MapLayer,
) -> None:
    """Legacy COG generation via GDAL subprocess calls.

    This is the fallback path when the Dask pipeline is unavailable or fails.
    Kept as a standalone function so it can be tested independently.
    """

    async def _run_cmd(cmd: list[str], timeout_seconds: int = 30) -> str:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_bytes, stderr_bytes = await within(
                proc.communicate(), timeout=timeout_seconds
            )
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except Exception:
                logger.debug("Failed to kill timed-out process", exc_info=True)
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail=f"Command timed out after {timeout_seconds}s: {' '.join(cmd)}",
            )
        if (proc.returncode or 0) != 0:
            stderr_text = (stderr_bytes or b"").decode("utf-8", "ignore")
            raise subprocess.CalledProcessError(
                returncode=int(proc.returncode or 1),
                cmd=cmd,
                output=stdout_bytes,
                stderr=stderr_text,
            )
        return (stdout_bytes or b"").decode("utf-8", "ignore")

    # Get raster info
    gdalinfo_cmd = ["gdalinfo", "-json", local_input_file]
    try:
        gdalinfo_out = await _run_cmd(gdalinfo_cmd, timeout_seconds=30)
        gdalinfo_json = json.loads(gdalinfo_out)
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to process raster info for layer {layer.layer_id}.",
        )

    input_file_for_cog = local_input_file
    num_bands = len(gdalinfo_json.get("bands", []))
    needs_color_ramp_suffix = False

    if num_bands == 1:
        try:
            local_rgb_file = os.path.join(
                temp_dir, f"layer_{layer.layer_id}_rgb.tif"
            )
            rgb_cmd = [
                "gdal_translate", "-of", "GTiff",
                "-expand", "rgb",
                local_input_file, local_rgb_file,
            ]
            await _run_cmd(rgb_cmd)
            input_file_for_cog = local_rgb_file
        except subprocess.CalledProcessError:
            meta = layer.metadata_dict or {}
            if isinstance(meta, dict) and "raster_value_stats_b1" in meta:
                needs_color_ramp_suffix = True

    # Build gdalwarp command for COG creation
    warp_cmd_base = [
        "gdalwarp", "-t_srs", "EPSG:3857",
        "-r", "bilinear", "-of", "COG",
        "-co", "BLOCKSIZE=512",
        "-multi", "-wo", "NUM_THREADS=ALL_CPUS",
    ]
    if needs_color_ramp_suffix:
        warp_cmd_base.extend(["-ot", "Float32"])
        warp_compress = ["-co", "COMPRESS=LZW"]
    else:
        warp_compress = ["-co", "COMPRESS=JPEG", "-co", "QUALITY=85"]

    warp_cmd = (
        warp_cmd_base + warp_compress
        + ["-co", "OVERVIEWS=AUTO", input_file_for_cog, local_cog_file]
    )

    try:
        await _run_cmd(warp_cmd)
    except subprocess.CalledProcessError:
        raise HTTPException(status_code=500, detail="COG generation failed")


@layer_router.get(
    "/layer/{layer_id}.pmtiles",
    operation_id="view_layer_as_pmtiles",
)
async def get_layer_pmtiles(
    request: Request,
    layer: MapLayer = Depends(get_layer),
):
    # Check if layer is a vector or postgis type
    if layer.type not in (LAYER_TYPE_VECTOR, LAYER_TYPE_POSTGIS):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Layer is not a vector or PostGIS type. PMTiles can only be generated from vector data.",
        )

    if layer.remote_url and layer.remote_url.endswith(".pmtiles"):
        return RedirectResponse(url=layer.remote_url, status_code=302)

    # Set up S3 client and bucket
    bucket_name = get_bucket_name()

    # Check if metadata has pmtiles_key
    pmtiles_key = layer.metadata_dict.get("pmtiles_key")

    # Lazy PMTiles generation: if upload-time generation failed or was
    # skipped, generate now (with a distributed lock to prevent stampede).
    if not pmtiles_key:
        lock_key = f"lock:pmtiles:{layer.layer_id}"
        lock = redis.lock(lock_key, timeout=600, blocking_timeout=30)
        loop = asyncio.get_running_loop()
        acquired = await loop.run_in_executor(None, lambda: lock.acquire(blocking=True))
        if not acquired:
            raise HTTPException(
                status_code=status.HTTP_423_LOCKED,
                detail="Vector tiles are generating. Please refresh in a moment.",
            )
        try:
            # Re-check after acquiring lock (another request may have finished)
            async with get_async_db_connection() as conn:  # no user: get_layer has let them in
                row = await conn.fetchrow(
                    "SELECT metadata FROM map_layers WHERE layer_id = $1",
                    layer.layer_id,
                )
                if (
                    row
                    and isinstance(row["metadata"], dict)
                    and row["metadata"].get("pmtiles_key")
                ):
                    pmtiles_key = row["metadata"]["pmtiles_key"]

            if not pmtiles_key:
                feature_count = layer.feature_count or 1

                if layer.type == LAYER_TYPE_POSTGIS:
                    # PostGIS layer: generate PMTiles from the query
                    from src.upload.pmtiles import postgis_layer_pmtiles_key

                    pmtiles_key = await postgis_layer_pmtiles_key(layer.layer_id)
                else:
                    # Vector layer: download S3 source file and generate
                    from src.upload.pmtiles import generate_pmtiles_from_ogr_source

                    with tempfile.TemporaryDirectory() as temp_dir:
                        local_file = os.path.join(temp_dir, "source")
                        s3_dl = await get_async_s3_client()
                        await s3_op(s3_dl.download_file(bucket_name, layer.s3_key, local_file),
                                    "download", f"PMTiles source {layer.layer_id}")

                        pmtiles_key = await generate_pmtiles_from_ogr_source(
                            layer.layer_id,
                            local_file,
                            feature_count,
                            str(layer.owner_uuid),
                        )

                logger.info(
                    "Lazy PMTiles generated for layer %s -> %s",
                    layer.layer_id,
                    pmtiles_key,
                )
        except HTTPException:
            raise
        except Exception as e:
            logger.warning(
                "Lazy PMTiles generation failed for %s: %s", layer.layer_id, e
            )
            raise HTTPException(
                status_code=status.HTTP_423_LOCKED,
                detail="Vector tile generation failed. Please try again.",
            )
        finally:
            try:
                lock.release()
            except Exception:
                logger.debug("Failed to release PMTiles generation lock", exc_info=True)

    if not pmtiles_key:
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail="Vector tiles are still generating. Please refresh in a moment.",
        )

    # Get the file size first to handle range requests using async S3
    s3 = await get_async_s3_client()
    s3_head = await s3_op(s3.head_object(Bucket=bucket_name, Key=pmtiles_key),
                         "head_object", f"PMTiles {pmtiles_key}")
    file_size = s3_head["ContentLength"]

    # Check for Range header to support byte serving
    range_header = request.headers.get("range", None) if request else None
    start_byte = 0
    end_byte = file_size - 1

    # Parse the Range header if present
    if range_header:
        range_match = re.search(r"bytes=(\d+)-(\d*)", range_header)
        if range_match:
            start_byte = int(range_match.group(1))
            end_group = range_match.group(2)
            if end_group:
                end_byte = min(int(end_group), file_size - 1)
            else:
                end_byte = file_size - 1

        # Calculate content length for the range
        content_length = end_byte - start_byte + 1

    # Create streaming function that handles S3 connection properly
    async def stream_s3_file():
        s3 = await get_async_s3_client()
        if range_header:
            # Get range from S3
            s3_response = await s3_op(
                s3.get_object(Bucket=bucket_name, Key=pmtiles_key, Range=f"bytes={start_byte}-{end_byte}"),
                "get_object (range)", f"PMTiles {pmtiles_key}",
            )
        else:
            # Get entire file from S3
            s3_response = await s3_op(s3.get_object(Bucket=bucket_name, Key=pmtiles_key),
                                      "get_object", f"PMTiles {pmtiles_key}")

        # Read all content and yield in chunks
        body = s3_response["Body"]
        chunk_size = 8192
        while True:
            chunk = await body.read(chunk_size)
            if not chunk:
                break
            yield chunk

    # Set headers based on range request
    if range_header:
        status_code = 206  # Partial Content
        headers = {
            "Content-Range": f"bytes {start_byte}-{end_byte}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(content_length),
            "Content-Type": "application/octet-stream",
        }
    else:
        status_code = 200
        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(file_size),
            "Content-Type": "application/octet-stream",
        }

    # Return a streaming response with the appropriate status and headers
    return StreamingResponse(stream_s3_file(), status_code=status_code, headers=headers)


@layer_router.get(
    "/layer/{layer_id}.laz",
    operation_id="view_layer_as_laz",
)
async def get_layer_laz(
    request: Request,
    layer: MapLayer = Depends(get_layer),
):
    if layer.type != LAYER_TYPE_POINT_CLOUD:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Layer is not a point cloud type",
        )

    # Set up S3 client and bucket
    bucket_name = get_bucket_name()

    # Check if layer has s3_key
    s3_key = layer.s3_key

    # If S3 key doesn't exist, return error
    if not s3_key:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="LAZ file for this layer has not been generated yet",
        )

    # Get the file size first to handle range requests using async S3
    s3 = await get_async_s3_client()
    s3_head = await s3_op(s3.head_object(Bucket=bucket_name, Key=s3_key),
                         "head_object", f"LAZ {s3_key}")
    file_size = s3_head["ContentLength"]

    # Check for Range header to support byte serving
    range_header = request.headers.get("range", None) if request else None
    start_byte = 0
    end_byte = file_size - 1

    # Parse the Range header if present
    if range_header:
        range_match = re.search(r"bytes=(\d+)-(\d*)", range_header)
        if range_match:
            start_byte = int(range_match.group(1))
            end_group = range_match.group(2)
            if end_group:
                end_byte = min(int(end_group), file_size - 1)
            else:
                end_byte = file_size - 1

        # Calculate content length for the range
        content_length = end_byte - start_byte + 1

    # Create streaming function that handles S3 connection properly
    async def stream_s3_file():
        s3 = await get_async_s3_client()
        if range_header:
            # Get range from S3
            s3_response = await s3_op(
                s3.get_object(Bucket=bucket_name, Key=s3_key, Range=f"bytes={start_byte}-{end_byte}"),
                "get_object (range)", f"LAZ {s3_key}",
            )
        else:
            # Get entire file from S3
            s3_response = await s3_op(s3.get_object(Bucket=bucket_name, Key=s3_key),
                                      "get_object", f"LAZ {s3_key}")

        # Read all content and yield in chunks
        body = s3_response["Body"]
        chunk_size = 8192
        while True:
            chunk = await body.read(chunk_size)
            if not chunk:
                break
            yield chunk

    # Set headers based on range request
    if range_header:
        status_code = 206  # Partial Content
        headers = {
            "Content-Range": f"bytes {start_byte}-{end_byte}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(content_length),
            "Content-Type": "application/octet-stream",
        }
    else:
        status_code = 200
        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(file_size),
            "Content-Type": "application/octet-stream",
        }

    # Return a streaming response with the appropriate status and headers
    return StreamingResponse(stream_s3_file(), status_code=status_code, headers=headers)


@layer_router.get(
    "/layer/{layer_id}/photos/{sha256}",
    operation_id="view_inspection_photo",
)
async def get_inspection_photo(
    sha256: str,
    layer: MapLayer = Depends(get_layer),
):
    """One original photo of a photo-inspection layer, named by its SHA-256. Needs view rights on the layer's
    project (the same check as the layer's tiles) and serves only keys under this layer's own inspection prefix."""
    if not photo_inspections.enabled():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Photo inspections are switched off")
    if not photo_inspections.is_sha256(sha256):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="A photo is named by its SHA-256: 64 lower-case hexadecimal characters")
    prefix = photo_inspections.stored_prefix(layer.metadata_dict, layer.layer_id)
    if prefix is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This layer is not a photo inspection")

    bucket_name = get_bucket_name()
    s3 = await get_async_s3_client()
    key = await s3_op(photo_inspections.stored_photo_key(s3, bucket_name, prefix, sha256),
                      "list_objects_v2", f"inspection photo {layer.layer_id}")
    if key is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such photo in this inspection")

    s3_response = await s3_op(s3.get_object(Bucket=bucket_name, Key=key), "get_object", f"inspection photo {key}")

    body = s3_response["Body"]

    async def stream_photo():
        async with body:  # releases the storage connection if the viewer goes away
            while chunk := await body.read(256 * 1024):
                yield chunk

    headers = {
        "Content-Length": str(s3_response["ContentLength"]),
        # Named by its content, so a photo never changes; private because it needs the viewer's rights.
        "Cache-Control": "private, max-age=86400, immutable",
        "X-Content-Type-Options": "nosniff",
    }
    return StreamingResponse(stream_photo(), media_type=photo_inspections.content_type(key), headers=headers)


@layer_router.get(
    "/layer/{layer_id}/{z}/{x}/{y}.png",
    operation_id="get_raster_xyz_tile",
)
async def get_raster_xyz_tile(
    z: int,
    x: int,
    y: int,
    request: Request,
    layer: MapLayer = Depends(get_layer),
):
    return await _raster_xyz_tile(layer, z, x, y, request, raster_display.PNG_TILE)


@layer_router.get(
    "/layer/{layer_id}/{z}/{x}/{y}.webp",
    operation_id="get_raster_xyz_tile_webp",
)
async def get_raster_xyz_tile_webp(
    z: int,
    x: int,
    y: int,
    request: Request,
    layer: MapLayer = Depends(get_layer),
):
    """The tile the map loads (`raster_display.tile_url`): the .png tile's picture as WebP, 5 to 11 times smaller."""
    return await _raster_xyz_tile(layer, z, x, y, request, raster_display.WEBP_TILE)


async def _raster_xyz_tile(
    layer: MapLayer,
    z: int,
    x: int,
    y: int,
    request: Request,
    fmt: raster_display.TileFormat,
) -> Response:
    """Tile z/x/y of a stored raster layer in `fmt`: from the Redis tile cache, or drawn by the tile engine
    (rio-tiler when the engine has no tile) and kept in the cache, except where a reply says it is not."""
    if layer.type != LAYER_TYPE_RASTER:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Layer is not a raster type",
        )

    if z < 0 or z > DEEPEST_ZOOM or x < 0 or y < 0 or x >= (1 << z) or y >= (1 << z):
        raise HTTPException(status_code=400, detail="Invalid tile coordinates")

    # The version of the layer this request reads: in the names its tiles are kept under, and in the ETag that
    # enables browser 304 responses. Every layer has one (last_edited is NOT NULL). cast: the model types
    # last_edited as its column, which the type checker refuses.
    version = layer_version(cast(datetime, layer.last_edited))
    _etag = f'"{layer.layer_id}-{version}"'
    # Only the viewer's browser may keep a tile, since a layer's tiles need sign-in: 5 minutes (CacheControlMiddleware,
    # src/wsgi.py), or a week when the address names the version it is drawn from, as the map's addresses do: a change
    # gives the layer other addresses. Asking whether a tile is still the same costs as long a trip as the tile.
    _tile_headers = {
        "Access-Control-Allow-Origin": "*",
        "ETag": _etag,
    }
    if request.query_params.get("v") == version:
        _tile_headers["Cache-Control"] = f"private, max-age={_VERSIONED_TILE_KEPT_S}, immutable"
    if_none_match = request.headers.get("if-none-match")
    if if_none_match and if_none_match == _etag:
        return Response(status_code=304, headers=_tile_headers)

    # --- Server-side cache: Redis -----------------------------------------
    cached = await tile_cache.get(layer.layer_id, z, x, y, fmt=fmt.cache_fmt, version=version)
    if cached is not None:
        return Response(
            content=cached,
            media_type=fmt.media_type,
            headers=_tile_headers,
        )

    metadata = layer.metadata_dict or {}

    async def send(png: bytes, headers: dict[str, str], *, keep: bool) -> Response:
        """Serve the drawn tile `png` in `fmt`; with `keep`, keep it in the tile cache first. Without, it stands in for
        a tile that cannot be drawn now, and the browser may not keep it either. A drawn tile that cannot be made into
        `fmt` is served as drawn and not kept, so the next view draws it again."""
        # No ETag: the route answers the layer's ETag with 304 for any of its tiles, so a browser would keep a stand-in
        # until the layer changes.
        stand_in = {key: value for key, value in headers.items() if key != "ETag"} | {"Cache-Control": "no-cache"}
        try:
            tile = await fmt.from_drawn(png, metadata)
        except Exception:
            logger.warning(
                "Raster tile for layer=%s z=%d x=%d y=%d could not be made %s; served as drawn",
                layer.layer_id, z, x, y, fmt.suffix, exc_info=True,
            )
            return Response(content=png, media_type=raster_display.PNG_TILE.media_type, headers=stand_in)
        if keep:
            await tile_cache.put(layer.layer_id, z, x, y, tile, fmt=fmt.cache_fmt, version=version)
        return Response(content=tile, media_type=fmt.media_type, headers=headers if keep else stand_in)

    # A photo's tile already kept as drawn for this version (the PNG route still serves tiles as drawn) is made into
    # `fmt`, not drawn again. A colour layer's is drawn again: until 2026-12-19 the tiles drawn ahead at its centre
    # were kept grey.
    if fmt.cache_fmt != raster_display.PNG_TILE.cache_fmt and not raster_display.colour_ramped(metadata):
        # str(): the model types layer_id as its column, which the type checker refuses here.
        drawn = await tile_cache.get(str(layer.layer_id), z, x, y, fmt=raster_display.PNG_TILE.cache_fmt,
                                     version=version)
        if drawn is not None:
            return await send(drawn, _tile_headers, keep=True)

    # --- Cache miss: render from optimized COG or raw uploaded raster -----
    cog_key = metadata.get("cog_key")
    source_key = cast("str | None", cog_key or layer.s3_key)  # the model types s3_key as its column
    source_kind = "optimized_cog" if cog_key else "raw_upload"

    if not source_key:
        return await send(
            _get_empty_tile(),
            {**_tile_headers, "X-Raster-Status": "missing_source"},
            keep=False,
        )

    raster_minzoom = raster_source_minzoom(metadata, layer.bounds)
    if z < raster_minzoom:
        return await send(
            _get_empty_tile(), {**_tile_headers, "X-Raster-MinZoom": str(raster_minzoom)}, keep=True
        )

    lock_key, render_lock = await _get_raster_tile_inflight_lock(layer.layer_id, z, x, y)
    try:
        async with render_lock:
            cached = await tile_cache.get(layer.layer_id, z, x, y, fmt=fmt.cache_fmt, version=version)
            if cached is not None:
                return Response(
                    content=cached,
                    media_type=fmt.media_type,
                    headers=_tile_headers,
                )

            engine_tile = None
            engine_asset_url = _get_raster_engine_asset_url(source_key)
            if not engine_asset_url and _get_raster_engine_url():
                engine_asset_url = await _get_presigned_url(source_key)

            if engine_asset_url:
                engine_tile = await _try_raster_engine_tile(
                    layer_id=layer.layer_id,
                    asset_url=engine_asset_url,
                    optimized=bool(cog_key),
                    metadata=metadata,
                    z=z,
                    x=x,
                    y=y,
                )
            if engine_tile is not None:
                return await send(engine_tile, {**_tile_headers, "X-Raster-Source": source_kind}, keep=True)

            if not cog_key:
                return await send(
                    _get_empty_tile(),
                    {
                        **_tile_headers,
                        "X-COG-Status": "pending",
                        "X-Raster-Status": "raw_engine_unavailable",
                    },
                    keep=False,
                )

            # Reuse presigned URL across concurrent tile requests for the Python fallback.
            asset_url = await _get_presigned_url(cog_key)

            _ensure_rio_tiler()

            def _render_tile() -> bytes:
                with _Reader(asset_url) as src:
                    img = src.tile(x, y, z, indexes=raster_display.display_indexes(metadata))
                    return raster_display.render_png(img, metadata)

            try:
                async with RASTER_TILE_SEMAPHORE:
                    loop = asyncio.get_running_loop()
                    content = await loop.run_in_executor(None, _render_tile)

                # Store in Redis for subsequent requests.
                return await send(content, _tile_headers, keep=True)
            except _TileOutsideBounds:
                # Expected: tile coords outside raster extent — transparent tile, cached
                return await send(_get_empty_tile(), _tile_headers, keep=True)
            except Exception as e:
                error_class = type(e).__name__
                logger.error(
                    "Raster tile render failed for layer=%s z=%d x=%d y=%d: %s: %s",
                    layer.layer_id, z, x, y, error_class, str(e),
                    exc_info=True
                )
                return await send(_get_empty_tile(), _tile_headers, keep=False)
    finally:
        await _release_raster_tile_inflight_lock(lock_key, render_lock)


@layer_router.get(
    "/layer/{layer_id}/{z}/{x}/{y}.mvt",
    operation_id="get_layer_mvt_tile",
)
async def get_layer_mvt_tile(
    z: int,
    x: int,
    y: int,
    request: Request,
    layer: MapLayer = Depends(get_layer),
):
    # Validate tile coordinates
    if z < 0 or z > 18 or x < 0 or y < 0 or x >= (1 << z) or y >= (1 << z):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid tile coordinates"
        )

    # The version of the layer this request reads: in the names its tiles are kept under, and in the ETag that
    # enables browser 304 responses. Every layer has one (last_edited is NOT NULL).
    version = layer_version(cast(datetime, layer.last_edited))
    _mvt_etag = f'"{layer.layer_id}-mvt-{version}"'
    if_none_match = request.headers.get("if-none-match")
    if if_none_match and if_none_match == _mvt_etag:
        return Response(status_code=304)

    # --- Server-side cache: Redis (MVT) ------------------------------------
    _mvt_headers_base = {  # Cache-Control: CacheControlMiddleware (src/wsgi.py)
        "Access-Control-Allow-Origin": "*",
        "Vary": "Accept-Encoding",
    }
    _mvt_headers_base["ETag"] = _mvt_etag

    cached_mvt = await tile_cache.get(layer.layer_id, z, x, y, fmt=MVT_FMT, version=version)
    if cached_mvt is not None:
        accept_encoding = request.headers.get("accept-encoding", "").lower()
        if "gzip" in accept_encoding and len(cached_mvt) > 0:
            compressed = gzip.compress(cached_mvt, compresslevel=6)
            return Response(
                content=compressed,
                media_type="application/vnd.mapbox-vector-tile",
                headers={**_mvt_headers_base, "Content-Encoding": "gzip"},
            )
        return Response(
            content=cached_mvt,
            media_type="application/vnd.mapbox-vector-tile",
            headers=_mvt_headers_base,
        )

    async with async_conn("mvt") as conn:  # no user: get_layer has let them in
        # Get PostGIS connection details (authorization handled by get_layer)
        connection_details = await conn.fetchrow(
            """
            SELECT connection_uri
            FROM project_postgres_connections
            WHERE id = $1 AND soft_deleted_at IS NULL
            """,
            layer.postgis_connection_id,
        )

        if not connection_details:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="PostGIS connection not found",
            )

    # ST_TileEnvelope requires PostGIS 3.0.0 which was 2019... so
    try:
        # some geometries just aren't valid, so make them valid.
        async with get_pooled_connection(
            connection_details["connection_uri"]
        ) as postgis_conn:
            # race between the tile fetch and client disconnect detection
            # note that proxies sometimes swallow these disconnection events
            async def watch_disconnect():
                while True:
                    message = await request.receive()
                    if message["type"] == "http.disconnect":
                        return "disconnect"

            fetchval_task = asyncio.create_task(
                fetch_mvt_tile(layer, postgis_conn, z, x, y)
            )
            disconnect_task = asyncio.create_task(watch_disconnect())

            done, pending = await asyncio.wait(
                [fetchval_task, disconnect_task], return_when=asyncio.FIRST_COMPLETED
            )

            # cancel the old query if it's still running
            for task in pending:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

            completed_task = done.pop()
            if completed_task == disconnect_task:
                return Response(
                    content=b"", media_type="application/vnd.mapbox-vector-tile"
                )
            else:
                mvt_data = completed_task.result()

        # Keep the tile, raw (not compressed), for later views; an empty one only for a short while, as
        # fetch_mvt_tile kept it until it stopped keeping tiles of its own (2026-12-19).
        if mvt_data is None:
            mvt_data = b""
        else:
            await tile_cache.put(layer.layer_id, z, x, y, mvt_data, fmt=MVT_FMT, version=version,
                                 ttl=None if mvt_data else EMPTY_MVT_TTL)

        # Check if client accepts gzip encoding and if there's data to compress
        accept_encoding = request.headers.get("accept-encoding", "").lower()
        should_compress = "gzip" in accept_encoding and len(mvt_data) > 0

        if should_compress:
            compressed_data = gzip.compress(mvt_data, compresslevel=6)
            return Response(
                content=compressed_data,
                media_type="application/vnd.mapbox-vector-tile",
                headers={**_mvt_headers_base, "Content-Encoding": "gzip"},
            )
        else:
            return Response(
                content=mvt_data,
                media_type="application/vnd.mapbox-vector-tile",
                headers=_mvt_headers_base,
            )

    except asyncpg.exceptions.InternalServerError as e:
        # Re-raise any other internal server errors that aren't handled by the fallback
        raise e


@layer_router.get(
    "/layer/{layer_id}.geojson",
    operation_id="view_layer_as_geojson",
)
async def get_layer_geojson(
    layer: MapLayer = Depends(get_layer),
):
    # ─── PostGIS layers: execute query and return GeoJSON directly ────────
    if layer.type == LAYER_TYPE_POSTGIS and layer.postgis_connection_id and layer.postgis_query:
        async with async_conn("geojson") as conn:  # no user: get_layer has let them in
            connection_details = await conn.fetchrow(
                """
                SELECT connection_uri
                FROM project_postgres_connections
                WHERE id = $1 AND soft_deleted_at IS NULL
                """,
                layer.postgis_connection_id,
            )
            if not connection_details:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="PostGIS connection not found",
                )

        async with get_pooled_connection(
            connection_details["connection_uri"]
        ) as postgis_conn:
            rows = await postgis_conn.fetch(
                f"""
                SELECT jsonb_build_object(
                    'type', 'FeatureCollection',
                    'features', COALESCE(jsonb_agg(
                        jsonb_build_object(
                            'type', 'Feature',
                            'geometry', ST_AsGeoJSON(ST_Transform(sub.geom, 4326))::jsonb,
                            'properties', to_jsonb(sub) - 'geom'
                        )
                    ), '[]'::jsonb)
                ) AS fc
                FROM ({layer.postgis_query}) AS sub
                """
            )
            geojson_content = rows[0]["fc"] if rows else '{"type":"FeatureCollection","features":[]}'

        # Return as string if it's a dict (jsonb comes back as dict)
        import json as _json
        content = _json.dumps(geojson_content) if isinstance(geojson_content, dict) else str(geojson_content)
        return Response(
            content=content,
            media_type="application/geo+json",
            headers={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "private, max-age=300",  # needs the viewer's sign-in: no shared cache
            },
        )

    # Check if layer is a vector type
    if layer.type != LAYER_TYPE_VECTOR:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Layer is not a vector type. GeoJSON format is only available for vector and PostGIS data.",
        )

    # Get unified OGR source (works for S3 and remote URLs)
    async with await layer.get_ogr_source() as ogr_source:
        with tempfile.TemporaryDirectory() as temp_dir:
            # Convert to GeoJSON using ogr2ogr with unified source
            local_geojson_file = os.path.join(
                temp_dir, f"layer_{layer.layer_id}.geojson"
            )
            ogr_cmd = [
                "ogr2ogr",
                "-f",
                "GeoJSON",
                "-t_srs",
                "EPSG:4326",  # Ensure coordinates are in WGS84
                "-lco",
                "COORDINATE_PRECISION=6",  # ~1m precision at equator
                "-skipfailures",  # Skip features with NULL geometries or other issues
                local_geojson_file,
                ogr_source,
            ]

            process = await asyncio.create_subprocess_exec(*ogr_cmd)
            await process.wait()
            if process.returncode != 0:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Failed to convert layer to GeoJSON format",
                )

            # Read the GeoJSON file and return it
            with open(local_geojson_file, "r") as f:
                geojson_content = f.read()

        # Return the GeoJSON with appropriate headers and cache control
        return Response(
            content=geojson_content,
            media_type="application/geo+json",
            headers={
                "Content-Disposition": f'attachment; filename="{layer.name}.geojson"',
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "private, max-age=86400",  # 24 hours, the viewer's browser only (needs sign-in)
            },
        )


# Re-export from service layer so existing callers continue to work.
# New code should import from src.services.layer_service directly.
from src.services.layer_service import describe_layer_internal  # noqa: F811


@layer_router.get(
    "/layer/{layer_id}/describe",
    operation_id="describe_layer",
)
async def describe_layer(
    layer_id: str,
    request: Request,
    session: UserContext = Depends(verify_session_required),
    layer_describer: LayerDescriber = Depends(get_layer_describer),
):
    markdown_response = await describe_layer_internal(
        layer_id, layer_describer, session.get_user_id()
    )

    return Response(
        content=markdown_response,
        media_type="text/plain",
    )


class SetStyleRequest(BaseModel):
    maplibre_json_layers: list = Field(
        description="Array of MapLibre layer objects like fill, line, symbol [(style spec v8)](https://maplibre.org/maplibre-style-spec/)"
    )
    map_id: str = Field(description="Map ID where this new style will be applied")


class SetStyleResponse(BaseModel):
    style_id: str = Field(description="ID of the created style")
    layer_id: str = Field(description="ID of the layer the style was applied to")


@layer_router.post(
    "/layers/{layer_id}/style",
    operation_id="set_layer_style",
    summary="Set layer style",
    response_model=SetStyleResponse,
)
async def set_layer_style(
    request: SetStyleRequest,
    layer: MapLayer = Depends(edit_layer),
    session: UserContext = Depends(verify_session_required),
) -> SetStyleResponse:
    """Sets a layer's active style in the map to a MapLibre JSON layer list.

    This operation will fail if the style is invalid according to the
    [style spec](https://maplibre.org/maplibre-style-spec/layers/) and the source
    definition.

    Returns the created style_id and confirmation that it has been applied.
    """
    await edit_map(request.map_id, session)  # the map comes in the message: whose it is was not asked until 2027-01-01
    return await style_on_map(layer, request.map_id, request.maplibre_json_layers, session.get_user_id())


async def style_on_map(layer: MapLayer, map_id: str, layers: Any, user_id: str) -> SetStyleResponse:
    """A layer's new look on one map, once it is checked. Whoever calls it has asked whether this person may."""
    layer_id = layer.layer_id
    if not isinstance(layers, list):
        raise HTTPException(
            status_code=400,
            detail="Expected maplibre_json_layers to be an array of layer objects",
        )

    for layer_obj in layers:
        if not isinstance(layer_obj, dict):
            raise HTTPException(
                status_code=400,
                detail="Expected layer object to be a dict",
            )

        # will be removed later if not needed
        layer_obj["source-layer"] = MVT_LAYER_NAME
        # don't cross-get sources
        if layer_obj.get("source") != layer_id:
            raise HTTPException(
                status_code=400,
                detail=f"Layer source must be '{layer_id}'",
            )

    from src.symbology.verify import (
        StyleValidationError,
        verify_style_json_str,
    )

    try:
        await verify_style_json_str(
            json.dumps(layers),
            get_base_map_provider(),
            layer,
        )
    except StyleValidationError as e:
        raise HTTPException(
            status_code=400, detail=f"Style validation failed: {str(e)}"
        )

    style_id = generate_id(prefix="S")

    async with get_async_db_connection() as conn:  # no user: an editor styles the owner's map; edit_map has let them in
        await conn.execute(
            """
            INSERT INTO layer_styles
            (style_id, layer_id, style_json, created_by)
            VALUES ($1, $2, $3, $4)
            """,
            style_id,
            layer_id,
            json.dumps(layers),
            user_id,
        )

        await conn.execute(
            """
            INSERT INTO map_layer_styles (map_id, layer_id, style_id)
            VALUES ($1, $2, $3)
            ON CONFLICT (map_id, layer_id)
            DO UPDATE SET style_id = $3
            """,
            map_id,
            layer_id,
            style_id,
        )

    return SetStyleResponse(
        style_id=style_id,
        layer_id=layer_id,
    )


class LayerUpdateRequest(BaseModel):
    name: str = Field(description="New name for the layer")


class LayerUpdateResponse(BaseModel):
    layer_id: str = Field(description="ID of the updated layer")
    name: str = Field(description="New name of the layer")


@layer_router.patch(
    "/layer/{layer_id}",
    operation_id="update_layer",
    summary="Update layer",
    response_model=LayerUpdateResponse,
)
async def update_layer(
    update_data: LayerUpdateRequest,
    layer: MapLayer = Depends(edit_layer),
    user_id: str = Depends(session_user_id),
) -> LayerUpdateResponse:
    """Updates properties of an existing layer. Currently supports updating
    the layer's display name.

    ```py
    result = httpx.patch(
        "https://app.mundi.ai/api/layer/L4b2c3d4e5f6",
        json={"name": "New name in layer list"},
        headers={"Authorization": f"Bearer {os.environ['MUNDI_API_KEY']}"}
    ).json()

    assert result == {
        "layer_id": "L4b2c3d4e5f6",
        "name": "New name in layer list",
        "message": "Layer updated successfully"
    }
    ```"""
    if user_id != str(layer.owner_uuid):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the layer owner can update this layer",
        )

    async with get_async_db_connection(user_id=user_id) as conn:
        await conn.execute(
            """
            UPDATE map_layers SET name = $1, last_edited = CURRENT_TIMESTAMP
            WHERE layer_id = $2
            """,
            update_data.name,
            layer.layer_id,
        )

    return LayerUpdateResponse(
        layer_id=layer.layer_id,
        name=update_data.name,
    )


@layer_router.get(
    "/layer/{layer_id}/bounds",
    operation_id="get_layer_bounds",
    summary="Get or compute layer bounds",
)
async def get_layer_bounds(
    layer: MapLayer = Depends(get_layer),
):
    """Return [xmin, ymin, xmax, ymax] bounds for a layer.

    If bounds are already stored in the DB, return them immediately.
    Otherwise, compute them from the source data, persist them, and return.
    """
    # Fast path: bounds already exist
    if layer.bounds and len(layer.bounds) == 4:
        return {"bounds": list(layer.bounds)}

    bounds = None

    if layer.type == LAYER_TYPE_VECTOR and layer.s3_key:
        bounds = await _compute_vector_bounds(layer)
    elif layer.type == LAYER_TYPE_POSTGIS and layer.postgis_query:
        bounds = await _compute_postgis_bounds(layer)
    elif layer.type == LAYER_TYPE_RASTER and layer.s3_key:
        bounds = await _compute_raster_bounds(layer)

    if bounds and len(bounds) == 4:
        # Persist so future lookups are instant
        async with get_async_db_connection() as conn:  # no user: get_layer has let them in
            await conn.execute(
                "UPDATE map_layers SET bounds = $1 WHERE layer_id = $2",
                bounds,
                layer.layer_id,
            )
        return {"bounds": bounds}

    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Could not compute bounds for this layer",
    )


async def _compute_vector_bounds(layer: MapLayer) -> list | None:
    """Compute bounds from a vector file stored in S3."""
    try:
        from src.geoprocessing.vector_io import compute_vector_bounds

        s3_client = await get_async_s3_client()
        bucket = get_bucket_name()
        with tempfile.NamedTemporaryFile(suffix=os.path.splitext(layer.s3_key)[1]) as tmp:
            await s3_op(
                s3_client.download_file(bucket, layer.s3_key, tmp.name),
                "download", f"bounds for {layer.layer_id}",
            )
            return await asyncio.to_thread(compute_vector_bounds, tmp.name)
    except Exception as e:
        logger.warning("Failed to compute vector bounds for %s: %s", layer.layer_id, e)
        return None


async def _compute_postgis_bounds(layer: MapLayer) -> list | None:
    """Compute bounds from a PostGIS query using ST_Extent."""
    try:
        from src.dependencies.postgres_connection import PostgresConnectionManager

        mgr = PostgresConnectionManager()
        pg = await mgr.connect_to_postgres(layer.postgis_connection_id)
        try:
            q = layer.postgis_query
            row = await pg.fetchrow(
                f"""
                WITH ext AS (
                    SELECT ST_Extent(geom) AS e,
                           COALESCE(NULLIF((SELECT ST_SRID(geom) FROM ({q}) s2 WHERE geom IS NOT NULL LIMIT 1), 0), 4326) AS srid
                    FROM ({q}) s WHERE geom IS NOT NULL
                )
                SELECT
                    CASE WHEN srid = 4326 THEN ST_XMin(e) ELSE ST_XMin(ST_Transform(ST_SetSRID(e, srid), 4326)) END AS xmin,
                    CASE WHEN srid = 4326 THEN ST_YMin(e) ELSE ST_YMin(ST_Transform(ST_SetSRID(e, srid), 4326)) END AS ymin,
                    CASE WHEN srid = 4326 THEN ST_XMax(e) ELSE ST_XMax(ST_Transform(ST_SetSRID(e, srid), 4326)) END AS xmax,
                    CASE WHEN srid = 4326 THEN ST_YMax(e) ELSE ST_YMax(ST_Transform(ST_SetSRID(e, srid), 4326)) END AS ymax
                FROM ext WHERE e IS NOT NULL
                """
            )
            if row and all(row[k] is not None for k in ("xmin", "ymin", "xmax", "ymax")):
                return [float(row["xmin"]), float(row["ymin"]), float(row["xmax"]), float(row["ymax"])]
        finally:
            await pg.close()
    except Exception as e:
        logger.warning("Failed to compute PostGIS bounds for %s: %s", layer.layer_id, e)
    return None


async def _compute_raster_bounds(layer: MapLayer) -> list | None:
    """Compute bounds from a raster COG in S3."""
    try:
        import rasterio
        from pyproj import Transformer

        s3_client = await get_async_s3_client()
        bucket = get_bucket_name()
        url = await s3_client.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": layer.s3_key},
            ExpiresIn=300,
        )
        loop = asyncio.get_event_loop()

        def _read():
            with rasterio.open(url) as src:
                b = src.bounds
                if src.crs and src.crs.to_epsg() != 4326:
                    t = Transformer.from_crs(src.crs, "EPSG:4326", always_xy=True)
                    x1, y1 = t.transform(b.left, b.bottom)
                    x2, y2 = t.transform(b.right, b.top)
                    return [x1, y1, x2, y2]
                return [b.left, b.bottom, b.right, b.top]

        return await loop.run_in_executor(None, _read)
    except Exception as e:
        logger.warning("Failed to compute raster bounds for %s: %s", layer.layer_id, e)
        return None

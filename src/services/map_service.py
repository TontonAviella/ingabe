import io
import os
import math
import json
import copy
import hashlib
import tempfile
import asyncio
import contextlib
import signal
import subprocess
import ipaddress
import socket
import shutil
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
from typing import NamedTuple, Optional

from botocore.exceptions import ClientError
from fastapi import HTTPException, status
from fastapi.responses import Response
from PIL import Image

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from src.services.h3_risk_classes import legend, maplibre_color_expression
from src.structures import get_async_db_connection, async_conn
from src.utils import (
    get_async_s3_client,
    get_bucket_name,
    get_s3_public_endpoint_url,
    generate_id,
    s3_op,
)
from src.upload.keys import upload_key
from src.upload.models import InternalLayerUploadResponse
from src.dependencies.base_map import BaseMapProvider
from src.postgis_tiles import MVT_LAYER_NAME
from src.tile_cache import layer_version
from src.database.models import LAYER_TYPE_RASTER, LAYER_TYPE_VECTOR, LAYER_TYPE_POINT_CLOUD, LAYER_TYPE_POSTGIS
from src.services.raster_zoom import raster_source_maxzoom, raster_source_minzoom
from src.services import background_jobs, photo_inspections, raster_display
from src.services.remote_cog_layer import build_remote_cog_maplibre_layer
from src.upload.pmtiles import postgis_layer_pmtiles_key

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)

LEGACY_MVT_SOURCE_LAYER_NAMES = ("reprojected",)
VISIBLE_H3_RISK_COLOR = maplibre_color_expression()
VISIBLE_H3_RISK_OPACITY = [
    "interpolate",
    ["linear"],
    ["coalesce", ["get", "risk_score"], 0],
    0,
    0.18,
    40,
    0.38,
    60,
    0.58,
    80,
    0.76,
    100,
    0.84,
]
VISIBLE_H3_OUTLINE_COLOR = [
    "case",
    [">=", ["coalesce", ["get", "risk_score"], 0], 60],
    "#ffffff",
    "#111827",
]
VISIBLE_H3_OUTLINE_WIDTH = [
    "interpolate",
    ["linear"],
    ["coalesce", ["get", "risk_score"], 0],
    0,
    0.75,
    60,
    1.4,
    90,
    2.2,
]


def _normalize_h3_resolution_filter(filter_expr: object) -> object:
    if (
        isinstance(filter_expr, list)
        and len(filter_expr) == 3
        and filter_expr[0] == "=="
        and filter_expr[1] == ["get", "h3_resolution"]
    ):
        resolution = filter_expr[2]
        try:
            numeric_resolution = int(resolution)
        except (TypeError, ValueError):
            return filter_expr
        return [
            "any",
            ["==", ["get", "h3_resolution"], numeric_resolution],
            ["==", ["get", "h3_resolution"], str(numeric_resolution)],
        ]
    return filter_expr


def _normalize_runtime_h3_attention_style(layer: dict) -> dict:
    normalized_layer = copy.deepcopy(layer)
    layer_id = normalized_layer.get("id")
    layer_type = normalized_layer.get("type")
    if not isinstance(layer_id, str):
        return normalized_layer

    # Only rewrite an existing filter: writing `"filter": None` onto a layer
    # without one makes MapLibre reject the whole style ("filter: array
    # expected, null found"), so no layer of the map draws.
    if layer_id.startswith(("h3-risk-fill-", "h3-risk-outline-")) and "filter" in normalized_layer:
        normalized_layer["filter"] = _normalize_h3_resolution_filter(
            normalized_layer["filter"]
        )

    paint = normalized_layer.setdefault("paint", {})
    if not isinstance(paint, dict):
        return normalized_layer

    if layer_id.startswith(("h3-risk-fill-", "h3-risk-extrusion-")):
        metadata = normalized_layer.setdefault("metadata", {})
        if isinstance(metadata, dict):
            metadata["mundi:legend"] = legend()

    if layer_id.startswith("h3-risk-fill-") and layer_type == "fill":
        paint["fill-color"] = VISIBLE_H3_RISK_COLOR
        paint["fill-opacity"] = VISIBLE_H3_RISK_OPACITY
    elif layer_id.startswith("h3-risk-extrusion-") and layer_type == "fill-extrusion":
        paint["fill-extrusion-color"] = VISIBLE_H3_RISK_COLOR
        paint["fill-extrusion-opacity"] = VISIBLE_H3_RISK_OPACITY
    elif layer_id.startswith("h3-risk-outline-") and layer_type == "line":
        paint["line-color"] = VISIBLE_H3_OUTLINE_COLOR
        paint["line-width"] = VISIBLE_H3_OUTLINE_WIDTH
        paint["line-opacity"] = 0.92

    return normalized_layer


def append_mvt_layers_with_legacy_source_fallbacks(
    target_layers: list[dict],
    maplibre_layers: list[dict],
) -> None:
    """Append stored MVT layers plus aliases for older PMTiles source-layer names."""

    normalized_layers = [
        _normalize_runtime_h3_attention_style(layer)
        for layer in maplibre_layers
    ]
    target_layers.extend(normalized_layers)
    existing_ids = {
        layer.get("id")
        for layer in target_layers
        if isinstance(layer.get("id"), str)
    }
    for layer in normalized_layers:
        if layer.get("source-layer") != MVT_LAYER_NAME:
            continue
        layer_id = layer.get("id")
        if not isinstance(layer_id, str) or not layer_id:
            continue
        for legacy_source_layer in LEGACY_MVT_SOURCE_LAYER_NAMES:
            fallback_id = f"{layer_id}-legacy-{legacy_source_layer}"
            if fallback_id in existing_ids:
                continue
            fallback_layer = copy.deepcopy(layer)
            fallback_layer["id"] = fallback_id
            fallback_layer["source-layer"] = legacy_source_layer
            metadata = fallback_layer.setdefault("metadata", {})
            if isinstance(metadata, dict):
                metadata["legacy_source_layer_fallback"] = True
            target_layers.append(fallback_layer)
            existing_ids.add(fallback_id)


def vector_source_maxzoom(metadata: dict) -> int | None:
    raw_maxzoom = metadata.get("pmtiles_maxzoom")
    if raw_maxzoom is None:
        return None
    try:
        maxzoom = int(raw_maxzoom)
    except (TypeError, ValueError):
        return None
    if maxzoom < 0 or maxzoom > 24:
        return None
    return maxzoom


def validate_remote_url(url: str, source_type: str) -> str:
    """
    Validate remote URL to prevent SSRF attacks and ensure proper format.

    Args:
        url: The URL to validate
        source_type: Type of source ('vector', 'raster', 'sheets')

    Returns:
        The validated and possibly modified URL

    Raises:
        HTTPException: If URL is invalid or potentially malicious
    """
    # Basic URL format validation
    if source_type == "sheets":
        # CSV sources must have the CSV:/vsicurl/ prefix
        if not url.startswith("CSV:/vsicurl/"):
            raise HTTPException(
                status_code=400,
                detail="Google Sheets URLs must use CSV:/vsicurl/https://... format",
            )
        # Extract the actual URL from CSV:/vsicurl/URL format
        actual_url = url.replace("CSV:/vsicurl/", "")
    elif url.startswith("WFS:"):
        # Extract the actual URL from WFS:URL format
        actual_url = url.replace("WFS:", "")
    elif url.startswith("ESRIJSON:"):
        # Extract the actual URL from ESRIJSON:URL format
        actual_url = url.replace("ESRIJSON:", "")
    else:
        actual_url = url

    # URL must start with http:// or https://
    if not (actual_url.startswith("http://") or actual_url.startswith("https://")):
        raise HTTPException(
            status_code=400, detail="URL must start with http:// or https://"
        )

    try:
        parsed = urlparse(actual_url)
        hostname = parsed.hostname

        if not hostname:
            raise HTTPException(status_code=400, detail="Invalid URL: missing hostname")

        # Resolve hostname to IP address to check for private ranges
        try:
            # Get all IP addresses for the hostname
            addr_info = socket.getaddrinfo(
                hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM
            )
            ips = [info[4][0] for info in addr_info]

            for ip_str in ips:
                try:
                    ip = ipaddress.ip_address(ip_str)

                    # Block private IP ranges
                    if ip.is_private:
                        raise HTTPException(
                            status_code=400,
                            detail=f"Access to private IP addresses is not allowed: {ip_str}",
                        )

                    # Block loopback
                    if ip.is_loopback:
                        raise HTTPException(
                            status_code=400,
                            detail=f"Access to loopback addresses is not allowed: {ip_str}",
                        )

                    # Block link-local addresses
                    if ip.is_link_local:
                        raise HTTPException(
                            status_code=400,
                            detail=f"Access to link-local addresses is not allowed: {ip_str}",
                        )

                    # Block multicast
                    if ip.is_multicast:
                        raise HTTPException(
                            status_code=400,
                            detail=f"Access to multicast addresses is not allowed: {ip_str}",
                        )

                    # Block cloud metadata endpoints specifically
                    cloud_metadata_ips = [
                        "169.254.169.254",  # AWS, GCP, Azure metadata
                        "169.254.170.2",  # ECS task metadata
                        "100.100.100.200",  # Alibaba Cloud metadata
                    ]

                    if ip_str in cloud_metadata_ips:
                        raise HTTPException(
                            status_code=400,
                            detail=f"Access to cloud metadata endpoints is not allowed: {ip_str}",
                        )

                except ValueError:
                    # Don't skip invalid IP addresses - reject them
                    raise HTTPException(
                        status_code=400, detail=f"Invalid IP address format: {ip_str}"
                    )

        except socket.gaierror:
            raise HTTPException(
                status_code=400, detail=f"Cannot resolve hostname: {hostname}"
            )

    except Exception as e:
        if isinstance(e, HTTPException):
            raise
        logger.debug("Invalid URL format during validation: %s", e)
        raise HTTPException(status_code=400, detail="Invalid URL format")

    return url


async def internal_upload_layer(
    map_id: str,
    file,
    layer_name: str,
    add_layer_to_map: bool,
    user_id: str,
    project_id: str,
    analysis_kind: Optional[str] = None,
) -> InternalLayerUploadResponse:
    """Internal function to upload a layer without auth checks. `analysis_kind`: what Sage drew, for a layer that is no
    file of a person's (such a layer stays behind when the map is shared, src/services/map_copies.py).

    Uses the Strategy Pattern to dispatch to format-specific handlers.
    See ``src/upload/handlers/`` for handler implementations.
    """
    from src.upload.base import UploadContext
    from src.upload.registry import get_layer_type, handler_for

    async with get_async_db_connection() as conn:
        bucket_name = get_bucket_name()

        filename = file.filename
        file_basename, file_ext = os.path.splitext(filename)
        file_ext = file_ext.lower()

        if not layer_name:
            layer_name = file_basename

        layer_type = get_layer_type(file_ext)
        if not file_ext:
            file_ext = ".tif" if layer_type == LAYER_TYPE_RASTER else ".geojson"

        metadata_dict = {"original_filename": filename}
        if analysis_kind:
            metadata_dict["analysis_kind"] = analysis_kind
        layer_id = generate_id(prefix="L")
        s3_key = upload_key(user_id, project_id, layer_id, file_ext)
        s3_client = await get_async_s3_client()

        # Stream file to temp disk (never buffer entire file in RAM)
        with tempfile.NamedTemporaryFile(suffix=file_ext) as temp_file:
            file_size_bytes = 0
            chunk_size = 1024 * 1024  # 1 MB
            while chunk := await file.read(chunk_size):
                temp_file.write(chunk)
                file_size_bytes += len(chunk)
            temp_file.flush()
            temp_file_path = temp_file.name

            # Build handler context
            ctx = UploadContext(
                map_id=map_id,
                layer_id=layer_id,
                layer_name=layer_name,
                file_basename=file_basename,
                user_id=user_id,
                project_id=project_id,
                temp_file_path=temp_file_path,
                file_ext=file_ext,
                file_size_bytes=file_size_bytes,
                s3_key=s3_key,
                metadata_dict=metadata_dict,
                conn=conn,
                bucket_name=bucket_name,
            )

            # Phase 1: Format-specific preprocessing (conversion, metadata)
            handler = await handler_for(file_ext, temp_file_path)
            layer_created = False
            result = None
            try:
                result = await handler.preprocess(ctx)

                # Apply any path/key/ext overrides from preprocessing
                upload_path = result.updated_temp_file_path or temp_file_path
                stored_key = result.updated_s3_key or s3_key
                ctx.s3_key = stored_key

                # Phase 2: Upload to S3
                # In parts: one request would hold the whole file in memory and stop the app meanwhile.
                await s3_op(s3_client.upload_file(upload_path, bucket_name, stored_key),
                            "upload", f"layer {ctx.layer_id}")

                # Phase 3 + 4: Create layer rows and update map in a single transaction
                async with conn.transaction():
                    result = await handler.create_layers(ctx, result)

                    # Phase 4: Update map layer list
                    if add_layer_to_map and result.created_layer_ids:
                        map_data = await conn.fetchrow(
                            """
                            SELECT layers FROM user_mundiai_maps
                            WHERE id = $1
                            """,
                            map_id,
                        )
                        current_layers = (
                            map_data["layers"] if map_data and map_data["layers"] else []
                        )
                        await conn.execute(
                            """
                            UPDATE user_mundiai_maps
                            SET layers = $1,
                                last_edited = CURRENT_TIMESTAMP
                            WHERE id = $2
                            """,
                            current_layers + result.created_layer_ids,
                            map_id,
                        )
                layer_created = bool(result.created_layer_ids)
            finally:
                if result is not None and result.temp_dir_to_cleanup:
                    shutil.rmtree(result.temp_dir_to_cleanup, ignore_errors=True)  # also when a later step failed
                if not layer_created:
                    await handler.discard(ctx)  # e.g. the photos a photo inspection stored before it failed

        if not result.created_layer_ids:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Uploaded vector layer contains no features. "
                    "Please upload a dataset with at least one feature."
                ),
            )

        return InternalLayerUploadResponse(
            id=result.created_layer_ids[0],
            name=result.first_layer_name or (layer_name or file_basename),
            type=result.layer_type,
            url=result.first_layer_url
            or (
                f"/api/layer/{result.created_layer_ids[0]}.pmtiles"
                if result.layer_type == LAYER_TYPE_VECTOR
                else (
                    f"/api/layer/{result.created_layer_ids[0]}.laz"
                    if result.layer_type == LAYER_TYPE_POINT_CLOUD
                    else f"/api/layer/{result.created_layer_ids[0]}.cog.tif"
                )
            ),
        )


INLINE_RASTER_SOURCE_PREFIX = "raster-source-"


def inline_raster_source_id(layer_id: str) -> str:
    """Style source id of a stored raster layer drawn from the app's own /api/layer tiles."""
    return f"{INLINE_RASTER_SOURCE_PREFIX}{layer_id}"


async def get_map_style_internal(
    map_id: str,
    base_map: BaseMapProvider,
    only_show_inline_sources: bool = False,
    override_layers: Optional[str] = None,
    basemap: Optional[str] = None,
    inline_s3_endpoint_url: Optional[str] = None,
):
    # Get vector layers for this map from the database
    async with async_conn("get_map_style_internal.fetch_layers") as conn:
        # Get layers and basemap from the map
        map_result = await conn.fetchrow(
            """
            SELECT layers, basemap
            FROM user_mundiai_maps
            WHERE id = $1 AND soft_deleted_at IS NULL
            """,
            map_id,
        )

        if map_result is None:
            raise HTTPException(status_code=404, detail="Map not found")

        # Get layers from the layer list
        layer_ids = map_result["layers"]
        if not layer_ids:
            all_layers = []
        else:
            # Fetch metadata as well to check for cog_url_suffix, and last_edited for cache busting
            all_layers = await conn.fetch(
                """
                SELECT ml.layer_id, ml.name, ml.type, ls.style_json as maplibre_layers, ml.feature_count, ml.bounds, ml.metadata, ml.geometry_type, ml.remote_url, ml.last_edited
                FROM map_layers ml
                LEFT JOIN map_layer_styles mls ON ml.layer_id = mls.layer_id AND mls.map_id = $1
                LEFT JOIN layer_styles ls ON mls.style_id = ls.style_id
                WHERE ml.layer_id = ANY($2)
                ORDER BY ml.id
                """,
                map_id,
                layer_ids,
            )

        vector_layers = [layer for layer in all_layers if layer["type"] == LAYER_TYPE_VECTOR]
        # Filter for raster layers; the .cog.tif endpoint handles generation if needed
        raster_layers = [layer for layer in all_layers if layer["type"] == LAYER_TYPE_RASTER]
        postgis_layers = [layer for layer in all_layers if layer["type"] == LAYER_TYPE_POSTGIS]

        def get_geometry_order(layer):
            geom_type = layer.get("geometry_type") or ""
            geom_type = geom_type.lower()
            if "polygon" in geom_type:
                return 1
            elif "line" in geom_type:
                return 2
            elif "point" in geom_type:
                return 3
            return 4  # ??

        vector_layers.sort(key=get_geometry_order)
        postgis_layers.sort(key=get_geometry_order)

    # Use basemap parameter, or fall back to stored basemap from database.
    # If still None (new map, no stored preference), resolve to the provider's
    # first available style so the metadata always contains a valid string.
    effective_basemap = basemap or map_result["basemap"] or base_map.get_available_styles()[0]
    style_json = await base_map.get_base_style(effective_basemap)

    # Add current basemap to style metadata for frontend
    if "metadata" not in style_json:
        style_json["metadata"] = {}
    style_json["metadata"]["current_basemap"] = effective_basemap

    # compute combined WGS84 bounds from all_layers and derive center + zoom with 20% padding
    bounds_list = [layer["bounds"] for layer in all_layers if layer.get("bounds")]
    ZOOM_PADDING_PCT = 25
    if bounds_list:
        xs = [b[0] for b in bounds_list] + [b[2] for b in bounds_list]
        ys = [b[1] for b in bounds_list] + [b[3] for b in bounds_list]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)

        # Antimeridian handling: if the naive longitude span exceeds 180°,
        # the bounds likely cross the antimeridian.  Shift negative longitudes
        # to [0, 360) range, re-compute, then normalise back to [-180, 180].
        naive_lon_span = max_x - min_x
        if naive_lon_span > 180:
            xs_shifted = [(lng % 360) for lng in xs]
            min_x, max_x = min(xs_shifted), max(xs_shifted)

        # apply 1/2 padding on each side
        pad_x = (max_x - min_x) * ZOOM_PADDING_PCT / 100
        pad_y = (max_y - min_y) * ZOOM_PADDING_PCT / 100
        min_x -= pad_x
        max_x += pad_x
        min_y -= pad_y
        max_y += pad_y

        # Normalise longitude back to [-180, 180]
        center_x = (min_x + max_x) / 2
        if center_x > 180:
            center_x -= 360
        center_y = (min_y + max_y) / 2

        # final bounds and center
        style_json["center"] = [center_x, center_y]
        # calculate zoom to fit both longitude and latitude spans
        lon_span = max_x - min_x
        lat_span = max_y - min_y
        zoom_lon = math.log2(360.0 / lon_span) if lon_span else None
        zoom_lat = math.log2(180.0 / lat_span) if lat_span else None
        # use the smaller zoom level to ensure both dimensions fit
        zoom = (
            min(zoom_lon, zoom_lat) if zoom_lon and zoom_lat else zoom_lon or zoom_lat
        )
        if zoom is not None and zoom > 0.0:
            style_json["zoom"] = zoom

    if override_layers is not None:
        override_layers = json.loads(override_layers)

    # If no sources in the style, initialize it
    if "sources" not in style_json:
        style_json["sources"] = {}

    if only_show_inline_sources:
        for layer in raster_layers:
            layer_id = layer["layer_id"]
            metadata = json.loads(layer.get("metadata", "{}"))

            # WorldCover layers use the dedicated tile endpoint
            if metadata.get("worldcover"):
                wc_mode = metadata.get("worldcover_mode", "all")
                source_id = f"worldcover-source-{layer_id}"
                tile_url = f"/api/worldcover/{{z}}/{{x}}/{{y}}.png?mode={wc_mode}"
                # Append admin clip params if present (district/sector/cell)
                if metadata.get("clip_district"):
                    tile_url += f"&district={metadata['clip_district']}"
                if metadata.get("clip_sector"):
                    tile_url += f"&sector={metadata['clip_sector']}"
                if metadata.get("clip_cell"):
                    tile_url += f"&cell={metadata['clip_cell']}"
                if metadata.get("clip_bbox"):
                    _cb = metadata["clip_bbox"]
                    tile_url += f"&bbox={_cb[0]},{_cb[1]},{_cb[2]},{_cb[3]}"
                style_json["sources"][source_id] = {
                    "type": "raster",
                    "tiles": [tile_url],
                    "tileSize": 256,
                    "minzoom": 0,
                    "maxzoom": 14,  # Cap at z14 - WorldCover is 10m resolution, z16+ causes timeouts
                }
                style_json["layers"].append(
                    {
                        "id": f"raster-layer-{layer_id}",
                        "type": "raster",
                        "source": source_id,
                        "paint": {"raster-opacity": 0.85},
                    }
                )
                continue

            if metadata.get("remote_cog"):
                source_id, source, map_layer = build_remote_cog_maplibre_layer(
                    layer_id, metadata, layer.get("bounds")
                )
                style_json["sources"][source_id] = source
                style_json["layers"].append(map_layer)
                continue

            source_id = inline_raster_source_id(layer_id)
            # Add cache-busting parameter using last_edited timestamp
            cache_param = f"v={layer_version(layer['last_edited'])}" if layer.get('last_edited') else ""
            tile_url = raster_display.tile_url(layer_id)
            if cache_param:
                tile_url += f"?{cache_param}"

            # Keep per-source bounds so MapLibre only requests tiles inside the COG footprint, and ask for tiles
            # as deep as the raster's own pixels (a 3 cm drone photo: zoom 22), or it is shown blurred.
            _b = layer.get("bounds")
            raster_minzoom = raster_source_minzoom(metadata, _b)
            raster_maxzoom = raster_source_maxzoom(metadata, _b)
            raster_source: dict = {
                "type": "raster",
                "tiles": [tile_url],
                "tileSize": 256,
                "minzoom": raster_minzoom,
                "maxzoom": raster_maxzoom,
            }
            if _b and len(_b) == 4:
                # DB column is [west, south, east, north] in WGS84.
                raster_source["bounds"] = [float(_b[0]), float(_b[1]), float(_b[2]), float(_b[3])]
            style_json["sources"][source_id] = raster_source
            style_json["layers"].append(
                {
                    "id": f"raster-layer-{layer_id}",
                    "type": "raster",
                    "source": source_id,
                    # A sharp tile fades in over the blurred one under it: MapLibre's 300 ms is a third of a second
                    # more blur on every step of the zoom.
                    "paint": {"raster-fade-duration": 100},
                }
            )
    else:
        for idx, layer in enumerate(raster_layers, 1):
            layer_id = layer["layer_id"]
            metadata = json.loads(layer.get("metadata", "{}"))

            # WorldCover layers use the dedicated tile endpoint
            if metadata.get("worldcover"):
                wc_mode = metadata.get("worldcover_mode", "all")
                source_id = f"worldcover-source-{layer_id}"
                tile_url = f"/api/worldcover/{{z}}/{{x}}/{{y}}.png?mode={wc_mode}"
                # Append admin clip params if present (district/sector/cell)
                if metadata.get("clip_district"):
                    tile_url += f"&district={metadata['clip_district']}"
                if metadata.get("clip_sector"):
                    tile_url += f"&sector={metadata['clip_sector']}"
                if metadata.get("clip_cell"):
                    tile_url += f"&cell={metadata['clip_cell']}"
                if metadata.get("clip_bbox"):
                    _cb = metadata["clip_bbox"]
                    tile_url += f"&bbox={_cb[0]},{_cb[1]},{_cb[2]},{_cb[3]}"
                style_json["sources"][source_id] = {
                    "type": "raster",
                    "tiles": [tile_url],
                    "tileSize": 256,
                    "minzoom": 0,
                    "maxzoom": 14,  # Cap at z14 - WorldCover is 10m resolution, z16+ causes timeouts
                }
                style_json["layers"].append(
                    {
                        "id": f"raster-layer-{layer_id}",
                        "type": "raster",
                        "source": source_id,
                        "paint": {"raster-opacity": 0.85},
                    }
                )
                continue

            if metadata.get("remote_cog"):
                source_id, source, map_layer = build_remote_cog_maplibre_layer(
                    layer_id, metadata, layer.get("bounds")
                )
                style_json["sources"][source_id] = source
                style_json["layers"].append(map_layer)
                continue

            source_id = f"cog-source-{layer_id}"
            cog_url = f"cog:///api/layer/{layer_id}.cog.tif"

            # Generate suffix from raster_value_stats_b1
            if metadata and "raster_value_stats_b1" in metadata:
                min_val = metadata["raster_value_stats_b1"]["min"]
                max_val = metadata["raster_value_stats_b1"]["max"]
                cog_url += f"#color:BrewerSpectral9,{min_val},{max_val},c"

            style_json["sources"][source_id] = {
                "type": "raster",
                "url": cog_url,
                "tileSize": 256,
            }
            style_json["layers"].append(
                {
                    "id": f"raster-layer-{layer_id}",
                    "type": "raster",
                    "source": source_id,
                }
            )

    # Pre-generate all presigned URLs in parallel (avoids sequential S3 calls)
    presigned_urls: dict[str, str] = {}
    if only_show_inline_sources:
        presign_endpoint_url = inline_s3_endpoint_url or get_s3_public_endpoint_url()
        layers_needing_presigned: list[tuple[str, str]] = []
        for layer in vector_layers:
            if not layer["remote_url"]:
                metadata = json.loads(layer.get("metadata", "{}"))
                pmtiles_key = metadata.get("pmtiles_key")
                if pmtiles_key:
                    layers_needing_presigned.append((layer["layer_id"], pmtiles_key))

        if layers_needing_presigned:
            bucket_name = get_bucket_name()
            s3_client = await get_async_s3_client(endpoint_url=presign_endpoint_url)

            async def _gen_url(key: str) -> str:
                return await s3_op(
                    s3_client.generate_presigned_url("get_object", Params={"Bucket": bucket_name, "Key": key}, ExpiresIn=28800),
                    "presigned URL", f"PMTiles {key}",
                )

            urls = await asyncio.gather(*[_gen_url(k) for _, k in layers_needing_presigned])
            for (lid, _), url in zip(layers_needing_presigned, urls):
                presigned_urls[lid] = url

    # Add vector layers as sources and layers to the style
    for idx, layer in enumerate(vector_layers, 1):
        layer_id = layer["layer_id"]
        metadata = json.loads(layer.get("metadata", "{}"))
        source_maxzoom = vector_source_maxzoom(metadata)

        def _vector_pmtiles_source(url: str) -> dict:
            source: dict[str, object] = {"type": "vector", "url": url}
            if source_maxzoom is not None:
                source["maxzoom"] = source_maxzoom
            return source

        if layer_id in presigned_urls:
            style_json["sources"][layer_id] = _vector_pmtiles_source(
                f"pmtiles://{presigned_urls[layer_id]}"
            )
        elif only_show_inline_sources and not layer["remote_url"]:
            # Fallback: pmtiles_key was missing — should not happen
            pmtiles_key = metadata.get("pmtiles_key")
            assert pmtiles_key is not None, f"Missing pmtiles_key for layer {layer_id}"

            bucket_name = get_bucket_name()
            presign_endpoint_url = inline_s3_endpoint_url or get_s3_public_endpoint_url()
            s3_client = await get_async_s3_client(endpoint_url=presign_endpoint_url)
            presigned_url = await s3_op(
                s3_client.generate_presigned_url("get_object", Params={"Bucket": bucket_name, "Key": pmtiles_key}, ExpiresIn=28800),
                "presigned URL", f"PMTiles {pmtiles_key}",
            )
            style_json["sources"][layer_id] = _vector_pmtiles_source(
                f"pmtiles://{presigned_url}"
            )
        else:
            # Default to PMTiles
            style_json["sources"][layer_id] = _vector_pmtiles_source(
                f"pmtiles:///api/layer/{layer_id}.pmtiles"
            )

        # Check if override_layers is not None
        if override_layers is not None and layer_id in override_layers:
            maplibre_layers = override_layers[layer_id]
            if style_json["sources"][layer_id]["type"] == "geojson":
                for ml_layer in maplibre_layers:
                    # source-layer is prohibited for geojson sources
                    assert ml_layer["source-layer"] == MVT_LAYER_NAME
                    del ml_layer["source-layer"]
                    assert "source-layer" not in ml_layer
                    style_json["layers"].append(ml_layer)
            else:
                append_mvt_layers_with_legacy_source_fallbacks(style_json["layers"], maplibre_layers)
        # Use stored style_json from layer_styles if no override_layers
        elif layer["maplibre_layers"]:
            append_mvt_layers_with_legacy_source_fallbacks(
                style_json["layers"],
                json.loads(layer["maplibre_layers"]),
            )

    for layer in postgis_layers:
        if layer["type"] == LAYER_TYPE_POSTGIS:
            layer_id = layer["layer_id"]

            # Always use real-time MVT tiles for PostGIS layers.
            # MVT tiles dynamically join enrichment data (temp_mean, etc.)
            # via CTE, which static PMTiles cannot include.
            cache_param = f"v={layer_version(layer['last_edited'])}" if layer.get('last_edited') else ""
            tile_url = f"/api/layer/{layer_id}/{{z}}/{{x}}/{{y}}.mvt"
            if cache_param:
                tile_url += f"?{cache_param}"

            style_json["sources"][layer_id] = {
                "type": "vector",
                "tiles": [tile_url],
                "minzoom": 0,
                "maxzoom": 18,
            }

            # Check if override_layers is not None
            if override_layers is not None and layer_id in override_layers:
                for ml_layer in override_layers[layer_id]:
                    style_json["layers"].append(ml_layer)
            # Use stored style_json from layer_styles if no override_layers
            elif layer["maplibre_layers"]:
                for ml_layer in json.loads(layer["maplibre_layers"]):
                    style_json["layers"].append(ml_layer)

    # ── Inject persisted paint overrides (choropleth, color, opacity) ──────
    # These are saved per (map_id, layer_id) via the PATCH overrides endpoint.
    # Injecting them here ensures ALL users see choropleth colors on map load.
    photo_inspections.shrink_points(style_json["layers"], {
        layer["layer_id"] for layer in vector_layers if photo_inspections.is_inspection(layer["metadata"])})

    override_rows = []
    try:
        async with async_conn("get_map_style_internal.paint_overrides") as conn:
            override_rows = await conn.fetch(
                "SELECT layer_id, overrides_json FROM layer_paint_overrides WHERE map_id = $1",
                map_id,
            )
    except Exception:
        # Table may not exist yet if migration hasn't run — degrade gracefully
        logger.debug("layer_paint_overrides query failed (table may not exist yet)", exc_info=True)
    if override_rows:
        _OPACITY_PROP = {
            "fill": "fill-opacity", "line": "line-opacity", "circle": "circle-opacity",
            "symbol": "icon-opacity", "raster": "raster-opacity",
            "fill-extrusion": "fill-extrusion-opacity", "heatmap": "heatmap-opacity",
        }
        _COLOR_PROP = {"fill": "fill-color", "line": "line-color", "circle": "circle-color"}

        overrides_by_layer = {}
        for row in override_rows:
            ov = row["overrides_json"] if isinstance(row["overrides_json"], dict) else json.loads(row["overrides_json"])
            overrides_by_layer[row["layer_id"]] = ov

        for sl in style_json.get("layers", []):
            src = sl.get("source")
            if not src:
                continue
            # Match layer by source name (same logic as frontend injectOverridesIntoStyle)
            ov = overrides_by_layer.get(src)
            if not ov:
                # Check suffix match
                for lid, candidate in overrides_by_layer.items():
                    if src.endswith(f"-{lid}"):
                        ov = candidate
                        break
            if not ov:
                continue

            paint = sl.setdefault("paint", {})
            layer_type = sl.get("type", "")

            if ov.get("opacity") is not None:
                prop = _OPACITY_PROP.get(layer_type)
                if prop:
                    paint[prop] = ov["opacity"]

            if layer_type == "fill" and ov.get("choroplethExpression") is not None:
                paint["fill-color"] = ov["choroplethExpression"]
            elif ov.get("color") is not None:
                prop = _COLOR_PROP.get(layer_type)
                if prop:
                    paint[prop] = ov["color"]

    # We use globe
    style_json["projection"] = {
        "type": "globe",
    }

    # Add pointer positions source and layers for real-time collaboration
    style_json["sources"]["pointer-positions"] = {
        "type": "geojson",
        "data": {"type": "FeatureCollection", "features": []},
    }

    # label layers should be higher z-index than geometry layers. maintain order otherwise
    non_symbol_layers = [
        layer for layer in style_json["layers"] if layer.get("type") != "symbol"
    ]
    symbol_layers = [
        layer for layer in style_json["layers"] if layer.get("type") == "symbol"
    ]
    style_json["layers"] = non_symbol_layers + symbol_layers

    # Add cursor layer
    style_json["layers"].append(
        {
            "id": "pointer-cursors",
            "type": "symbol",
            "source": "pointer-positions",
            "layout": {
                "icon-image": "remote-cursor",
                "icon-size": 0.45,
                "icon-allow-overlap": True,
            },
        }
    )

    # Add labels layer
    style_json["layers"].append(
        {
            "id": "pointer-labels",
            "type": "symbol",
            "source": "pointer-positions",
            "layout": {
                "text-field": ["get", "abbrev"],
                "text-offset": [1, 1],
                "text-anchor": "top-left",
                "text-size": 11,
                "text-allow-overlap": True,
                "text-ignore-placement": True,
            },
            "paint": {
                "text-color": "#000000",
                "text-halo-color": "#FFFFFF",
                "text-halo-width": 1,
            },
        }
    )

    # Return the augmented style
    return style_json


async def pull_bounds_from_map(
    map_id: str, left_out_sources: frozenset[str] = frozenset()
) -> tuple[float, float, float, float]:
    """The box around the map's layers: min and max of their bounds.

    A layer whose style source was left out of a render (`left_out_sources`, see
    style_for_native_render) does not set the frame, so the picture centres on what it shows;
    unless no drawn layer has bounds, then every layer counts.
    """
    async with get_async_db_connection() as conn:
        rows = await conn.fetch(
            """
            SELECT ml.layer_id, ml.bounds
            FROM map_layers ml
            JOIN user_mundiai_maps m ON ml.layer_id = ANY(m.layers)
            WHERE m.id = $1 AND ml.bounds IS NOT NULL
            """,
            map_id,
        )

    def left_out(layer_id: str) -> bool:
        # A layer's style source is named by its id, or ends in "-<id>" (raster-source-<id>).
        return any(sid == layer_id or sid.endswith(f"-{layer_id}") for sid in left_out_sources)

    bounds = [row["bounds"] for row in rows if not left_out(row["layer_id"])]
    bounds = bounds or [row["bounds"] for row in rows]
    if not bounds:
        # No layers with bounds found
        return (-180, -90, 180, 90)
    return (
        min(b[0] for b in bounds),
        min(b[1] for b in bounds),
        max(b[2] for b in bounds),
        max(b[3] for b in bounds),
    )


# Longest side, in pixels, of the picture of a stored raster drawn into a static render.
# Social previews are 1200x630, so this is about one source pixel per screen pixel.
NATIVE_RENDER_RASTER_MAX_SIZE = 1200


def _has_relative_url(source: dict) -> bool:
    urls = list(source.get("tiles") or [])
    if isinstance(source.get("url"), str):
        urls.append(source["url"])
    return any(url.startswith("/") for url in urls)


def _raster_file(layer: dict) -> tuple[Optional[str], dict]:
    """(the key of a stored raster layer's COG, or None while it has none; its metadata)."""
    metadata = layer["metadata"] or {}
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
    return metadata.get("cog_key"), metadata


async def _raster_image_source(layer: dict, workdir: str) -> Optional[dict]:
    """An image source of a stored raster layer read from its COG, or None if it cannot be drawn."""
    cog_key, metadata = _raster_file(layer)
    bounds = layer["bounds"]
    if not cog_key or not bounds or len(bounds) != 4:
        return None
    west, south, east, north = (float(v) for v in bounds)

    s3 = await get_async_s3_client()
    cog_url = await s3_op(
        s3.generate_presigned_url(
            "get_object", Params={"Bucket": get_bucket_name(), "Key": cog_key}, ExpiresIn=600
        ),
        "presigned URL", f"render raster {layer['layer_id']}",
    )
    png = await raster_display.preview_png(
        cog_url, metadata, (west, south, east, north), NATIVE_RENDER_RASTER_MAX_SIZE
    )
    if png is None:
        return None
    path = os.path.join(workdir, f"{layer['layer_id']}.png")
    with open(path, "wb") as f:
        f.write(png)
    return {
        "type": "image",
        "url": f"file://{path}",
        "coordinates": [[west, north], [east, north], [east, south], [west, south]],
    }


async def _presigned_pmtiles_source(layer_id: str, pmtiles_key: str, metadata: dict) -> dict:
    s3 = await get_async_s3_client()
    url = await s3_op(
        s3.generate_presigned_url(
            "get_object", Params={"Bucket": get_bucket_name(), "Key": pmtiles_key}, ExpiresIn=600
        ),
        "presigned URL", f"render PMTiles {layer_id}",
    )
    source: dict[str, object] = {"type": "vector", "url": f"pmtiles://{url}"}
    maxzoom = vector_source_maxzoom(metadata)
    if maxzoom is not None:
        source["maxzoom"] = maxzoom
    return source


COPY_WAIT_SECONDS = 20.0  # a drawing waits this long for the copy of a PostGIS layer, which goes on being made without it


async def _postgis_pmtiles_source(layer: dict) -> Optional[dict]:
    """A PMTiles source of a PostGIS layer (built from its query on first use), or None if it cannot be made, or not in time."""
    layer_id, metadata = layer["layer_id"], layer["metadata"] or {}
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
    try:
        pmtiles_key = await background_jobs.shared(f"copy of {layer_id}", lambda: postgis_layer_pmtiles_key(layer_id),
                                                   COPY_WAIT_SECONDS)
    except TimeoutError:
        logger.warning("The PMTiles of PostGIS layer %s are still being made: drawn without it", layer_id)
        return None
    except Exception as e:
        logger.warning("No PMTiles for PostGIS layer %s: %s", layer_id, e)
        return None
    return await _presigned_pmtiles_source(layer_id, pmtiles_key, metadata)


class NativeRenderStyle(NamedTuple):
    style: dict
    # Sources the renderer could not be given; their layers are not drawn.
    left_out: list[str]
    # The layers among them that are kept here and could not be read this time: another try may draw them.
    unread: list[str]
    # Box around the stored rasters drawn from their own COG (drone images), if any:
    # [west, south, east, north].
    drone_bounds: Optional[tuple[float, float, float, float]]


async def style_for_native_render(style: dict, workdir: str) -> NativeRenderStyle:
    """A copy of `style` that the native renderer (src/renderer/render.js) can draw, the ids of the
    sources it left out, the layers among them that it could not read this time, and where its drone images are.

    The renderer runs in the app with no page origin and no signed-in user, so it cannot fetch the
    app's own relative tile URLs (/api/layer/...): one such source fails the whole render with
    "URL using bad/illegal format or missing URL". Each stored raster layer becomes an image source,
    the raster read from its COG and written into `workdir`; each PostGIS layer reads its PMTiles
    (the same query as its live tiles, same source-layer); any other relative source (WorldCover),
    or one of these that cannot be made, is left out with its layers, so the rest of the map still
    renders.
    """
    style = copy.deepcopy(style)
    unreachable = [sid for sid, src in style.get("sources", {}).items() if _has_relative_url(src)]
    if not unreachable:
        return NativeRenderStyle(style, [], [], None)

    # Stored rasters are sourced as raster-source-<layer id>, PostGIS layers by their layer id.
    async with async_conn("style_for_native_render.layers") as conn:
        rows = await conn.fetch(
            "SELECT layer_id, type, bounds, metadata FROM map_layers WHERE layer_id = ANY($1)",
            [sid.removeprefix(INLINE_RASTER_SOURCE_PREFIX) for sid in unreachable],
        )
    layers_by_source: dict[str, dict] = {}
    for row in rows:
        if row["type"] == LAYER_TYPE_RASTER:
            layers_by_source[inline_raster_source_id(row["layer_id"])] = dict(row)
        elif row["type"] == LAYER_TYPE_POSTGIS:
            layers_by_source[row["layer_id"]] = dict(row)

    left_out, unread = [], []
    drone_boxes: list[list[float]] = []
    for sid in unreachable:
        layer = layers_by_source.get(sid)
        replacement = None
        if layer is not None and layer["type"] == LAYER_TYPE_RASTER:
            replacement = await _raster_image_source(layer, workdir)
            if replacement is not None:
                drone_boxes.append([float(v) for v in layer["bounds"]])
        elif layer is not None and layer["type"] == LAYER_TYPE_POSTGIS:
            replacement = await _postgis_pmtiles_source(layer)
        if replacement is not None:
            style["sources"][sid] = replacement
            continue
        del style["sources"][sid]
        style["layers"] = [ml for ml in style.get("layers", []) if ml.get("source") != sid]
        left_out.append(sid)
        if layer is not None and (layer["type"] == LAYER_TYPE_POSTGIS or _raster_file(layer)[0]):
            unread.append(layer["layer_id"])
    if left_out:
        logger.warning("Static render leaves out sources it cannot fetch: %s", ", ".join(left_out))
    drone_bounds = (
        (
            min(b[0] for b in drone_boxes),
            min(b[1] for b in drone_boxes),
            max(b[2] for b in drone_boxes),
            max(b[3] for b in drone_boxes),
        )
        if drone_boxes
        else None
    )
    return NativeRenderStyle(style, left_out, unread, drone_bounds)


# Margin around the drone images when a picture is framed on them, as a share of their width/height.
DRONE_FRAME_MARGIN = 0.1


def _with_margin(bounds: tuple[float, float, float, float], margin: float) -> tuple[float, float, float, float]:
    west, south, east, north = bounds
    dx, dy = (east - west) * margin, (north - south) * margin
    return (west - dx, south - dy, east + dx, north + dy)


# requires style.json to be provided, so that we can do this without auth
async def render_map_internal(
    map_id: str,
    bbox: Optional[str],
    width: int,
    height: int,
    renderer: str,
    bgcolor: str,
    style_json: dict,
    frame_on_drone: bool = False,
) -> tuple[Response, list[str]]:
    """Render the map to a PNG: (it, the layers kept here that could not be read for it). With no `bbox` the picture
    frames every drawn layer, or, with `frame_on_drone`, the map's drone images when it has any (project cards)."""
    # The output PNG and the raster pictures the style points at live only for this render.
    with tempfile.TemporaryDirectory(prefix="render_") as workdir:
        output_path = os.path.join(workdir, "map.png")
        style, left_out, unread, drone_bounds = await style_for_native_render(style_json, workdir)

        if bbox is not None:
            xmin, ymin, xmax, ymax = map(float, bbox.split(","))
        elif frame_on_drone and drone_bounds is not None:
            xmin, ymin, xmax, ymax = _with_margin(drone_bounds, DRONE_FRAME_MARGIN)
        else:
            xmin, ymin, xmax, ymax = await pull_bounds_from_map(map_id, frozenset(left_out))

        # Format the style JSON with required parameters
        input_data = {
            "width": width,
            "height": height,
            "bounds": f"{xmin},{ymin},{xmax},{ymax}",
            "style": style,
            "ratio": 1,
        }

        # Run the renderer using subprocess
        try:
            with tracer.start_as_current_span("renderer.mbgl") as span:
                process = await asyncio.create_subprocess_exec(
                    "xvfb-run",
                    "-a",
                    "node",
                    "src/renderer/render.js",
                    output_path,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=True,  # it starts others (a screen, the renderer), stopped with it as one group
                )

                try:
                    stdout, stderr = await asyncio.wait_for(
                        process.communicate(input=json.dumps(input_data).encode()), DRAWING_SECONDS
                    )
                finally:
                    if process.returncode is None:  # it did not end in time, or nobody waits for it any more
                        with contextlib.suppress(ProcessLookupError):
                            os.killpg(process.pid, signal.SIGKILL)
                        await process.wait()

                def _iter_json_lines(buf: bytes):
                    for line in buf.decode(errors="ignore").splitlines():
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except (json.JSONDecodeError, ValueError):
                            continue
                        yield obj

                for m in list(_iter_json_lines(stdout)) + list(
                    _iter_json_lines(stderr)
                ):
                    if isinstance(m, dict):
                        sev = str(m.get("severity", "")).upper()
                        text_val = m.get("text")
                        if sev and sev != "INFO":
                            if sev == "WARNING":
                                try:
                                    logger.warning("Renderer warning: %s", text_val)
                                except Exception as e:
                                    logger.warning("Failed to log renderer warning: %s", e)
                            elif sev == "ERROR":
                                try:
                                    span.record_exception(
                                        RuntimeError(text_val or "renderer error")
                                    )
                                except Exception as e:
                                    logger.warning("Failed to record span exception: %s", e)
                                try:
                                    span.set_status(
                                        Status(
                                            StatusCode.ERROR,
                                            text_val or "renderer error",
                                        )
                                    )
                                except Exception as e:
                                    logger.warning("Failed to set span error status: %s", e)

                if process.returncode != 0:
                    raise subprocess.CalledProcessError(
                        process.returncode or -1,
                        "xvfb-run",
                        output=stdout,
                        stderr=stderr,
                    )

            screenshot_data = b""
            if os.path.exists(output_path):
                with open(output_path, "rb") as f:
                    screenshot_data = f.read()
            if not screenshot_data:
                renderer_stderr = stderr.decode(errors="replace").strip()
                renderer_stdout = stdout.decode(errors="replace").strip()
                message = "renderer produced empty PNG output"
                if renderer_stderr:
                    message = f"{message}: {renderer_stderr}"
                elif renderer_stdout:
                    message = f"{message}: {renderer_stdout}"
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=message,
                )

            return (
                Response(
                    content=screenshot_data,
                    media_type="image/png",
                    headers={
                        "Content-Type": "image/png",
                        "Content-Disposition": f"inline; filename=map_{map_id}.png",
                    },
                ),
                unread,
            )
        except TimeoutError:
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail="The map took too long to draw. Try again.",
            ) from None
        except subprocess.CalledProcessError as e:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Error rendering map: {e.stderr.decode()}",
            )


DRAWING_SECONDS = 60.0  # one takes a second or two; one that never ended would keep its place among the two below for good
_PICTURES_AT_ONCE = asyncio.Semaphore(2)  # drawing many maps at once ran the server out of memory
UNREAD_PICTURE_FOR = timedelta(hours=1)  # a picture without a layer that could not be read is drawn again after this
_PICTURE_METHOD = "2"  # moves when the code below would draw the same map another way: every picture is then drawn again


async def map_picture(map_id: str, base_map: BaseMapProvider) -> Optional[bytes]:
    """A map's picture (WebP) for its card on Home: the one kept while the map still shows the same, else drawn now, once for
    however many ask, and kept in its place. None for a map with nothing on it. Raises when it cannot be drawn."""
    shown = await _shown_in_picture(map_id)
    if shown is None:
        return None
    shows, left_out = shown
    if (kept := await _kept_picture(map_id, shows)) is not None:
        return kept

    async def draw() -> bytes:
        async with _PICTURES_AT_ONCE:
            picture, unread = await _draw_picture(map_id, base_map, left_out)
        said = {"shows": shows, **({"unread": "1"} if unread else {})}
        try:
            s3 = await get_async_s3_client()
            await s3.put_object(Bucket=get_bucket_name(), Key=_picture_key(map_id), Body=picture, ContentType="image/webp",
                                Metadata=said)
        except Exception as e:
            logger.warning("The picture of map %s could not be kept: %s", map_id, e)
        return picture

    return await background_jobs.shared(f"picture of {map_id} {shows}", draw)


def _picture_key(map_id: str) -> str:
    return f"social_previews/map_{map_id}.webp"


async def _kept_picture(map_id: str, shows: str) -> Optional[bytes]:
    """The picture kept of a map that still shows the same; one without a layer that could not be read, only for a while."""
    s3 = await get_async_s3_client()
    try:
        kept = await s3.get_object(Bucket=get_bucket_name(), Key=_picture_key(map_id))
    except ClientError as e:
        if e.response["Error"]["Code"] != "NoSuchKey":
            raise
        return None
    async with kept["Body"] as body:
        said = kept["Metadata"]
        try_again = "unread" in said and datetime.now(timezone.utc) - kept["LastModified"] >= UNREAD_PICTURE_FOR
        return await body.read() if said.get("shows") == shows and not try_again else None


async def _shown_in_picture(map_id: str) -> Optional[tuple[str, frozenset[str]]]:
    """What a map's picture is drawn from, as one stamp that moves when any of it does (its layers, where they lie, their
    looks, the colours a person gave them here, the background), and the layers left out of it: the dots where single photos
    were taken, when there is a photo of the whole land for them to lie on. None: there is nothing on the map."""
    async with async_conn("map_picture.shown") as conn:
        rows = await conn.fetch(
            """
            SELECT m.basemap, ml.layer_id, ml.type, ml.last_edited, ml.bounds, ml.metadata, mls.style_id, lpo.overrides_json::text AS paint
            FROM user_mundiai_maps m
            JOIN map_layers ml ON ml.layer_id = ANY(m.layers)
            LEFT JOIN map_layer_styles mls ON mls.map_id = m.id AND mls.layer_id = ml.layer_id
            LEFT JOIN layer_paint_overrides lpo ON lpo.map_id = m.id AND lpo.layer_id = ml.layer_id
            WHERE m.id = $1 AND m.soft_deleted_at IS NULL
            ORDER BY ml.layer_id
            """,
            map_id,
        )
    if not rows:
        return None
    said = [_PICTURE_METHOD, rows[0]["basemap"] or ""]
    said += [f"{row['layer_id']} {layer_version(row['last_edited'])} {row['bounds']} {row['style_id']} {row['paint']}" for row in rows]
    metadata = {row["layer_id"]: json.loads(row["metadata"] or "{}") for row in rows}
    land = any(row["type"] == LAYER_TYPE_RASTER and metadata[row["layer_id"]].get("cog_key") for row in rows)
    dots = frozenset(layer_id for layer_id, facts in metadata.items() if land and photo_inspections.stored_prefix(facts, layer_id))
    return hashlib.sha256("\n".join(said).encode()).hexdigest()[:32], dots


async def _draw_picture(map_id: str, base_map: BaseMapProvider, left_out: frozenset[str]) -> tuple[bytes, list[str]]:
    """(the picture as WebP, the layers that could not be read for it)."""
    style = await get_map_style_internal(map_id, base_map, only_show_inline_sources=True,
                                         inline_s3_endpoint_url=os.environ.get("S3_ENDPOINT_URL"))
    style["sources"] = {name: source for name, source in style["sources"].items() if name not in left_out}
    style["layers"] = [layer for layer in style["layers"] if layer.get("source") not in left_out]
    drawn, unread = await render_map_internal(map_id=map_id, bbox=None, width=1200, height=630, renderer="mbgl",
                                              bgcolor="#ffffff", style_json=style, frame_on_drone=True)

    def smaller() -> bytes:
        webp = io.BytesIO()
        Image.open(io.BytesIO(drawn.body)).save(webp, format="WEBP", quality=80)
        return webp.getvalue()

    return await asyncio.to_thread(smaller), unread

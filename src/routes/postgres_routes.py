import os
import functools
import json
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from urllib.parse import urlparse
import aiohttp
from fastapi import (
    APIRouter,
    BackgroundTasks,
    HTTPException,
    status,
    Request,
    Depends,
)
from fastapi.responses import Response
from pydantic import AwareDatetime, BaseModel, Field
from src.dependencies.dag import (
    edit_layer, edit_map, forked_map_by_user, get_layer, get_map,
)
from src.services.project_people import MAP_WORK_COLUMNS, can_work_on_map
from src.dependencies.rate_limiter import heavy_limit
from src.database.models import MundiMap, MapLayer, LAYER_TYPE_RASTER, LAYER_TYPE_VECTOR
from src.dependencies.session import (
    verify_session_required,
    verify_session_optional,
    UserContext,
    external_auth_enabled,
)
from typing import Any, List, Optional
import logging
from fastapi import File, UploadFile, Form
from src.dependencies.redis_client import get_redis_client
import tempfile
from starlette.requests import ClientDisconnect
from starlette.responses import (
    JSONResponse as StarletteJSONResponse,
)
import asyncio
from src.utils import (
    get_bucket_name,
    get_async_s3_client,
    get_s3_public_endpoint_url,
    get_async_r2_client,
    get_r2_bucket_name,
    is_r2_enabled,
)
from src.structures import get_async_db_connection, async_conn
from src.tile_cache import layer_version, tile_cache
from src.fs_lru import layer_cache
from src.dependencies.base_map import BaseMapProvider, get_base_map_provider
from src.dependencies.postgis import get_postgis_provider
from src.dependencies.layer_describer import LayerDescriber, get_layer_describer
from src.dependencies.postgres_connection import (
    PostgresConnectionManager,
    get_postgres_connection_manager,
)
from typing import Callable
from opentelemetry import trace
from src.dag import DAGEditOperationResponse

# Import shared service functions
from src.services.map_service import (
    generate_id,
    validate_remote_url,
    internal_upload_layer,
    get_map_style_internal,
    render_map_internal,
)
from src.services.posthog_analytics import (
    capture_backend_event,
    capture_for_session,
    elapsed_ms,
)
from src.services.raster_zoom import default_raster_maxzoom, raster_source_minzoom
from src.services import (
    drone_first_look,
    industry,
    layer_service,
    photo_content,
    photo_context,
    photo_inspections,
    raster_display,
    stored_files,
)

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)

redis = get_redis_client()


# Upload models — imported from src.upload.models (canonical location)
from src.upload import outcomes as upload_outcomes  # noqa: E402
from src.upload.keys import NotYourUpload, check_upload_key, upload_key  # noqa: E402
from src.upload.models import (  # noqa: E402
    VectorProcessingResult,
)


# Upload preprocessing — imported from src.upload.preprocessing (canonical location)
from src.upload.preprocessing import (  # noqa: E402
    get_layer_bounds_and_metadata,
)


# Create router
router = APIRouter()


class MapCreateRequest(BaseModel):
    title: str = Field(
        default="Untitled Map", description="Display name for the new map"
    )


class MapResponse(BaseModel):
    id: str = Field(description="Unique identifier for the map")
    project_id: str = Field(
        description="ID of the project containing this map. Projects can contain multiple related maps."
    )
    title: str = Field(description="Display name of the map")
    created_on: str = Field(description="ISO timestamp when the map was created")
    map_link: str = Field(description="URL to view the map project")


class UserMapsResponse(BaseModel):
    maps: List[MapResponse]


class PhotoSetSaid(BaseModel):
    """What the screens are told of a layer of photos (photo_inspections.summary): not where they are stored."""

    photos: Optional[int] = None
    on_ground: Optional[int] = None  # none: added before 2026-12-22, when it was not counted


# mundi-public/frontendts/src/lib/types.tsx
class LayerMetadata(BaseModel):
    original_filename: Optional[str] = None
    original_format: Optional[str] = None
    converted_to: Optional[str] = None
    original_srid: Optional[int] = None
    feature_count: Optional[int] = None
    geometry_type: Optional[str] = None
    raster_value_stats_b1: Optional[dict] = None  # {min: float, max: float}
    pointcloud_anchor: Optional[dict] = None  # {lon: float, lat: float}
    pointcloud_z_range: Optional[List[float]] = None  # [min_z, max_z]
    photo_inspection: Optional[PhotoSetSaid] = None


def _filter_layer_metadata(md: Optional[dict]) -> Optional[dict]:
    if not md or not isinstance(md, dict):
        return None

    allowed_keys = {
        "original_filename",
        "original_format",
        "converted_to",
        "original_srid",
        "feature_count",
        "geometry_type",
        "raster_value_stats_b1",
        "pointcloud_anchor",
        "pointcloud_z_range",
        "photo_inspection",
    }

    out: dict = {}
    for k in allowed_keys:
        if k in md:
            out[k] = md[k]

    return LayerMetadata(**out).model_dump(exclude_none=True)


class LayerResponse(BaseModel):
    id: str
    name: str
    type: str
    metadata: Optional[LayerMetadata] = None
    bounds: Optional[List[float]] = (
        None  # [xmin, ymin, xmax, ymax] in WGS84 coordinates
    )
    geometry_type: Optional[str] = None  # point, multipoint, line, polygon, etc.
    feature_count: Optional[int] = None  # number of features in the layer
    original_srid: Optional[int] = None  # original projection EPSG code


class LayersListResponse(BaseModel):
    map_id: str
    layers: List[LayerResponse]


class LayerUploadResponse(DAGEditOperationResponse):
    id: str = Field(description="Unique identifier for the newly uploaded layer")
    name: str = Field(description="Display name of the layer as it appears in the map")
    type: str = Field(description="Layer type (vector, raster, or point_cloud)")
    url: str = Field(
        description="Direct URL to access the layer data (PMTiles for vector, COG for raster)"
    )
    message: str = Field(
        default="Layer added successfully",
        description="Status message confirming successful upload",
    )
    conversation_id: Optional[int] = Field(
        default=None, description="Chat where Sage will post the first look at an uploaded drone image"
    )


class RemoteLayerRequest(BaseModel):
    url: str = Field(description="Remote URL to the spatial data file")
    name: str = Field(description="Display name for the layer")
    source_type: str = Field(
        description="Type of remote source: 'vector', 'raster', 'sheets'"
    )
    add_layer_to_map: bool = Field(
        default=True, description="Whether to add layer to the map"
    )


# InternalLayerUploadResponse imported from src.upload.models above


class LayerRemovalResponse(DAGEditOperationResponse):
    layer_id: str
    layer_name: str
    message: str = "Layer successfully removed from map"


class PresignedUrlResponse(BaseModel):
    url: str
    expires_in_seconds: int = 3600 * 24  # Default 24 hours
    format: str


class MapUpdateRequest(BaseModel):
    basemap: Optional[str] = Field(None, description="Basemap style name")


@router.post(
    "/create",
    response_model=MapResponse,
    operation_id="create_map",
    summary="Create a new map",
)
async def create_map(
    map_request: MapCreateRequest,
    session: UserContext = Depends(verify_session_required),
):
    """Creates a new map project. Projects contain multiple map versions ("maps"),
    unattached layer data, and a history of changes to the project. Each edit will
    create a new map version.

    Accepts `title` in the request body. Returns overarching project id
    `project_id` and initial map version id `id`.

    ```py
    result = httpx.post(
        "https://app.mundi.ai/api/maps/create",
        json={"title": "Brazilian catchment areas"},
        headers={"Authorization": f"Bearer {os.environ['MUNDI_API_KEY']}"}
    ).json()

    assert result == {
        "title": "Brazilian catchment areas",
        "created_on": "2025-08-29T12:34:56.789Z",
        "map_link": "https://app.mundi.ai/project/PGJSkB1zj7fT",
        "id": "MWfqcRak59bo",
        "project_id": "PGJSkB1zj7fT"
    }
    ```
    """
    import time

    started_at = time.monotonic()
    owner_id = session.get_user_id()

    # Generate unique IDs for project and map
    project_id = generate_id(prefix="P")
    map_id = generate_id(prefix="M")

    # Connect to database
    async with get_async_db_connection() as conn:
        # With sign-in on, a project waits until its creator works in an industry (industry.current_industry) instead
        # of silently becoming agriculture; the legacy single-user mode keeps the agriculture default (audit R1-31).
        if external_auth_enabled() and not await industry.current_industry(conn, owner_id, session.get_org_id()):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                detail="Choose your industry before creating a project.")
        async with conn.transaction():
            # First create a project
            # A project belongs to one industry: the one its creator works in now (industry.industry_for_new_project).
            await conn.execute(
                """
                INSERT INTO user_mundiai_projects
                (id, owner_uuid, maps, title, industry, partner_id)
                VALUES ($1, $2, ARRAY[$3], $4, $5, $6::uuid)
                """,
                project_id,
                owner_id,
                map_id,
                map_request.title,
                await industry.industry_for_new_project(conn, owner_id, session.get_org_id()),
                session.get_org_id(),  # the organization it acts for (src.services.project_partner)
            )

            # Then insert map with data including project_id and layer_ids
            result = await conn.fetchrow(
                """
                INSERT INTO user_mundiai_maps
                (id, project_id, owner_uuid, title)
                VALUES ($1, $2, $3, $4)
                RETURNING id, title, created_on
                """,
                map_id,
                project_id,
                owner_id,
                map_request.title,
            )

        # Validate the result
        if not result:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Database operation returned no result",
            )

        # Return the created map data
        website_domain = os.environ.get("WEBSITE_DOMAIN", "https://app.mundi.ai")
        response = MapResponse(
            id=map_id,
            project_id=project_id,
            title=result["title"],
            created_on=result["created_on"].isoformat(),
            map_link=f"{website_domain}/project/{project_id}",
        )
        capture_for_session(
            "backend_map_created",
            session,
            {
                "map_id": map_id,
                "project_id": project_id,
                "duration_ms": elapsed_ms(started_at),
            },
        )
        return response


@router.get(
    "/{map_id}",
    operation_id="get_map",
)
async def get_map_route(
    request: Request,
    map: MundiMap = Depends(get_map),
    session: UserContext = Depends(verify_session_optional),
):
    # Ensure map is part of a project
    if not map.project_id:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Map is not part of a project",
        )

    async with get_async_db_connection() as conn:
        # Load project and its changelog
        project = await conn.fetchrow(
            """
            SELECT maps, map_diff_messages
            FROM user_mundiai_projects
            WHERE id = $1 AND soft_deleted_at IS NULL
            """,
            map.project_id,
        )
        if not project:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Project not found",
            )

        # Get last_edited times for maps in the project
        map_ids = project["maps"] or []
        if map_ids:
            map_edit_rows = await conn.fetch(
                """
                SELECT id, last_edited
                FROM user_mundiai_maps
                WHERE id = ANY($1)
                """,
                map_ids,
            )
            map_edit_times = {row["id"]: row["last_edited"] for row in map_edit_rows}
        else:
            map_edit_times = {}

        proj_maps = project["maps"] or []
        diff_msgs = project["map_diff_messages"] or []
        diff_msgs = diff_msgs + ["current edit"]
        changelog = []
        # Pair each diff message with its resulting map state up to current
        for msg, state in zip(diff_msgs, proj_maps):
            changelog.append(
                {
                    "message": msg,
                    "map_state": state,
                    "last_edited": map_edit_times.get(state).isoformat()
                    if state in map_edit_times
                    else None,
                }
            )

        # Get layer IDs from the map
        layer_ids = map.layers if map.layers else []

        # Load layers using the layer IDs
        layers = await conn.fetch(
            """
            SELECT layer_id AS id,
                    name,
                    type,
                    metadata,
                    bounds,
                    geometry_type,
                    feature_count
            FROM map_layers
            WHERE layer_id = ANY($1)
            ORDER BY id
            """,
            layer_ids,
        )
        # Convert Record objects to mutable dictionaries
        layers = [dict(layer) for layer in layers]
        for layer in layers:
            if layer.get("metadata") and isinstance(layer["metadata"], str):
                layer["metadata"] = json.loads(layer["metadata"])
            layer["metadata"] = _filter_layer_metadata(layer.get("metadata"))

        # Return JSON payload
        response = {
            "map_id": map.id,
            "project_id": map.project_id,
            "layers": layers,
            "changelog": changelog,
        }

        return response


@router.get(
    "/{map_id}/layers",
    operation_id="list_map_layers",
    response_model=LayersListResponse,
)
async def get_map_layers(
    map: MundiMap = Depends(get_map),
):
    async with get_async_db_connection() as conn:
        # Get all layers by their IDs using ANY() instead of f-string
        layers = await conn.fetch(
            """
            SELECT layer_id as id, name, type, metadata, bounds, geometry_type, feature_count
            FROM map_layers
            WHERE layer_id = ANY($1)
            ORDER BY id
            """,
            map.layers,
        )

        # Process metadata JSON and add feature_count for vector layers if possible
        # Convert Record objects to mutable dictionaries
        layers = [dict(layer) for layer in layers]
        for layer in layers:
            if layer["metadata"] is not None:
                # Convert metadata from JSON string to Python dict if needed
                if isinstance(layer["metadata"], str):
                    layer["metadata"] = json.loads(layer["metadata"])
            layer["metadata"] = _filter_layer_metadata(layer.get("metadata"))

            # Set feature_count from metadata if it exists
            if (
                "metadata" in layer
                and layer["metadata"]
                and "feature_count" in layer["metadata"]
            ):
                layer["feature_count"] = layer["metadata"]["feature_count"]

            # Set original_srid from metadata if it exists
            if (
                "metadata" in layer
                and layer["metadata"]
                and "original_srid" in layer["metadata"]
            ):
                layer["original_srid"] = layer["metadata"]["original_srid"]

        # Return the layers
        return LayersListResponse(map_id=map.id, layers=layers)


@router.get(
    "/{map_id}/describe",
    operation_id="get_map_description",
)
async def get_map_description(
    request: Request,
    map_id: str,
    session: UserContext = Depends(verify_session_required),
    postgis_provider: Callable = Depends(get_postgis_provider),
    layer_describer: LayerDescriber = Depends(get_layer_describer),
    connection_manager: PostgresConnectionManager = Depends(
        get_postgres_connection_manager
    ),
):
    async with get_async_db_connection(user_id=session.get_user_id()) as conn:
        # First check if the map exists and is accessible
        map_result = await conn.fetchrow(
            f"""
            SELECT m.id, m.title, m.description, m.project_id, {MAP_WORK_COLUMNS}
            FROM user_mundiai_maps m
            JOIN user_mundiai_projects p ON p.id = m.project_id
            WHERE m.id = $1 AND m.soft_deleted_at IS NULL
            """,
            map_id,
        )
        if not map_result:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Map not found"
            )

        # Sage reads this before every answer: the map's owner and the project's editors may
        if not can_work_on_map(map_result, session.get_user_id()):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only the map's owner and the project's editors can read the map description",
            )
        # Auto-provision the internal Rwanda PostGIS connection so Sage
        # always sees it and can create layers from admin boundary tables.
        from src.routes.message_routes import _ensure_rwanda_postgis_connection
        await _ensure_rwanda_postgis_connection(
            conn, map_result["project_id"], str(map_result["owner_uuid"]),
        )

        content = []
        # Get PostgreSQL connections for this map's project with documentation
        postgres_connections = await conn.fetch(
            """
            SELECT
                ppc.id,
                ppc.connection_uri,
                ppc.connection_name,
                pps.friendly_name,
                pps.summary_md,
                pps.generated_at
            FROM project_postgres_connections ppc
            JOIN user_mundiai_maps m ON ppc.project_id = m.project_id
            LEFT JOIN project_postgres_summary pps ON ppc.id = pps.connection_id
            WHERE m.id = $1 AND ppc.soft_deleted_at IS NULL
            ORDER BY ppc.connection_name, pps.generated_at DESC
            """,
            map_id,
        )

        # Add PostgreSQL connection documentation and tables to content
        seen_connections = set()
        for connection in postgres_connections:
            # Only show the most recent documentation for each connection
            if connection["id"] in seen_connections:
                continue

            content.append(f"<PostGISConnection id={connection['id']}>")
            seen_connections.add(connection["id"])

            connection_name = (
                connection["friendly_name"]
                or connection["connection_name"]
                or "Loading..."
            )
            content.append(
                f'\n## PostGIS "{connection_name}" (ID {connection["id"]})\n'
            )

            # Add documentation if available
            if connection["summary_md"]:
                content.append("<SchemaSummary>")
                content.append(connection["summary_md"])
                content.append("</SchemaSummary>")
            else:
                content.append(
                    "No documentation available for this database connection."
                )

            # Also add live table information
            try:
                tables = await postgis_provider.get_tables_by_connection_id(
                    connection["id"], connection_manager
                )
                content.append("\n**Available Tables:** " + tables)
            except Exception:
                content.append("\nException while connecting to database.")
            content.append(f"</PostGISConnection id={connection['id']}>")

        # Batch-fetch all layers with their active styles in ONE query
        # (avoids N+1: previously each layer triggered 3 separate queries)
        layers_with_styles = await conn.fetch(
            """
            SELECT ml.layer_id, ml.name, ml.type, ml.metadata, ml.bounds,
                   ml.geometry_type, ml.created_on, ml.last_edited,
                   ml.feature_count, ml.s3_key, ml.remote_url,
                   ml.postgis_query, ml.postgis_connection_id,
                   ls.style_json, ls.style_id
            FROM map_layers ml
            JOIN user_mundiai_maps m ON ml.layer_id = ANY(m.layers)
            LEFT JOIN map_layer_styles mls
                ON mls.layer_id = ml.layer_id AND mls.map_id = m.id
            LEFT JOIN layer_styles ls ON mls.style_id = ls.style_id
            WHERE m.id = $1
            ORDER BY ml.name
            """,
            map_id,
        )

        # Generate comprehensive description
        content.append(f"# Map: {map_result['title']}\n")

        if map_result["description"]:
            content.append(f"{map_result['description']}\n")

        # Build layer descriptions in parallel using pre-loaded data
        # (no per-layer DB calls — ownership already verified at map level)
        layer_descriptions = await asyncio.gather(*[
            layer_describer.describe_layer(row["layer_id"], dict(row))
            for row in layers_with_styles
        ])

        for row, layer_description in zip(layers_with_styles, layer_descriptions):
            content.append(f"<{row['layer_id']}>")
            content.append(layer_description)
            # Append style info from pre-loaded JOIN data
            if row["style_id"]:
                style_section = f"\n## Style ID ({row['style_id']})\n"
                style_section += "```json\n"
                style_json = row["style_json"]
                if isinstance(style_json, str):
                    style_section += style_json
                else:
                    style_section += json.dumps(style_json)
                style_section += "\n```"
                content.append(style_section)
            content.append(f"</{row['layer_id']}>")

        # Join all content and return as plain text response
        response_content = "\n".join(content)

        return Response(
            content=response_content,
            media_type="text/plain",
            headers={
                "Content-Disposition": f'attachment; filename="{map_result["title"]}_description.txt"',
            },
        )


@router.get(
    "/{map_id}/style.json",
    operation_id="get_map_stylejson",
    response_class=StarletteJSONResponse,
)
async def get_map_style(
    request: Request,
    map: MundiMap = Depends(get_map),
    only_show_inline_sources: bool = False,
    override_layers: Optional[str] = None,
    basemap: Optional[str] = None,
    base_map: BaseMapProvider = Depends(get_base_map_provider),
):
    return await get_map_style_internal(
        str(map.id), base_map, only_show_inline_sources, override_layers, basemap
    )


# ── Paint override persistence (choropleth, color, opacity) ─────────────


class PaintOverridePayload(BaseModel):
    opacity: Optional[float] = None
    color: Optional[str] = None
    choroplethExpression: Optional[list] = None
    choroplethColumn: Optional[str] = None


@router.patch(
    "/{map_id}/layer/{layer_id}/overrides",
    operation_id="upsert_layer_paint_overrides",
    summary="Persist paint overrides (choropleth, color, opacity) for a layer on a map",
)
async def upsert_paint_overrides(
    map_id: str,
    layer_id: str,
    payload: PaintOverridePayload,
    map: MundiMap = Depends(edit_map),
):
    data = payload.model_dump(exclude_none=True)
    if not data:
        return {"ok": True}

    async with get_async_db_connection() as conn:
        # Merge new keys into existing overrides (if any)
        existing = await conn.fetchval(
            "SELECT overrides_json FROM layer_paint_overrides WHERE map_id = $1 AND layer_id = $2",
            map_id,
            layer_id,
        )
        merged = json.loads(existing) if existing else {}
        merged.update(data)

        await conn.execute(
            """
            INSERT INTO layer_paint_overrides (map_id, layer_id, overrides_json, updated_at)
            VALUES ($1, $2, $3, NOW())
            ON CONFLICT (map_id, layer_id)
            DO UPDATE SET overrides_json = $3, updated_at = NOW()
            """,
            map_id,
            layer_id,
            json.dumps(merged),
        )
    return {"ok": True}


@router.get(
    "/{map_id}/layer-overrides",
    operation_id="get_all_layer_paint_overrides",
    summary="Get all persisted paint overrides for every layer on a map",
)
async def get_all_paint_overrides(
    map_id: str,
    map: MundiMap = Depends(get_map),
):
    async with get_async_db_connection() as conn:
        rows = await conn.fetch(
            "SELECT layer_id, overrides_json FROM layer_paint_overrides WHERE map_id = $1",
            map_id,
        )
    result = {}
    for row in rows:
        parsed = json.loads(row["overrides_json"]) if isinstance(row["overrides_json"], str) else row["overrides_json"]
        result[row["layer_id"]] = parsed
    return result


@router.post(
    "/{original_map_id}/layers",
    response_model=LayerUploadResponse,
    operation_id="upload_layer_to_map",
    summary="Upload file as layer",
)
@heavy_limit
async def upload_layer(
    request: Request,
    original_map_id: str,
    forked_map: MundiMap = Depends(forked_map_by_user),
    file: UploadFile = File(...),
    layer_name: str = Form(None),
    add_layer_to_map: bool = Form(True),
    session: UserContext = Depends(verify_session_required),
):
    """Uploads spatial data, processes it, and adds it as a layer to the specified map.

    Supported formats:
    - Vector: Shapefile (as .zip), GeoJSON, GeoPackage, FlatGeobuf
    - Raster: GeoTIFF, DEM
    - [Point cloud](/guides/visualizing-point-clouds-las-laz/): LAZ, LAS

    Once uploaded, Mundi transforms, reprojects, styles, and creates optimized formats for display in the browser.
    Vector data is converted to [PMTiles](https://docs.protomaps.com/pmtiles/) while raster data is converted to
    [cloud-optimized GeoTIFFs](https://cogeo.org/). Point cloud data is compressed to LAZ 1.3.

    Returns the new layer details including its unique layer ID. The layer can optionally not be added to the map,
    but will be faster to add to an existing map later.

    ```py
    with open("brazil_watersheds.gpkg", "rb") as f:
        # project ID is PGJSkB1zj7fT, previous map ID is M4NzE8rk4FZS
        result = httpx.post(
            f"https://app.mundi.ai/api/maps/M4NzE8rk4FZS/layers",
            files={"file": ("brazil_watersheds.gpkg", f, "application/octet-stream")},
            data={"layer_name": "Amazon Basin Watersheds", "add_layer_to_map": True},
            headers={"Authorization": f"Bearer {os.environ['MUNDI_API_KEY']}"}
        ).json()

    assert result["name"] == "Amazon Basin Watersheds"
    assert result["dag_child_map_id"] == "M4NzE8rk4FZS"
    # use result["dag_child_map_id"] as the new map id, and view this new uploaded layer
    # by navigating to https://app.mundi.ai/project/PGJSkB1zj7fT/M4NzE8rk4FZS
    subprocess.run(["open", "https://app.mundi.ai/project/PGJSkB1zj7fT/M4NzE8rk4FZS"])
    ```
    """
    try:
        import time
        start_time = time.time()
        logger.info(f"Upload started: file={file.filename}, user={session.get_user_id()}")

        layer_result = await internal_upload_layer(
            map_id=forked_map.id,
            file=file,
            layer_name=layer_name,
            add_layer_to_map=add_layer_to_map,
            user_id=session.get_user_id(),
            project_id=forked_map.project_id,
        )

        elapsed = time.time() - start_time
        logger.info(f"Upload completed in {elapsed:.2f}s: layer={layer_result.id if layer_result else None}")
        assert layer_result is not None

        return LayerUploadResponse(
            dag_child_map_id=forked_map.id,
            dag_parent_map_id=original_map_id,
            id=layer_result.id,
            name=layer_result.name,
            type=layer_result.type,
            url=layer_result.url,
            message=layer_result.message,
        )
    except HTTPException:
        raise  # Let FastAPI handle HTTP exceptions normally
    except Exception as e:
        import traceback
        elapsed = time.time() - start_time
        tb = traceback.format_exc()
        logger.error(
            f"Upload failed after {elapsed:.2f}s for file={file.filename}: {str(e)}\n"
            f"Traceback:\n{tb}"
        )
        raise HTTPException(
            status_code=500,
            detail="Upload failed due to an internal error",
        )


class PresignUploadResponse(DAGEditOperationResponse):
    """Response for the presign endpoint — gives the browser a URL to PUT directly to S3."""
    upload_url: str = Field(description="Presigned PUT URL for direct browser upload to S3")
    s3_key: str = Field(description="S3 object key where the file will be stored")
    layer_id: str = Field(description="Pre-allocated layer ID")


class TakenHere(BaseModel):
    """Where a phone was when a person took one of the uploaded photos in Ingabe (its browser leaves it out of the photo).
    A photo can have several: the phone is surer from one moment to the next."""
    filename: str = Field(max_length=255, description="The photo's")
    lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    lon: float = Field(ge=-180, le=180, allow_inf_nan=False)
    error_m: float = Field(gt=0, allow_inf_nan=False, description="How far off that may be, in metres")
    at: AwareDatetime = Field(description="When the phone was there")


class CompleteUploadRequest(BaseModel):
    """Request body for the upload-complete endpoint."""
    s3_key: str = Field(description="S3 key where the file was uploaded")
    layer_id: str = Field(description="Layer ID returned by presign")
    filename: str = Field(description="Original filename (used for format detection)")
    layer_name: Optional[str] = Field(default=None, description="Display name for the layer")
    add_layer_to_map: bool = Field(default=True)
    conversation_id: Optional[int] = Field(
        default=None, description="Chat open in the browser; the drone first look is posted there"
    )
    taken_here: List[TakenHere] = Field(default_factory=list, max_length=20 * photo_inspections.MAX_PHOTOS)


@router.post(
    "/{original_map_id}/upload-presign",
    response_model=PresignUploadResponse,
    operation_id="presign_layer_upload",
    summary="Get presigned URL for direct S3 upload",
)
async def presign_layer_upload(
    original_map_id: str,
    filename: str,
    forked_map: MundiMap = Depends(forked_map_by_user),
    session: UserContext = Depends(verify_session_required),
):
    """Return a presigned PUT URL so the browser can upload directly to S3.

    This bypasses the server for large files, avoiding Render's 30-second
    proxy timeout. After the browser finishes uploading, call
    ``POST /{map_id}/upload-complete`` to finalise processing.
    """
    user_id = session.get_user_id()
    file_ext = os.path.splitext(filename)[1].lower() or ".bin"
    layer_id = generate_id(prefix="L")
    s3_key = upload_key(user_id, forked_map.project_id, layer_id, file_ext)

    s3_client, bucket_name = await _get_browser_upload_presign_client_and_bucket()
    upload_url = await s3_client.generate_presigned_url(
        "put_object",
        Params={"Bucket": bucket_name, "Key": s3_key},
        ExpiresIn=3600,
    )

    return PresignUploadResponse(
        dag_child_map_id=forked_map.id,
        dag_parent_map_id=original_map_id,
        upload_url=upload_url,
        s3_key=s3_key,
        layer_id=layer_id,
    )


class MultipartInitResponse(DAGEditOperationResponse):
    upload_id: str
    s3_key: str
    layer_id: str
    part_size: int
    total_parts: int


class MultipartPresignRequest(BaseModel):
    s3_key: str
    upload_id: str
    part_numbers: List[int]


class MultipartPresignResponse(BaseModel):
    urls: dict[int, str]


class MultipartCompletePartInfo(BaseModel):
    part_number: int
    etag: str


class MultipartCompleteRequest(BaseModel):
    s3_key: str
    upload_id: str
    parts: List[MultipartCompletePartInfo]
    layer_id: str
    filename: str
    layer_name: Optional[str] = None
    add_layer_to_map: bool = True


class MultipartPartUploadResponse(BaseModel):
    etag: str
    part_number: int


class MultipartStatusResponse(BaseModel):
    exists: bool
    parts: List[MultipartCompletePartInfo]


MULTIPART_CHUNK_SIZE = 10 * 1024 * 1024  # 10 MB
_CLIENT_CLOSED_REQUEST = 499  # nginx's status for it; nobody receives it, it keeps the request out of the 5xx counts


def _use_r2_transit() -> bool:
    """R2 transit upload path is enabled when STORAGE_TIER=r2-transit AND
    R2 credentials are configured. Falls back to MinIO direct otherwise."""
    return os.environ.get("STORAGE_TIER") == "r2-transit" and is_r2_enabled()


async def _get_upload_client_and_bucket():
    """Returns the (client, bucket) tuple to use for the upload path:
    R2 if r2-transit enabled, otherwise MinIO."""
    if _use_r2_transit():
        return await get_async_r2_client(), get_r2_bucket_name()
    return await get_async_s3_client(), get_bucket_name()


async def _get_browser_upload_presign_client_and_bucket():
    """Client used only for browser-facing presigned upload URLs."""
    if _use_r2_transit():
        return await get_async_r2_client(), get_r2_bucket_name()
    return (
        await get_async_s3_client(endpoint_url=get_s3_public_endpoint_url()),
        get_bucket_name(),
    )


async def _r2_delete_object(s3_key: str):
    """Best-effort delete of a transit object from R2 after MinIO mirror.

    R2 has a 1-day lifecycle policy as the safety net, so failures here are
    logged but not fatal — orphaned objects get GC'd within 24h regardless.
    """
    try:
        r2_client = await get_async_r2_client()
        r2_bucket = get_r2_bucket_name()
        await r2_client.delete_object(Bucket=r2_bucket, Key=s3_key)
        logger.info("R2 transit cleanup: deleted %s", s3_key)
    except Exception as e:
        logger.warning(
            "R2 transit cleanup failed for %s (lifecycle GC will handle): %s",
            s3_key, e,
        )


def _own_upload(s3_key: str, session: UserContext, *, project_id: Optional[str] = None,
                layer_id: Optional[str] = None) -> None:
    """403 unless `s3_key` is the caller's own upload (of this project and layer when given)."""
    try:
        check_upload_key(s3_key, session.get_user_id(), project_id=project_id, layer_id=layer_id)
    except NotYourUpload as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))


@router.post(
    "/{original_map_id}/upload-multipart-init",
    response_model=MultipartInitResponse,
    operation_id="init_multipart_upload",
    summary="Initiate S3 multipart upload for large files",
)
async def init_multipart_upload(
    original_map_id: str,
    filename: str,
    file_size: int,
    forked_map: MundiMap = Depends(forked_map_by_user),
    session: UserContext = Depends(verify_session_required),
):
    import time

    started_at = time.monotonic()
    user_id = session.get_user_id()
    file_ext = os.path.splitext(filename)[1].lower() or ".bin"
    layer_id = generate_id(prefix="L")
    s3_key = upload_key(user_id, forked_map.project_id, layer_id, file_ext)

    total_parts = max(1, -(-file_size // MULTIPART_CHUNK_SIZE))  # ceil division

    s3_client, bucket_name = await _get_upload_client_and_bucket()
    resp = await s3_client.create_multipart_upload(Bucket=bucket_name, Key=s3_key)
    upload_id = resp["UploadId"]

    response = MultipartInitResponse(
        dag_child_map_id=forked_map.id,
        dag_parent_map_id=original_map_id,
        upload_id=upload_id,
        s3_key=s3_key,
        layer_id=layer_id,
        part_size=MULTIPART_CHUNK_SIZE,
        total_parts=total_parts,
    )
    capture_for_session(
        "backend_upload_multipart_initialized",
        session,
        {
            "map_id": forked_map.id,
            "project_id": forked_map.project_id,
            "layer_id": layer_id,
            "file_ext": file_ext,
            "file_size_bytes": file_size,
            "part_size_bytes": MULTIPART_CHUNK_SIZE,
            "total_parts": total_parts,
            "duration_ms": elapsed_ms(started_at),
            "storage_tier": os.environ.get("STORAGE_TIER", "minio"),
        },
    )
    return response


@router.post(
    "/{map_id}/upload-multipart-presign",
    response_model=MultipartPresignResponse,
    operation_id="presign_multipart_parts",
    summary="Get presigned URLs for multipart upload parts",
)
async def presign_multipart_parts(
    map_id: str,
    body: MultipartPresignRequest,
    session: UserContext = Depends(verify_session_required),
):
    _own_upload(body.s3_key, session)
    s3_client, bucket_name = await _get_browser_upload_presign_client_and_bucket()

    urls = {}
    for part_num in body.part_numbers:
        url = await s3_client.generate_presigned_url(
            "upload_part",
            Params={
                "Bucket": bucket_name,
                "Key": body.s3_key,
                "UploadId": body.upload_id,
                "PartNumber": part_num,
            },
            ExpiresIn=3600,
        )
        urls[part_num] = url

    return MultipartPresignResponse(urls=urls)


@router.put(
    "/{map_id}/upload-multipart-part",
    response_model=MultipartPartUploadResponse,
    operation_id="upload_multipart_part",
    summary="Upload one multipart chunk through the backend",
)
async def upload_multipart_part(
    map_id: str,
    upload_id: str,
    s3_key: str,
    part_number: int,
    request: Request,
    session: UserContext = Depends(verify_session_required),
):
    """Upload a single multipart chunk without exposing MinIO to the browser.

    Local MinIO images do not reliably support browser CORS for direct PUTs.
    Keeping chunks small lets the backend proxy this path while preserving
    progress, retry, and resume semantics for large drone rasters.
    """
    if part_number < 1:
        raise HTTPException(status_code=400, detail="part_number must be >= 1")
    _own_upload(s3_key, session)

    try:
        body = await request.body()
    except ClientDisconnect:
        # The person's connection dropped or the page closed; the browser sends the part again. Not a server fault.
        return Response(status_code=_CLIENT_CLOSED_REQUEST)
    if not body:
        raise HTTPException(status_code=400, detail="Empty upload part")

    s3_client, bucket_name = await _get_upload_client_and_bucket()
    resp = await s3_client.upload_part(
        Bucket=bucket_name,
        Key=s3_key,
        UploadId=upload_id,
        PartNumber=part_number,
        Body=body,
    )
    return MultipartPartUploadResponse(
        etag=resp["ETag"].replace('"', ""),
        part_number=part_number,
    )


@router.get(
    "/{map_id}/upload-multipart-status",
    response_model=MultipartStatusResponse,
    operation_id="get_multipart_upload_status",
    summary="List parts S3 has confirmed for an in-progress multipart upload",
)
async def get_multipart_upload_status(
    map_id: str,
    upload_id: str,
    s3_key: str,
    session: UserContext = Depends(verify_session_required),
):
    """Returns the parts S3 has actually received for a given multipart upload.
    Used by the frontend to resume an interrupted upload — localStorage is just
    a hint, S3 is the source of truth. If the upload was aborted or expired,
    returns exists=false so the client can clear its local state.
    """
    _own_upload(s3_key, session)
    s3_client, bucket_name = await _get_upload_client_and_bucket()

    try:
        parts: List[MultipartCompletePartInfo] = []
        next_marker = 0
        while True:
            kwargs = {"Bucket": bucket_name, "Key": s3_key, "UploadId": upload_id}
            if next_marker:
                kwargs["PartNumberMarker"] = next_marker
            resp = await s3_client.list_parts(**kwargs)
            for p in resp.get("Parts", []):
                parts.append(
                    MultipartCompletePartInfo(
                        part_number=p["PartNumber"],
                        etag=p["ETag"].replace('"', ""),
                    )
                )
            if resp.get("IsTruncated"):
                next_marker = resp["NextPartNumberMarker"]
            else:
                break
        return MultipartStatusResponse(exists=True, parts=parts)
    except Exception as e:
        msg = str(e)
        if "NoSuchUpload" in msg or "404" in msg:
            return MultipartStatusResponse(exists=False, parts=[])
        raise


@router.post(
    "/{map_id}/upload-multipart-complete",
    response_model=dict,
    operation_id="complete_multipart_upload",
    summary="Complete S3 multipart upload",
)
async def complete_multipart_upload(
    map_id: str,
    body: MultipartCompleteRequest,
    session: UserContext = Depends(verify_session_required),
):
    import time

    started_at = time.monotonic()
    _own_upload(body.s3_key, session, layer_id=body.layer_id)
    s3_client, bucket_name = await _get_upload_client_and_bucket()

    parts = [
        {"PartNumber": p.part_number, "ETag": p.etag}
        for p in sorted(body.parts, key=lambda x: x.part_number)
    ]

    await s3_client.complete_multipart_upload(
        Bucket=bucket_name,
        Key=body.s3_key,
        UploadId=body.upload_id,
        MultipartUpload={"Parts": parts},
    )

    capture_for_session(
        "backend_upload_multipart_completed",
        session,
        {
            "map_id": map_id,
            "layer_id": body.layer_id,
            "part_count": len(parts),
            "file_ext": os.path.splitext(body.filename)[1].lower() or ".bin",
            "duration_ms": elapsed_ms(started_at),
            "storage_tier": os.environ.get("STORAGE_TIER", "minio"),
        },
    )
    return {
        "status": "assembled",
        "s3_key": body.s3_key,
        "layer_id": body.layer_id,
        "filename": body.filename,
    }


def _is_already_cog(path: str) -> bool:
    """Heuristic COG check: tiled GeoTIFF with overviews.

    Strict COG validation would also verify IFD ordering and ghost-area layout,
    but rio-tiler tolerates lenient COGs. Worst case: a borderline file gets
    treated as COG and tiles render slightly slower (more HTTP range requests).
    Best case: user converts locally with `gdal_translate -of COG -co COMPRESS=WEBP`
    and we skip the server-side gdalwarp pass entirely.
    """
    try:
        import rasterio
        with rasterio.open(path) as ds:
            if ds.driver != "GTiff":
                return False
            if not ds.profile.get("tiled", False):
                return False
            if not ds.overviews(1):
                return False
            return True
    except Exception:
        return False


def _raster_epsg(path: str) -> int | None:
    """Return the raster CRS EPSG code when rasterio can identify it."""
    try:
        import rasterio
        with rasterio.open(path) as ds:
            if not ds.crs:
                return None
            return ds.crs.to_epsg()
    except Exception:
        return None


def _epsg_from_srs(srs: str) -> int | None:
    if not srs:
        return None
    value = srs.strip().upper()
    if value.startswith("EPSG:"):
        value = value.split(":", 1)[1]
    try:
        return int(value)
    except ValueError:
        return None


async def _set_layer_cog_status(
    layer_id: str,
    status: str,
    *,
    detail: str | None = None,
    error: str | None = None,
    cog_key: str | None = None,
    cog_source: str | None = None,
    cog_srs: str | None = None,
) -> dict:
    """Persist background COG worker state so upload UIs don't wait blindly."""
    async with get_async_db_connection() as conn:
        row = await conn.fetchrow(
            "SELECT metadata FROM map_layers WHERE layer_id = $1",
            layer_id,
        )
        metadata = {}
        if row and row["metadata"]:
            metadata = json.loads(row["metadata"]) if isinstance(row["metadata"], str) else dict(row["metadata"])

        metadata["cog_status"] = status
        metadata["cog_status_detail"] = detail or {
            "generating": "Optimizing raster tiles",
            "ready": "Optimized raster tiles ready",
            "failed": "Raster tile optimization failed",
        }.get(status, status)
        metadata["cog_status_updated_at"] = datetime.now(timezone.utc).isoformat()

        if cog_key:
            metadata["cog_key"] = cog_key
        if cog_source:
            metadata["cog_source"] = cog_source
        if cog_srs:
            metadata["cog_srs"] = cog_srs

        if error:
            metadata["cog_error"] = error[-2000:]
        elif status != "failed":
            metadata.pop("cog_error", None)

        await conn.execute(
            "UPDATE map_layers SET metadata = $1, last_edited = CURRENT_TIMESTAMP WHERE layer_id = $2",
            json.dumps(metadata),
            layer_id,
        )
        if status == "ready":
            await tile_cache.invalidate_layer(layer_id)
        return metadata


def _truthy_env(name: str, default: str = "0") -> bool:
    return os.environ.get(name, default).strip().lower() in {"1", "true", "yes", "on"}


def _tile_xy_from_lonlat(lon: float, lat: float, z: int) -> tuple[int, int]:
    import math

    lat = max(-85.05112878, min(85.05112878, lat))
    n = 1 << z
    x = int((lon + 180.0) / 360.0 * n)
    lat_rad = math.radians(lat)
    y = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return max(0, min(n - 1, x)), max(0, min(n - 1, y))


async def _prewarm_raster_tiles_after_cog(
    layer_id: str,
    cog_key: str,
    metadata: dict,
    bounds: list | tuple | None,
    edited: datetime | None,
) -> None:
    """Render a tiny center grid once so the first map view is not cold. `edited` is the layer's last_edited as the
    step that made `cog_key` its photo wrote it: the tiles are kept under that version, the one the first view reads,
    and never under a later one, which may show another photo."""
    if edited is None:
        return  # the layer was deleted meanwhile
    if not _truthy_env("RASTER_COG_PREWARM_TILES", "1"):
        return
    if raster_display.colour_ramped(metadata):
        return  # rio-tiler draws these with the colour ramp; the tile engine asked here would draw them grey
    if str(metadata.get("cog_srs", "")).upper() not in {"EPSG:3857", "3857"}:
        return
    if not bounds or len(bounds) != 4:
        return

    engine_url = os.environ.get("RASTER_TILE_ENGINE_URL", "").strip().rstrip("/")
    if not engine_url:
        return

    try:
        west, south, east, north = [float(v) for v in bounds]
    except (TypeError, ValueError):
        return

    maxzoom = default_raster_maxzoom()
    prewarm_zoom = max(raster_source_minzoom(metadata, bounds), min(maxzoom, 18))
    if "raster_prewarm_zoom" in metadata:
        try:
            prewarm_zoom = int(metadata["raster_prewarm_zoom"])
        except (TypeError, ValueError):
            pass
    prewarm_zoom = max(0, min(22, prewarm_zoom))

    center_lon = (west + east) / 2.0
    center_lat = (south + north) / 2.0
    cx, cy = _tile_xy_from_lonlat(center_lon, center_lat, prewarm_zoom)
    bands = raster_display.engine_bands(metadata, optimized=True)
    asset_url = f"/vsis3/{get_bucket_name()}/{cog_key}"
    version = layer_version(edited)

    try:
        import httpx

        started = asyncio.get_running_loop().time()
        warmed = 0
        async with httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=2.0)) as client:
            for dx, dy in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1)):
                x, y = cx + dx, cy + dy
                if x < 0 or y < 0 or x >= (1 << prewarm_zoom) or y >= (1 << prewarm_zoom):
                    continue
                resp = await client.get(
                    f"{engine_url}/tiles/{prewarm_zoom}/{x}/{y}.png",
                    params={"url": asset_url, "layer_id": layer_id, "bands": bands},
                )
                if resp.status_code == 200 and resp.content:
                    tile = await raster_display.MAP_TILE.from_drawn(resp.content, metadata)
                    await tile_cache.put(layer_id, prewarm_zoom, x, y, tile, fmt=raster_display.MAP_TILE.cache_fmt,
                                         version=version)
                    warmed += 1
        elapsed = asyncio.get_running_loop().time() - started
        logger.info(
            "Raster tile prewarm complete for %s zoom=%s warmed=%s elapsed=%.2fs",
            layer_id, prewarm_zoom, warmed, elapsed,
        )
    except Exception:
        logger.warning("Raster tile prewarm failed for %s (non-fatal)", layer_id, exc_info=True)


async def _point_layer_at_cog(conn, layer_id: str, cog_key: str, cog_srs: str | None, source: str,
                              extra: dict[str, Any]) -> None:
    """Make a layer use an optimised photo that already exists. Plots, surveys and spots are kept per optimised
    photo (photo_plots.photo_key), so the layer gets every analysis already made for it at no cost."""
    row = await conn.fetchrow("SELECT metadata, bounds FROM map_layers WHERE layer_id = $1", layer_id)
    metadata = (row["metadata"] if row else None) or {}
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
    metadata.update(extra)
    metadata["cog_key"] = cog_key
    metadata["cog_srs"] = cog_srs or "EPSG:3857"
    metadata["cog_source"] = source
    metadata["cog_status"] = "ready"
    metadata["cog_status_detail"] = "Reused existing optimized raster tiles"
    metadata["cog_status_updated_at"] = datetime.now(timezone.utc).isoformat()
    metadata.pop("cog_error", None)
    edited = await conn.fetchval(
        "UPDATE map_layers SET metadata = $1, last_edited = CURRENT_TIMESTAMP WHERE layer_id = $2 RETURNING last_edited",
        json.dumps(metadata),
        layer_id,
    )
    await tile_cache.invalidate_layer(layer_id)
    await _prewarm_raster_tiles_after_cog(layer_id, cog_key, metadata, row["bounds"] if row else None, edited)


async def _background_generate_cog(
    layer_id: str,
    s3_key: str,
    local_seed_path: str | None = None,
    cleanup_dir: str | None = None,
):
    """Generate COG in the background after upload-complete returns.

    Downloads the raw raster from S3, converts to COG via gdalwarp subprocess,
    uploads the COG, and updates the layer metadata with the cog_key.

    Fast path: if the uploaded file is already a COG (user converted locally
    with `gdal_translate -of COG`), we skip gdalwarp and just server-side-copy
    the object to the canonical cog_key. Saves several minutes per file plus
    the temp-disk usage of an unnecessary re-encode.
    """
    from src.structures import get_async_db_connection
    import shutil
    import time

    started_at = time.monotonic()
    bucket_name = get_bucket_name()
    # Reuse happens only for byte-identical uploads (photo_content, below). A name-and-size guess used to run
    # here; it could attach another partner's different photo (audit 2026-10-09, R1-6).

    tmp_dir = cleanup_dir or tempfile.mkdtemp()
    keep_original = None  # set once the uploaded file was read
    try:
        await _set_layer_cog_status(
            layer_id,
            "generating",
            detail="Preparing optimized raster tiles",
        )
        target_srs = os.environ.get("RASTER_COG_TARGET_SRS", "EPSG:3857").strip()
        target_epsg = _epsg_from_srs(target_srs)
        file_ext = os.path.splitext(s3_key)[1] or ".tif"
        local_input = local_seed_path if local_seed_path and os.path.exists(local_seed_path) else os.path.join(tmp_dir, f"{layer_id}{file_ext}")
        local_cog = os.path.join(tmp_dir, f"{layer_id}.cog.tif")

        s3 = await get_async_s3_client(signature_version="s3v4")
        if local_seed_path and os.path.exists(local_seed_path):
            logger.info("Background COG: reusing upload-complete local file for %s (size=%d bytes)", layer_id, os.path.getsize(local_input))
        else:
            logger.info("Background COG: downloading %s/%s for %s", bucket_name, s3_key, layer_id)
            await _set_layer_cog_status(
                layer_id,
                "generating",
                detail="Downloading uploaded raster for optimization",
            )
            await s3.download_file(bucket_name, s3_key, local_input)
            logger.info("Background COG: download complete for %s (size=%d bytes)", layer_id, os.path.getsize(local_input))

        # Same bytes uploaded before (any name, any partner): share that optimised photo and all its analyses.
        content_sha = await asyncio.to_thread(stored_files.file_sha256, local_input)
        keep_original = functools.partial(photo_content.keep_one_original, s3, bucket_name, s3_key, content_sha,
                                          os.path.getsize(local_input))
        same = await photo_content.find(s3, bucket_name, content_sha, target_srs)
        if same:
            async with get_async_db_connection() as conn:
                await _point_layer_at_cog(conn, layer_id, same["cog_key"], same.get("cog_srs"), "same_content",
                                          {"content_sha256": content_sha})
            logger.info("Background COG: %s has the same content as %s; reusing it", layer_id, same["cog_key"])
            capture_backend_event(
                "backend_cog_generation_completed",
                properties={"layer_id": layer_id, "duration_ms": elapsed_ms(started_at), "cog_source": "same_content"},
            )
            return
        source_epsg = _raster_epsg(local_input)

        # Fast path: already a COG. Server-side copy to canonical key, skip gdalwarp.
        if _is_already_cog(local_input) and (not target_epsg or source_epsg == target_epsg):
            cog_key = f"cog/layer/{layer_id}.cog.tif"
            logger.info("Background COG: input %s already COG-shaped, copying to %s without re-encode", layer_id, cog_key)
            await s3.copy_object(
                Bucket=bucket_name,
                CopySource={"Bucket": bucket_name, "Key": s3_key},
                Key=cog_key,
            )
            async with get_async_db_connection() as conn:
                row = await conn.fetchrow("SELECT metadata, bounds FROM map_layers WHERE layer_id = $1", layer_id)
                metadata = {}
                if row and row["metadata"]:
                    import json as _json
                    metadata = _json.loads(row["metadata"]) if isinstance(row["metadata"], str) else dict(row["metadata"])
                metadata["cog_key"] = cog_key
                metadata["content_sha256"] = content_sha
                metadata["cog_source"] = "client_provided"
                metadata["cog_status"] = "ready"
                metadata["cog_status_detail"] = "Optimized raster tiles ready"
                metadata["cog_status_updated_at"] = datetime.now(timezone.utc).isoformat()
                metadata.pop("cog_error", None)
                if source_epsg:
                    metadata["cog_srs"] = f"EPSG:{source_epsg}"
                edited = await conn.fetchval(
                    "UPDATE map_layers SET metadata = $1, last_edited = CURRENT_TIMESTAMP WHERE layer_id = $2 "
                    "RETURNING last_edited",
                    json.dumps(metadata), layer_id,
                )
            await tile_cache.invalidate_layer(layer_id)
            await photo_content.remember(s3, bucket_name, content_sha, target_srs, cog_key, metadata.get("cog_srs"))
            logger.info("Background COG fast-path complete for %s", layer_id)
            await _prewarm_raster_tiles_after_cog(layer_id, cog_key, metadata, row["bounds"] if row else None, edited)
            capture_backend_event(
                "backend_cog_generation_completed",
                properties={
                    "layer_id": layer_id,
                    "duration_ms": elapsed_ms(started_at),
                    "cog_source": "client_provided",
                    "source_epsg": source_epsg,
                },
            )
            return

        # Always use gdalwarp subprocess for COG generation.
        # The in-process Dask/rasterio path can segfault on multi-band rasters,
        # killing the uvicorn worker.  A subprocess crash is isolated.
        # BIGTIFF=YES is required for outputs > 4 GB (drone orthos with overview
        # pyramids routinely exceed Classic TIFF's 32-bit offset limit).
        gdalwarp_cmd = [
            "gdalwarp",
        ]
        if target_srs:
            gdalwarp_cmd.extend(["-t_srs", target_srs])
        gdalwarp_cmd.extend([
            "-of", "COG",
            "-co", "BIGTIFF=YES",
            "-co", "BLOCKSIZE=512",
            "-co", "COMPRESS=DEFLATE",
            "-co", "OVERVIEWS=AUTO",
            "-co", "OVERVIEW_RESAMPLING=NEAREST",
            "-multi", "-wo", "NUM_THREADS=ALL_CPUS",
            local_input, local_cog,
        ])
        await _set_layer_cog_status(
            layer_id,
            "generating",
            detail="Building optimized raster tiles",
        )
        proc = await asyncio.create_subprocess_exec(
            *gdalwarp_cmd,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            error = stderr.decode(errors="replace")
            logger.error("gdalwarp COG failed for %s: %s", layer_id, error)
            await _set_layer_cog_status(
                layer_id,
                "failed",
                detail="Raster tile optimization failed",
                error=error or f"gdalwarp exited with code {proc.returncode}",
            )
            capture_backend_event(
                "backend_cog_generation_failed",
                properties={
                    "layer_id": layer_id,
                    "duration_ms": elapsed_ms(started_at),
                    "failure_stage": "gdalwarp",
                    "return_code": proc.returncode,
                },
            )
            return
        logger.info("Background COG generated via gdalwarp for %s", layer_id)

        cog_key = f"cog/layer/{layer_id}.cog.tif"
        await _set_layer_cog_status(
            layer_id,
            "generating",
            detail="Uploading optimized raster tiles",
        )
        await s3.upload_file(local_cog, bucket_name, cog_key)

        async with get_async_db_connection() as conn:
            row = await conn.fetchrow("SELECT metadata, bounds FROM map_layers WHERE layer_id = $1", layer_id)
            metadata = {}
            if row and row["metadata"]:
                import json as _json
                metadata = _json.loads(row["metadata"]) if isinstance(row["metadata"], str) else dict(row["metadata"])
            metadata["cog_key"] = cog_key
            metadata["content_sha256"] = content_sha
            metadata["cog_status"] = "ready"
            metadata["cog_status_detail"] = "Optimized raster tiles ready"
            metadata["cog_status_updated_at"] = datetime.now(timezone.utc).isoformat()
            metadata.pop("cog_error", None)
            if target_srs:
                metadata["cog_srs"] = target_srs.upper()
            edited = await conn.fetchval(
                "UPDATE map_layers SET metadata = $1, last_edited = CURRENT_TIMESTAMP WHERE layer_id = $2 "
                "RETURNING last_edited",
                json.dumps(metadata), layer_id,
            )
        await tile_cache.invalidate_layer(layer_id)
        await photo_content.remember(s3, bucket_name, content_sha, target_srs, cog_key, metadata.get("cog_srs"))
        logger.info("Background COG uploaded for %s -> %s", layer_id, cog_key)
        await _prewarm_raster_tiles_after_cog(layer_id, cog_key, metadata, row["bounds"] if row else None, edited)
        capture_backend_event(
            "backend_cog_generation_completed",
            properties={
                "layer_id": layer_id,
                "duration_ms": elapsed_ms(started_at),
                "cog_source": "gdalwarp",
                "target_srs": target_srs,
                "source_epsg": source_epsg,
            },
        )
    except Exception as e:
        logger.error("Background COG generation failed for %s: %s", layer_id, e)
        capture_backend_event(
            "backend_cog_generation_failed",
            properties={
                "layer_id": layer_id,
                "duration_ms": elapsed_ms(started_at),
                "failure_stage": "exception",
                "error_type": type(e).__name__,
            },
        )
        try:
            await _set_layer_cog_status(
                layer_id,
                "failed",
                detail="Raster tile optimization failed",
                error=str(e),
            )
        except Exception:
            logger.warning("Failed to persist COG failure state for %s", layer_id, exc_info=True)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        if keep_original:  # last: nobody waits for it, and the tiles above were made from the upload
            await keep_original()


@router.post(
    "/{map_id}/layers/{layer_id}/generate-cog",
    operation_id="generate_cog_for_layer",
)
async def generate_cog_for_layer(
    layer_id: str,
    background_tasks: BackgroundTasks,
    force: bool = False,
    mundi_map: MundiMap = Depends(edit_map),
    layer: MapLayer = Depends(edit_layer),
    session: UserContext = Depends(verify_session_required),
):
    """Trigger COG generation for an existing raster layer.

    Use force=true to rebuild older COGs into the current target projection. The caller must be able to edit the
    layer itself, and the layer must be on this map (editing a map is not permission over other people's layers).
    """
    from src.structures import async_read_conn

    if layer_id not in (mundi_map.layers or []):
        raise HTTPException(404, f"Layer {layer_id} not found")
    async with async_read_conn("generate_cog", user_id=session.get_user_id()) as conn:
        row = await conn.fetchrow(
            "SELECT layer_id, type, s3_key, metadata FROM map_layers WHERE layer_id = $1",
            layer.layer_id,
        )
    if not row:
        raise HTTPException(404, f"Layer {layer_id} not found")
    if row["type"] != "raster":
        raise HTTPException(400, "Only raster layers support COG generation")

    metadata = {}
    if row["metadata"]:
        metadata = json.loads(row["metadata"]) if isinstance(row["metadata"], str) else dict(row["metadata"])
    if metadata.get("cog_key") and not force:
        return {"status": "already_exists", "cog_key": metadata["cog_key"]}

    if not force:
        # Check if COG already exists in S3 (e.g. uploaded manually) but DB not updated.
        expected_cog_key = f"cog/layer/{layer_id}.cog.tif"
        try:
            s3 = await get_async_s3_client(signature_version="s3v4")
            await s3.head_object(Bucket=get_bucket_name(), Key=expected_cog_key)
            # COG exists in S3 — just update DB metadata
            metadata["cog_key"] = expected_cog_key
            async with async_conn("generate_cog_update") as conn:
                await conn.execute(
                    "UPDATE map_layers SET metadata = $1, last_edited = CURRENT_TIMESTAMP WHERE layer_id = $2",
                    json.dumps(metadata), layer_id,
                )
            # A new version of the layer: tiles drawn from the raw upload are not read again; this frees them.
            await tile_cache.invalidate_layer(layer_id)
            return {"status": "linked_existing", "cog_key": expected_cog_key}
        except Exception:
            pass  # COG not in S3 yet, generate it

    background_tasks.add_task(_background_generate_cog, layer_id, row["s3_key"])
    background_tasks.add_task(photo_context.start_after_upload, layer_id)
    return {"status": "regenerating" if force else "generating", "layer_id": layer_id}


@router.post(
    "/{map_id}/upload-complete",
    response_model=LayerUploadResponse,
    operation_id="complete_layer_upload",
    summary="Finalise a presigned upload",
)
async def complete_layer_upload(
    map_id: str,
    body: CompleteUploadRequest,
    background_tasks: BackgroundTasks,
    mundi_map: MundiMap = Depends(edit_map),
    session: UserContext = Depends(verify_session_required),
):
    """Finalise a layer that was uploaded directly to S3 via presigned URL (see _finish_upload).

    How it ended is also kept for GET upload-outcome: a browser whose request was cut off asks there.
    """
    _own_upload(body.s3_key, session, project_id=mundi_map.project_id, layer_id=body.layer_id)
    await upload_outcomes.start(body.layer_id)
    try:
        response = await _finish_upload(map_id, body, background_tasks, mundi_map, session)
    except HTTPException as e:
        await upload_outcomes.failed(body.layer_id, str(e.detail))
        raise
    await upload_outcomes.done(body.layer_id, response.model_dump(mode="json"))
    return response


@router.get(
    "/{map_id}/upload-outcome",
    operation_id="get_upload_outcome",
    summary="How preparing an upload ended: working, done (with the layer) or failed (with the reason)",
)
async def get_upload_outcome(
    map_id: str,
    s3_key: str,
    layer_id: str,
    session: UserContext = Depends(verify_session_required),
) -> dict[str, Any]:
    _own_upload(s3_key, session, layer_id=layer_id)
    return await upload_outcomes.read(layer_id)


async def _finish_upload(
    map_id: str,
    body: CompleteUploadRequest,
    background_tasks: BackgroundTasks,
    mundi_map: MundiMap,
    session: UserContext,
) -> LayerUploadResponse:
    """Finalise a layer that was uploaded directly to S3 via presigned URL.

    Downloads the file from S3 to a temp path, runs format-specific
    preprocessing + create_layers, and returns the same response shape
    as the regular upload endpoint.
    """
    from src.upload.base import UploadContext
    from src.upload.registry import get_layer_type, handler_for
    from boto3.s3.transfer import TransferConfig
    import time

    started_at = time.monotonic()
    user_id = session.get_user_id()
    bucket_name = get_bucket_name()
    s3_client = await get_async_s3_client()

    filename = body.filename
    # If the upload was gzipped client-side (Phase 2 of upload pipeline), the
    # filename has a trailing .gz. Strip it for downstream processing — the
    # rest of the pipeline expects the original extension (.tif, .geojson...).
    is_gzipped = filename.lower().endswith(".gz")
    if is_gzipped:
        filename = filename[:-3]
    file_ext = os.path.splitext(filename)[1].lower() or ".bin"
    layer_name = body.layer_name or os.path.splitext(filename)[0]
    layer_type_for_file = get_layer_type(file_ext)
    remote_raster_metadata = (
        layer_type_for_file == LAYER_TYPE_RASTER
        and file_ext in {".tif", ".tiff"}
        and not is_gzipped
        and _truthy_env("RASTER_UPLOAD_REMOTE_METADATA", "1")
    )

    import shutil
    from src.utils import s3_op
    from src.structures import get_async_db_connection

    # Download the already-uploaded file from S3 to a temp path
    tmp_dir = tempfile.mkdtemp()
    download_ext = ".gz" if is_gzipped else file_ext
    download_path = os.path.join(tmp_dir, f"{body.layer_id}{download_ext}")
    tmp_path = os.path.join(tmp_dir, f"{body.layer_id}{file_ext}")
    try:
        one_shot = TransferConfig(multipart_threshold=5 * 1024 * 1024 * 1024)
        # When R2 transit is enabled, the upload USUALLY landed in R2. But pre-R2
        # uploads (or any path that bypasses presign) live in MinIO. So we probe
        # R2 first and only fall back to MinIO if the object isn't there.
        landed_in_r2 = False
        if _use_r2_transit():
            r2_client = await get_async_r2_client()
            r2_bucket = get_r2_bucket_name()
            try:
                await r2_client.head_object(Bucket=r2_bucket, Key=body.s3_key)
                landed_in_r2 = True
            except Exception:
                landed_in_r2 = False

        head = await s3_op(
            s3_client.head_object(Bucket=bucket_name, Key=body.s3_key),
            "head_object", f"layer {body.layer_id}",
        )
        file_size = int(head.get("ContentLength") or 0)
        upload_etag = str(head.get("ETag") or "").strip('"')
        capture_for_session(
            "backend_upload_processing_started",
            session,
            {
                "map_id": map_id,
                "project_id": mundi_map.project_id,
                "layer_id": body.layer_id,
                "file_ext": file_ext,
                "file_size_bytes": file_size,
                "layer_type": layer_type_for_file,
                "is_gzipped": is_gzipped,
                "remote_raster_metadata": remote_raster_metadata,
                "storage_tier": os.environ.get("STORAGE_TIER", "minio"),
            },
        )

        if remote_raster_metadata and not landed_in_r2:
            tmp_path = f"/vsis3/{bucket_name}/{body.s3_key}"
            logger.info(
                "upload-complete using remote GDAL metadata path for %s instead of downloading %.2f GiB",
                body.layer_id,
                file_size / (1024 ** 3),
            )
        elif landed_in_r2:
            # Pull bytes server-side from R2, mirror to MinIO at the canonical
            # s3_key so downstream pipelines (COG, raw-data fetches) work
            # unchanged, then schedule R2 cleanup. R2's 1-day lifecycle is the
            # safety net for missed cleanups.
            await s3_op(
                r2_client.download_file(r2_bucket, body.s3_key, download_path, Config=one_shot),
                "r2-pull", f"layer {body.layer_id}",
            )
            await s3_op(
                s3_client.upload_file(download_path, bucket_name, body.s3_key, Config=one_shot),
                "minio-mirror", f"layer {body.layer_id}",
            )
            background_tasks.add_task(_r2_delete_object, body.s3_key)
        else:
            await s3_op(
                s3_client.download_file(bucket_name, body.s3_key, download_path, Config=one_shot),
                "download", f"layer {body.layer_id}",
            )
        if not (remote_raster_metadata and not landed_in_r2):
            logger.info("upload-complete downloaded %s in %.2fs", body.layer_id, time.monotonic() - started_at)

        # Decompress gzipped uploads in-place to a sibling temp file. Streaming
        # gunzip — never loads the whole file in memory. Crucial for 1 GB+ tifs.
        if is_gzipped:
            import gzip
            with gzip.open(download_path, "rb") as src, open(tmp_path, "wb") as dst:
                shutil.copyfileobj(src, dst, length=8 * 1024 * 1024)
            os.remove(download_path)
            file_size = os.path.getsize(tmp_path)
        elif not (remote_raster_metadata and not landed_in_r2):
            tmp_path = download_path
            file_size = os.path.getsize(tmp_path)

        async with get_async_db_connection() as conn:
            ctx = UploadContext(
                map_id=map_id,
                layer_id=body.layer_id,
                layer_name=layer_name,
                file_basename=os.path.splitext(filename)[0],
                user_id=user_id,
                project_id=mundi_map.project_id,
                temp_file_path=tmp_path,
                file_ext=file_ext,
                file_size_bytes=file_size,
                s3_key=body.s3_key,
                metadata_dict={
                    "original_filename": filename,
                    "upload_etag": upload_etag,
                },
                conn=conn,
                bucket_name=bucket_name,
                phone_places=tuple(photo_inspections.PhonePlace(**{**place.model_dump(), "at": place.at.isoformat()})
                                   for place in body.taken_here),
            )

            handler = await handler_for(file_ext, tmp_path)
            layer_created = False
            try:
                result = await handler.preprocess(ctx)
                logger.info("upload-complete preprocessed %s in %.2fs", body.layer_id, time.monotonic() - started_at)

                # If preprocessing changed the file, re-upload the new version
                upload_path = result.updated_temp_file_path or tmp_path
                stored_key = result.updated_s3_key or body.s3_key
                if result.updated_temp_file_path or result.updated_s3_key:
                    ctx.s3_key = stored_key
                    await s3_op(
                        # In parts: one request would hold the whole file in memory and stop the app meanwhile.
                        s3_client.upload_file(upload_path, bucket_name, stored_key),
                        "re-upload", f"layer {body.layer_id}",
                    )

                async with conn.transaction():
                    result = await handler.create_layers(ctx, result)
                    logger.info("upload-complete created DB layers for %s in %.2fs", body.layer_id, time.monotonic() - started_at)

                    if body.add_layer_to_map and result.created_layer_ids:
                        map_data = await conn.fetchrow(
                            "SELECT layers FROM user_mundiai_maps WHERE id = $1", map_id,
                        )
                        current_layers = (map_data["layers"] if map_data and map_data["layers"] else [])
                        await conn.execute(
                            """
                            UPDATE user_mundiai_maps
                            SET layers = $1, last_edited = CURRENT_TIMESTAMP
                            WHERE id = $2
                            """,
                            current_layers + result.created_layer_ids,
                            map_id,
                        )
                layer_created = bool(result.created_layer_ids)
            finally:
                if not layer_created:
                    await handler.discard(ctx)  # e.g. the photos a photo inspection stored before it failed

        if not result.created_layer_ids:
            raise HTTPException(status_code=400, detail="No features found in uploaded file.")

        # A photo inspection stored each photo on its own: the uploaded ZIP (or photo) would be a second copy.
        if not result.keep_uploaded_file and stored_key != body.s3_key:
            try:
                await s3_client.delete_object(Bucket=bucket_name, Key=body.s3_key)
            except Exception:  # noqa: BLE001 - the layer exists; a leftover upload is only storage
                logger.warning("could not delete the uploaded file of layer %s", body.layer_id, exc_info=True)

        primary_id = result.created_layer_ids[0]
        layer_type = result.layer_type  # what the handler made: a photo (JPG) can become a vector photo inspection
        background_seed_dir = None
        background_seed_path = None
        if layer_type == LAYER_TYPE_RASTER and upload_path and os.path.exists(upload_path):
            background_seed_dir = tempfile.mkdtemp(prefix=f"cog-{primary_id}-")
            seed_ext = os.path.splitext(upload_path)[1] or file_ext or ".tif"
            background_seed_path = os.path.join(background_seed_dir, f"{primary_id}{seed_ext}")
            shutil.move(upload_path, background_seed_path)
            logger.info("upload-complete handed local raster file to COG worker for %s", primary_id)

        if result.temp_dir_to_cleanup:
            shutil.rmtree(result.temp_dir_to_cleanup, ignore_errors=True)

        url_map = {
            "vector": f"/api/layer/{primary_id}.pmtiles",
            "point_cloud": f"/api/layer/{primary_id}.laz",
            "raster": f"/api/layer/{primary_id}.cog.tif",
        }

        # Kick off background COG generation for raster uploads, then Sage's first look
        # (background tasks run in order, so it starts once the COG step is done).
        first_look_conversation = None
        if layer_type == LAYER_TYPE_RASTER:
            background_tasks.add_task(
                _background_generate_cog,
                primary_id,
                stored_key,
                background_seed_path,
                background_seed_dir,
            )
            background_tasks.add_task(photo_context.start_after_upload, primary_id)  # before Sage's first look: that one waits long
            try:
                async with get_async_db_connection() as conn:
                    # The first look is a farm capability: other industries get no empty "Drone image" chat (R1-29).
                    if industry.available("drone_first_look", await industry.industry_of_project(conn, mundi_map.project_id)):
                        first_look_conversation = await drone_first_look.conversation_for_upload(
                            conn, mundi_map.project_id, user_id, body.conversation_id,
                            f"Drone image: {result.first_layer_name or layer_name}",
                        )
                if first_look_conversation is not None:
                    background_tasks.add_task(
                        drone_first_look.post_first_look,
                        primary_id, map_id, user_id, first_look_conversation,
                    )
            except Exception:  # noqa: BLE001 - the upload succeeded; only the automatic summary is skipped
                logger.exception("first look not scheduled for %s", primary_id)

        logger.info("upload-complete response ready for %s in %.2fs", body.layer_id, time.monotonic() - started_at)
        response = LayerUploadResponse(
            dag_child_map_id=map_id,
            dag_parent_map_id=map_id,  # already on the forked map
            id=primary_id,
            name=result.first_layer_name or layer_name,
            type=result.layer_type,
            url=result.first_layer_url or url_map.get(layer_type, f"/api/layer/{primary_id}.pmtiles"),
            message="Layer added successfully",
            conversation_id=first_look_conversation,
        )
        capture_for_session(
            "backend_upload_processing_completed",
            session,
            {
                "map_id": map_id,
                "project_id": mundi_map.project_id,
                "layer_id": primary_id,
                "file_ext": file_ext,
                "file_size_bytes": file_size,
                "layer_type": result.layer_type,
                "created_layer_count": len(result.created_layer_ids),
                "add_layer_to_map": body.add_layer_to_map,
                "remote_raster_metadata": remote_raster_metadata,
                "duration_ms": elapsed_ms(started_at),
            },
        )
        return response
    except HTTPException:
        raise
    except Exception as e:
        import traceback
        logger.error("upload-complete failed for %s: %s\n%s", body.layer_id, e, traceback.format_exc())
        capture_for_session(
            "backend_upload_processing_failed",
            session,
            {
                "map_id": map_id,
                "project_id": mundi_map.project_id,
                "layer_id": body.layer_id,
                "file_ext": file_ext,
                "layer_type": layer_type_for_file,
                "duration_ms": elapsed_ms(started_at),
                "error_type": type(e).__name__,
            },
        )
        raise HTTPException(status_code=500, detail="Processing failed after upload")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


CLOUD_NATIVE_EXTS = {".pmtiles", ".tif"}
RASTER_EXTS = {".tif", ".jpg", ".jpeg", ".png", ".dem"}
VECTOR_EXTS = {".pmtiles", ".geojson", ".fgb", ".gpkg", ".shp", ".csv"}

ESRI_PREFIX = "ESRIJSON:"
WFS_PREFIX = "WFS:"
CSV_PREFIX = "CSV:"  # expected "CSV:/vsicurl/<URL>"


@router.post(
    "/{original_map_id}/layers/remote",
    response_model=LayerUploadResponse,
    operation_id="add_remote_layer_to_map",
    summary="Add remote layer to map",
)
async def add_remote_layer(
    original_map_id: str,
    request: RemoteLayerRequest,
    forked_map: MundiMap = Depends(forked_map_by_user),
    session: UserContext = Depends(verify_session_required),
):
    """Add a remote data source as a layer to the specified map.

    Supported remote sources:
    - Cloud Optimized GeoTIFFs (COG)
    - Remote vector files (GeoJSON, Shapefile, etc.)
    - Google Sheets (CSV export format)
    - WFS services (Web Feature Service)
    - ESRI Feature Services and Map Services
    - Any OGR/GDAL compatible URL

    The remote data is accessed via OGR's vsicurl virtual file system or appropriate drivers,
    allowing efficient access to cloud-optimized formats without downloading the entire file.
    """

    validate_remote_url(request.url, request.source_type)

    url = request.url
    declared = request.source_type
    if declared not in {"sheets", "vector", "raster"}:
        raise HTTPException(
            status_code=400, detail=f"Unsupported source type: {declared}"
        )
    if declared == "sheets" and not url.startswith(CSV_PREFIX):
        raise HTTPException(
            status_code=400, detail=f"Google Sheets must use CSV: prefix, got: {url}"
        )

    parsed = urlparse(url)
    ext = Path(parsed.path).suffix.lower()

    if url.startswith(CSV_PREFIX):
        kind = "csv"
        ext = ".csv"
    elif url.startswith(WFS_PREFIX):
        kind = "wfs"
        ext = ".gml"
    elif url.startswith(ESRI_PREFIX):
        kind = "esri"
        ext = ".geojson"
    else:
        if not url.startswith(("http://", "https://")):
            raise HTTPException(
                status_code=400,
                detail="Remote sources must be HTTP(S) URLs or supported service prefixes.",
            )
        kind = "cloud" if ext in CLOUD_NATIVE_EXTS else "http"

    # infer layer type
    if declared == "raster":
        layer_type = "raster"
    elif declared in {"vector", "sheets"}:
        layer_type = "vector"
    else:
        layer_type = "raster" if ext in RASTER_EXTS else "vector"

    is_cloud_native = kind == "cloud"
    if declared == "raster" and not url.startswith(("http://", "https://")):
        raise HTTPException(
            status_code=400, detail=f"Raster sources must be HTTP URLs, got: {url}"
        )

    temp_paths_to_cleanup: list[str] = []

    if kind == "csv":
        # "CSV:/vsicurl/<URL>"
        ogr_source = url
    elif kind in {"wfs", "esri"}:
        ogr_source = url
    elif is_cloud_native:
        ogr_source = f"/vsicurl/{url}"
    else:
        # regular HTTP file: download and use internal upload
        async with aiohttp.ClientSession() as http_session:
            async with http_session.get(url) as resp:
                if resp.status != 200:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Unable to download remote file: HTTP {resp.status}",
                    )
                content = await resp.read()

        filename = Path(parsed.path).name or f"remote_file{ext}"
        file_obj = UploadFile(
            file=BytesIO(content),
            filename=filename,
            headers={"content-type": "application/octet-stream"},
        )

        internal_response = await internal_upload_layer(
            forked_map.id,
            file_obj,
            request.name,
            request.add_layer_to_map,
            session.get_user_id(),
            forked_map.project_id,
        )
        assert internal_response is not None

        return LayerUploadResponse(
            dag_child_map_id=forked_map.id,
            dag_parent_map_id=original_map_id,
            id=internal_response.id,
            name=internal_response.name,
            type=internal_response.type,
            url=internal_response.url,
            message="Remote layer processed and added successfully",
        )

    # external vector sources are converted to local files
    if layer_type == LAYER_TYPE_VECTOR and not is_cloud_native:
        with tempfile.NamedTemporaryFile(suffix=".fgb", delete=False) as t:
            out_path = t.name
        os.remove(out_path)

        ogr_cmd = ["ogr2ogr", "-overwrite", "-f", "FlatGeobuf", out_path, ogr_source]
        if ext == ".csv" or url.startswith(CSV_PREFIX):
            ogr_cmd += [
                "-oo",
                "X_POSSIBLE_NAMES=lon,long,longitude,lng,x",
                "-oo",
                "Y_POSSIBLE_NAMES=lat,latitude,y",
                "-oo",
                "KEEP_GEOM_COLUMNS=NO",
                "-a_srs",
                "EPSG:4326",
                "-lco",
                "SPATIAL_INDEX=YES",
            ]

        proc = await asyncio.create_subprocess_exec(
            *ogr_cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        _stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Failed to convert remote file to optimized format. Check URL accessibility and validity.",
            )

        temp_paths_to_cleanup.append(out_path)
        ogr_source = out_path
        ext = ".fgb"

    layer_id = generate_id(prefix="L")
    metadata = {"original_url": url, "source": "remote"}
    if url.startswith(CSV_PREFIX):
        metadata.update(
            {
                "original_filename": "Google Sheets CSV Export",
                "google_sheets_url": url.replace("CSV:/vsicurl/", ""),
            }
        )
    else:
        metadata["original_filename"] = Path(parsed.path).name or f"remote_file{ext}"

    bounds = None
    geometry_type = "unknown"
    feature_count = None

    try:
        layer_result: Optional[VectorProcessingResult] = None
        processing_source = ogr_source

        if is_cloud_native:
            li = await get_layer_bounds_and_metadata(processing_source, layer_type, url)
            bounds = li.bounds
            geometry_type = li.geometry_type if layer_type == LAYER_TYPE_VECTOR else "raster"
            feature_count = li.feature_count
            metadata.update(li.metadata_updates.model_dump(exclude_none=True))
            layer_result = None
        elif layer_type == LAYER_TYPE_VECTOR:
            layer_result = await process_vector_layer_common(
                layer_id,
                processing_source,
                request.name,
                session.get_user_id(),
                forked_map.project_id,
            )
            bounds = layer_result.bounds
            geometry_type = layer_result.geometry_type
            feature_count = layer_result.feature_count
            metadata = {
                **metadata,
                **layer_result.metadata.model_dump(exclude_none=True),
            }
        else:
            li = await get_layer_bounds_and_metadata(processing_source, layer_type, url)
            bounds = li.bounds
            geometry_type = "raster"
            feature_count = None
            metadata.update(li.metadata_updates.model_dump(exclude_none=True))

        async with get_async_db_connection() as conn:
          async with conn.transaction():
            await conn.fetchrow(
                """
                INSERT INTO map_layers
                (layer_id, owner_uuid, name, type, metadata, bounds, geometry_type, feature_count, source_map_id, remote_url)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                RETURNING layer_id
                """,
                layer_id,
                session.get_user_id(),
                request.name,
                layer_type,
                json.dumps(metadata),
                bounds,
                geometry_type if layer_type == LAYER_TYPE_VECTOR else None,
                feature_count,
                forked_map.id,
                url,
            )

            if (
                layer_type == LAYER_TYPE_VECTOR
                and geometry_type != "unknown"
                and not is_cloud_native
            ):
                assert layer_result is not None
                maplibre_layers = layer_result.maplibre_style
                if maplibre_layers:
                    style_id = generate_id(prefix="S")
                    await conn.execute(
                        "INSERT INTO layer_styles (style_id, layer_id, style_json, created_by) VALUES ($1,$2,$3,$4)",
                        style_id,
                        layer_id,
                        json.dumps(maplibre_layers),
                        session.get_user_id(),
                    )
                    await conn.execute(
                        "INSERT INTO map_layer_styles (map_id, layer_id, style_id) VALUES ($1,$2,$3)",
                        forked_map.id,
                        layer_id,
                        style_id,
                    )

            if request.add_layer_to_map:
                map_data = await conn.fetchrow(
                    "SELECT layers FROM user_mundiai_maps WHERE id=$1", forked_map.id
                )
                current_layers = (
                    map_data["layers"] if map_data and map_data["layers"] else []
                )
                await conn.execute(
                    "UPDATE user_mundiai_maps SET layers=$1, last_edited=CURRENT_TIMESTAMP WHERE id=$2",
                    current_layers + [layer_id],
                    forked_map.id,
                )

            try:
                from src.dependencies.brain_dep import get_brain_service
                hook_type = "vector_upload" if layer_type == LAYER_TYPE_VECTOR else "raster_upload"
                payload = {
                    "layer_ids": [layer_id],
                    "layer_id": layer_id,
                    "layer_name": request.name,
                    "user_id": session.get_user_id(),
                    "bounds": bounds,
                }
                await get_brain_service().enqueue_hook(conn, hook_type, payload)
            except Exception:
                logger.debug("Brain hook enqueue skipped for remote layer %s", layer_id)

    finally:
        for p in temp_paths_to_cleanup:
            try:
                if p and os.path.exists(p):
                    os.unlink(p)
            except Exception:
                logger.debug("Failed to clean up temp file: %s", p)

    layer_url = (
        f"/api/layer/{layer_id}.pmtiles"
        if layer_type == LAYER_TYPE_VECTOR
        else f"/api/layer/{layer_id}.cog.tif"
    )

    return LayerUploadResponse(
        dag_child_map_id=forked_map.id,
        dag_parent_map_id=original_map_id,
        id=layer_id,
        name=request.name,
        type=layer_type,
        url=layer_url,
        message="Remote layer processed and added successfully",
    )


# PMTiles generation and vector processing — imported from src.upload.pmtiles (canonical location)
from src.upload.pmtiles import (  # noqa: E402
    process_vector_layer_common,
)


@router.put("/{map_id}/layer/{layer_id}", operation_id="add_layer_to_map")
async def add_layer_to_map(
    map: MundiMap = Depends(edit_map),
    # Who may change a map may change the layers on it (edit_layer), so only a layer this person may change already can
    # be put on one.
    layer: MapLayer = Depends(edit_layer),
):
    # MapLayer.id is an unused integer column; the key is layer_id. Using id appended NULL to the map (audit R1-34).
    if map.layers is not None and layer.layer_id in map.layers:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Layer is already associated with this map",
        )

    async with get_async_db_connection() as conn:
        # A layer never joins another industry's map, and a layer of unknown origin joins none (as in the
        # add_layer_to_map tool, audit R1-16).
        layer_industry = await industry.industry_of_layer(conn, layer.layer_id)
        if layer_industry is None or layer_industry != await industry.industry_of_map(conn, map.id):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Layer not found")

        async with conn.transaction():
            now = await conn.fetchrow(
                """
                SELECT m.layers, b.layers AS before
                FROM user_mundiai_maps m LEFT JOIN user_mundiai_maps b ON b.id = m.parent_map_id
                WHERE m.id = $1 FOR UPDATE OF m
                """,
                map.id,
            )
            updated_map = now and await conn.fetchrow(
                """
                UPDATE user_mundiai_maps SET layers = $1, last_edited = CURRENT_TIMESTAMP WHERE id = $2 RETURNING id
                """,
                layer_service.put_on(now["layers"] or [], layer.layer_id, now["before"]),
                map.id,
            )

        if not updated_map:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to associate layer with map",
            )

        return {
            "message": "Layer successfully associated with map",
            "layer_id": layer.layer_id,
            "layer_name": layer.name,
            "map_id": map.id,
        }


@router.get(
    "/{map_id}/render.png",
    operation_id="render_map_to_png",
    summary="Render a map as PNG",
)
async def render_map(
    request: Request,
    map: MundiMap = Depends(get_map),
    bbox: Optional[str] = None,
    width: int = 1024,
    height: int = 600,
    bgcolor: str = "#ffffff",
    base_map: BaseMapProvider = Depends(get_base_map_provider),
    session: Optional[UserContext] = Depends(verify_session_optional),
):
    """Renders a map as a static PNG image, including layers and their symbology.

    If no `bbox` is provided, the extent defaults to the smallest extent that contains
    all layers with well-defined bounding boxes. `bbox` must be in the format `xmin,ymin,xmax,ymax` (EPSG:4326).

    Width and height are in pixels.

    A layer that cannot be read at this moment is left out of the image; the header `X-Layers-Not-Read` then names it.
    """
    style_json = await get_map_style_internal(
        str(map.id),
        base_map,
        only_show_inline_sources=True,
        inline_s3_endpoint_url=os.environ.get("S3_ENDPOINT_URL"),
    )

    picture, unread = await render_map_internal(map.id, bbox, width, height, "mbgl", bgcolor, style_json)
    if unread:
        picture.headers["X-Layers-Not-Read"] = ", ".join(unread)
    return picture


@router.delete(
    "/{original_map_id}/layer/{layer_id}",
    operation_id="remove_layer_from_map",
    response_model=LayerRemovalResponse,
)
async def remove_layer_from_map(
    original_map_id: str,
    layer_id: str,
    forked_map: MundiMap = Depends(forked_map_by_user),
):
    # Check if the layer exists and is in the map's layers array
    if layer_id not in forked_map.layers:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Layer not found or not associated with this map",
        )

    photo_to_check = None
    inspection_prefix = None
    async with get_async_db_connection() as conn:
        async with conn.transaction():
            # Get layer name and metadata for response and S3 cleanup
            layer_result = await conn.fetchrow(
                """
                SELECT name, metadata FROM map_layers WHERE layer_id = $1
                """,
                layer_id,
            )
            layer_name = layer_result["name"] if layer_result else "Unknown"
            layer_metadata = layer_result["metadata"] if layer_result else None

            # Parse metadata if it's a JSON string
            if layer_metadata and isinstance(layer_metadata, str):
                try:
                    layer_metadata = json.loads(layer_metadata)
                except Exception:
                    layer_metadata = None

            # Invalidate Redis tile cache (raster + MVT)
            try:
                deleted_tiles = await tile_cache.invalidate_layer(layer_id)
                if deleted_tiles:
                    logger.info("Invalidated %d cached tiles for layer %s", deleted_tiles, layer_id)
            except Exception as e:
                logger.warning("Failed to invalidate tile cache for layer %s: %s", layer_id, e)

            # Invalidate fs_lru GPKG cache
            try:
                lc = layer_cache()
                if lc.invalidate_layer(layer_id):
                    logger.info("Invalidated fs_lru GPKG cache for layer %s", layer_id)
            except Exception as e:
                logger.warning("Failed to invalidate fs_lru cache for layer %s: %s", layer_id, e)

            # Delete the map_layers row if no other map references this layer
            orphan_check = await conn.fetchval(
                """
                SELECT COUNT(*) FROM user_mundiai_maps
                WHERE $1 = ANY(layers) AND id != $2
                """,
                layer_id,
                forked_map.id,
            )
            if orphan_check == 0:
                await conn.execute(
                    "DELETE FROM map_layers WHERE layer_id = $1",
                    layer_id,
                )
                logger.info("Deleted orphaned map_layers row for layer %s", layer_id)
                # Files go with the row: earlier versions of this map still show the layer while the row exists.
                # The optimised photo (cog_key) is shared by copies and identical uploads: it goes only once no
                # layer uses it, checked after this transaction commits (photo_content.forget_if_unused).
                photo_to_check = layer_metadata if isinstance(layer_metadata, dict) else None
                # A photo inspection's original photos go with the row too (photo_inspections.forget_if_unused).
                inspection_prefix = photo_inspections.stored_prefix(layer_metadata, layer_id)
                s3_keys_to_delete = [
                    layer_metadata[key_name]
                    for key_name in ("pmtiles_key", "s3_key")
                    if isinstance(layer_metadata, dict) and layer_metadata.get(key_name)
                ]
                try:
                    s3 = await get_async_s3_client()
                    bucket = get_bucket_name()
                    for s3_key in s3_keys_to_delete:
                        await s3.delete_object(Bucket=bucket, Key=s3_key)
                        logger.info("Cleaned up S3 object: %s", s3_key)
                except Exception as e:
                    logger.warning("Failed to clean up S3 objects for layer %s: %s", layer_id, e)

            # Remove the layer from the child map's layers array
            updated_layers = [lid for lid in forked_map.layers if lid != layer_id]
            await conn.execute(
                """
                UPDATE user_mundiai_maps
                SET layers = $1,
                    last_edited = CURRENT_TIMESTAMP
                WHERE id = $2
                """,
                updated_layers,
                forked_map.id,
            )
        if photo_to_check:
            try:
                await photo_content.forget_if_unused(conn, await get_async_s3_client(), get_bucket_name(),
                                                     photo_to_check)
            except Exception:  # noqa: BLE001 - the layer is removed; a leftover photo is only storage
                logger.warning("Unused optimised photo cleanup failed for layer %s", layer_id, exc_info=True)
        if inspection_prefix:
            try:
                await photo_inspections.forget_if_unused(conn, await get_async_s3_client(), get_bucket_name(),
                                                         inspection_prefix, layer_id)
            except Exception:  # noqa: BLE001 - the layer is removed; leftover photos are only storage
                logger.warning("Photo inspection cleanup failed for layer %s", layer_id, exc_info=True)

    return LayerRemovalResponse(
        dag_child_map_id=forked_map.id,
        dag_parent_map_id=original_map_id,
        layer_id=layer_id,
        layer_name=layer_name,
        message="Layer successfully removed from map",
    )


@router.patch("/{map_id}", operation_id="update_map", summary="Update map")
async def update_map(
    update_data: MapUpdateRequest,
    map: MundiMap = Depends(get_map),
):
    """Updates an existing map's properties. Currently supports updating
    the map's basemap style.

    The basemap determines the background map tiles displayed beneath your
    data layers. Available basemap options for Mundi cloud are from MapTiler:
    - `hybrid` - Satellite imagery
    - `basic-v2` - Basic street map (default)
    - `dataviz` - Light basemap for data visualization
    - `dataviz-dark` - Dark basemap for data visualization
    - `outdoor-v2` - Outdoor/terrain map

    ```py
    result = httpx.patch(
        "https://app.mundi.ai/api/maps/MWfqcRak59bo",
        json={"basemap": "hybrid"},
        headers={"Authorization": f"Bearer {os.environ['MUNDI_API_KEY']}"}
    ).json()

    assert result == {
        "id": "MWfqcRak59bo",
        "basemap": "hybrid",
        "message": "Map updated successfully"
    }
    ```"""
    if update_data.basemap is None:
        return {"message": "No basemap update provided"}

    async with async_conn("update_map") as conn:
        updated_map = await conn.fetchrow(
            """
            UPDATE user_mundiai_maps
            SET basemap = $1, last_edited = CURRENT_TIMESTAMP
            WHERE id = $2
            RETURNING id, basemap
        """,
            update_data.basemap,
            map.id,
        )

        if not updated_map:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to update map",
            )

        return {
            "message": "Map updated successfully",
            "map_id": updated_map["id"],
            "basemap": updated_map["basemap"],
        }


@router.get("/", operation_id="list_user_maps", response_model=UserMapsResponse)
async def get_user_maps(
    request: Request, session: UserContext = Depends(verify_session_required)
):
    """
    Get all maps owned by the authenticated user.

    Returns a list of all maps that belong to the currently authenticated user.
    Authentication is required via SuperTokens session or API key.
    """
    # Get the user ID from authentication
    user_id = session.get_user_id()

    # Connect to database
    async with get_async_db_connection() as conn:
        # Get all maps owned by this user that are not soft-deleted
        maps_data = await conn.fetch(
            """
            SELECT m.id, m.title, m.description, m.created_on, m.last_edited, m.project_id
            FROM user_mundiai_maps m
            WHERE m.owner_uuid = $1 AND m.soft_deleted_at IS NULL
            ORDER BY m.last_edited DESC
            """,
            user_id,
        )

        # Convert datetime objects to ISO format strings for JSON serialization
        maps_response = []
        for map_data in maps_data:
            maps_response.append(
                MapResponse(
                    id=map_data["id"],
                    project_id=map_data["project_id"],
                    title=map_data["title"] or "Untitled Map",
                    created_on=map_data["created_on"].isoformat(),
                    map_link=f"{os.environ['WEBSITE_DOMAIN']}/project/{map_data['project_id']}",
                )
            )

        # Return the list of maps
        return UserMapsResponse(maps=maps_response)


# Export both routers
__all__ = ["router"]

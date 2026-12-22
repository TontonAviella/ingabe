import os
import uuid
import math
import json
import hashlib
import time
from fastapi import (
    Request,
    APIRouter,
    File,
    HTTPException,
    status,
    Depends,
    BackgroundTasks,
    UploadFile,
)
from fastapi.responses import Response, HTMLResponse
from pydantic import BaseModel
from src.dependencies.session import (
    external_auth_enabled,
    verify_session_required,
    UserContext,
)
from src.dependencies.auth import require_auth
from src.dependencies.base_map import BaseMapProvider, get_base_map_provider
from typing import List, Optional, Sequence, cast
import logging
from datetime import datetime, date, timezone
from src.dependencies.redis_client import get_redis_client
import asyncio
from botocore.exceptions import ClientError

from src.utils import (
    get_bucket_name,
    get_async_s3_client,
    get_openai_client,
)
import io
from opentelemetry import trace
from src.database.models import MundiProject
from src.structures import get_async_db_connection
from src.dependencies.database_documenter import (
    DatabaseDocumenter,
    get_database_documenter,
)
from src.dependencies.chat_completions import (
    ChatArgsProvider,
    get_chat_args_provider,
)
from src.dependencies.postgres_connection import (
    PostgresConnectionManager,
    get_postgres_connection_manager,
    PostgresConnectionURIError,
    PostgresConfigurationError,
)
from src.dependencies.dag import edit_project, get_project, may_edit, own_deleted_project
from src.services import industry, project_people, workos_auth
from src.services.map_service import (
    generate_id,
    get_map_style_internal,
    render_map_internal,
)
from src.services.posthog_analytics import (
    capture_backend_event,
    capture_for_session,
    elapsed_ms,
)

# Global semaphore to limit concurrent social image renderings
# This prevents OOM issues when many maps load simultaneously
SOCIAL_RENDER_SEMAPHORE = asyncio.Semaphore(2)  # Max 2 concurrent renders

logger = logging.getLogger(__name__)
tracer = trace.get_tracer(__name__)

redis = get_redis_client()

project_router = APIRouter()


class MostRecentVersion(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    last_edited: Optional[str] = None


class PostgresConnectionDetails(BaseModel):
    connection_id: str
    table_count: int
    is_documented: bool
    processed_tables_count: Optional[int] = None
    friendly_name: Optional[str] = None
    last_error_text: Optional[str] = None
    last_error_timestamp: Optional[datetime] = None


class ProjectResponse(BaseModel):
    id: str
    title: Optional[str] = None
    maps: Optional[List[str]] = None
    created_on: str
    most_recent_version: Optional[MostRecentVersion] = None
    soft_deleted_at: Optional[datetime] = None
    # The one industry the project belongs to: the app hides farm-only controls elsewhere (audit R1-28).
    industry: str = "agriculture"
    # The signed-in user owns it (only the owner deletes or shares it); None where a response does not say.
    is_owner: Optional[bool] = None
    # The signed-in user may change it (its owner and its editors); a viewer's screen then has no editing buttons.
    can_edit: Optional[bool] = None


class OtherIndustry(BaseModel):
    industry: str
    label: str
    count: int


class UserProjectsResponse(BaseModel):
    projects: List[ProjectResponse]
    total_pages: int
    total_items: int
    # The industry this list shows (the one the user works in now, industry.current_industry) and its label;
    # None: every industry (nobody has chosen, or the legacy single-user mode).
    industry: Optional[str] = None
    industry_label: Optional[str] = None
    # The user's projects in the other industries, which this list leaves out (industry.other_industries).
    other_industries: List[OtherIndustry] = []


# The projects user $1 may list: the live ones they own, edit or view ...
_LIVE = "p.soft_deleted_at IS NULL AND (p.owner_uuid = $1 OR $1 = ANY(p.editor_uuids) OR $1 = ANY(p.viewer_uuids))"
# ... or, under "Recently deleted", those they deleted themselves: only an owner deletes a map, or puts it back.
_DELETED = "p.soft_deleted_at IS NOT NULL AND p.owner_uuid = $1"
# The industry the home shows ($2; NULL: every industry).
_IN_INDUSTRY = "($2::text IS NULL OR p.industry = $2::text)"


# What the app calls a map until somebody names it (frontendts/src/contexts/ProjectsContext.tsx).
UNNAMED_MAP = "New Map"
# The name of the newest drone photo on a map, for a row of user_mundiai_maps called m.
_NEWEST_PHOTO = """(SELECT l.name FROM map_layers l WHERE l.layer_id = ANY(m.layers) AND l.type = 'raster'
    ORDER BY l.created_on DESC LIMIT 1) AS newest_photo"""


def shown_title(title: Optional[str], newest_photo: Optional[str]) -> Optional[str]:
    """A map nobody has named goes by its newest drone photo: a home full of maps called "New Map" tells none apart."""
    return newest_photo if newest_photo and (not title or title == UNNAMED_MAP) else title


@project_router.get(
    "/", response_model=UserProjectsResponse, operation_id="list_user_projects"
)
async def list_user_projects(
    session: UserContext = Depends(verify_session_required),
    page: int = 1,
    limit: int = 12,
    deleted: bool = False,
):
    """
    List the projects of the industry the user works in now (their own choice, else their company's) that they own,
    edit or view; a project shared with them is listed under its own industry. Every industry when nobody has chosen
    (and in the legacy single-user mode). Counts and pages are those of the listed industry; `other_industries` counts
    the user's projects in the others. `deleted`: the projects the user deleted instead, in the same industry.
    """
    started_at = time.monotonic()
    user_id = session.get_user_id()

    # Calculate offset for pagination
    offset = (page - 1) * limit

    async with get_async_db_connection(user_id=user_id) as conn:
        shown = await industry.current_industry(conn, user_id, session.get_org_id())
        listable = _DELETED if deleted else _LIVE

        # Get total count for pagination
        total_items = await conn.fetchval(
            f"SELECT COUNT(*) FROM user_mundiai_projects p WHERE {listable} AND {_IN_INDUSTRY}", user_id, shown
        )
        others: list = []
        # A partner company works in one industry: its people are never told about projects in the others.
        if shown is not None and not await industry.locked_industry(conn, session.get_org_id()):
            per_industry = await conn.fetch(
                f"SELECT p.industry, COUNT(*) AS n FROM user_mundiai_projects p WHERE {listable} GROUP BY p.industry",
                user_id,
            )
            others = industry.other_industries({r["industry"]: r["n"] for r in per_industry}, shown)

        # Calculate total pages
        total_pages = (total_items + limit - 1) // limit

        projects_data = await conn.fetch(
            f"""
            SELECT p.id, p.title, p.maps, p.created_on, p.soft_deleted_at, p.industry,
                   p.owner_uuid = $1 AS is_owner
            FROM user_mundiai_projects p
            WHERE {listable} AND {_IN_INDUSTRY}
            ORDER BY {"p.soft_deleted_at" if deleted else "p.created_on"} DESC
            LIMIT $3 OFFSET $4
            """,
            user_id,
            shown,
            limit,
            offset,
        )

        # Batch-fetch most-recent map details in a single query (avoids N+1)
        map_ids_to_fetch = [
            project_data["maps"][-1]
            for project_data in projects_data
            if project_data["maps"] and len(project_data["maps"]) > 0
        ]

        map_details_by_id: dict = {}
        photo_by_map: dict[str, Optional[str]] = {}
        if map_ids_to_fetch:
            map_rows = await conn.fetch(
                f"""
                SELECT m.id, m.title, m.description, m.last_edited, {_NEWEST_PHOTO}
                FROM user_mundiai_maps m
                WHERE m.id = ANY($1) AND m.soft_deleted_at IS NULL
                """,
                map_ids_to_fetch,
            )
            for row in map_rows:
                photo_by_map[row["id"]] = row["newest_photo"]
                last_edited_str = (
                    row["last_edited"].isoformat()
                    if isinstance(row["last_edited"], datetime)
                    else str(row["last_edited"])
                )
                map_details_by_id[row["id"]] = MostRecentVersion(
                    title=row["title"],
                    description=row["description"],
                    last_edited=last_edited_str,
                )

        projects_response = []
        for project_data in projects_data:
            created_on_str = (
                project_data["created_on"].isoformat()
                if isinstance(project_data["created_on"], datetime)
                else str(project_data["created_on"])
            )
            most_recent_map_details = None
            if project_data["maps"] and len(project_data["maps"]) > 0:
                most_recent_map_details = map_details_by_id.get(
                    project_data["maps"][-1]
                )

            projects_response.append(
                ProjectResponse(
                    id=project_data["id"],
                    title=shown_title(project_data["title"], photo_by_map.get((project_data["maps"] or [""])[-1])),
                    maps=project_data["maps"],
                    created_on=created_on_str,
                    most_recent_version=most_recent_map_details,
                    soft_deleted_at=project_data["soft_deleted_at"],
                    industry=project_data["industry"],
                    is_owner=project_data["is_owner"],
                )
            )

    response = UserProjectsResponse(
        projects=projects_response,
        total_pages=total_pages,
        total_items=total_items,
        industry=shown,
        industry_label=industry.INDUSTRIES[shown]["label"] if shown else None,
        other_industries=[OtherIndustry(**o) for o in others],
    )
    capture_for_session(
        "backend_projects_listed",
        session,
        {
            "page": page,
            "limit": limit,
            "deleted": deleted,
            "industry": shown,
            "project_count": len(projects_response),
            "total_items": total_items,
            "total_pages": total_pages,
            "duration_ms": elapsed_ms(started_at),
        },
    )
    return response


@project_router.get(
    "/{project_id}/sources",
    response_model=List[PostgresConnectionDetails],
    operation_id="list_project_sources",
)
async def list_project_sources(
    project: MundiProject = Depends(get_project),
    session: UserContext = Depends(verify_session_required),
    connection_manager: PostgresConnectionManager = Depends(
        get_postgres_connection_manager
    ),
):
    user_id = session.get_user_id()
    if str(project.owner_uuid) != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the project owner can view sources",
        )
    async with get_async_db_connection() as conn:
        postgres_connections: List[PostgresConnectionDetails] = []

        postgres_conn_results = await conn.fetch(
            """
            SELECT id, connection_uri, connection_name
            FROM project_postgres_connections
            WHERE project_id = $1 AND soft_deleted_at IS NULL
            ORDER BY created_at ASC
            """,
            project.id,
        )

        for postgres_conn_result in postgres_conn_results:
            connection_id = postgres_conn_result["id"]

            # Get AI-generated friendly name and table_count
            summary_result = await conn.fetchrow(
                """
                SELECT friendly_name, table_count
                FROM project_postgres_summary
                WHERE connection_id = $1
                ORDER BY generated_at DESC
                LIMIT 1
                """,
                connection_id,
            )

            # Prefer stored summary values; otherwise fall back to progress from Redis
            if summary_result:
                friendly_name: str = summary_result["friendly_name"]
                table_count: int = summary_result["table_count"] or 0
                processed_tables_count: Optional[int] = None
            else:
                friendly_name = postgres_conn_result["connection_name"] or "Loading..."
                table_count = int(
                    redis.get(f"dbdocumenter:{connection_id}:total_tables") or 0
                )
                processed_tables_count = int(
                    redis.get(f"dbdocumenter:{connection_id}:processed_tables") or 0
                )

            # Get error details recorded for this connection attempt
            connection_details = await connection_manager.get_connection(connection_id)

            postgres_connections.append(
                PostgresConnectionDetails(
                    connection_id=connection_id,
                    table_count=table_count,
                    processed_tables_count=processed_tables_count,
                    friendly_name=friendly_name,
                    is_documented=summary_result is not None,
                    last_error_text=connection_details["last_error_text"],
                    last_error_timestamp=connection_details["last_error_timestamp"],
                )
            )

        return postgres_connections


@project_router.get(
    "/{project_id}", response_model=ProjectResponse, operation_id="get_project"
)
async def get_project_route(
    project: MundiProject = Depends(get_project),
    session: UserContext = Depends(verify_session_required),
):
    async with get_async_db_connection() as conn:
        created_on_str = project.created_on.isoformat()
        most_recent_map_details = None
        newest_photo = None

        maps_value = cast(Sequence[str] | None, project.maps)
        if maps_value and len(maps_value) > 0:
            most_recent_map_id = maps_value[-1]
            map_details = await conn.fetchrow(
                f"""
                SELECT m.title, m.description, m.last_edited, {_NEWEST_PHOTO}
                FROM user_mundiai_maps m
                WHERE m.id = $1 AND m.soft_deleted_at IS NULL
                """,
                most_recent_map_id,
            )
            if map_details:
                newest_photo = map_details["newest_photo"]
                last_edited_str = (
                    map_details["last_edited"].isoformat()
                    if isinstance(map_details["last_edited"], datetime)
                    else str(map_details["last_edited"])
                )
                most_recent_map_details = MostRecentVersion(
                    title=map_details["title"],
                    description=map_details["description"],
                    last_edited=last_edited_str,
                )

        return ProjectResponse(
            id=project.id,
            title=shown_title(project.title, newest_photo),
            maps=project.maps,
            created_on=created_on_str,
            most_recent_version=most_recent_map_details,
            industry=project.industry,
            can_edit=may_edit(project, session),
        )


class ProjectUpdateRequest(BaseModel):
    title: Optional[str] = None


class ProjectUpdateResponse(BaseModel):
    updated: bool


@project_router.post(
    "/{project_id}", response_model=ProjectUpdateResponse, operation_id="update_project"
)
async def update_project(
    update_data: ProjectUpdateRequest,
    project: MundiProject = Depends(edit_project),
):
    async with get_async_db_connection() as conn:
        updated = False

        if update_data.title is not None:
            await conn.execute(
                """
                UPDATE user_mundiai_projects
                SET title = $1
                WHERE id = $2
                """,
                update_data.title,
                project.id,
            )
            updated = True

        return ProjectUpdateResponse(updated=updated)


class PostgresConnectionRequest(BaseModel):
    connection_uri: str
    connection_name: Optional[str] = None


class PostgresConnectionResponse(BaseModel):
    success: bool
    message: str


class PostgresCreateConnectionResponse(BaseModel):
    message: str
    connection_id: str


class DatabaseDocumentationResponse(BaseModel):
    connection_id: str
    connection_name: str
    friendly_name: Optional[str] = None
    documentation: Optional[str] = None
    generated_at: Optional[datetime] = None


@project_router.post(
    "/{project_id}/postgis-connections",
    response_model=PostgresCreateConnectionResponse,
    operation_id="add_postgis_connection",
)
async def add_postgis_connection(
    connection_data: PostgresConnectionRequest,
    background_tasks: BackgroundTasks,
    request: Request,
    project: MundiProject = Depends(get_project),
    session: UserContext = Depends(verify_session_required),
    database_documenter: DatabaseDocumenter = Depends(get_database_documenter),
    connection_manager: PostgresConnectionManager = Depends(
        get_postgres_connection_manager
    ),
    chat_args_provider: ChatArgsProvider = Depends(get_chat_args_provider),
):
    """
    Add a PostgreSQL connection URI to a project.
    Only the project owner or editors can add connections.
    """
    started_at = time.monotonic()
    user_id = session.get_user_id()

    async with get_async_db_connection() as conn:
        # Validate the connection URI format and accessibility
        connection_uri = connection_data.connection_uri.strip()

        # Handle demo database
        if connection_uri == "DEMO":
            demo_uri = os.environ.get("DEMO_POSTGIS_URI")
            if not demo_uri:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Demo database is not available",
                )
            connection_uri = demo_uri

        try:
            processed_uri, was_rewritten = connection_manager.verify_postgresql_uri(
                connection_uri
            )
            # Use the processed URI (which may have been rewritten for Docker)
            connection_uri = processed_uri
        except PostgresConnectionURIError as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=e.message,
            )
        except PostgresConfigurationError:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        # Generate new connection ID
        connection_id = generate_id(prefix="C")

        # Insert the new connection
        await conn.execute(
            """
            INSERT INTO project_postgres_connections
            (id, project_id, user_id, connection_uri, connection_name)
            VALUES ($1, $2, $3, $4, $5)
            """,
            connection_id,
            project.id,
            user_id,
            connection_uri,
            connection_data.connection_name,
        )

        try:
            from src.dependencies.brain_dep import get_brain_service

            payload = {
                "layer_id": connection_id,
                "layer_name": connection_data.connection_name or "Database",
                "user_id": user_id,
                "connection_type": "postgis",
            }
            await get_brain_service().enqueue_hook(conn, "vector_upload", payload)
        except Exception:
            logger.debug(
                "Brain hook enqueue skipped for postgis connection %s", connection_id
            )

        # Start background task to generate database documentation
        try:
            documentation_openai_client = get_openai_client(request)
        except HTTPException as e:
            if e.status_code != status.HTTP_503_SERVICE_UNAVAILABLE:
                raise
            logger.info(
                "Skipping database documentation LLM client for postgis connection %s: %s",
                connection_id,
                e.detail,
            )
            documentation_openai_client = None

        background_tasks.add_task(
            database_documenter.generate_documentation,
            connection_id,
            connection_uri,
            connection_data.connection_name or "Database",
            connection_manager,
            documentation_openai_client,
            chat_args_provider,
            user_id,
        )

        response = PostgresCreateConnectionResponse(
            message="PostgreSQL connection added successfully",
            connection_id=connection_id,
        )
        capture_for_session(
            "backend_postgis_connection_added",
            session,
            {
                "project_id": project.id,
                "connection_id": connection_id,
                "was_demo_connection": connection_data.connection_uri.strip() == "DEMO",
                "connection_rewritten": was_rewritten,
                "duration_ms": elapsed_ms(started_at),
            },
        )
        return response


@project_router.delete(
    "/{project_id}/postgis-connections/{connection_id}",
    response_model=PostgresConnectionResponse,
    operation_id="soft_delete_postgis_connection",
)
async def soft_delete_postgis_connection(
    connection_id: str,
    project: MundiProject = Depends(get_project),
    session: UserContext = Depends(verify_session_required),
):
    """
    Soft delete a PostgreSQL connection from a project.
    Only the project owner or editors can delete connections.
    """
    started_at = time.monotonic()
    async with get_async_db_connection() as conn:
        # Check if the connection exists and belongs to this project
        connection = await conn.fetchrow(
            """
            SELECT id, soft_deleted_at
            FROM project_postgres_connections
            WHERE id = $1 AND project_id = $2
            """,
            connection_id,
            project.id,
        )

        if not connection:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"PostgreSQL connection {connection_id} not found in project {project.id}.",
            )

        if connection["soft_deleted_at"] is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="PostgreSQL connection is already deleted.",
            )

        # Soft delete the connection by setting the timestamp
        await conn.execute(
            """
            UPDATE project_postgres_connections
            SET soft_deleted_at = CURRENT_TIMESTAMP
            WHERE id = $1 AND project_id = $2
            """,
            connection_id,
            project.id,
        )

        response = PostgresConnectionResponse(
            success=True, message="PostgreSQL connection deleted successfully"
        )
        capture_for_session(
            "backend_postgis_connection_deleted",
            session,
            {
                "project_id": project.id,
                "connection_id": connection_id,
                "duration_ms": elapsed_ms(started_at),
            },
        )
        return response


@project_router.get(
    "/{project_id}/postgis-connections/{connection_id}/documentation",
    response_model=DatabaseDocumentationResponse,
    operation_id="get_database_documentation",
)
async def get_database_documentation(
    connection_id: str,
    project: MundiProject = Depends(get_project),
):
    async with get_async_db_connection() as conn:
        # Get the database connection and documentation (most recent summary)
        connection = await conn.fetchrow(
            """
            SELECT
                ppc.id,
                ppc.connection_name,
                pps.friendly_name,
                pps.summary_md,
                pps.generated_at
            FROM project_postgres_connections ppc
            LEFT JOIN project_postgres_summary pps ON ppc.id = pps.connection_id
            WHERE ppc.id = $1 AND ppc.project_id = $2 AND ppc.soft_deleted_at IS NULL
            ORDER BY pps.generated_at DESC
            LIMIT 1
            """,
            connection_id,
            project.id,
        )

        if not connection:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Database connection {connection_id} not found.",
            )

        return DatabaseDocumentationResponse(
            connection_id=connection["id"],
            connection_name=connection["connection_name"] or "Loading...",
            friendly_name=connection["friendly_name"],
            documentation=connection["summary_md"],
            generated_at=connection["generated_at"],
        )


@project_router.post(
    "/{project_id}/postgis-connections/{connection_id}/regenerate-documentation",
    response_model=PostgresConnectionResponse,
    operation_id="regenerate_database_documentation",
)
async def regenerate_database_documentation(
    connection_id: str,
    background_tasks: BackgroundTasks,
    request: Request,
    project: MundiProject = Depends(get_project),
    database_documenter: DatabaseDocumenter = Depends(get_database_documenter),
    connection_manager: PostgresConnectionManager = Depends(
        get_postgres_connection_manager
    ),
    chat_args_provider: ChatArgsProvider = Depends(get_chat_args_provider),
    session: UserContext = Depends(verify_session_required),
):
    async with get_async_db_connection() as conn:
        # Get the database connection
        connection = await conn.fetchrow(
            """
            SELECT id, connection_uri, connection_name
            FROM project_postgres_connections
            WHERE id = $1 AND project_id = $2 AND soft_deleted_at IS NULL
            """,
            connection_id,
            project.id,
        )

        if not connection:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Database connection {connection_id} not found.",
            )

        # Start background task to regenerate database documentation
        user_id = session.get_user_id()
        background_tasks.add_task(
            database_documenter.generate_documentation,
            connection_id,
            connection["connection_uri"],
            connection["connection_name"] or "Database",
            connection_manager,
            get_openai_client(request),
            chat_args_provider,
            user_id,
        )

        return PostgresConnectionResponse(
            success=True, message="Database documentation regeneration started"
        )


class SocialImageCacheBustedError(Exception):
    pass


def _default_social_preview_response(
    base_map_provider: BaseMapProvider,
    *,
    cache_seconds: int = 900,
    stand_in: bool = False,
) -> Response:
    try:
        with open(base_map_provider.get_default_preview_path(), "rb") as f:
            image_data = f.read()
    except OSError as e:
        logger.error("Default social preview is unavailable: %s", e)
        return Response(
            content=b"",
            media_type="image/webp",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            headers={"Cache-Control": "no-store"},
        )

    return Response(
        content=image_data,
        media_type="image/webp",
        headers={
            "Content-Type": "image/webp",
            # A stand-in for a picture that cannot be drawn is kept by no one, so it does not outlast the failure
            "Cache-Control": "no-cache" if stand_in else f"max-age={cache_seconds}, public",
        },
    )


@project_router.get("/{project_id}/social.webp", response_class=Response)
async def get_project_social_preview(
    project_id: str,
    base_map_provider: BaseMapProvider = Depends(get_base_map_provider),
):
    # Public endpoint — thumbnails are loaded via CSS background-image which
    # cannot send Authorization headers.  No sensitive data is exposed.
    from src.database.pool import get_async_read_connection
    from src.database.models import MundiProject

    async with get_async_read_connection() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM user_mundiai_projects WHERE id = $1 AND soft_deleted_at IS NULL",
            project_id,
        )
        if not row:
            raise HTTPException(status_code=404, detail="Project not found")
        project = MundiProject(**dict(row))

    if not project.maps:
        return _default_social_preview_response(base_map_provider)

    latest_map_id = project.maps[-1]

    # If map has no layers, stream the provider's default basemap preview directly
    async with get_async_db_connection() as conn:
        map_row = await conn.fetchrow(
            """
            SELECT layers
            FROM user_mundiai_maps
            WHERE id = $1 AND soft_deleted_at IS NULL
            """,
            latest_map_id,
        )

        layer_ids = (map_row["layers"] or []) if map_row else []
    if not layer_ids:
        return _default_social_preview_response(base_map_provider)

    # S3 configuration - key by map_id instead of project_id
    bucket_name = get_bucket_name()
    s3_key = f"social_previews/map_{latest_map_id}.webp"

    # Try to get the image from S3
    try:
        s3 = await get_async_s3_client()
        s3_response = await s3.get_object(Bucket=bucket_name, Key=s3_key)
        image_data = await s3_response["Body"].read()

    except ClientError:
        # Re-render with semaphore to limit concurrent renders
        async with SOCIAL_RENDER_SEMAPHORE:
            logger.info(
                "Rendering social image for map %s (semaphore acquired)", latest_map_id
            )

            try:
                style_json = await get_map_style_internal(
                    latest_map_id,
                    base_map_provider,
                    only_show_inline_sources=True,
                    inline_s3_endpoint_url=os.environ.get("S3_ENDPOINT_URL"),
                )

                render_response, _ = await render_map_internal(
                    map_id=latest_map_id,
                    bbox=None,
                    width=1200,
                    height=630,
                    renderer="mbgl",
                    bgcolor="#ffffff",
                    style_json=style_json,
                    frame_on_drone=True,
                )

                from PIL import Image, UnidentifiedImageError

                render_body = getattr(render_response, "body", b"") or b""
                if not render_body:
                    raise ValueError("renderer produced empty social preview")

                try:
                    img = Image.open(io.BytesIO(render_body))
                    img.load()
                except UnidentifiedImageError as e:
                    raise ValueError(
                        "renderer produced non-image social preview"
                    ) from e

                webp_buffer = io.BytesIO()
                img.save(webp_buffer, format="WEBP", quality=80, lossless=False)
                image_data = webp_buffer.getvalue()

                s3 = await get_async_s3_client()
                try:
                    await s3.put_object(
                        Bucket=bucket_name,
                        Key=s3_key,
                        Body=image_data,
                        ContentType="image/webp",
                    )
                except Exception as e:
                    logger.warning(
                        "Failed to cache social image for map %s: %s", latest_map_id, e
                    )

            except Exception as e:
                logger.warning(
                    "Social image render failed for map %s; using default preview: %s",
                    latest_map_id,
                    e,
                )
                return _default_social_preview_response(base_map_provider, stand_in=True)

    return Response(
        content=image_data,
        media_type="image/webp",
        headers={
            "Content-Type": "image/webp",
            "Cache-Control": "max-age=900, public",
        },
    )


@project_router.delete(
    "/{project_id}",
    operation_id="delete_project",
    summary="Delete a map",
    description="Marks a map project as deleted (uses soft delete).",
)
async def delete_project(
    project: MundiProject = Depends(edit_project),
    session: UserContext = Depends(verify_session_required),
):
    """
    Soft deletes a map project. This project will no longer be listed in the user's
    list of projects, but will appear in recently deleted projects. Only its owner may delete it: an editor it was
    shared with could, until 2026-10-22.
    """
    _require_owner(project, session, "delete")
    started_at = time.monotonic()
    async with get_async_db_connection() as conn:
        # Soft delete the project
        updated_project = await conn.fetchrow(
            """
            UPDATE user_mundiai_projects
            SET soft_deleted_at = CURRENT_TIMESTAMP
            WHERE id = $1
            RETURNING id
            """,
            project.id,
        )

        if not updated_project:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to delete project",
            )

        capture_backend_event(
            "backend_project_deleted",
            distinct_id=str(project.owner_uuid),
            properties={
                "project_id": project.id,
                "duration_ms": elapsed_ms(started_at),
            },
        )
        return {
            "message": "Project successfully deleted",
            "project_id": project.id,
        }


@project_router.post(
    "/{project_id}/restore",
    operation_id="restore_project",
    summary="Put a deleted map back",
)
async def restore_project(
    project: MundiProject = Depends(own_deleted_project),
    session: UserContext = Depends(verify_session_required),
):
    """Lists a deleted project again, as it was: deleting only marks it, so none of its maps, layers or chats are gone."""
    async with get_async_db_connection(user_id=session.get_user_id()) as conn:
        await conn.execute("UPDATE user_mundiai_projects SET soft_deleted_at = NULL WHERE id = $1", project.id)
    capture_for_session("backend_project_restored", session, {"project_id": project.id})
    return {"project_id": project.id}


def _require_owner(project: MundiProject, session: UserContext, action: str) -> None:
    """403 unless the signed-in user owns the project (with sign-in on; the legacy single-user mode has one user)."""
    if external_auth_enabled() and not project_people.owns(project.owner_uuid, session.get_user_id()):
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"Only the project's owner can {action} it")


class ProjectPerson(BaseModel):
    user_id: str
    email: Optional[str] = None
    role: Optional[str] = None  # editor or viewer; None for the owner


class ProjectGuest(BaseModel):
    id: int
    email: str
    role: str  # editor or viewer
    status: str  # invited (not signed in yet) or active
    expires_at: str  # when their access ends (ISO)


class ProjectPeopleResponse(BaseModel):
    owner: ProjectPerson
    people: List[ProjectPerson]  # the people it is shared with
    can_share: bool  # the signed-in user owns it (and sign-in is on)
    colleagues: List[ProjectPerson] = []  # who the owner may share with; empty for everyone else
    guests: List[ProjectGuest] = []  # people outside the organization with this project only, for a time; owner only
    guest_days: List[int] = list(project_people.GUEST_DAYS)


class ShareRequest(BaseModel):
    email: str
    role: project_people.Role = "editor"


async def _people_response(conn, project: MundiProject, session: UserContext, listed: dict) -> ProjectPeopleResponse:
    can_share = external_auth_enabled() and project_people.owns(project.owner_uuid, session.get_user_id())
    return ProjectPeopleResponse(
        owner=ProjectPerson(**listed["owner"]),
        people=[ProjectPerson(**p) for p in listed["people"]],
        can_share=can_share,
        colleagues=[ProjectPerson(**c) for c in await project_people.colleagues(conn, session.get_user_id())]
        if can_share else [],
        guests=[ProjectGuest(**g) for g in listed.get("guests", [])] if can_share else [],
    )


@project_router.get("/{project_id}/people", response_model=ProjectPeopleResponse, operation_id="list_project_people")
async def list_project_people(
    project: MundiProject = Depends(get_project),
    session: UserContext = Depends(verify_session_required),
):
    """Who the project is shared with; for its owner, also the colleagues it can be shared with."""
    async with get_async_db_connection(user_id=session.get_user_id()) as conn:
        return await _people_response(conn, project, session, await project_people.people(conn, project.id))


@project_router.put("/{project_id}/people", response_model=ProjectPeopleResponse, operation_id="share_project")
async def share_project(
    body: ShareRequest,
    project: MundiProject = Depends(get_project),
    session: UserContext = Depends(verify_session_required),
):
    """Shares the project with a colleague of its owner (someone in one of the owner's organizations) as editor or
    viewer, or changes their role. Owner only."""
    _require_owner(project, session, "share")
    async with get_async_db_connection(user_id=session.get_user_id()) as conn:
        try:
            listed = await project_people.share(conn, project.id, session.get_user_id(), body.email, body.role)
        except project_people.NotOwner:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the project's owner can share it")
        except project_people.NotShareable:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                f"{body.email} is not in your organization yet. Invite them from People first, then share.",
            )
        capture_for_session("backend_project_shared", session, {"project_id": project.id, "role": body.role})
        return await _people_response(conn, project, session, listed)


@project_router.delete(
    "/{project_id}/people/{user_id}", response_model=ProjectPeopleResponse, operation_id="unshare_project"
)
async def unshare_project(
    user_id: uuid.UUID,
    project: MundiProject = Depends(get_project),
    session: UserContext = Depends(verify_session_required),
):
    """Stops sharing the project with someone (the owner always keeps it). Owner only."""
    _require_owner(project, session, "change who has")
    async with get_async_db_connection(user_id=session.get_user_id()) as conn:
        try:
            listed = await project_people.unshare(conn, project.id, session.get_user_id(), str(user_id))
        except project_people.NotOwner:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the project's owner can change who has it")
        capture_for_session("backend_project_unshared", session, {"project_id": project.id})
        return await _people_response(conn, project, session, listed)


class GuestRequest(BaseModel):
    email: str
    role: project_people.Role = "viewer"
    days: int = 7


@project_router.post("/{project_id}/guests", response_model=ProjectPeopleResponse, operation_id="invite_project_guest")
async def invite_project_guest(
    body: GuestRequest,
    project: MundiProject = Depends(get_project),
    session: UserContext = Depends(verify_session_required),
):
    """Shares this one project with anyone by email for 1, 7 or 30 days (a guest; src/services/project_people.py):
    the address gets an invitation and opens the project by signing in with it. Inviting again renews the time and
    changes the role. Owner only."""
    _require_owner(project, session, "share")
    async with get_async_db_connection(user_id=session.get_user_id()) as conn:
        try:
            guest = await project_people.invite_guest(conn, project.id, session.get_user_id(), body.email,
                                                      body.role, body.days)
        except project_people.NotOwner:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the project's owner can share it")
        except ValueError as e:  # NotGuest or days
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
        if not guest["signed_in"]:
            invitation = await asyncio.to_thread(workos_auth.invite_guest, guest["email"], body.days)
            if invitation:
                await project_people.note_invitation(conn, guest["id"], invitation)
        capture_for_session("backend_project_guest_invited", session,
                            {"project_id": project.id, "role": body.role, "days": body.days})
        return await _people_response(conn, project, session, await project_people.people(conn, project.id))


@project_router.delete(
    "/{project_id}/guests/{guest_id}", response_model=ProjectPeopleResponse, operation_id="remove_project_guest"
)
async def remove_project_guest(
    guest_id: int,
    project: MundiProject = Depends(get_project),
    session: UserContext = Depends(verify_session_required),
):
    """Ends a guest's access to this project now. Owner only."""
    _require_owner(project, session, "change who has")
    async with get_async_db_connection(user_id=session.get_user_id()) as conn:
        try:
            invitation = await project_people.remove_guest(conn, project.id, session.get_user_id(), guest_id)
        except project_people.NotOwner:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the project's owner can change who has it")
        except LookupError:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No such guest on this project")
        if invitation:
            await asyncio.to_thread(workos_auth.revoke_guest_invitation, invitation)
        capture_for_session("backend_project_guest_removed", session, {"project_id": project.id})
        return await _people_response(conn, project, session, await project_people.people(conn, project.id))


@project_router.get("/embed/v1/{project_id}.html", response_class=HTMLResponse)
async def get_project_embed(
    project_id: str,
    request: Request,
    base_map_provider: BaseMapProvider = Depends(get_base_map_provider),
    allowed_origins: List[str] = Depends(require_auth),
):
    async with get_async_db_connection() as conn:
        project_data = await conn.fetchrow(
            """
            SELECT id, maps, title
            FROM user_mundiai_projects
            WHERE id = $1 AND soft_deleted_at IS NULL
            """,
            project_id,
        )

        if not project_data:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Project {project_id} not found",
            )

        maps = project_data["maps"]
        project_title = project_data["title"] or "Untitled Map"
        if not maps or len(maps) == 0:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Project has no maps"
            )

        latest_map_id = maps[-1]

        # Get layers for the latest map to calculate bounds
        map_result = await conn.fetchrow(
            """
            SELECT layers
            FROM user_mundiai_maps
            WHERE id = $1 AND soft_deleted_at IS NULL
            """,
            latest_map_id,
        )

        if not map_result or not map_result["layers"]:
            all_layers = []
        else:
            all_layers = await conn.fetch(
                """
                SELECT bounds
                FROM map_layers
                WHERE layer_id = ANY($1)
                """,
                map_result["layers"],
            )

    # Calculate bounds from all layers
    bounds_list = [layer["bounds"] for layer in all_layers if layer.get("bounds")]
    center = [0, 0]
    zoom = 2

    if bounds_list:
        xs = [b[0] for b in bounds_list] + [b[2] for b in bounds_list]
        ys = [b[1] for b in bounds_list] + [b[3] for b in bounds_list]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)

        # Apply 25% padding
        ZOOM_PADDING_PCT = 25
        pad_x = (max_x - min_x) * ZOOM_PADDING_PCT / 100
        pad_y = (max_y - min_y) * ZOOM_PADDING_PCT / 100
        min_x -= pad_x
        max_x += pad_x
        min_y -= pad_y
        max_y += pad_y

        center = [(min_x + max_x) / 2, (min_y + max_y) / 2]

        # Calculate zoom to fit both longitude and latitude spans
        lon_span = max_x - min_x
        lat_span = max_y - min_y
        zoom_lon = math.log2(360.0 / lon_span) if lon_span else None
        zoom_lat = math.log2(180.0 / lat_span) if lat_span else None

        zoom = (
            min(zoom_lon, zoom_lat) if zoom_lon and zoom_lat else zoom_lon or zoom_lat
        )
        if zoom is None or zoom <= 0:
            zoom = 2
        else:
            zoom = max(0.5, min(zoom, 18))

    # Get the style JSON directly instead of making client request it
    from src.services.map_service import get_map_style_internal

    style_json = await get_map_style_internal(
        latest_map_id,
        base_map_provider,
        only_show_inline_sources=True,
        inline_s3_endpoint_url=os.environ.get("S3_ENDPOINT_URL"),
    )

    # Override the calculated center and zoom in the style JSON
    if bounds_list:
        style_json["center"] = center
        style_json["zoom"] = zoom

    style_json_str = json.dumps(style_json)

    base_map_csp = base_map_provider.get_csp_policies()
    base_csp = {
        "frame-ancestors": ["'self'"] + allowed_origins,
        "script-src": ["'self'", "'unsafe-inline'", "https://unpkg.com"],
        "worker-src": ["'self'", "blob:"],
        "style-src": ["'self'", "'unsafe-inline'", "https://unpkg.com"],
        "connect-src": ["'self'", "https://unpkg.com"],
        "img-src": ["'self'", "data:"],
        "font-src": ["'self'", "https://unpkg.com"],
    }

    for directive, sources in base_map_csp.items():
        if directive in base_csp:
            base_csp[directive].extend(sources)
        else:
            base_csp[directive] = sources

    csp_parts = []
    for directive, sources in base_csp.items():
        sources_str = " ".join(sources)
        csp_parts.append(f"{directive} {sources_str}")
    csp_header = "; ".join(csp_parts)

    html_content = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Mundi Map Embed</title>
    <meta name="viewport" content="initial-scale=1,maximum-scale=1,user-scalable=no">
    <link href="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.css" rel="stylesheet">
    <script src="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.js"></script>
    <style>
        body {{ margin: 0; padding: 0; }}
        #map {{ position: absolute; top: 0; bottom: 0; width: 100%; }}
        #title-overlay {{
            position: absolute;
            top: 10px;
            left: 10px;
            background: #1e2939;
            color: white;
            padding: 8px 12px;
            border-radius: 4px;
            font-family: Arial, sans-serif;
            font-size: 14px;
            font-weight: 600;
            z-index: 1000;
            max-width: calc(100% - 40px);
            box-sizing: border-box;
            word-wrap: break-word;
        }}
    </style>
</head>
<body>
    <div id="map"></div>
    <div id="title-overlay">{project_title}</div>
    <script>
        const map = new maplibregl.Map({{
            container: 'map',
            attributionControl: {{
                compact: false
            }},
            style: {style_json_str}
        }});

        map.addControl(new maplibregl.NavigationControl());
    </script>
</body>
</html>"""

    headers = {
        "Content-Type": "text/html; charset=utf-8",
        "Content-Security-Policy": csp_header,
        "X-Frame-Options": "SAMEORIGIN",
    }

    return HTMLResponse(content=html_content, headers=headers)


# ---------------------------------------------------------------------------
# Document upload for Brain
# ---------------------------------------------------------------------------

DOC_MAX_FILE_SIZE = 50 * 1024 * 1024  # 50 MB
DOC_MAX_PDF_PAGES = 500
DOC_ALLOWED_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".md", ".csv"}


class DocumentUploadResponse(BaseModel):
    document_id: str
    slug: str
    title: str
    status: str


async def _extract_text_pdf(data: bytes) -> str:
    def _extract(pdf_bytes: bytes) -> str:
        from pypdf import PdfReader
        import io as _io

        reader = PdfReader(_io.BytesIO(pdf_bytes))
        if len(reader.pages) > DOC_MAX_PDF_PAGES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"PDF has {len(reader.pages)} pages, max is {DOC_MAX_PDF_PAGES}.",
            )
        parts = []
        for page in reader.pages:
            text = page.extract_text()
            if text:
                parts.append(text)
        return "\n\n".join(parts)

    return await asyncio.to_thread(_extract, data)


async def _extract_text_docx(data: bytes) -> str:
    def _extract(docx_bytes: bytes) -> str:
        from docx import Document
        import io as _io

        doc = Document(_io.BytesIO(docx_bytes))
        parts = []
        for para in doc.paragraphs:
            if para.text.strip():
                parts.append(para.text)
        for table in doc.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                if cells:
                    parts.append(" | ".join(cells))
        return "\n\n".join(parts)

    return await asyncio.to_thread(_extract, data)


async def _extract_text_xlsx(data: bytes) -> str:
    def _extract(xlsx_bytes: bytes) -> str:
        from openpyxl import load_workbook
        import io as _io

        wb = load_workbook(_io.BytesIO(xlsx_bytes), read_only=True, data_only=True)
        parts = []
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            parts.append(f"Sheet: {sheet_name}")
            for row in ws.iter_rows(values_only=True):
                cells = [str(c) for c in row if c is not None]
                if cells:
                    parts.append(" | ".join(cells))
        wb.close()
        return "\n\n".join(parts)

    return await asyncio.to_thread(_extract, data)


async def _extract_text_pptx(data: bytes) -> str:
    def _extract(pptx_bytes: bytes) -> str:
        from pptx import Presentation
        import io as _io

        prs = Presentation(_io.BytesIO(pptx_bytes))
        parts = []
        for i, slide in enumerate(prs.slides, 1):
            slide_parts = [f"Slide {i}:"]
            for shape in slide.shapes:
                if shape.has_text_frame:
                    for para in shape.text_frame.paragraphs:
                        if para.text.strip():
                            slide_parts.append(para.text)
                if shape.has_table:
                    for row in shape.table.rows:
                        cells = [
                            cell.text.strip() for cell in row.cells if cell.text.strip()
                        ]
                        if cells:
                            slide_parts.append(" | ".join(cells))
            if len(slide_parts) > 1:
                parts.append("\n".join(slide_parts))
        return "\n\n".join(parts)

    return await asyncio.to_thread(_extract, data)


def _extract_text_plain(data: bytes) -> str:
    for encoding in ("utf-8", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


@project_router.post(
    "/{project_id}/upload-document",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a document to Brain for Sage search",
)
async def upload_document_to_brain(
    project_id: str,
    file: UploadFile = File(...),
    project: MundiProject = Depends(edit_project),
    session: UserContext = Depends(verify_session_required),
):
    """Upload a PDF, DOCX, XLSX, PPTX, or TXT file into Brain.

    Text is extracted, stored as a brain page, and becomes searchable by Sage.
    The raw file is stored in S3 for reference.
    """
    from src.dependencies.brain_dep import get_brain_service
    from src.services.brain_service import PageInput, TimelineInput, _validate_slug
    import uuid

    user_id = session.get_user_id()

    filename = file.filename or "document"
    ext = os.path.splitext(filename)[1].lower()
    if ext not in DOC_ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Sage cannot read {ext or 'these'} files. Choose a PDF, Word, Excel, PowerPoint, text or CSV file.",
        )

    data = await file.read()
    if len(data) > DOC_MAX_FILE_SIZE:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"This file is {len(data) / 1024 / 1024:.1f} MB; the most Sage can take is {DOC_MAX_FILE_SIZE / 1024 / 1024:.0f} MB.",
        )
    if len(data) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This file is empty.",
        )

    extractors = {
        ".pdf": _extract_text_pdf,
        ".docx": _extract_text_docx,
        ".xlsx": _extract_text_xlsx,
        ".pptx": _extract_text_pptx,
    }
    extractor = extractors.get(ext)
    if extractor:
        try:
            text = await extractor(data)
        except HTTPException:
            raise
        except Exception as e:
            logger.exception("A %s document could not be read", ext)
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="This file could not be read. It may be damaged, or locked with a password.",
            ) from e
    else:
        text = _extract_text_plain(data)

    if not text.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="There are no words in this file that Sage can read. A scanned page is a picture, not text.",
        )

    doc_id = uuid.uuid4().hex[:16]
    title = os.path.splitext(filename)[0]
    slug = _validate_slug(f"doc-{project_id[:8]}-{doc_id}")
    content_hash = await asyncio.to_thread(lambda: hashlib.sha256(data).hexdigest())
    now = datetime.now(timezone.utc)

    # Upload raw file to S3
    s3_key = f"brain-docs/{project_id}/{doc_id}{ext}"
    try:
        s3_client = await get_async_s3_client()
        await s3_client.put_object(
            Bucket=get_bucket_name(),
            Key=s3_key,
            Body=data,
        )
    except Exception:
        logger.warning(
            "S3 upload failed for brain doc %s, continuing without raw file storage",
            doc_id,
        )
        s3_key = ""

    brain = get_brain_service()
    # The document belongs to this project's industry (MundiProject.industry): Brain's row-level security
    # labels it from app.industry and only shows it to that industry.
    from src.database.pool import set_request_industry

    set_request_industry(project.industry)
    async with get_async_db_connection(user_id=user_id) as conn:
        async with conn.transaction():
            await brain.put_page(
                conn,
                slug,
                PageInput(
                    type="source_document",
                    title=title,
                    compiled_truth=text,
                    frontmatter={
                        "source_type": "document_upload",
                        "original_filename": filename,
                        "s3_key": s3_key,
                        "file_size_bytes": len(data),
                        "content_type": file.content_type,
                        "project_id": project_id,
                    },
                    content_hash=content_hash,
                ),
                owner_uuid=user_id,
            )

            await conn.execute(
                """
                UPDATE brain_pages
                SET source_id  = $2,
                    fetched_at = $3
                WHERE slug = $1
                """,
                slug,
                f"document-upload-{project_id[:8]}",
                now,
            )

            await brain.add_timeline_entry(
                conn,
                slug,
                TimelineInput(
                    date=date.today(),
                    summary=f"Document uploaded: {filename}",
                    source="document_upload",
                ),
                owner_uuid=user_id,
            )

    logger.info(
        "Document uploaded to Brain: %s (%s, %d bytes, %d chars text)",
        slug,
        filename,
        len(data),
        len(text),
    )

    return DocumentUploadResponse(
        document_id=doc_id,
        slug=slug,
        title=title,
        status="ready",
    )

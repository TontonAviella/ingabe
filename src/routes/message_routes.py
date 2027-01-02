from fastapi import APIRouter, HTTPException, status, Request, Depends
from fastapi.responses import JSONResponse
from datetime import datetime, timedelta
from typing import Any, Awaitable, List, Optional, Union
from collections import defaultdict
from pydantic import BaseModel, Field
import asyncpg
import base64
import copy
import hashlib
import logging
import math
import os
import json
import re
import time
from fastapi import BackgroundTasks
from opentelemetry import trace
import asyncio
import traceback
import uuid as _uuid
from src.services.legacy_tool_shim import (
    LEGACY_HANDLERS,
    LegacyToolContext,
    execute_legacy_tool,
)
from src.dependencies.dag import get_map
from src.services.project_people import MAP_WORK_COLUMNS, can_work_on_map
from typing import Callable
from src.dependencies.rate_limiter import expensive_limit
from src.dependencies.sage_allowed import question_left
from src.dependencies.redis_client import get_redis_client
from openai.types.chat.chat_completion_message import ChatCompletionMessage
from openai.types.chat.chat_completion_tool_message_param import (
    ChatCompletionToolMessageParam,
)
from openai.types.chat.chat_completion_user_message_param import (
    ChatCompletionUserMessageParam,
)
from openai.types.chat.chat_completion_system_message_param import (
    ChatCompletionSystemMessageParam,
)
from openai.types.chat.chat_completion_message_param import (
    ChatCompletionMessageParam,
)
from openai.types.chat import ChatCompletionMessageToolCall
from openai import APIError, BadRequestError


from src.structures import (
    async_conn,
    SanitizedMessage,
    convert_mundi_message_to_sanitized,
)
from src.utils import get_chat_client_for_model, get_openai_client
from src.llm_defaults import supports_strict_tool_schema, usage_extra_body
from src.models.messages import ANSWER_CARD, _parse_tool_args as _clean_tool_args, read_tool_args
from src.routes.postgres_routes import get_map_description
from src.services.brain_context import extract_user_message_text
from src.services.claude_chat import with_prompt_cache
from src.services.map_service import (
    generate_id,
)
from src.services.life_harness import (
    ANSWER_NOW,
    ToolRounds,
    life_harness_tool_signature,
    repeated_life_harness_tool_error,
    validate_life_harness_tool_args,
)
from src.services.tool_call_scrubber import _ToolCallTextScrubber
from src.services.posthog_analytics import capture_for_session, elapsed_ms
from src.dependencies import health_metrics
from src.services.admin_boundaries import place_asked_for
from src.services.sage_flight_recorder import sage_turn_trace
from src.services import allowances, card_questions, chat_memory, chat_turns, data_coverage, industry, llm_cache, map_versions, project_partner, registered_parcels, sage_numbers
from src.database.pool import BorrowingConnection, get_request_industry, set_request_industry
from src.database.rwanda_reader import READER_ROLES, RWANDA_INTERNAL_CONNECTION_NAME, reader_uri, tables_for
from src.services.sage_result_checks import apply_result_checks
from src.geoprocessing.dispatch import (
    get_tools,
)
from src.dependencies.conversation import get_or_create_conversation
from src.dependencies.postgis import get_postgis_provider
from src.dependencies.layer_describer import LayerDescriber, get_layer_describer
from src.dependencies.chat_completions import ChatArgsProvider, get_chat_args_provider
from src.dependencies.map_state import (
    MapStateProvider,
    get_map_state_provider,
    SelectedFeature,
)
from src.dependencies.system_prompt import (
    SystemPromptProvider,
    get_system_prompt_provider,
)
from src.dependencies.sage_routing import (
    ADMIN_BOUNDARY_TOOL,
    FastToolCall,
    PHOTO_TOOLS,
    RASTER_FACT_TOOL,
    RASTER_H3_CONTEXT_TOOL,
    RASTER_OBJECT_CANDIDATES_TOOL,
    PHOTO_CARD,
    PARCEL_TOOL,
    PLACE_PLANTS_TOOL,
    SATELLITE_VIEW_TOOL,
    build_project_fast_tool_call,
    detect_raster_building_count_question,
    extract_last_user_text,
    select_ready_fast_raster_layer,
)
from src.dependencies.sage_turn_request import (
    abdication_guard_enabled,
    add_tool_call_delta,
    apply_tool_shortlist,
    fit_request,
    build_sage_tools_payload,
    guard_request,
    guard_tool_calls,
    guard_tools,
    RATE_LIMIT_RETRIES,
    is_abdication,
    plan_sage_turn,
    rate_limit_retry_after,
    rate_limit_user_message,
    tool_call_for_provider,
    tool_shortlist_k,
)
from src.dependencies.session import (
    verify_session_required,
    UserContext,
)
from src.dependencies.postgres_connection import (
    PostgresConnectionManager,
    get_postgres_connection_manager,
)
from src.database.models import (
    MundiChatCompletionMessage,
    MundiMap,
    MapLayer,
    Conversation,
)
from src.routes.websocket import kue_ephemeral_action, kue_notify_error, kue_stream_token
from src.tools import chat_layers, registered_parcel
from src.tools.pyd import IngabeToolCallMetaArgs
from src.dependencies.pydantic_tools import (
    get_pydantic_tool_calls,
    PydanticToolRegistry,
)
from src.time_limit import within

logger = logging.getLogger(__name__)

# Tools the loop offers but that are not schemas in get_tools(): added by hand in the loop itself.
_HARDCODED_TOOL_NAMES = frozenset({
    "add_layer_to_map", "zoom_to_bounds", "set_layer_style", "new_layer_from_postgis", "create_point_layer",
})


def replayable_tool_names() -> set[str]:
    """Every tool name Sage's loop can offer: a past call of one of these is replayed with its result, never dropped.

    Built from the same schemas the loop sends (build_sage_tools_payload), so a tool added there cannot be missing
    here. On 2026-10-14 reverse_geocode_coordinates (defined in build_sage_tools_payload only) was missing: each
    replay dropped Sage's call and its result, so Sage asked again every 4 s until the person stopped it.
    """
    from src.dependencies.pydantic_tools import get_pydantic_tool_calls

    calls = get_pydantic_tool_calls()
    offered = build_sage_tools_payload(calls, {"L": "layer"})
    return (set(_HARDCODED_TOOL_NAMES) | {t["function"]["name"] for t in offered}
            | {t["function"]["name"] for t in get_tools()} | set(calls) | set(LEGACY_HANDLERS))
tracer = trace.get_tracer(__name__)

# Compact deterministic IDs for each project's internal Rwanda PostGIS
# connection. The database column is varchar(12), so keep these short.
# The approved tables and the read-only login that enforces them: src/database/rwanda_reader.py.
_SQL_TABLE_REF_RE = re.compile(
    r'\b(?:from|join)\s+((?:"?[a-zA-Z_][a-zA-Z0-9_]*"?\.)?"?[a-zA-Z_][a-zA-Z0-9_]*"?)',
    re.IGNORECASE,
)


def _compact_project_hash(prefix: str, project_id: str) -> str:
    digest = hashlib.blake2s(project_id.encode("utf-8"), digest_size=8).digest()
    token = base64.b32encode(digest).decode("ascii").lower().rstrip("=")
    return f"{prefix}{token[:11]}"


def _rwanda_internal_conn_id(project_id: str) -> str:
    return _compact_project_hash("C", project_id)


def _rwanda_internal_summary_id(project_id: str) -> str:
    return _compact_project_hash("S", project_id)


def _referenced_sql_tables(query: str) -> set[str]:
    tables: set[str] = set()
    for match in _SQL_TABLE_REF_RE.finditer(query):
        ref = match.group(1).replace('"', "")
        tables.add(ref.split(".")[-1].lower())
    return tables


def validate_internal_rwanda_query(query: str, industry: Optional[str] = "agriculture") -> None:
    """A friendly early error for tables this project's industry may not read (the reader roles enforce it)."""
    referenced = _referenced_sql_tables(query)
    if not referenced:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Internal Rwanda queries must reference an allowed Rwanda table",
        )
    disallowed = sorted(referenced - tables_for(industry))
    if disallowed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Internal Rwanda connection can only query approved Rwanda "
                f"tables; blocked: {', '.join(disallowed)}"
            ),
        )


def is_internal_rwanda_connection(
    connection_id: str,
    project_id: str,
    connection_name: str | None,
) -> bool:
    return (
        connection_id == _rwanda_internal_conn_id(project_id)
        and connection_name == RWANDA_INTERNAL_CONNECTION_NAME
    )


_PROVINCES = """
    CREATE OR REPLACE VIEW rwanda_province_boundaries AS
    SELECT
        province,
        ST_Multi(ST_UnaryUnion(ST_Collect(geom)))::geometry(MultiPolygon, 4326) AS geom,
        ST_XMin(ST_Extent(geom))::double precision AS bbox_west,
        ST_YMin(ST_Extent(geom))::double precision AS bbox_south,
        ST_XMax(ST_Extent(geom))::double precision AS bbox_east,
        ST_YMax(ST_Extent(geom))::double precision AS bbox_north
    FROM (
        SELECT
            CASE district
                WHEN 'Gasabo' THEN 'Kigali City'
                WHEN 'Kicukiro' THEN 'Kigali City'
                WHEN 'Nyarugenge' THEN 'Kigali City'
                WHEN 'Burera' THEN 'Northern Province'
                WHEN 'Gakenke' THEN 'Northern Province'
                WHEN 'Gicumbi' THEN 'Northern Province'
                WHEN 'Musanze' THEN 'Northern Province'
                WHEN 'Rulindo' THEN 'Northern Province'
                WHEN 'Gisagara' THEN 'Southern Province'
                WHEN 'Huye' THEN 'Southern Province'
                WHEN 'Kamonyi' THEN 'Southern Province'
                WHEN 'Muhanga' THEN 'Southern Province'
                WHEN 'Nyamagabe' THEN 'Southern Province'
                WHEN 'Nyanza' THEN 'Southern Province'
                WHEN 'Nyaruguru' THEN 'Southern Province'
                WHEN 'Ruhango' THEN 'Southern Province'
                WHEN 'Bugesera' THEN 'Eastern Province'
                WHEN 'Gatsibo' THEN 'Eastern Province'
                WHEN 'Kayonza' THEN 'Eastern Province'
                WHEN 'Kirehe' THEN 'Eastern Province'
                WHEN 'Ngoma' THEN 'Eastern Province'
                WHEN 'Nyagatare' THEN 'Eastern Province'
                WHEN 'Rwamagana' THEN 'Eastern Province'
                WHEN 'Karongi' THEN 'Western Province'
                WHEN 'Ngororero' THEN 'Western Province'
                WHEN 'Nyabihu' THEN 'Western Province'
                WHEN 'Nyamasheke' THEN 'Western Province'
                WHEN 'Rubavu' THEN 'Western Province'
                WHEN 'Rusizi' THEN 'Western Province'
                WHEN 'Rutsiro' THEN 'Western Province'
            END AS province,
            geom
        FROM rwanda_district_boundaries
    ) districts
    WHERE province IS NOT NULL
    GROUP BY province
"""


async def _have_province_table(conn) -> None:
    """Makes the view of the provinces where it is missing. Until 2027-01-02 every question made it anew, and of two people who asked
    at the same moment one was refused by the database ("tuple concurrently updated") and lost the quick answer."""
    if not await conn.fetchval("SELECT to_regclass('public.rwanda_district_boundaries') IS NOT NULL "
                               "AND to_regclass('public.rwanda_province_boundaries') IS NULL"):
        return
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('rwanda_province_boundaries', 0))")
        await conn.execute(_PROVINCES)
        for role in READER_ROLES:  # a view first made after the reader-role migration
            await conn.execute(f"GRANT SELECT ON rwanda_province_boundaries TO {role}")


async def _ensure_rwanda_postgis_connection(
    conn, project_id: str, user_id: str,
) -> str | None:
    """Auto-provision an internal PostGIS connection for Rwanda data.

    Creates a project_postgres_connections row pointing to the app's own
    database so Sage can use new_layer_from_postgis to create layers from
    rwanda_district_boundaries, rwanda_cell_boundaries, etc.

    Returns the connection ID, or None on failure.
    """
    try:
        connection_id = _rwanda_internal_conn_id(project_id)
        summary_id = _rwanda_internal_summary_id(project_id)
        existing = await conn.fetchrow(
            """
            SELECT id, project_id, user_id, soft_deleted_at, connection_uri
            FROM project_postgres_connections
            WHERE id = $1
            """,
            connection_id,
        )
        # Logs in as the project's industry's read-only reader role (it can SELECT only the approved tables).
        uri = reader_uri(await industry.industry_of_project(conn, project_id))

        if existing:
            if existing["project_id"] != project_id:
                logger.error(
                    "Rwanda internal connection ID collision: id=%s existing_project=%s new_project=%s",
                    connection_id,
                    existing["project_id"],
                    project_id,
                )
                return None
            # Un-delete if soft-deleted, and ensure correct project + user
            needs_update = (
                existing["soft_deleted_at"] is not None
                or str(existing["user_id"]) != str(user_id)
                or existing["connection_uri"] != uri
            )
            if needs_update:
                await conn.execute(
                    """
                    UPDATE project_postgres_connections
                    SET project_id = $1,
                        user_id = $2,
                        connection_uri = $3,
                        connection_name = $5,
                        soft_deleted_at = NULL
                    WHERE id = $4
                    """,
                    project_id, user_id, uri, connection_id, RWANDA_INTERNAL_CONNECTION_NAME,
                )
                logger.info(
                    "Updated Rwanda PostGIS connection: project=%s soft_deleted=%s uri_changed=%s",
                    project_id,
                    existing["soft_deleted_at"] is not None,
                    existing["connection_uri"] != uri,
                )
        else:
            await conn.execute(
                """
                INSERT INTO project_postgres_connections
                (id, project_id, user_id, connection_uri, connection_name)
                VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT (id) DO NOTHING
                """,
                connection_id,
                project_id,
                user_id,
                uri,
                RWANDA_INTERNAL_CONNECTION_NAME,
            )
            logger.info("Auto-provisioned Rwanda PostGIS connection %s for project %s",
                         connection_id, project_id)

        # Province boundaries are derived from district polygons. Keeping this
        # as a view avoids a separate seed step while giving Sage a real
        # province polygon surface for map display.
        await _have_province_table(conn)

        # Dynamically count which Rwanda admin tables actually exist
        _RWANDA_TABLES = [
            "rwanda_province_boundaries",
            "rwanda_district_boundaries",
            "rwanda_sector_boundaries",
            "rwanda_cell_boundaries",
            "rwanda_village_boundaries",
        ]
        existing_tables = await conn.fetch(
            """
            SELECT table_name FROM information_schema.tables
            WHERE table_schema = 'public'
              AND table_name = ANY($1::text[])
            """,
            _RWANDA_TABLES,
        )
        _table_count = len(existing_tables)

        # Build schema summary including only tables that actually exist
        _existing_set = {r["table_name"] for r in existing_tables}
        _summary_parts = ["## Rwanda Administrative Boundaries\n"]

        if "rwanda_province_boundaries" in _existing_set:
            _summary_parts.append(
                "### rwanda_province_boundaries\n"
                "All 5 Rwanda provinces/city areas derived from district polygons.\n"
                "| Column | Type | Description |\n"
                "|--------|------|-------------|\n"
                "| province | text | Province name (Kigali City, Eastern Province, Northern Province, Southern Province, Western Province) |\n"
                "| geom | geometry(MultiPolygon, 4326) | Province boundary |\n"
            )
        if "rwanda_district_boundaries" in _existing_set:
            _summary_parts.append(
                "### rwanda_district_boundaries\n"
                "All 30 Rwanda districts with polygon geometries.\n"
                "| Column | Type | Description |\n"
                "|--------|------|-------------|\n"
                "| district | text | District name (primary key, e.g. 'Nyagatare', 'Bugesera') |\n"
                "| geom | geometry(MultiPolygon, 4326) | District boundary |\n"
            )
        if "rwanda_sector_boundaries" in _existing_set:
            _summary_parts.append(
                "### rwanda_sector_boundaries\n"
                "All Rwanda sectors with polygon geometries.\n"
                "| Column | Type | Description |\n"
                "|--------|------|-------------|\n"
                "| sector_id | integer | Primary key |\n"
                "| sector_name | text | Sector name |\n"
                "| district_name | text | Parent district |\n"
                "| geom | geometry(MultiPolygon, 4326) | Sector boundary |\n"
            )
        if "rwanda_cell_boundaries" in _existing_set:
            _summary_parts.append(
                "### rwanda_cell_boundaries\n"
                "All ~2,148 Rwanda cells with polygon geometries.\n"
                "| Column | Type | Description |\n"
                "|--------|------|-------------|\n"
                "| cell_id | integer | Primary key |\n"
                "| cell_name | text | Cell name |\n"
                "| sector_name | text | Parent sector |\n"
                "| district_name | text | Parent district |\n"
                "| geom | geometry(MultiPolygon, 4326) | Cell boundary |\n"
            )
        if "rwanda_village_boundaries" in _existing_set:
            _summary_parts.append(
                "### rwanda_village_boundaries\n"
                "All ~14,815 Rwanda villages with polygon geometries.\n"
                "| Column | Type | Description |\n"
                "|--------|------|-------------|\n"
                "| village_id | integer | Primary key |\n"
                "| village_name | text | Village name |\n"
                "| cell_name | text | Parent cell |\n"
                "| sector_name | text | Parent sector |\n"
                "| district_name | text | Parent district |\n"
                "| geom | geometry(MultiPolygon, 4326) | Village boundary |\n"
            )

        _summary_parts.append(
            "\n### Admin hierarchy\n"
            "Province (5) → District (30) → Sector (~416) → Cell (~2,148) → Village (~14,815)\n\n"
            "### Usage with new_layer_from_postgis\n"
            "Queries MUST return columns named `id` and `geom`.\n"
            "Example (provinces): `SELECT province AS id, province, geom "
            "FROM rwanda_province_boundaries`\n"
            "Example (districts): `SELECT district AS id, geom "
            "FROM rwanda_district_boundaries`\n"
            "Example (sectors): `SELECT sector_id AS id, sector_name, "
            "district_name, geom FROM rwanda_sector_boundaries "
            "WHERE district_name = 'Nyagatare'`\n"
            "Example (cells): `SELECT cell_id AS id, cell_name, sector_name, "
            "district_name, geom FROM rwanda_cell_boundaries "
            "WHERE district_name = 'Nyagatare'`\n"
            "Example (villages): `SELECT village_id AS id, village_name, cell_name, "
            "sector_name, district_name, geom FROM rwanda_village_boundaries "
            "WHERE district_name = 'Gasabo'`\n"
        )
        _summary_md = "\n".join(_summary_parts)

        # Always upsert summary so table_count stays accurate
        await conn.execute(
            """
            INSERT INTO project_postgres_summary
            (id, connection_id, friendly_name, summary_md, table_count)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (id) DO UPDATE
            SET summary_md = EXCLUDED.summary_md,
                table_count = EXCLUDED.table_count
            """,
            summary_id,
            connection_id,
            "Rwanda Administrative Boundaries",
            _summary_md,
            _table_count,
        )

        return connection_id
    except Exception:
        logger.exception("Failed to auto-provision Rwanda PostGIS connection")
        return None


redis = get_redis_client()


PENDING_TITLE = "title pending"  # a new chat's title until Sage names it
_TITLE_CHARS = 80
_naming_tasks: set[asyncio.Task] = set()  # kept so a naming task is not collected before it finishes

_TITLE_PROMPT = ("Name this conversation in 3 to 6 plain words, in sentence case (only the first word and names "
                 "capitalised), the way a chat list shows it, e.g. 'Rainfall deficit for Gatsibo maize'. "
                 "Return only the name: no quotes, no full stop.")


def _clean_title(raw: str) -> str:
    title = " ".join(raw.strip().strip('"\'*').split())
    return title.rstrip(".")[:_TITLE_CHARS]


async def label_conversation_inline(conversation_id: int) -> Optional[str]:
    """Name a chat from its first messages with Sage's model, if it still has no name; the name, or None.

    Off from the first commit until 2026-10-26 (every chat read "title pending"); it also sent a temperature, which
    Claude Haiku 5.5 refuses. The database connection is not held while the model answers."""
    try:
        async with async_conn("label_conversation") as conn:  # no user: the turn names its own chat
            messages = await conn.fetch(
                "SELECT message_json FROM chat_completion_messages WHERE conversation_id = $1 "
                "ORDER BY created_at ASC LIMIT 5",
                conversation_id,
            )
        conversation_content = []
        for msg in messages:
            message_data = json.loads(msg["message_json"])
            role = message_data.get("role", "")
            content = message_data.get("content", "")
            if content and role in ["user", "assistant"]:
                conversation_content.append(f"{role}: {str(content)[:200]}")
        if not conversation_content:
            return None

        request = Request({"type": "http", "method": "POST", "headers": []})
        openai_client, title_model = get_chat_client_for_model(request)
        title_messages = [
            {"role": "system", "content": _TITLE_PROMPT},
            {"role": "user", "content": "Conversation:\n" + "\n".join(conversation_content)},
        ]

        async def name_it() -> dict:
            response = await openai_client.chat.completions.create(
                model=title_model,
                messages=title_messages,
                # Thinking models spend tokens on reasoning before the title: Luna gave none with 20 (CODING_STANDARDS
                # lesson), and Haiku 5.5 and Opus 5.5 have used up to 93. A title cut at the limit is not used.
                max_tokens=400,
                extra_body=usage_extra_body(openai_client.base_url),
            )
            llm_cache.record("chat_title", response.usage, title_model)
            return {"title": llm_cache.finished_text(response)}

        # Chats that start the same way (an Ask Sage question from a card) get their title for free.
        named, _ = await llm_cache.answer("chat_title", llm_cache.key_of(title_model, title_messages), name_it)
        title = _clean_title(named["title"])
        if not title:
            return None
        async with async_conn("label_conversation") as conn:  # no user: the turn names its own chat
            await conn.execute(
                "UPDATE conversations SET title = $1 WHERE id = $2 AND title = $3",
                title, conversation_id, PENDING_TITLE,
            )
        logger.info("Named conversation %s: %s", conversation_id, title)
        return title
    except Exception as e:  # noqa: BLE001 - a chat without a name still works; it reads "New chat"
        logger.warning("Error naming conversation %s: %s", conversation_id, e)
        return None


async def name_after_question(conversation_id: int, question: str) -> None:
    """A chat the code answered by itself is called by its question: no model is paid for a name."""
    title = " ".join(card_questions.own_words(question).split())[:_TITLE_CHARS]
    if not title:
        return
    try:
        async with async_conn("name_after_question") as conn:  # no user: the turn names its own chat
            await conn.execute("UPDATE conversations SET title = $1 WHERE id = $2 AND title = $3", title, conversation_id, PENDING_TITLE)
    except Exception:  # noqa: BLE001 - the answer is given: a chat without a name still works, it reads "New chat"
        logger.warning("Conversation %s was not named after its question", conversation_id, exc_info=True)


def name_conversation_later(conversation_id: int) -> None:
    """Name a chat in the background, after the answer it needs (the turn does not wait for it)."""
    task = asyncio.create_task(label_conversation_inline(conversation_id))
    _naming_tasks.add(task)
    task.add_done_callback(_naming_tasks.discard)


# Create router
router = APIRouter()


async def get_all_conversation_messages(
    conversation_id: int,
    session: UserContext,
) -> List[MundiChatCompletionMessage]:
    user_id = session.get_user_id()
    try:
        user_uuid = _uuid.UUID(user_id)
    except (ValueError, AttributeError):
        return []
    async with async_conn("get_all_conversation_messages", user_id=user_id) as conn:
        db_messages = await conn.fetch(
            """
            SELECT ccm.*
            FROM chat_completion_messages ccm
            JOIN conversations c ON ccm.conversation_id = c.id
            WHERE ccm.conversation_id = $1
            AND c.owner_uuid = $2
            AND c.soft_deleted_at IS NULL
            ORDER BY ccm.created_at ASC
            """,
            conversation_id,
            user_uuid,
        )

        messages: list[MundiChatCompletionMessage] = []
        for msg in db_messages:
            msg_dict = dict(msg)
            # Parse message_json ... when using raw asyncpg
            msg_dict["message_json"] = json.loads(msg_dict["message_json"])
            messages.append(MundiChatCompletionMessage(**msg_dict))
        return messages


class LayerInfo(BaseModel):
    layer_id: str
    name: str
    type: str
    geometry_type: str | None = None
    feature_count: int | None = None

    @classmethod
    def from_map_layer(cls, layer: MapLayer) -> "LayerInfo":
        return cls(
            layer_id=layer.layer_id,
            name=layer.name,
            type=layer.type,
            geometry_type=layer.geometry_type,
            feature_count=layer.feature_count,
        )


class LayerDiff(BaseModel):
    added_layers: List[LayerInfo]
    removed_layers: List[LayerInfo]


class MapNode(BaseModel):
    map_id: str
    messages: List[SanitizedMessage]
    fork_reason: str | None = None
    created_on: str
    diff_from_previous: LayerDiff | None = None


class MapTreeResponse(BaseModel):
    project_id: str
    tree: List[MapNode]


@router.get(
    "/{map_id}/tree",
    operation_id="get_map_tree",
    response_model=MapTreeResponse,
)
async def get_map_tree(
    map: MundiMap = Depends(get_map),
    conversation_id: int | None = None,
    session: UserContext = Depends(verify_session_required),
):
    leaf_map_id = map.id
    project_id = map.project_id

    # TODO: if you add a message to a previous map, it interrupts the chain.
    # adding a message should be considered creating a new node in the DAG...
    async with async_conn("describe_map_tree", user_id=session.get_user_id()) as conn:
        # Collect all map IDs in the parent chain
        map_ids: list[str] = []
        current_map_id: str | None = leaf_map_id

        while current_map_id:
            map_ids.insert(0, current_map_id)

            # Get parent map ID
            parent_result = await conn.fetchrow(
                """
                SELECT parent_map_id
                FROM user_mundiai_maps
                WHERE id = $1 AND soft_deleted_at IS NULL
                """,
                current_map_id,
            )
            if not parent_result:
                break

            if parent_result["parent_map_id"] in map_ids:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Encountered loop in DAG inside describe_map_tree",
                )

            current_map_id = parent_result["parent_map_id"]

        # Fetch all map data including layers
        db_maps = await conn.fetch(
            """
            SELECT id, fork_reason, created_on, layers
            FROM user_mundiai_maps
            WHERE id = ANY($1) AND soft_deleted_at IS NULL
            ORDER BY array_position($1, id)
            """,
            map_ids,
        )
        db_maps: List[MundiMap] = [MundiMap(**dict(map)) for map in db_maps]

        # Fetch all unique layer IDs from all maps in the chain
        all_layer_ids = set()
        for db_map in db_maps:
            if db_map.layers:
                all_layer_ids.update(db_map.layers)

        # Fetch all layer data
        layers_by_id = {}
        if all_layer_ids:
            db_layers = await conn.fetch(
                """
                SELECT layer_id, owner_uuid, name, s3_key, type,
                       postgis_connection_id, postgis_query, metadata, bounds, geometry_type,
                       feature_count, size_bytes, source_map_id, created_on, last_edited
                FROM map_layers
                WHERE layer_id = ANY($1)
                """,
                list(all_layer_ids),
            )
            for layer_row in db_layers:
                layer_dict = dict(layer_row)
                layer_dict["metadata_json"] = layer_dict.pop("metadata")
                layers_by_id[layer_dict["layer_id"]] = MapLayer(**layer_dict)

        # Fetch all messages from the conversation if conversation_id is provided
        db_messages = []
        if conversation_id is not None:
            raw_uid = session.get_user_id()
            if not raw_uid:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid session",
                )
            try:
                user_uuid = _uuid.UUID(raw_uid)
            except (ValueError, AttributeError):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid session",
                )
            conv_ok = await conn.fetchrow(
                """
                SELECT 1
                FROM conversations c
                WHERE c.id = $1
                  AND c.owner_uuid = $2
                  AND c.project_id = $3
                  AND c.soft_deleted_at IS NULL
                """,
                conversation_id,
                user_uuid,
                map.project_id,
            )
            if not conv_ok:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Conversation not found",
                )

            db_messages = await conn.fetch(
                """
                SELECT ccm.*
                FROM chat_completion_messages ccm
                WHERE ccm.conversation_id = $1
                ORDER BY ccm.created_at ASC
                """,
                conversation_id,
            )
    # Group messages by map_id
    # some maps may have no messages
    messages_by_map: defaultdict[str, List[SanitizedMessage]] = defaultdict(list)
    for msg in db_messages:
        msg_dict = dict(msg)
        # Parse message_json when using raw asyncpg
        msg_dict["message_json"] = json.loads(msg_dict["message_json"])
        cc_message = MundiChatCompletionMessage(**msg_dict)
        if cc_message.message_json["role"] == "system":
            continue
        sanitized_payload = convert_mundi_message_to_sanitized(cc_message)

        messages_by_map[sanitized_payload.map_id].append(sanitized_payload)

    # Create MapNode objects with layer diffs
    nodes: List[MapNode] = []
    for i, map in enumerate(db_maps):
        # Calculate diff from previous map
        diff_from_previous = None
        if i > 0:
            prev_map = db_maps[i - 1]
            prev_layers = set(prev_map.layers or [])
            current_layers = set(map.layers or [])

            added_layer_ids = current_layers - prev_layers
            removed_layer_ids = prev_layers - current_layers

            added_layers = [
                LayerInfo.from_map_layer(layers_by_id[layer_id])
                for layer_id in added_layer_ids
                if layer_id in layers_by_id
            ]
            removed_layers = [
                LayerInfo.from_map_layer(layers_by_id[layer_id])
                for layer_id in removed_layer_ids
                if layer_id in layers_by_id
            ]

            diff_from_previous = LayerDiff(
                added_layers=added_layers, removed_layers=removed_layers
            )

        node = MapNode(
            map_id=map.id,
            messages=messages_by_map[map.id],
            fork_reason=map.fork_reason,
            created_on=map.created_on.isoformat(),
            diff_from_previous=diff_from_previous,
        )
        nodes.append(node)

    return MapTreeResponse(project_id=project_id, tree=nodes)


def check_postgis_readonly(plan: dict):
    if plan.get("Node Type") == "ModifyTable":
        raise ValueError("Write operations not allowed")
    for child in plan.get("Plans", []):
        check_postgis_readonly(child)


def validate_sql_query(query: str) -> str:
    """Validate that a SQL query is a safe SELECT statement.

    Prevents SQL injection by checking for dangerous patterns
    before the query is used in f-string interpolation.

    Raises HTTPException if the query is unsafe.
    """
    # Strip and normalize
    query = query.strip().rstrip(";").strip()

    if not query:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Query cannot be empty",
        )

    # Must start with SELECT (case-insensitive)
    if not re.match(r'^\s*SELECT\b', query, re.IGNORECASE):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only SELECT queries are allowed",
        )

    # Block multiple statements (semicolons not inside quotes)
    # Simple check: no semicolons at all (we already stripped trailing ones)
    if ";" in query:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Multiple SQL statements are not allowed",
        )

    # Block dangerous keywords that should never appear in a read-only query
    dangerous_patterns = [
        r'\bINSERT\b', r'\bUPDATE\b', r'\bDELETE\b', r'\bDROP\b',
        r'\bALTER\b', r'\bCREATE\b', r'\bTRUNCATE\b', r'\bGRANT\b',
        r'\bREVOKE\b', r'\bEXEC\b', r'\bEXECUTE\b', r'\bINTO\b\s+\b(OUTFILE|DUMPFILE)\b',
        r'\bCOPY\b', r'\bpg_read_file\b', r'\bpg_read_binary_file\b',
        r'\bpg_write_file\b',
        r'\blo_import\b', r'\blo_export\b',
        r'\bpg_sleep\b',  # Prevent DoS via sleep
        r'\bdblink\b',  # Prevent lateral movement
        r'\bpg_shadow\b',  # Prevent credential access
        r'\bpg_authid\b',  # Prevent credential access
        r'\bpg_roles\b',  # Prevent role enumeration
        r'\binformation_schema\b',  # Prevent schema enumeration
    ]

    for pattern in dangerous_patterns:
        if re.search(pattern, query, re.IGNORECASE):
            keyword = pattern.replace(r'\b', '').replace(r'\s+', ' ')
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Dangerous SQL keyword detected in query: {keyword}",
            )

    return query


async def _generate_postgis_pmtiles_background(
    layer_id: str,
    postgis_connection_id: str,
    query: str,
    feature_count: int,
    user_id: str,
    project_id: str,
    conversation_id: int | None = None,
) -> None:
    """Fire-and-forget wrapper for PostGIS PMTiles generation.

    Never raises — all exceptions are logged and swallowed so the chat
    flow is never interrupted.

    When conversation_id is provided, sends a WebSocket style_json update
    after PMTiles is ready so the frontend refetches the style with
    pmtiles:// URLs instead of the .mvt fallback.
    """
    try:
        from src.upload.pmtiles import generate_pmtiles_for_postgis_layer

        pmtiles_key = await generate_pmtiles_for_postgis_layer(
            layer_id, postgis_connection_id, query,
            feature_count, user_id, project_id,
        )
        logger.info(
            "Background PMTiles generation completed for PostGIS layer %s -> %s",
            layer_id, pmtiles_key,
        )

        # Notify frontend to refetch style.json now that PMTiles is available
        if conversation_id is not None and pmtiles_key:
            try:
                async with kue_ephemeral_action(
                    conversation_id,
                    "Vector tiles ready",
                    update_style_json=True,
                ):
                    pass  # Just need the active→completed cycle to trigger refetch
            except Exception:
                logger.debug("Failed to send PMTiles-ready notification", exc_info=True)
    except Exception:
        logger.warning(
            "Background PMTiles generation failed for PostGIS layer %s",
            layer_id, exc_info=True,
        )


def _admin_boundary_style(layer_id: str) -> list[dict]:
    source_layer = "reprojectedfgb"
    return [
        {
            "id": f"{layer_id}-fill",
            "type": "fill",
            "source": layer_id,
            "source-layer": source_layer,
            "paint": {
                "fill-color": "#ff4d4d",
                "fill-opacity": 0.16,
            },
        },
        {
            "id": f"{layer_id}-outline",
            "type": "line",
            "source": layer_id,
            "source-layer": source_layer,
            "paint": {
                "line-color": "#ff2d2d",
                "line-width": 3,
            },
        },
    ]


def _admin_place_text(place: dict[str, object]) -> str:
    """"Ruganda cell, Gatare sector, Nyamagabe district" from a place's parent names."""
    return ", ".join(
        f"{place[level]} {level}" for level in ("cell", "sector", "district") if place.get(level)
    )


def _admin_boundary_fast_reply(result: dict[str, object]) -> str:
    name = str(result.get("admin_name") or "that area")
    level = str(result.get("admin_level") or "admin")
    status = result.get("status")
    if status == "success":
        within = result.get("within") if isinstance(result.get("within"), dict) else {}
        where = _admin_place_text(within)
        count = result.get("feature_count")
        if isinstance(count, int) and count > 1:
            return f"I added the {count} {level} boundaries{f' in {where}' if where else ''} to the map."
        unit = name if name.lower().endswith(level.lower()) else f"{name} {level}"
        return f"I added {unit}{f' ({where})' if where else ''} to the map."
    if status == "ambiguous":
        candidates = [c for c in result.get("candidates") or [] if isinstance(c, dict)]
        count = result.get("match_count") or len(candidates)
        places = [_admin_place_text(c) or str(c.get("name")) for c in candidates]
        shown = "; ".join(places[:5]) + (f"; and {count - 5} more" if isinstance(count, int) and count > 5 else "")
        units_of = result.get("units_of")
        given = result.get("given") if isinstance(result.get("given"), dict) else {}
        given_text = f" in {_admin_place_text(given)}" if given else ""
        example = f"{name} {level} in {places[0]}" if places and places[0] else f"{name} {level}"
        if units_of:
            return (
                f"There are {count} {level}s called {name}: {shown}. I haven't added any {units_of}s to the map. "
                f"Which {level} do you mean? For example: \"the {units_of}s of {example}\"."
            )
        return (
            f"There are {count} {level}s called {name}{given_text}: {shown}. I haven't added any to the map. "
            f"Which one do you mean? For example: \"{example}\"."
        )
    return str(result.get("error") or f"I couldn't find {name}.")


async def _run_abdication_guard(
    client,
    attempt_kwargs: dict,
    last_user_text: str,
    history: list[dict],
    full_tools: list[dict],
) -> dict[int, dict]:
    """One forced-tool retry over the guard tools. Returns tool calls in the
    loop's accumulator shape, or {} when the retry produced none (logged)."""
    tools = await guard_tools(last_user_text, history, full_tools)
    try:
        # What asks for the call's cost (usage_extra_body) is already in the turn's own request.
        response = await client.chat.completions.create(**guard_request(attempt_kwargs, tools))
        llm_cache.record("sage_guard", getattr(response, "usage", None), attempt_kwargs.get("model"))
        calls = guard_tool_calls(llm_cache.finished_calls(response))
    except Exception:
        logger.warning("sage_routing: abdication guard retry failed; keeping the prose answer", exc_info=True)
        return {}
    logger.info(
        "sage_routing: abdication guard fired (tools=%s) -> %s",
        ",".join(t["function"]["name"] for t in tools),
        ",".join(c.function.name for c in calls) or "no tool call",
    )
    return {
        i: {"id": c.id, "type": "function",
            "function": {"name": c.function.name, "arguments": c.function.arguments or "{}"},
            **({"extra_content": c.model_extra["extra_content"]}
               if (getattr(c, "model_extra", None) or {}).get("extra_content") else {})}
        for i, c in enumerate(calls)
    }


async def _maybe_run_fast_admin_boundary_turn(
    *,
    map_id: str,
    session: UserContext,
    user_id: str,
    conversation: Conversation,
    openai_messages: list[dict],
    fast_call: FastToolCall | None,
) -> bool:
    if os.environ.get("SAGE_FAST_ADMIN_BOUNDARIES", "1").strip().lower() in {
        "0", "false", "no", "off",
    }:
        return False

    user_text = extract_last_user_text(openai_messages)
    if not fast_call or fast_call.tool_name != ADMIN_BOUNDARY_TOOL:
        return False

    started = asyncio.get_running_loop().time()
    turn_id = f"fast-admin-{conversation.id}-{_uuid.uuid4().hex[:8]}"
    partner_id = session.get_org_id()

    async with async_conn(
        "sage.fast_admin_boundary",
        user_id=user_id,
        partner_id=partner_id,
    ) as conn:
        project_row = await conn.fetchrow(
            "SELECT project_id FROM user_mundiai_maps WHERE id = $1",
            map_id,
        )
        if not project_row:
            return False
        project_id = project_row["project_id"]
        pgc_id = await _ensure_rwanda_postgis_connection(conn, project_id, user_id)
        if not pgc_id:
            return False

        result = await place_asked_for(conn, user_text, fast_call.arguments)
        if result is None:  # not known to be about a place: the model reads the question itself
            logger.info("Sage fast admin boundary route: conv=%s left to the model", conversation.id)
            return False
        # Only exactly what was asked is drawn; an ambiguous name draws nothing.
        if result.get("status") == "success" and result.get("query"):
            layer_id = generate_id(prefix="L")
            style_id = generate_id(prefix="S")
            layer_name = str(result["layer_name"])
            query = str(result["query"])
            bounds = result.get("bounds")
            attr_cols = result.get("attribute_columns") or []
            feature_count = int(result.get("feature_count") or 0)

            async with kue_ephemeral_action(
                conversation.id,
                "Showing admin boundary...",
                update_style_json=True,
                bounds=bounds if isinstance(bounds, list) and len(bounds) == 4 else None,
            ):
                async with conn.transaction():
                    await conn.execute(
                        """
                        INSERT INTO map_layers
                        (layer_id, owner_uuid, name, type,
                         postgis_connection_id, postgis_query,
                         metadata, feature_count, bounds, geometry_type, source_map_id,
                         created_on, last_edited, postgis_attribute_column_list)
                        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,
                                CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,$12)
                        """,
                        layer_id,
                        user_id,
                        layer_name,
                        "postgis",
                        pgc_id,
                        query,
                        json.dumps({"fast_admin_boundary": True}),
                        feature_count,
                        bounds,
                        "multipolygon",
                        map_id,
                        attr_cols,
                    )
                    await conn.execute(
                        """
                        INSERT INTO layer_styles
                        (style_id, layer_id, style_json, created_by, created_on)
                        VALUES ($1, $2, $3, $4, CURRENT_TIMESTAMP)
                        """,
                        style_id,
                        layer_id,
                        json.dumps(_admin_boundary_style(layer_id)),
                        user_id,
                    )
                    await conn.execute(
                        """
                        INSERT INTO map_layer_styles (map_id, layer_id, style_id)
                        VALUES ($1, $2, $3)
                        """,
                        map_id,
                        layer_id,
                        style_id,
                    )
                    await map_versions.add_layers(conn, map_id, [layer_id])
            result["layer_id"] = layer_id

        assistant_text = _admin_boundary_fast_reply(result)
        await conn.execute(
            """
            INSERT INTO chat_completion_messages
            (map_id, sender_id, message_json, conversation_id)
            VALUES ($1, $2, $3, $4)
            """,
            map_id,
            user_id,
            json.dumps({"role": "assistant", "content": assistant_text}),
            conversation.id,
        )

    await kue_stream_token(conversation.id, assistant_text, turn_id=turn_id)
    await kue_stream_token(conversation.id, "", done=True, turn_id=turn_id)
    logger.info(
        "Sage fast admin boundary route: conv=%s args=%s status=%s elapsed=%.3fs",
        conversation.id,
        json.dumps(fast_call.arguments, default=str),
        result.get("status"),
        asyncio.get_running_loop().time() - started,
    )
    return True


def _format_fast_ha(value: object) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number >= 100:
        return f"{number:,.0f}"
    if 0 < number < 0.1:  # a small field is not nothing: 0.04 ha was told as "0"
        return f"{number:.2f}" if number >= 0.005 else "less than 0.01"
    return f"{number:,.1f}".rstrip("0").rstrip(".")


def _photo_not_read(result: dict, photo: str) -> str:
    """What a person is told when a tool could not read their photo; the tool's own words, with its layer numbers, are for the log."""
    logger.warning("Sage fast photo route: could not be read: %s", result.get("error") or result.get("status"))
    if chat_layers.is_refused(result.get("error")):
        return f"I cannot read {photo} here: it has to lie on a map you may work on."
    return f"I could not answer this from {photo}. Ask again, or ask it in other words."


def _raster_area_fast_reply(result: dict, layer_name: str) -> str:
    name = str(result.get("name") or layer_name)
    if result.get("error"):
        return _photo_not_read(result, name)

    area_valid = result.get("area_valid_ha")
    area_bbox = result.get("area_bbox_ha") or result.get("area_ha")
    area_label = result.get("area_label")
    valid_fraction = result.get("valid_pixel_fraction")

    if area_valid is not None:
        reply = f"{name} covers {_format_fast_ha(area_valid)} ha of valid imagery/field footprint."
        if area_bbox is not None:
            reply += f" The full rectangular raster extent is {_format_fast_ha(area_bbox)} ha."
        if valid_fraction is not None:
            try:
                reply += f" Valid pixels are {float(valid_fraction) * 100:.1f}% of that extent."
            except (TypeError, ValueError):
                pass
    elif area_label:
        reply = f"{name} covers {area_label}."
    elif area_bbox is not None:
        reply = f"{name} covers about {_format_fast_ha(area_bbox)} ha by its raster bounding box."
    else:
        reply = f"I found {name}, but it does not have enough geospatial metadata to calculate hectares yet."

    cog_status = result.get("cog_status")
    if cog_status and cog_status != "ready":
        reply += f" The optimized COG is still {cog_status}, so this uses the best metadata available now."
    return reply


def _raster_context_fast_reply(
    result: dict,
    layer_name: str,
    *,
    requested_building_count: bool = False,
) -> str:
    if result.get("error"):
        return _photo_not_read(result, layer_name)

    summary = result.get("summary") if isinstance(result.get("summary"), dict) else {}
    domain = str(summary.get("domain") or "mixed")
    cell_count = summary.get("cell_count") or result.get("geojson_feature_count")
    high_count = summary.get("high_or_severe_cell_count")
    max_score = summary.get("max_score")
    evidence_basis = str(summary.get("evidence_basis") or "")

    stats_sentence = ""
    if cell_count:
        stats_sentence = f" The layer has {cell_count} screening cells"
        if high_count is not None:
            stats_sentence += f", with {high_count} higher-priority cells"
        if max_score is not None:
            stats_sentence += f" and a top proxy score of {max_score}"
        stats_sentence += "."

    if requested_building_count:
        reply = (
            f"This view of {layer_name} highlights built-up-looking areas, "
            "but it does not mark individual houses yet."
        )
        reply += stats_sentence
        reply += (
            " For a house count, I need the small roof/house shapes outlined "
            "on the map. Once those marks are visible, treat the number as "
            "marks to review until the important ones are spot-checked."
        )
        return reply

    if domain == "housing":
        reply = (
            f"I screened {layer_name} itself for settlement-looking visual "
            "patterns and added proxy cells on top of the orthophoto."
        )
    elif domain == "agriculture":
        reply = (
            f"I screened {layer_name} itself for vegetation and field-condition "
            "patterns and added proxy cells on top of the orthophoto."
        )
    elif domain == "infrastructure":
        reply = (
            f"I screened {layer_name} itself for road, drainage, and other "
            "infrastructure-looking visual patterns and added proxy cells on "
            "top of the orthophoto."
        )
    elif domain == "environment":
        reply = (
            f"I screened {layer_name} itself for environmental surface patterns "
            "and added proxy cells on top of the orthophoto."
        )
    else:
        reply = (
            f"I screened {layer_name} itself and added visual proxy cells on top "
            "of the orthophoto."
        )

    reply += stats_sentence

    if domain in {"housing", "infrastructure"}:
        reply += (
            " This is a fast visual screen from the uploaded image, so use it "
            "to find where to look first. It is not an exact count of houses, "
            "roads, or other assets."
        )
    elif evidence_basis:
        reply += f" Evidence basis: {evidence_basis}."

    return reply


async def _map_rasters(conn, map_id: str) -> list:
    """The raster layers on the map, in map order, with what says whether they can be read (metadata, bounds):
    what the raster fast paths choose from."""
    return await conn.fetch(
        """
        SELECT ml.layer_id, ml.name, ml.metadata, ml.bounds
        FROM user_mundiai_maps m
        JOIN LATERAL unnest(m.layers) WITH ORDINALITY AS map_layer(layer_id, ord)
          ON TRUE
        JOIN map_layers ml ON ml.layer_id = map_layer.layer_id
        WHERE m.id = $1
          AND ml.type = 'raster'
        ORDER BY map_layer.ord
        """,
        map_id,
    )


async def _maybe_run_fast_raster_context_turn(
    *,
    map_id: str,
    session: UserContext,
    user_id: str,
    conversation: Conversation,
    openai_messages: list[dict],
    fast_call: FastToolCall | None,
) -> bool:
    if os.environ.get("SAGE_FAST_RASTER_CONTEXT", "1").strip().lower() in {
        "0", "false", "no", "off",
    }:
        return False

    user_text = extract_last_user_text(openai_messages)
    if not fast_call or fast_call.tool_name != RASTER_H3_CONTEXT_TOOL:
        return False

    requested_building_count = detect_raster_building_count_question(user_text)
    started = asyncio.get_running_loop().time()
    turn_id = f"fast-raster-context-{conversation.id}-{_uuid.uuid4().hex[:8]}"
    partner_id = session.get_org_id()

    async with async_conn(
        "sage.fast_raster_context",
        user_id=user_id,
        partner_id=partner_id,
    ) as conn:
        project_row = await conn.fetchrow(
            "SELECT project_id FROM user_mundiai_maps WHERE id = $1",
            map_id,
        )
        if not project_row:
            return False

        rows = await _map_rasters(conn, map_id)

    layer = select_ready_fast_raster_layer(user_text, rows)
    if not layer:
        return False

    from src.tools.pyd import IngabeToolCallMetaArgs
    from src.tools.raster_h3_context import (
        CreateRasterH3ContextLayerArgs,
        create_raster_h3_context_layer,
    )

    tool_args = dict(fast_call.arguments)
    tool_args["layer_id"] = str(layer["layer_id"])
    layer_name = str(layer.get("name") or "that raster")

    async with kue_ephemeral_action(
        conversation.id,
        "Analyzing orthophoto pixels...",
        layer_id=str(layer["layer_id"]),
    ):
        result = await create_raster_h3_context_layer(
            CreateRasterH3ContextLayerArgs(**tool_args),
            IngabeToolCallMetaArgs(
                user_uuid=user_id,
                conversation_id=conversation.id,
                map_id=map_id,
                project_id=str(project_row["project_id"]),
                session=session,
            ),
        )

    assistant_text = _raster_context_fast_reply(
        result,
        layer_name,
        requested_building_count=requested_building_count,
    )
    summary = result.get("summary") if isinstance(result.get("summary"), dict) else {}
    capture_for_session(
        "backend_sage_fast_raster_context_answered",
        session,
        {
            "map_id": map_id,
            "conversation_id": conversation.id,
            "layer_id": str(layer["layer_id"]),
            "domain": tool_args.get("domain"),
            "status": result.get("status"),
            "requested_building_count": requested_building_count,
            "answer_evidence_class": (
                "proxy_not_counted" if requested_building_count else "raster_proxy"
            ),
            "cell_count": summary.get("cell_count") or result.get("geojson_feature_count"),
            "high_or_severe_cell_count": summary.get("high_or_severe_cell_count"),
            "max_score": summary.get("max_score"),
            "duration_ms": int((asyncio.get_running_loop().time() - started) * 1000),
        },
    )
    async with async_conn(
        "sage.fast_raster_context.persist",
        user_id=user_id,
        partner_id=partner_id,
    ) as conn:
        await conn.execute(
            """
            INSERT INTO chat_completion_messages
            (map_id, sender_id, message_json, conversation_id)
            VALUES ($1, $2, $3, $4)
            """,
            map_id,
            user_id,
            json.dumps({"role": "assistant", "content": assistant_text}),
            conversation.id,
        )

    await kue_stream_token(conversation.id, assistant_text, turn_id=turn_id)
    await kue_stream_token(conversation.id, "", done=True, turn_id=turn_id)
    logger.info(
        "Sage fast raster context route: conv=%s layer_id=%s domain=%s status=%s elapsed=%.3fs",
        conversation.id,
        layer["layer_id"],
        tool_args.get("domain"),
        result.get("status"),
        asyncio.get_running_loop().time() - started,
    )
    return True


def _raster_object_fast_reply(
    result: dict,
    layer_name: str,
    *,
    requested_building_count: bool = False,
) -> str:
    if result.get("status") != "success":
        if result.get("status") == "timeout":
            return (
                f"I could not finish marking the houses in {layer_name} within the live chat limit. "
                "I stopped this attempt so Sage does not keep thinking forever. "
                "Zoom into the village area and ask again, or run the deeper map analysis job."
            )
        return _photo_not_read(result, layer_name)

    summary = result.get("summary") if isinstance(result.get("summary"), dict) else {}
    candidate_count = int(summary.get("candidate_count") or result.get("geojson_feature_count") or 0)
    class_counts = summary.get("class_counts") if isinstance(summary.get("class_counts"), dict) else {}
    class_text = ", ".join(f"{klass}: {count}" for klass, count in sorted(class_counts.items())) or "building candidates"
    performance_note = summary.get("performance_note")
    engines = result.get("engines") if isinstance(result.get("engines"), dict) else {}
    selection = (
        engines.get("selection")
        if isinstance(engines.get("selection"), dict)
        else {}
    )
    engine_used = str(selection.get("used") or summary.get("screening_model") or "").strip()
    used_fastsam = engine_used == "fastsam_s_candidate_masks_v1"
    rendered_layer_id = result.get("layer_id")
    if not rendered_layer_id:
        render_engine = engines.get("render") if isinstance(engines.get("render"), dict) else {}
        rendered_layer_id = render_engine.get("layer_id")
    delivery = result.get("delivery") if isinstance(result.get("delivery"), dict) else {}
    delivery_status = str(delivery.get("status") or "unverified")
    delivery_verified = delivery_status == "verified" and bool(
        delivery.get("verified")
    )
    from src.tools.raster_object_candidates import review_layer_name  # as the call itself: a heavy module

    visible_layer_name = review_layer_name(layer_name, ["house"] if requested_building_count else [])
    if delivery_verified and rendered_layer_id:
        delivery_sentence = "I added them as a colored mask layer."
    elif delivery_status == "preview_only":
        delivery_sentence = (
            "I prepared a colored preview, but I could not verify a persistent "
            "map layer, so I am not claiming that it is visible yet."
        )
    else:
        delivery_sentence = (
            "The analysis finished, but I could not verify that its colored mask "
            "layer reached the map, so I am not claiming that it is visible yet."
        )
    layer_hint = (
        f" Turn on the layer `{visible_layer_name}`"
        f" to see the colored polygons on the orthophoto"
        f"{f' (layer {rendered_layer_id})' if rendered_layer_id else ''}."
        if delivery_verified and rendered_layer_id
        else ""
    )
    is_capped = bool(summary.get("candidate_count_capped"))
    plain_performance_note = _plain_raster_object_performance_note(performance_note)
    performance_suffix = f" {plain_performance_note}" if plain_performance_note else ""
    cap_note = ""
    if is_capped:
        max_candidates = int(summary.get("max_candidates") or candidate_count)
        cap_note = (
            f" I displayed {candidate_count} mask polygons because live map "
            f"answers are capped at {max_candidates}; read that as the visible "
            "overlay size, not a full object count."
        )
    suffix = f"{cap_note} {plain_performance_note}".strip()
    suffix = f" {suffix}" if suffix else ""
    engine_note = ""
    if not used_fastsam and engine_used:
        engine_note = (
            " FastSAM was not available for this live run, so I used the quick "
            "image screener. Treat this as a rough overlay until FastSAM is active."
        )
    if requested_building_count and (class_counts.get("building") or summary.get("candidate_building_count")):
        building_candidates = int(class_counts.get("building") or summary.get("candidate_building_count") or 0)
        if is_capped:
            max_candidates = int(summary.get("max_candidates") or candidate_count)
            return (
                f"I found {candidate_count} possible roof/house shapes in {layer_name} "
                f"from the image. {delivery_sentence} The analysis result is capped at "
                f"{max_candidates}, so this is not the final house count."
                f"{layer_hint} Some roofs may still be missing or mixed with trees, "
                "shadows, and bare ground."
                f"{engine_note}{performance_suffix}"
            )
        return (
            f"I found {building_candidates} possible roof/house shapes in {layer_name} "
            f"from the image. {delivery_sentence}"
            f"{layer_hint} Treat this as a map overlay to review, not a final house count yet. "
            "Spot-check the important areas, "
            "especially where roofs touch trees, shadows, or roads."
            f"{engine_note}{suffix}"
        )
    return (
        f"I found {candidate_count} possible features in {layer_name} ({class_text}) "
        f"from the image. {delivery_sentence}"
        f"{layer_hint} Review the overlay against the image before treating the counts as final."
        f"{engine_note}{suffix}"
    )


def _plain_raster_object_performance_note(note: object) -> str:
    if not note:
        return ""
    lowered = str(note).lower()
    if "timed out" in lowered or "fallback" in lowered or "rasterio" in lowered:
        return "I used the quick image-analysis path for this live answer; a deeper pass can refine the marks later."
    return ""


def _fast_raster_object_turn_timeout_seconds() -> float:
    raw = os.environ.get("SAGE_FAST_RASTER_OBJECTS_TIMEOUT_SECONDS", "600")
    try:
        return max(15.0, float(raw))
    except (TypeError, ValueError):
        return 600.0


def _tool_timeout_seconds() -> float:
    raw = os.environ.get("SAGE_TOOL_TIMEOUT_SECONDS", "120")
    try:
        return max(15.0, float(raw))
    except (TypeError, ValueError):
        return 120.0


# System blocks added on every turn (the map, the view, the selected feature, Brain memory). Each turn stores a
# fresh copy; replaying the old ones re-sent ~2,700 stale tokens a turn (39k-token prompts after 4 turns).
_PER_TURN_CONTEXT = ("<MapState>", "<CurrentAOI>", "<NoSelectedFeature", "<SelectedFeature", "<BrainContext")


def _latest_context_only(messages: list[Any]) -> list[Any]:
    """The replayed history with only the newest copy of each per-turn context block: older copies describe a
    map that has changed since, cost tokens on every call, and can mislead the model."""
    kinds = {}
    for i, m in enumerate(messages):
        if isinstance(m, dict) and m.get("role") == "system" and isinstance(m.get("content"), str):
            kind = next((k for k in _PER_TURN_CONTEXT if m["content"].lstrip().startswith(k)), None)
            if kind:
                kinds.setdefault(kind, []).append(i)
    stale = {i for positions in kinds.values() for i in positions[:-1]}
    return [m for i, m in enumerate(messages) if i not in stale]


OLD_TOOL_RESULT_CHARS = 1_500  # a tool result from an earlier turn is replayed this long at most


def _shorten_old_tool_results(messages: list[Any]) -> list[Any]:
    """Tool results from earlier turns, cut to their first OLD_TOOL_RESULT_CHARS: their substance is already in
    the answers given then, and a forecast alone was 20,000 characters replayed on every later call."""
    last_user = max((i for i, m in enumerate(messages) if isinstance(m, dict) and m.get("role") == "user"), default=-1)
    shortened = []
    for i, m in enumerate(messages):
        content = m.get("content") if isinstance(m, dict) else None
        if i < last_user and m.get("role") == "tool" and isinstance(content, str) and len(content) > OLD_TOOL_RESULT_CHARS:
            m = {**m, "content": content[:OLD_TOOL_RESULT_CHARS] + " … [shortened: this result was used in an earlier "
                                                                     "answer; call the tool again for all of it]"}
        shortened.append(m)
    return shortened


def _without_other_industries_calls(messages: list[Any], project_industry: Optional[str]) -> list[Any]:
    """The replayed history without tool calls this project may not make now, nor their results: another industry's
    (one farm result stored in a Telecom conversation would otherwise ride along on every later turn,
    audit R2-14) and a switched-off capability's (tower counts once TOWERS is off). Results are matched to calls by
    id, so a dropped call takes its result with it."""
    dropped: set[str] = set()
    out: list[Any] = []
    for m in messages:
        if isinstance(m, dict) and m.get("role") == "tool" and m.get("tool_call_id") in dropped:
            continue
        calls = m.get("tool_calls") if isinstance(m, dict) else None
        if calls:
            kept = []
            for call in calls:
                name = (call.get("function") or {}).get("name", "") if isinstance(call, dict) else ""
                if name and not industry.available(name, project_industry):
                    logger.warning("Dropping wrong-industry tool_call %r from history replay", name)
                    dropped.add(call.get("id"))
                else:
                    kept.append(call)
            if len(kept) != len(calls):
                m = {**m, "tool_calls": kept} if kept else {k: v for k, v in m.items() if k != "tool_calls"}
        out.append(m)
    return out


def _pair_tool_results(messages: list[Any]) -> list[Any]:
    """Every tool call in the replayed history gets exactly one result, or the provider rejects the whole
    conversation (HTTP 400) on every later message. A turn cut off mid-tool (a restart, a crash) left calls
    without results; a call dropped while cleaning the history can leave a result without its call."""
    def calls(m: Any) -> list[str]:
        if not isinstance(m, dict) or m.get("role") != "assistant":
            return []
        return [tc["id"] for tc in m.get("tool_calls") or [] if isinstance(tc, dict) and tc.get("id")]

    called = {call_id for m in messages for call_id in calls(m)}
    answered = {m.get("tool_call_id") for m in messages if isinstance(m, dict) and m.get("role") == "tool"}
    unfinished = json.dumps({"status": "error", "error": "This tool did not finish: the turn was interrupted."})
    out: list[Any] = []
    missing: list[str] = []
    for m in messages:
        if isinstance(m, dict) and m.get("role") == "tool":
            if m.get("tool_call_id") in called:
                out.append(m)
            else:
                logger.warning("Dropped a tool result with no call before it: %s", m.get("tool_call_id"))
            continue
        out.extend({"role": "tool", "tool_call_id": call_id, "content": unfinished} for call_id in missing)
        out.append(m)
        missing = [call_id for call_id in calls(m) if call_id not in answered]
        if missing:
            logger.warning("Gave %d unfinished tool call(s) a result: %s", len(missing), missing)
    out.extend({"role": "tool", "tool_call_id": call_id, "content": unfinished} for call_id in missing)
    return out


# Added to a reply that ended early, so that part of an answer is never passed off as all of it.
CUT_REPLY_NOTE = "My answer was cut off here because it grew too long. Ask me to go on, or ask about a smaller area."
NO_REPLY_NOTE = "I could not answer that. Please ask it another way."


def _ending_note(finish_reason: Optional[str]) -> Optional[str]:
    """What the person reads after a reply the model did not finish: cut at the token limit, or ended for another
    reason (a refusal, say). None for a finished one. The question is not sent again: a refused one would be refused
    again."""
    if not llm_cache.ended_early(finish_reason):
        return None
    return CUT_REPLY_NOTE if finish_reason == "length" else NO_REPLY_NOTE


def _call_not_run(function_name: str, cut: bool, unreadable: bool) -> Optional[dict[str, Any]]:
    """The result of a tool call whose arguments are not all there, None when they are. Most of Sage's tools need no
    argument, so such a call, run with what is left, would answer for all of Rwanda instead of the place asked about."""
    if not (cut or unreadable):
        return None
    why = "your reply ended before the call was complete" if cut else "its arguments were not one JSON object"
    # harness_layer: counted with the other argument checks (src/services/sage_turn_log.py rule_of_tool_result).
    return {"status": "error", "harness_layer": "H2",
            "error": f"{function_name} was not run: {why}. Send the call again with all its arguments."}


async def _within_tool_limit(function_name: str, call: Any, left: float = math.inf) -> Any:
    """Runs one tool call. A tool that never returns (a stalled download, say) must not hold the
    person's turn for ever: it is stopped and the model told, so it answers with what it has. `left`: the seconds this turn
    still has for looking things up."""
    limit = min(_tool_timeout_seconds(), left)
    try:
        result = await within(call, timeout=limit)
    except TimeoutError:
        logger.warning("Sage tool %s stopped after %.0f s", function_name, limit)
        await health_metrics.count("sage_tool_calls_total", {"tool": function_name, "outcome": "timeout"})
        return {
            "status": "error",
            "error": (f"{function_name} did not finish within {limit:.0f} seconds and was stopped. "
                      "Answer with what the other tools found, and say plainly which part is missing."),
            # Marks the result as the tool time limit's (src/services/sage_turn_log.py rule_of_tool_result).
            "stopped_after_seconds": round(limit),
        }
    except Exception:
        await health_metrics.count("sage_tool_calls_total", {"tool": function_name, "outcome": "error"})
        raise
    failed = isinstance(result, dict) and result.get("status") == "error"
    await health_metrics.count("sage_tool_calls_total", {"tool": function_name, "outcome": "error" if failed else "ok"})
    return result


async def _maybe_run_fast_raster_object_turn(
    *,
    map_id: str,
    session: UserContext,
    user_id: str,
    conversation: Conversation,
    openai_messages: list[dict],
    fast_call: FastToolCall | None,
) -> bool:
    if os.environ.get("SAGE_FAST_RASTER_OBJECTS", "1").strip().lower() in {
        "0", "false", "no", "off",
    }:
        return False

    user_text = extract_last_user_text(openai_messages)
    if not fast_call or fast_call.tool_name != RASTER_OBJECT_CANDIDATES_TOOL:
        return False

    requested_building_count = detect_raster_building_count_question(user_text)

    started = asyncio.get_running_loop().time()
    turn_id = f"fast-raster-objects-{conversation.id}-{_uuid.uuid4().hex[:8]}"
    partner_id = session.get_org_id()

    async with async_conn(
        "sage.fast_raster_objects",
        user_id=user_id,
        partner_id=partner_id,
    ) as conn:
        project_row = await conn.fetchrow(
            "SELECT project_id FROM user_mundiai_maps WHERE id = $1",
            map_id,
        )
        if not project_row:
            return False

        rows = await _map_rasters(conn, map_id)

    layer = select_ready_fast_raster_layer(user_text, rows)
    if not layer:
        return False

    from src.tools.pyd import IngabeToolCallMetaArgs
    from src.tools.raster_object_candidates import (
        AnalyzeRasterObjectCandidatesArgs,
        analyze_raster_object_candidates,
    )

    tool_args = dict(fast_call.arguments)
    tool_args["layer_id"] = str(layer["layer_id"])
    layer_name = str(layer.get("name") or "that raster")
    fast_timeout_seconds = _fast_raster_object_turn_timeout_seconds()

    capture_for_session(
        "backend_sage_fast_raster_objects_started",
        session,
        {
            "map_id": map_id,
            "conversation_id": conversation.id,
            "layer_id": str(layer["layer_id"]),
            "requested_building_count": requested_building_count,
            "target_classes_csv": ",".join(
                str(value) for value in tool_args.get("target_classes", []) if value
            ),
            "max_candidates": tool_args.get("max_candidates"),
            "engine_preference": tool_args.get("engine_preference"),
            "timeout_seconds": fast_timeout_seconds,
        },
    )

    async with kue_ephemeral_action(
        conversation.id,
        (
            "Marking likely houses on the orthophoto..."
            if requested_building_count
            else "Marking requested features on the orthophoto..."
        ),
        layer_id=str(layer["layer_id"]),
    ):
        try:
            result = await within(
                analyze_raster_object_candidates(
                    AnalyzeRasterObjectCandidatesArgs(**tool_args),
                    IngabeToolCallMetaArgs(
                        user_uuid=user_id,
                        conversation_id=conversation.id,
                        map_id=map_id,
                        project_id=str(project_row["project_id"]),
                        session=session,
                    ),
                ),
                timeout=fast_timeout_seconds,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "Sage fast raster object route timed out: conv=%s layer_id=%s timeout=%.1fs",
                conversation.id,
                layer["layer_id"],
                fast_timeout_seconds,
            )
            result = {
                "status": "timeout",
                "error": (
                    "Raster object marking exceeded the live chat timeout "
                    f"of {fast_timeout_seconds:.0f}s."
                ),
                "summary": {
                    "source_layer_id": str(layer["layer_id"]),
                    "source_layer_name": layer_name,
                    "candidate_count": 0,
                    "candidate_building_count": 0,
                    "confirmed_count_available": False,
                    "requested_targets": tool_args.get("target_classes", []),
                    "count_semantics": "not_available_timeout",
                    "timeout_seconds": fast_timeout_seconds,
                },
                "engines": {
                    "selection": {
                        "requested": tool_args.get("engine_preference"),
                        "used": "timeout_before_result",
                    }
                },
            }
        except Exception as exc:
            logger.exception(
                "Sage fast raster object route crashed: conv=%s layer_id=%s",
                conversation.id,
                layer["layer_id"],
            )
            result = {
                "status": "error",
                "error": f"{type(exc).__name__}: {exc}",
                "summary": {
                    "source_layer_id": str(layer["layer_id"]),
                    "source_layer_name": layer_name,
                    "candidate_count": 0,
                    "candidate_building_count": 0,
                    "confirmed_count_available": False,
                    "requested_targets": tool_args.get("target_classes", []),
                    "count_semantics": "not_available_error",
                },
                "engines": {
                    "selection": {
                        "requested": tool_args.get("engine_preference"),
                        "used": "error_before_result",
                    }
                },
            }

    assistant_text = _raster_object_fast_reply(
        result,
        layer_name,
        requested_building_count=requested_building_count,
    )
    summary = result.get("summary") if isinstance(result.get("summary"), dict) else {}
    engines = result.get("engines") if isinstance(result.get("engines"), dict) else {}
    selection = (
        engines.get("selection")
        if isinstance(engines.get("selection"), dict)
        else {}
    )
    capture_for_session(
        "backend_sage_fast_raster_objects_answered",
        session,
        {
            "map_id": map_id,
            "conversation_id": conversation.id,
            "layer_id": str(layer["layer_id"]),
            "status": result.get("status"),
            "candidate_count": summary.get("candidate_count")
            or result.get("geojson_feature_count"),
            "candidate_building_count": summary.get("candidate_building_count"),
            "confirmed_count_available": summary.get("confirmed_count_available"),
            "requested_building_count": requested_building_count,
            "count_semantics": summary.get("count_semantics"),
            "class_counts": json.dumps(summary.get("class_counts") or {}),
            "source_storage": summary.get("source_storage"),
            "engine_requested": selection.get("requested"),
            "engine_used": selection.get("used"),
            "screening_model": summary.get("screening_model")
            or selection.get("used"),
            "candidate_count_capped": summary.get("candidate_count_capped"),
            "duration_ms": int((asyncio.get_running_loop().time() - started) * 1000),
        },
    )
    async with async_conn(
        "sage.fast_raster_objects.persist",
        user_id=user_id,
        partner_id=partner_id,
    ) as conn:
        await conn.execute(
            """
            INSERT INTO chat_completion_messages
            (map_id, sender_id, message_json, conversation_id)
            VALUES ($1, $2, $3, $4)
            """,
            map_id,
            user_id,
            json.dumps({"role": "assistant", "content": assistant_text}),
            conversation.id,
        )

    await kue_stream_token(conversation.id, assistant_text, turn_id=turn_id)
    await kue_stream_token(conversation.id, "", done=True, turn_id=turn_id)
    logger.info(
        "Sage fast raster object route: conv=%s layer_id=%s status=%s elapsed=%.3fs",
        conversation.id,
        layer["layer_id"],
        result.get("status"),
        asyncio.get_running_loop().time() - started,
    )
    return True


async def _maybe_run_fast_raster_fact_turn(
    *,
    map_id: str,
    session: UserContext,
    user_id: str,
    conversation: Conversation,
    openai_messages: list[dict],
    fast_call: FastToolCall | None,
) -> bool:
    if os.environ.get("SAGE_FAST_RASTER_FACTS", "1").strip().lower() in {
        "0", "false", "no", "off",
    }:
        return False

    user_text = extract_last_user_text(openai_messages)
    if not fast_call or fast_call.tool_name != RASTER_FACT_TOOL:
        return False

    started = asyncio.get_running_loop().time()
    turn_id = f"fast-raster-{conversation.id}-{_uuid.uuid4().hex[:8]}"
    partner_id = session.get_org_id()

    async with async_conn(
        "sage.fast_raster_fact",
        user_id=user_id,
        partner_id=partner_id,
    ) as conn:
        project_row = await conn.fetchrow(
            "SELECT project_id FROM user_mundiai_maps WHERE id = $1",
            map_id,
        )
        if not project_row:
            return False

        rows = await _map_rasters(conn, map_id)

    layer = select_ready_fast_raster_layer(user_text, rows)
    if not layer:
        return False

    from src.tools.pyd import IngabeToolCallMetaArgs
    from src.tools.raster_query import DescribeUserRasterArgs, describe_user_raster

    async with kue_ephemeral_action(
        conversation.id,
        "Measuring raster area...",
        layer_id=str(layer["layer_id"]),
    ):
        result = await describe_user_raster(
            DescribeUserRasterArgs(layer_id=str(layer["layer_id"])),
            IngabeToolCallMetaArgs(
                user_uuid=user_id,
                conversation_id=conversation.id,
                map_id=map_id,
                project_id=str(project_row["project_id"]),
                session=session,
            ),
        )

    assistant_text = _raster_area_fast_reply(result, str(layer.get("name") or "this photo"))
    async with async_conn(
        "sage.fast_raster_fact.persist",
        user_id=user_id,
        partner_id=partner_id,
    ) as conn:
        await conn.execute(
            """
            INSERT INTO chat_completion_messages
            (map_id, sender_id, message_json, conversation_id)
            VALUES ($1, $2, $3, $4)
            """,
            map_id,
            user_id,
            json.dumps({"role": "assistant", "content": assistant_text}),
            conversation.id,
        )

    await kue_stream_token(conversation.id, assistant_text, turn_id=turn_id)
    await kue_stream_token(conversation.id, "", done=True, turn_id=turn_id)
    logger.info(
        "Sage fast raster fact route: conv=%s layer_id=%s elapsed=%.3fs",
        conversation.id,
        layer["layer_id"],
        asyncio.get_running_loop().time() - started,
    )
    return True


async def _say_without_model(text: str, *, map_id: str, user_id: str, partner_id: str | None, conversation_id: int, turn_id: str,
                             card: dict[str, Any] | None = None) -> None:
    """An answer the code wrote itself, into the conversation and onto the screen; `card`: the question card it was read from."""
    async with async_conn("sage.fast_answer.persist", user_id=user_id, partner_id=partner_id) as conn:
        await conn.execute(
            "INSERT INTO chat_completion_messages (map_id, sender_id, message_json, conversation_id) VALUES ($1, $2, $3, $4)",
            map_id, user_id, json.dumps({"role": "assistant", "content": text, **({ANSWER_CARD: card} if card else {})}), conversation_id)
    await kue_stream_token(conversation_id, text, turn_id=turn_id)
    await kue_stream_token(conversation_id, "", done=True, turn_id=turn_id)


async def _maybe_run_fast_place_plants_turn(
    *,
    map_id: str,
    session: UserContext,
    user_id: str,
    conversation: Conversation,
    openai_messages: list[dict],
    fast_call: FastToolCall | None,
) -> bool:
    """"NDVI of Kivumu cell last month": the place's map is shown and told in the tool's own sentences, with no model call. So is
    that a place is still being read, or could not be: the model would read the same again, and be paid for it (2026-12-24). A name
    that is no place is left to the model."""
    asked = next((message for message in reversed(openai_messages) if message.get("role") != "system"), None)
    if asked is None or asked.get("role") != "user":
        return False  # the model is answering already: the same reading would run again at each of its steps
    if not fast_call or fast_call.tool_name != PLACE_PLANTS_TOOL:
        return False

    from src.tools import place_view
    from src.tools.pyd import IngabeToolCallMetaArgs
    from src.tools.satellite_view import reply as satellite_view_reply

    started = asyncio.get_running_loop().time()
    partner_id = session.get_org_id()
    async with async_conn("sage.fast_place_plants", user_id=user_id, partner_id=partner_id) as conn:
        project_id = await conn.fetchval("SELECT project_id FROM user_mundiai_maps WHERE id = $1", map_id)
    if not project_id:
        return False
    async with kue_ephemeral_action(conversation.id, "Reading the satellite over this place..."):
        result = await _within_tool_limit(PLACE_PLANTS_TOOL, place_view.show_plants_of_a_place(
            place_view.ShowPlantsOfAPlaceArgs(**fast_call.arguments),  # type: ignore[arg-type]
            IngabeToolCallMetaArgs(user_uuid=user_id, conversation_id=conversation.id, map_id=map_id, project_id=str(project_id), session=session)))
    status = result.get("status")
    logger.info("Sage fast place plants route: conv=%s status=%s elapsed=%.3fs", conversation.id, status, asyncio.get_running_loop().time() - started)
    if "stopped_after_seconds" in result:  # the limit's own words are for a model
        result = place_view.still_reading(f"{fast_call.arguments['name']} {fast_call.arguments['level']}".removesuffix(" auto"))
    elif status not in ("success", "ambiguous", "reading") and "place" not in result:
        return False
    await _say_without_model(
        _admin_boundary_fast_reply(result) if status == "ambiguous" else satellite_view_reply(result), map_id=map_id, user_id=user_id,
        partner_id=partner_id, conversation_id=conversation.id, turn_id=f"fast-place-plants-{conversation.id}-{_uuid.uuid4().hex[:8]}")
    capture_for_session("backend_sage_fast_place_plants_answered", session, {
        "map_id": map_id, "conversation_id": conversation.id, "status": status,
        "duration_ms": int((asyncio.get_running_loop().time() - started) * 1000)})
    return True


async def _maybe_run_fast_parcel_turn(
    *,
    map_id: str,
    session: UserContext,
    user_id: str,
    conversation: Conversation,
    openai_messages: list[dict],
    fast_call: FastToolCall | None,
) -> bool:
    """"Where is parcel 3/01/11/04/1554?": it is opened on the map and told in the tool's own sentences, with no model call."""
    if not fast_call or fast_call.tool_name != PARCEL_TOOL:
        return False
    result = await _within_tool_limit(PARCEL_TOOL, registered_parcel.show_registered_parcel(
        registered_parcel.ShowRegisteredParcelArgs(**fast_call.arguments),  # type: ignore[arg-type]
        IngabeToolCallMetaArgs(user_uuid=user_id, conversation_id=conversation.id, map_id=map_id, project_id="", session=session)))
    if "stopped_after_seconds" in result:  # the limit's own words are for a model
        result = {"status": "error", "error": registered_parcels.NOT_NOW}
    await _say_without_model(registered_parcel.reply(result), map_id=map_id, user_id=user_id, partner_id=session.get_org_id(),
                             conversation_id=conversation.id, turn_id=f"fast-parcel-{conversation.id}-{_uuid.uuid4().hex[:8]}")
    capture_for_session("backend_sage_fast_parcel_answered", session,
                        {"map_id": map_id, "conversation_id": conversation.id, "status": result["status"]})
    return True


async def _maybe_run_fast_satellite_view_turn(
    *,
    map_id: str,
    session: UserContext,
    user_id: str,
    conversation: Conversation,
    openai_messages: list[dict],
    fast_call: FastToolCall | None,
) -> bool:
    """A question about the crops on a farm project's drone photo: the map it asks for (plants or soil moisture) is shown on
    the photo and told in the tool's own sentences, with no model call."""
    user_text = extract_last_user_text(openai_messages)
    if not fast_call or fast_call.tool_name != SATELLITE_VIEW_TOOL:
        return False

    started = asyncio.get_running_loop().time()
    turn_id = f"fast-satellite-view-{conversation.id}-{_uuid.uuid4().hex[:8]}"
    partner_id = session.get_org_id()
    async with async_conn("sage.fast_satellite_view", user_id=user_id, partner_id=partner_id) as conn:
        project_row = await conn.fetchrow("SELECT project_id FROM user_mundiai_maps WHERE id = $1", map_id)
        if not project_row:
            return False
        rows = await _map_rasters(conn, map_id)
    layer = select_ready_fast_raster_layer(user_text, rows)
    if not layer:
        return False

    from src.tools.pyd import IngabeToolCallMetaArgs
    from src.tools.satellite_view import (
        ShowPlantsAndSoilFromSatelliteArgs,
        one_field_named,
        reply as satellite_view_reply,
        show_plants_and_soil_from_satellite,
    )

    async with kue_ephemeral_action(conversation.id, "Reading the satellite over this photo...", layer_id=str(layer["layer_id"])):
        result = await show_plants_and_soil_from_satellite(
            ShowPlantsAndSoilFromSatelliteArgs(layer_id=str(layer["layer_id"]), **fast_call.arguments,  # type: ignore[arg-type]
                                               **await one_field_named(user_text, str(layer["layer_id"]), layer["metadata"])),
            IngabeToolCallMetaArgs(
                user_uuid=user_id,
                conversation_id=conversation.id,
                map_id=map_id,
                project_id=str(project_row["project_id"]),
                session=session,
            ),
        )
    assistant_text = _photo_not_read(result, str(layer.get("name") or "this photo")) if chat_layers.is_refused(result.get("error")) else satellite_view_reply(result)
    capture_for_session(
        "backend_sage_fast_satellite_view_answered",
        session,
        {
            "map_id": map_id,
            "conversation_id": conversation.id,
            "layer_id": str(layer["layer_id"]),
            "status": result.get("status"),
            "has_plants": bool(result.get("plants")),
            "has_soil": bool(result.get("soil")),
            "layers_reused": sum(1 for item in result.get("layers") or [] if item.get("already_on_map")),
            "duration_ms": int((asyncio.get_running_loop().time() - started) * 1000),
        },
    )
    await _say_without_model(assistant_text, map_id=map_id, user_id=user_id, partner_id=partner_id, conversation_id=conversation.id, turn_id=turn_id)
    logger.info(
        "Sage fast satellite view route: conv=%s layer_id=%s status=%s elapsed=%.3fs",
        conversation.id,
        layer["layer_id"],
        result.get("status"),
        asyncio.get_running_loop().time() - started,
    )
    return True


PHOTO_CARD_SECONDS = 20.0  # a card is read in under a second, and in about five when the photo's analysis is loaded anew


def _card_before(messages: list[dict]) -> dict[str, Any] | None:
    """The card of Sage's reply to the question before the last one: empty when it was read from none, None when nothing was asked
    before. A map of the whole photo from the satellite counts as that photo's card."""
    asked = [n for n, message in enumerate(messages) if message.get("role") == "user"]
    if len(asked) < 2:
        return None
    card = next((message[ANSWER_CARD] for message in reversed(messages[asked[-2]:asked[-1]]) if message.get(ANSWER_CARD)), None)
    if card:
        return card
    before = build_project_fast_tool_call(extract_last_user_text(messages[:asked[-2] + 1]), get_request_industry())
    return {"card_id": card_questions.SATELLITE, "plot": None} if before and before.tool_name == SATELLITE_VIEW_TOOL else {}


async def _maybe_run_fast_photo_card_turn(
    *,
    map_id: str,
    session: UserContext,
    user_id: str,
    conversation: Conversation,
    openai_messages: list[dict],
    fast_call: FastToolCall | None,
) -> bool:
    """"How many plants came up?": what the drone photo's question card says already, said in the chat with no model call, and the
    card brought up on the map. A card without an answer on this photo leaves the question to the model."""
    user_text = extract_last_user_text(openai_messages)
    if not fast_call or fast_call.tool_name != PHOTO_CARD:
        return False
    if card_questions.may_mean_what_came_before(user_text, _card_before(openai_messages)):
        return False

    started = asyncio.get_running_loop().time()
    partner_id = session.get_org_id()
    async with async_conn("sage.fast_photo_card", user_id=user_id, partner_id=partner_id) as conn:
        project_id = await conn.fetchval("SELECT project_id FROM user_mundiai_maps WHERE id = $1", map_id)
        rows = await _map_rasters(conn, map_id) if project_id else []
    # a card question holds plain words only: a photo called "Plants" is not named by them, only by the page
    if len(rows) > 1 and card_questions.photo_named(user_text) is None:
        return False
    layer = select_ready_fast_raster_layer(user_text, rows)
    if not layer:
        return False

    from src.tools import drone_photo_tools
    from src.tools.pyd import IngabeToolCallMetaArgs

    layer_id = str(layer["layer_id"])
    async with kue_ephemeral_action(conversation.id, "Reading the answers of this photo...", layer_id=layer_id):
        try:
            told = await within(drone_photo_tools.answer_from_card(
                layer_id, **fast_call.arguments,  # type: ignore[arg-type]
                meta=IngabeToolCallMetaArgs(user_uuid=user_id, conversation_id=conversation.id, map_id=map_id, project_id=str(project_id),
                                            session=session)), timeout=PHOTO_CARD_SECONDS)
        except Exception:  # noqa: BLE001 - the model can still answer: it reads the same cards with a tool, and is told what fails
            logger.warning("Sage fast photo card route: conv=%s card %s could not be read", conversation.id, fast_call.arguments["card_id"], exc_info=True)
            told = None
    elapsed = asyncio.get_running_loop().time() - started
    logger.info("Sage fast photo card route: conv=%s card=%s answered=%s elapsed=%.3fs", conversation.id, fast_call.arguments["card_id"],
                told is not None, elapsed)
    if told is None:
        return False
    text, card = told
    await _say_without_model(text, map_id=map_id, user_id=user_id, partner_id=partner_id, conversation_id=conversation.id,
                             turn_id=f"fast-photo-card-{conversation.id}-{_uuid.uuid4().hex[:8]}", card=card)
    capture_for_session("backend_sage_fast_photo_card_answered", session, {
        "map_id": map_id, "conversation_id": conversation.id, "layer_id": layer_id, "card_id": card["card_id"],
        "one_plot": card["plot"] is not None, "duration_ms": int(elapsed * 1000)})
    return True


async def _fast_call(text: str, *, map_id: str, user_id: str, partner_id: str | None) -> FastToolCall | None:
    """The quick answer this question asks for. The names of the photos on the map are read only when it is one about a photo:
    a name is no part of what is asked."""
    call = build_project_fast_tool_call(text, get_request_industry())
    if call is None or call.tool_name not in PHOTO_TOOLS:
        return call
    async with async_conn("sage.fast_photo_names", user_id=user_id, partner_id=partner_id) as conn:
        photos = [str(row["name"] or "") for row in await _map_rasters(conn, map_id)]
    return build_project_fast_tool_call(text, get_request_industry(), photos=photos)


async def _run_first_fast_path(
    *,
    map_id: str,
    session: UserContext,
    user_id: str,
    conversation: Conversation,
    openai_messages: list[dict],
) -> str | None:
    """Run the proven single-purpose paths in order; the name of the one
    that answered the turn, or None when the model has to plan it."""
    fast_call = await _fast_call(extract_last_user_text(openai_messages), map_id=map_id, user_id=user_id, partner_id=session.get_org_id())
    # Built at call time so tests can patch individual handlers.
    handlers = (
        ("admin_boundary", _maybe_run_fast_admin_boundary_turn),
        ("place_plants", _maybe_run_fast_place_plants_turn),
        ("parcel", _maybe_run_fast_parcel_turn),
        ("raster_object", _maybe_run_fast_raster_object_turn),
        ("satellite_view", _maybe_run_fast_satellite_view_turn),
        ("photo_card", _maybe_run_fast_photo_card_turn),
        ("raster_context", _maybe_run_fast_raster_context_turn),
        ("raster_fact", _maybe_run_fast_raster_fact_turn),
    )
    for name, handler in handlers:
        if await handler(
            map_id=map_id,
            session=session,
            user_id=user_id,
            conversation=conversation,
            openai_messages=openai_messages,
            fast_call=fast_call,
        ):
            return name
    return None


async def _scope_request_to_map_industry(map_id: str) -> Optional[str]:
    """Look up the industry of the map's project and scope every connection this request opens from now on to it
    (app.industry, which Brain's row-level security reads). Returns the industry; None if the map's project cannot
    be found, in which case everything fails closed (shared tools only, general Brain notes only)."""
    async with async_conn("request.project_industry") as conn:  # no user: which industry the map is of, before anybody is let in
        project_industry = await industry.industry_of_map(conn, map_id)
    set_request_industry(project_industry)
    return project_industry


# Longest the Brain memory for one turn may take before Sage answers without it.
BRAIN_PACKET_TIMEOUT_SECONDS = float(os.environ.get("SAGE_BRAIN_PACKET_TIMEOUT_SECONDS", "5"))


# Read only when no answer could be written at all (the AI model failed, the server restarted): tools that fail do not end a
# turn (life_harness.ToolRounds).
UNFINISHED_TURN_REPLY = "Something went wrong on our side, so I have no answer for you yet. Please ask again."
SAGE_STEPS = 25  # the most model steps of one turn; the last is for the answer
STOPPED_TURN_REPLY = "Stopped."
CHAT_TOO_LONG_REPLY = "This chat has become too long for me to read. Please start a new chat and ask again there."
STILL_ANSWERING = "Sage is still answering your last question in this chat. Ask the next one when the answer is there."
TOO_LONG_TURN_REPLY = ("This took longer than three minutes, so I stopped. Please ask about a smaller area, or about one thing at a time.")
# A running turn saves a message at least every tool call (each at most SAGE_TOOL_TIMEOUT_SECONDS, 120 s by
# default); a turn silent for longer than this is no longer running.
STALE_TURN_SECONDS = 180


def _waits_for_sage(message_json: Any) -> bool:
    """A conversation whose last message is this still waits for Sage: a question, a tool result, or a Sage message
    that calls a tool ("Let me check…") or is empty. The screen then shows "Sage is working…" until her answer
    (waitsForSage in frontendts/src/lib/sageLine.ts is the same rule)."""
    message = json.loads(message_json) if isinstance(message_json, str) else (message_json or {})
    role = message.get("role")
    return role in ("user", "tool") or (role == "assistant" and (bool(message.get("tool_calls")) or not (message.get("content") or "").strip()))


async def close_unfinished_turn(conversation_id: int, map_id: str, user_id: str, reply: str = UNFINISHED_TURN_REPLY,
                                older_than_seconds: Optional[int] = None) -> bool:
    """Save a closing Sage message when the conversation still waits for one; True when one was saved.

    A turn that ends without a final answer (the round limit, a stop, a crash, a server restart) otherwise reads
    as "Sage working…" for ever, and Stop has nothing left to stop (2026-10-21: a turn that hit the round limit on
    2026-10-14 still showed "working" a week later). With ``older_than_seconds`` only a turn silent that long is
    closed, so a turn that is still running is left to stop itself.
    """
    async with async_conn("close_unfinished_turn", user_id=user_id) as conn:
        last = await conn.fetchrow(
            "SELECT message_json, created_at FROM chat_completion_messages WHERE conversation_id = $1 "
            "AND message_json->>'role' <> 'system' ORDER BY id DESC LIMIT 1",  # what the model was told is saved after the question
            conversation_id,
        )
        if last is None or not _waits_for_sage(last["message_json"]):
            return False
        if older_than_seconds is not None and last["created_at"] is not None:
            age = await conn.fetchval("SELECT EXTRACT(EPOCH FROM (now() - $1::timestamptz))", last["created_at"])
            if age is not None and age < older_than_seconds:
                return False
        await conn.execute(
            "INSERT INTO chat_completion_messages (map_id, sender_id, message_json, conversation_id) "
            "VALUES ($1, $2, $3, $4)",
            map_id,
            user_id,
            json.dumps({"role": "assistant", "content": reply}),
            conversation_id,
        )
    logger.info("Closed an unfinished Sage turn in conversation %s", conversation_id)
    return True


def _stop_key(conversation_id: int) -> str:
    """The mark that stops Sage in one conversation. Never one for the map (until 2026-12-23): two people may ask on one
    map at the same moment, and each stops only their own answer."""
    return f"chat_stop:{os.environ.get('POSTGRES_DB', 'mundidb')}:{conversation_id}"


def _stop_asked(conversation_id: int) -> bool:
    """Whether the person pressed Stop in this conversation; takes the mark away."""
    try:
        return bool(redis.delete(_stop_key(conversation_id)))
    except Exception:  # noqa: BLE001 - Sage then answers to the end
        logger.warning("Redis unavailable: Stop could not be read for conversation %s", conversation_id)
        return False


async def _act_for_project(map_id: str, session: UserContext) -> UserContext:
    """The session acting for the map's project's organization (see src.services.project_partner)."""
    async with async_conn("request.project_partner", user_id=session.get_user_id()) as conn:
        project_id = await conn.fetchval("SELECT project_id FROM user_mundiai_maps WHERE id = $1", map_id)
        partner = await project_partner.partner_for_project(conn, project_id, session.get_user_id(),
                                                            session.get_org_id())
    return session.for_partner(partner)


async def process_chat_interaction_task(
    request: Request,  # Keep request for get_map_messages
    map_id: str,
    session: UserContext,  # Pass session for auth
    user_id: str,  # Pass user_id directly
    chat_args: ChatArgsProvider,
    map_state: MapStateProvider,
    conversation: Conversation,
    system_prompt_provider: SystemPromptProvider,
    connection_manager: PostgresConnectionManager,
    pydantic_tool_calls: PydanticToolRegistry,
    client_turn_id: str | None = None,
    user_message_id: str | None = None,
    add_model_context: Callable[[list[dict]], Awaitable[None]] | None = None,
    turn: chat_turns.Turn | None = None,
):
    """One turn: the quick readers, and for a question none of them takes the model. `add_model_context` saves what only the model
    needs, and is awaited just before it is asked. `turn` says how long Sage may still look things up."""
    turn = turn or chat_turns.Turn(redis, conversation.id)
    # Everything this turn does follows the project's industry: the tools Sage is
    # offered and may run, and (through app.industry on every connection) which
    # Brain notes it can read or write. See src/services/industry.py.
    project_industry = await _scope_request_to_map_industry(map_id)
    logger.info("sage turn: conversation=%s map=%s industry=%s", conversation.id, map_id, project_industry)

    # kick it off with a quick sleep, to detach from the event loop blocking /send
    await asyncio.sleep(0.1)
    partner_id = session.get_org_id()

    # tool_call_id -> (tool name, arguments), for result checks.
    _tool_calls_by_id: dict[str, tuple[str, Any]] = {}
    _rounds = ToolRounds(SAGE_STEPS)

    async def add_chat_completion_message(
        message: Union[ChatCompletionMessage, ChatCompletionMessageParam],
    ):
        message_dict = (
            message.model_dump() if isinstance(message, BaseModel) else message
        )
        if isinstance(message_dict, dict) and message_dict.get("role") == "tool":
            # A known failure gets the facts to fix it before the model sees it.
            _call_name, _call_args = _tool_calls_by_id.get(
                str(message_dict.get("tool_call_id") or ""), ("", {})
            )
            _checked = await apply_result_checks(
                _call_name,
                _call_args,
                message_dict.get("content"),
                open_conn=lambda: async_conn("tool_result_check"),  # no user: the turn writes into its own chat
                project_id=current_project_id,
                user_id=user_id,
                connection_manager=connection_manager,
                admin_boundary_tool=ADMIN_BOUNDARY_TOOL,
            )
            if _checked is not None:
                turn_trace.flag(f"result_checked:{_checked['error_kind']}")
                message_dict = {**message_dict, "content": json.dumps(_checked)}
            # Say what one value covers (a district, a cell, a forecast square).
            _covered = data_coverage.annotate(_call_name, _call_args, message_dict.get("content"))
            if _covered is not None:
                message_dict = {**message_dict, "content": _covered}

        async with async_conn("add_chat_message") as msg_conn:  # no user: the turn writes into its own chat
            await msg_conn.execute(
                """
                INSERT INTO chat_completion_messages
                (map_id, sender_id, message_json, conversation_id)
                VALUES ($1, $2, $3, $4)
                """,
                map_id,
                user_id,
                json.dumps(message_dict),
                conversation.id,
            )
        if isinstance(message_dict, dict) and message_dict.get("role") == "tool":
            _rounds.returned(message_dict.get("content"))
            turn_trace.tool_finished(
                str(message_dict.get("tool_call_id") or ""), message_dict.get("content")
            )

    with tracer.start_as_current_span("app.process_chat_interaction") as span, sage_turn_trace(
        session_id=str(conversation.id),
        user_id=user_id,
        metadata={
            "map_id": map_id,
            "partner_id": partner_id,
            "client_turn_id": client_turn_id,
            "message_id": user_message_id,
        },
    ) as turn_trace:
        _recent_tool_signatures: list[str] = []

        # Initialised inside the loop per LLM call, but referenced by the
        # pre-LLM cancellation break too (so the WS clear event below has
        # a turn_id to attach when the very first iteration cancels).
        turn_id: str | None = None

        _stopped = _stop_asked(conversation.id)  # asking takes the mark away: the loop below ends the turn on it
        if not _stopped:
            with tracer.start_as_current_span("kue.quick_readers"):
                _said_so_far = [message.message_json for message in await get_all_conversation_messages(conversation.id, session)]
                _fast_path = await _run_first_fast_path(
                    map_id=map_id,
                    session=session,
                    user_id=user_id,
                    conversation=conversation,
                    openai_messages=_said_so_far,
                )
            if _fast_path is not None:
                _question = extract_last_user_text(_said_so_far)
                turn_trace.fast_path(_fast_path, user_text=_question)
                if str(conversation.title) == PENDING_TITLE:
                    await name_after_question(conversation.id, _question)
                return
            if add_model_context is not None:
                with tracer.start_as_current_span("kue.model_context"):
                    await add_model_context(_said_so_far[:-1])

        for i in range(SAGE_STEPS):
            _out_of_time = turn.look_up_left() <= 0
            _answer_now = _out_of_time or _rounds.must_answer(i)
            if _answer_now:
                turn_trace.flag("time_limit" if _out_of_time else "tools_keep_failing" if _rounds.keep_failing else "step_limit")
            # Check if the message processing has been cancelled
            if _stopped or _stop_asked(conversation.id):
                turn_trace.flag("cancelled")
                # Emit a WS done=True so the frontend clears the loading
                # state and finalises whatever partial message it has.
                # Without this, the cancel button "succeeds" on the server
                # but the UI sits on a zombie spinner until the user
                # refreshes. See feedback memory on cancel WS-emit.
                try:
                    await kue_stream_token(conversation.id, "", done=True, turn_id=turn_id)
                except Exception:
                    logger.debug("kue_stream_token done=True (pre-LLM cancel) failed", exc_info=True)
                break

            # Refresh messages to include any new system messages we just added
            with tracer.start_as_current_span("kue.fetch_messages"):
                updated_messages_response = await get_all_conversation_messages(
                    conversation.id, session
                )

            # Fields added by the OpenAI SDK that non-OpenAI providers reject
            # Strip fields that are null/empty — providers like DeepSeek, Groq,
            # Cerebras reject null tool_calls, annotations, audio, etc.
            _STRIP_NULL_FIELDS = {"annotations", "audio", "refusal", "function_call", "tool_calls"}
            # Always strip these regardless of value (waste tokens in history)
            _ALWAYS_STRIP_FIELDS = {"reasoning", "reasoning_details", ANSWER_CARD}

            openai_messages = []
            for msg in updated_messages_response:
                m = msg.message_json
                if isinstance(m, dict):
                    m = {k: v for k, v in m.items()
                         if k not in _ALWAYS_STRIP_FIELDS and
                         (k not in _STRIP_NULL_FIELDS or (v is not None and v != []))}
                    # Defense-in-depth for rows persisted before write-time
                    # cleaning landed. gemma4:31b sometimes (a) streams
                    # tool_call.arguments with trailing tokens / concatenated
                    # JSON objects, or (b) fuses two tool names into one string
                    # (e.g. "add_layer_to_mapzoom_to_bounds"). Both cause Ollama
                    # to reject the replayed history with HTTP 400 "invalid tool
                    # call arguments" → "Error connecting to LLM". Fix: clean
                    # args + repair name via longest-prefix match.
                    _tcs = m.get("tool_calls")
                    if _tcs:
                        _tcs = m["tool_calls"] = [
                            tool_call_for_provider(_tc, os.environ.get("OPENAI_BASE_URL")) if isinstance(_tc, dict) else _tc
                            for _tc in _tcs
                        ]
                        _all_tool_names: list[str] | None = None
                        for _tc in _tcs:
                            _fn = _tc.get("function") if isinstance(_tc, dict) else None
                            if not _fn:
                                continue
                            _tc_name = _fn.get("name", "")
                            if _tc_name:
                                if _all_tool_names is None:
                                    _all_tool_names = sorted(replayable_tool_names())
                                if _tc_name not in _all_tool_names:
                                    _match = max(
                                        (n for n in _all_tool_names if _tc_name.startswith(n)),
                                        key=len,
                                        default=None,
                                    )
                                    if _match:
                                        logger.warning(
                                            "Repaired malformed tool_call name %r → %r in history replay",
                                            _tc_name, _match,
                                        )
                                        _fn["name"] = _match
                                    else:
                                        logger.warning(
                                            "Dropping unrepaiable tool_call name %r from history replay",
                                            _tc_name,
                                        )
                                        _fn["name"] = "__dropped__"
                            if isinstance(_fn.get("arguments"), str):
                                try:
                                    _fn["arguments"] = json.dumps(
                                        _clean_tool_args(_fn["arguments"])
                                    )
                                except Exception:
                                    pass
                        # Remove tool calls with dropped/invalid names
                        m["tool_calls"] = [
                            _tc for _tc in _tcs
                            if not (isinstance(_tc, dict)
                                    and isinstance(_tc.get("function"), dict)
                                    and _tc["function"].get("name") == "__dropped__")
                        ] or None  # type: ignore[assignment]
                        if m["tool_calls"] is None:
                            m.pop("tool_calls", None)
                    # OpenAI spec allows content=null for assistant messages with
                    # tool_calls, but Ollama's gemma adapter rejects with HTTP 400
                    # "invalid message content type: <nil>". Coerce to empty string
                    # so the replayed history is accepted across providers.
                    if "content" in m and m["content"] is None:
                        m["content"] = ""
                openai_messages.append(m)
            openai_messages = _shorten_old_tool_results(_latest_context_only(_pair_tool_results(
                _without_other_industries_calls(openai_messages, project_industry))))

            with tracer.start_as_current_span("kue.fetch_unattached_layers"):
                async with async_conn("fetch_unattached_layers") as ul_conn:  # no user: the turn was let in to this map when it began
                    # Only layers made in a project of this industry (audit R1-16).
                    unattached_layers = await ul_conn.fetch(
                        """
                        SELECT ml.layer_id, ml.created_on, ml.last_edited, ml.type, ml.name
                        FROM map_layers ml
                        JOIN user_mundiai_maps sm ON sm.id = ml.source_map_id
                        JOIN user_mundiai_projects sp ON sp.id = sm.project_id
                        WHERE ml.owner_uuid = $1
                        AND sp.industry = $3
                        AND NOT EXISTS (
                            SELECT 1 FROM user_mundiai_maps m
                            WHERE ml.layer_id = ANY(m.layers) AND m.owner_uuid = $2
                        )
                        ORDER BY ml.created_on DESC
                        LIMIT 10
                        """,
                        user_id,
                        user_id,
                        project_industry,
                    )

            layer_enum = {}
            for layer in unattached_layers:
                layer_name = (
                    layer.get("name") or f"Unnamed Layer ({layer['layer_id'][:8]})"
                )
                layer_enum[layer["layer_id"]] = (
                    f"{layer_name} (type: {layer.get('type', 'unknown')}, created: {layer['created_on']})"
                )

            client = with_prompt_cache(get_openai_client(request))

            tools_payload = industry.tools_for(build_sage_tools_payload(pydantic_tool_calls, layer_enum),
                                               project_industry)

            chat_completions_args = await chat_args.get_args(
                user_id, "send_map_message_async"
            )

            # --- Sage routing fast-path ---
            # On every turn we send ~6.7K tokens of system prompt and ~13.4K
            # tokens of tool schemas. For trivial small-talk this is wasted
            # transatlantic prefill on a 31B model. The router classifies the
            # last user message:
            #   - small-talk ("hi", "thanks") -> drop tools, swap in a 1-line
            #     system prompt, route to the local 7B model.
            #   - high-confidence intent (clearly map-edit / agriculture /
            #     user-raster / brain) -> filter the tool list to that domain
            #     plus an always-on display set.
            #   - uncertain -> fall through to current behavior (full list).
            _last_user_text = extract_last_user_text(openai_messages)
            _full_tools_payload = tools_payload
            _turn_plan = plan_sage_turn(
                _last_user_text,
                openai_messages,
                tools_payload,
                system_prompt_provider.get_system_prompt,
            )
            _shortlist_k = tool_shortlist_k()
            if _shortlist_k:
                _turn_plan = await apply_tool_shortlist(
                    _turn_plan,
                    _last_user_text,
                    openai_messages[:-1],
                    _full_tools_payload,
                    k=_shortlist_k,
                )
            _routing = _turn_plan.routing
            _system_prompt_content = _turn_plan.system_prompt
            tools_payload = _turn_plan.tools
            if _turn_plan.model_override:
                chat_completions_args = {
                    **chat_completions_args,
                    "model": _turn_plan.model_override,
                }
            if i == 0:
                turn_trace.routing(
                    user_text=_last_user_text,
                    reason=_routing.reason,
                    categories=list(_routing.selected_categories),
                    small_talk=_routing.is_small_talk,
                    tools=tools_payload,
                    shortlist=_turn_plan.shortlist,
                    model=str(chat_completions_args.get("model") or ""),
                )
            if _routing.is_small_talk:
                logger.info(
                    "sage_routing: small-talk fast-path engaged (model=%s, "
                    "msg_len=%d)",
                    chat_completions_args.get("model"),
                    len(_last_user_text),
                )

            _fitted = fit_request(_system_prompt_content, openai_messages, tools_payload, chat_completions_args.get("model"))
            _llm_messages = _fitted.messages
            if _answer_now:
                _llm_messages = [*_llm_messages, {"role": "user", "content": ANSWER_NOW}]
            _tool_choice = "none" if _answer_now else _turn_plan.tool_choice
            _llm_kwargs = dict(
                **chat_completions_args,
                messages=_llm_messages,
                tools=tools_payload if tools_payload else None,
                tool_choice=_tool_choice,
                max_tokens=_fitted.max_tokens,
            )

            turn_id = str(_uuid.uuid4())
            async with kue_ephemeral_action(conversation.id, "Sage is thinking..."):
                with tracer.start_as_current_span(
                    "kue.openai.chat.completions.create"
                ):
                    # Build the model fallback chain. Tries primary first, then
                    # walks through OPENROUTER_FALLBACK_MODELS (comma-separated, in
                    # order). Falls back ONLY on upstream 5xx and ONLY if no tokens
                    # have streamed yet (so we never deliver a half-written response).
                    # OPENROUTER_FALLBACK_MODEL (singular, legacy) still works as a
                    # single-item chain.
                    _primary_model = _llm_kwargs.get("model")
                    _chain_env = (
                        os.environ.get("OPENROUTER_FALLBACK_MODELS", "").strip()
                        or os.environ.get("OPENROUTER_FALLBACK_MODEL", "").strip()
                    )
                    _model_chain: list[str] = [_primary_model] + [
                        m.strip()
                        for m in _chain_env.split(",")
                        if m.strip() and m.strip() != _primary_model
                    ]
                    # Dedupe while preserving order
                    _seen: set[str] = set()
                    _model_chain = [m for m in _model_chain if not (m in _seen or _seen.add(m))]

                    _last_err: Optional[APIError] = None
                    _attempted_models: list[str] = []
                    _rate_limit_retries = 0

                    content_parts: list[str] = []
                    tool_calls_acc: dict[int, dict] = {}
                    # Why the model stopped, and the calls whose arguments could not be read.
                    _finish_reason: Optional[str] = None
                    _unreadable_calls: set[Any] = set()
                    # Abdication guard: on the first model call of a turn, hold
                    # streamed prose back until we know the model called no
                    # tool; a guarded retry may replace it with a tool call.
                    _guard_armed = (
                        abdication_guard_enabled()
                        and not _answer_now
                        and bool(tools_payload)
                        and bool(openai_messages)
                        and openai_messages[-1].get("role") == "user"
                    )

                    for _model_idx, _model_name in enumerate(_model_chain):
                        # Reset accumulators for each attempt
                        content_parts = []
                        tool_calls_acc = {}
                        _finish_reason = None
                        _attempted_models.append(_model_name)
                        _attempt_tools = copy.deepcopy(tools_payload) if tools_payload else None
                        if _answer_now and _model_name.startswith("ollama:"):
                            _attempt_tools = None  # it does not read tool_choice, and a call it made now would be dropped
                        if _attempt_tools and not supports_strict_tool_schema(_model_name):
                            for tool in _attempt_tools:
                                tool.get("function", {}).pop("strict", None)
                        _attempt_kwargs = {
                            **_llm_kwargs,
                            "model": _model_name,
                            "tools": _attempt_tools,
                            "tool_choice": _tool_choice if _attempt_tools else None,
                        }
                        # Provider routing: an `ollama:<tag>` chain entry is
                        # served by the local Ollama container (OpenAI-compat
                        # endpoint). Everything else uses the configured cloud
                        # client (OpenRouter / Vercel / OpenAI / etc).
                        if _model_name.startswith("ollama:"):
                            from openai import AsyncOpenAI
                            _attempt_kwargs["model"] = _model_name.split(":", 1)[1]
                            _attempt_client = AsyncOpenAI(
                                base_url=os.environ.get(
                                    "OLLAMA_BASE_URL", "http://ollama:11434/v1"
                                ),
                                api_key="ollama",
                            )
                        else:
                            _attempt_client = client
                        _generation = turn_trace.generation(
                            model=_model_name,
                            messages=_llm_messages,
                            tools=_attempt_tools,
                            step=i,
                            attempt=_model_idx,
                            parameters={
                                "max_tokens": _fitted.max_tokens,
                                "tool_choice": _attempt_kwargs["tool_choice"],
                                "input_tokens_estimate": _fitted.input_tokens_estimate,
                            },
                        )
                        try:
                            # Per-attempt scrubber so Nemotron's
                            # `<tool_call>...</tool_call>` text emissions don't
                            # leak into the user-visible chat. See class docstring.
                            _xml_scrub = _ToolCallTextScrubber()
                            if not _model_name.startswith("ollama:"):
                                # The last chunk carries the call's tokens and cost, and how much of the prompt
                                # the provider served from its cache (llm_cache.record logs it).
                                _attempt_kwargs["stream_options"] = {"include_usage": True}
                                _attempt_kwargs["extra_body"] = {**(_attempt_kwargs.get("extra_body") or {}),
                                                                 **usage_extra_body(_attempt_client.base_url)}
                            stream = await _attempt_client.chat.completions.create(
                                **_attempt_kwargs, stream=True,
                            )
                            async for chunk in stream:
                                if getattr(chunk, "usage", None):
                                    llm_cache.record("sage", chunk.usage, _attempt_kwargs.get("model"))
                                if not chunk.choices:
                                    continue
                                _generation.first_token()
                                _finish_reason = llm_cache.stream_end(chunk) or _finish_reason
                                delta = chunk.choices[0].delta
                                if delta.content:
                                    _safe = _xml_scrub.feed(delta.content)
                                    if _safe:
                                        content_parts.append(_safe)
                                        if not _guard_armed:
                                            await kue_stream_token(conversation.id, _safe, turn_id=turn_id)
                                if delta.tool_calls:
                                    for tc in delta.tool_calls:
                                        add_tool_call_delta(tool_calls_acc, tc)
                            # End of stream — flush the XML scrubber's lookback
                            # tail. Anything still inside an unclosed `<tool_call>`
                            # is silently dropped (real tool_call already routed
                            # via delta.tool_calls accumulation above).
                            _tail = _xml_scrub.flush()
                            if _tail:
                                content_parts.append(_tail)
                                if not _guard_armed:
                                    await kue_stream_token(conversation.id, _tail, turn_id=turn_id)
                            # Success
                            _generation.end(output={
                                "content": "".join(content_parts) or None,
                                "tool_calls": [tool_calls_acc[k] for k in sorted(tool_calls_acc)],
                            })
                            if _model_name != _primary_model:
                                turn_trace.flag("fallback_model")
                            _last_err = None
                            await health_metrics.count("sage_llm_calls_total", {"outcome": "ok"})
                            break
                        except APIError as _api_err:
                            _last_err = _api_err
                            _err_str = str(_api_err)
                            await health_metrics.count("sage_llm_calls_total", {"outcome": "error"})
                            await health_metrics.count("sage_llm_errors_total", {
                                "kind": health_metrics.llm_error_kind(_api_err), "stage": "attempt"})
                            _generation.end(level="ERROR", status=_err_str)
                            _is_upstream_5xx = (
                                "Provider returned error" in _err_str
                                or " 500" in _err_str or " 502" in _err_str or " 503" in _err_str or " 504" in _err_str
                                or (hasattr(_api_err, "status_code") and getattr(_api_err, "status_code", 0) >= 500)
                                or (hasattr(_api_err, "code") and str(getattr(_api_err, "code", "") or "") in ("500", "502", "503", "504"))
                            )
                            # Gemma/Ollama payload rejection (HTTP 400). Common
                            # patterns: "invalid message content type: <nil>",
                            # "invalid tool call arguments", "invalid_request_error"
                            # — all from gemma's stricter-than-OpenAI parser.
                            # Qwen accepts these payloads, so fall over to it
                            # automatically. Excludes context_length_exceeded
                            # (handled by its own UX path at line 1710+) and
                            # auth 4xx (401/403/404 — not recoverable by retry).
                            _err_lower = _err_str.lower()
                            _is_context_overflow_err = (
                                "context_length_exceeded" in _err_lower
                                or "context length" in _err_lower
                                or "maximum context" in _err_lower
                                or "context window" in _err_lower
                            )
                            _is_payload_400 = (
                                not _is_context_overflow_err
                                and (
                                    isinstance(_api_err, BadRequestError)
                                    or " 400" in _err_str
                                    or "Error code: 400" in _err_str
                                    or (hasattr(_api_err, "status_code") and getattr(_api_err, "status_code", 0) == 400)
                                )
                            )
                            # A per-minute rate limit (free models: 20/min) is
                            # waited out and the same model retried, as long as
                            # nothing has streamed; a daily cap is not.
                            _rl_wait = rate_limit_retry_after(_api_err, _attempt_client.base_url)
                            if (
                                _rl_wait is not None
                                and _rate_limit_retries < RATE_LIMIT_RETRIES
                                and not content_parts
                                and not tool_calls_acc
                            ):
                                _rate_limit_retries += 1
                                turn_trace.flag("rate_limited")
                                logger.warning(
                                    "LLM model %s rate-limited; retrying in %.1fs (%d/%d)",
                                    _model_name, _rl_wait, _rate_limit_retries, RATE_LIMIT_RETRIES,
                                )
                                await asyncio.sleep(_rl_wait)
                                _model_chain.insert(_model_idx + 1, _model_name)
                                continue
                            _has_more_in_chain = _model_idx + 1 < len(_model_chain)
                            # A rate limit that waiting cannot fix (a daily
                            # cap) moves on to the next model in the chain.
                            _is_rate_limited = getattr(_api_err, "status_code", None) == 429
                            _can_retry = (
                                _has_more_in_chain
                                and (_is_upstream_5xx or _is_payload_400 or _is_rate_limited)
                                and len(content_parts) == 0
                                and len(tool_calls_acc) == 0
                            )
                            if _can_retry:
                                _next = _model_chain[_model_idx + 1]
                                logger.warning(
                                    "LLM model %s failed (%s) with no content streamed — falling back to %s (chain step %d/%d)",
                                    _model_name, _err_str[:120], _next,
                                    _model_idx + 2, len(_model_chain),
                                )
                                continue
                            break

                    try:
                        if _last_err is not None:
                            raise _last_err
                        # Recorded whether or not the guard is on, so the
                        # flight recorder shows the abdication rate either way.
                        _abdicated = (
                            bool(openai_messages)
                            and openai_messages[-1].get("role") == "user"
                            and is_abdication(
                                _turn_plan, _last_user_text, "".join(content_parts), bool(tool_calls_acc)
                            )
                        )
                        if _abdicated:
                            turn_trace.flag("abdication")
                        if _guard_armed:
                            if _abdicated:
                                turn_trace.flag("guard_fired")
                                _guard_step = turn_trace.observe(
                                    "abdication_guard",
                                    kind="guardrail",
                                    input={"held_back_reply": "".join(content_parts)},
                                )
                                _guard_calls = await _run_abdication_guard(
                                    _attempt_client, _attempt_kwargs, _last_user_text,
                                    openai_messages[:-1], _full_tools_payload,
                                )
                                _guard_step.end(
                                    output={"tool_calls": [_guard_calls[k] for k in sorted(_guard_calls)]},
                                    level=None if _guard_calls else "WARNING",
                                    status=None if _guard_calls else "retry made no tool call; prose kept",
                                )
                                if _guard_calls:
                                    turn_trace.flag("guard_recovered")
                                    tool_calls_acc = _guard_calls
                                    content_parts = []
                                    _finish_reason = "tool_calls"  # llm_cache.finished_calls has checked them
                            if content_parts:
                                # Release the held-back prose in one piece.
                                await kue_stream_token(conversation.id, "".join(content_parts), turn_id=turn_id)
                        _note = None if tool_calls_acc else _ending_note(_finish_reason)
                        if _note:
                            turn_trace.flag("reply_cut" if _finish_reason == "length" else "no_reply")
                            _note = f"\n\n{_note}" if content_parts else _note
                            content_parts.append(_note)
                            await kue_stream_token(conversation.id, _note, turn_id=turn_id)
                        if content_parts:
                            await kue_stream_token(conversation.id, "", done=True, turn_id=turn_id)
                        full_content = "".join(content_parts) or None
                        # gemma4:31b sometimes streams tool_call.function.name
                        # as two fused tool names (e.g. "add_layer_to_map" +
                        # "zoom_to_bounds" → "add_layer_to_mapzoom_to_bounds") and
                        # tool_call.arguments as concatenated JSON objects. Both
                        # cause HTTP 400 from Ollama on next turn. Fix at write
                        # time so the DB record is always clean.
                        if tool_calls_acc:
                            from src.dependencies.pydantic_tools import get_pydantic_tool_calls
                            _wt_tool_names = list(
                                {"add_layer_to_map", "zoom_to_bounds", "set_layer_style",
                                 "new_layer_from_postgis", "create_point_layer"}
                                | {t["function"]["name"] for t in get_tools()}
                                | set(get_pydantic_tool_calls().keys())
                            )
                            for _wt_idx in tool_calls_acc:
                                _wt_fn = tool_calls_acc[_wt_idx].get("function", {})
                                _wt_name = _wt_fn.get("name", "")
                                if _wt_name and _wt_name not in _wt_tool_names:
                                    _wt_match = max(
                                        (n for n in _wt_tool_names if _wt_name.startswith(n)),
                                        key=len,
                                        default=None,
                                    )
                                    if _wt_match:
                                        logger.warning(
                                            "Write-time: repaired fused tool_call name %r → %r",
                                            _wt_name, _wt_match,
                                        )
                                        _wt_fn["name"] = _wt_match
                                _wt_raw_args = _wt_fn.get("arguments", "")
                                if _wt_raw_args:
                                    _wt_args = read_tool_args(_wt_raw_args)
                                    if _wt_args is None:
                                        _unreadable_calls.add(tool_calls_acc[_wt_idx].get("id"))
                                    _wt_fn["arguments"] = json.dumps(_wt_args or {})
                        full_tool_calls = (
                            [ChatCompletionMessageToolCall(**tool_calls_acc[i])
                             for i in sorted(tool_calls_acc)]
                            if tool_calls_acc else None
                        )
                        assistant_message = ChatCompletionMessage(
                            role="assistant",
                            content=full_content,
                            tool_calls=full_tool_calls,
                        )
                        if len(_attempted_models) > 1:
                            logger.info(
                                "LLM completion succeeded with fallback model after primary failed. attempted=%s",
                                _attempted_models,
                            )
                    except APIError as e:
                        if content_parts:
                            await kue_stream_token(conversation.id, "", done=True, turn_id=turn_id)
                        logger.error("LLM APIError (code=%s): %s", e.code, e, exc_info=True)
                        turn_trace.flag("llm_error")
                        await health_metrics.count("sage_llm_errors_total", {
                            "kind": health_metrics.llm_error_kind(e), "stage": "final"})
                        _is_context_overflow = (
                            e.code == "context_length_exceeded"
                            or "context length" in str(e).lower()
                            or "maximum context" in str(e).lower()
                        )
                        _quota_message = rate_limit_user_message(e, client.base_url)
                        if _quota_message:
                            turn_trace.flag("rate_limited")
                        # said in the chat itself, once: a second notice beside it told the same in other words
                        await close_unfinished_turn(conversation.id, map_id, user_id, _quota_message or (
                            CHAT_TOO_LONG_REPLY if _is_context_overflow else UNFINISHED_TURN_REPLY))
                        span.set_status(
                            trace.Status(trace.StatusCode.ERROR, str(e))
                        )
                        span.set_attribute(
                            "error.traceback", traceback.format_exc()
                        )
                        break
                    except Exception as e:
                        if content_parts:
                            await kue_stream_token(conversation.id, "", done=True, turn_id=turn_id)
                        logger.error("LLM unexpected error: %s", e, exc_info=True)
                        turn_trace.flag("llm_error")
                        await health_metrics.count("sage_llm_errors_total", {"kind": "other", "stage": "final"})
                        await close_unfinished_turn(conversation.id, map_id, user_id)
                        span.set_status(
                            trace.Status(trace.StatusCode.ERROR, str(e))
                        )
                        span.set_attribute(
                            "error.traceback", traceback.format_exc()
                        )
                        break

            # after chat completions is a pretty common spot to get a cancelled message
            if _stop_asked(conversation.id):
                turn_trace.flag("cancelled")
                # Same WS done=True signal as the pre-LLM cancel branch,
                # so the frontend clears its spinner.
                try:
                    await kue_stream_token(conversation.id, "", done=True, turn_id=turn_id)
                except Exception:
                    logger.debug("kue_stream_token done=True (post-LLM cancel) failed", exc_info=True)
                break

            if _answer_now:
                assistant_message.tool_calls = None  # a model may call a tool although it was told that it cannot

            # An empty reply is not stored: it says nothing, and it would be sent again with every later question.
            # close_unfinished_turn then tells the person that this one was not finished.
            if not assistant_message.tool_calls and not (assistant_message.content or "").strip():
                turn_trace.flag("no_reply")
                break

            # Store the assistant message in the database
            await add_chat_completion_message(assistant_message)

            if not assistant_message.tool_calls:
                turn_trace.set_output(assistant_message.content)
                _told, _without = await asyncio.to_thread(
                    sage_numbers.without_source, assistant_message.content or "", sage_numbers.given_to_her(_llm_messages, _system_prompt_content))
                await health_metrics.count("sage_figures_total", {"source": "found"}, by=_told - _without)
                await health_metrics.count("sage_figures_total", {"source": "none"}, by=_without)
                if _without:
                    turn_trace.flag("figure_without_source")
                break

            # Fetch project_id for this map once for all tool calls
            async with async_conn("tool.project_id_for_map") as proj_conn:  # no user: the turn was let in to this map when it began
                row = await proj_conn.fetchrow(
                    "SELECT project_id FROM user_mundiai_maps WHERE id = $1",
                    map_id,
                )
                assert row is not None
                current_project_id: str = row["project_id"]

            # Process each tool call returned by the assistant
            # The older tools read and write as the signed-in user and partner: with no user on the connection, row-level
            # security treats it as a background worker and every user's rows are visible (audit 2026-10-09, round 2).
            conn = BorrowingConnection("tool_execution", user_id=user_id, partner_id=partner_id)
            for tool_call in assistant_message.tool_calls:
                tool_call: ChatCompletionMessageToolCall = tool_call
                function_name = tool_call.function.name
                tool_args = _clean_tool_args(tool_call.function.arguments or "{}")
                turn_trace.tool_started(tool_call.id, function_name, tool_args)
                _tool_calls_by_id[tool_call.id] = (function_name, tool_args)
                tool_result = {}

                _not_run = _call_not_run(
                    function_name,
                    cut=llm_cache.ended_early(_finish_reason),
                    unreadable=tool_call.id in _unreadable_calls,
                )
                if not _not_run:  # sent again, as asked, it is no repeat
                    _recent_tool_signatures.append(
                        life_harness_tool_signature(function_name, tool_args)
                    )
                tool_result = _not_run or industry.tool_refusal(
                    function_name, project_industry
                ) or repeated_life_harness_tool_error(
                    _recent_tool_signatures
                ) or validate_life_harness_tool_args(
                    function_name,
                    tool_args,
                    tools_payload,
                ) or {}
                if tool_result:
                    await add_chat_completion_message(
                        ChatCompletionToolMessageParam(
                            role="tool",
                            tool_call_id=tool_call.id,
                            content=json.dumps(tool_result),
                        ),
                    )
                    continue

                if function_name in pydantic_tool_calls:
                    fn, ArgModel, MundiModel = pydantic_tool_calls[function_name]
                    try:
                        parsed_args = ArgModel(**(tool_args or {}))

                    except Exception as e:
                        tool_result = {
                            "status": "error",
                            "error": f"Invalid arguments for {function_name}: {e}",
                        }
                        await add_chat_completion_message(
                            ChatCompletionToolMessageParam(
                                role="tool",
                                tool_call_id=tool_call.id,
                                content=json.dumps(tool_result),
                            ),
                        )
                        continue

                    span.add_event(
                        "kue.tool_call_started",
                        {"tool_name": function_name},
                    )
                    with tracer.start_as_current_span(f"kue.{function_name}"):
                        try:
                            mundi_args = MundiModel(
                                user_uuid=user_id,
                                conversation_id=conversation.id,
                                map_id=map_id,
                                project_id=current_project_id,
                                session=session,
                            )
                            tool_result = await _within_tool_limit(function_name, fn(parsed_args, mundi_args), turn.look_up_left())

                        except Exception as e:
                            logger.exception("Tool execution failed for %s", tool_call.function.name)
                            tool_result = {
                                "status": "error",
                                "error": f"{function_name} failed: {e}",
                            }

                    await add_chat_completion_message(
                        ChatCompletionToolMessageParam(
                            role="tool",
                            tool_call_id=tool_call.id,
                            content=json.dumps(tool_result),
                        ),
                    )
                    continue

                span.add_event(
                    "kue.tool_call_started",
                    {"tool_name": function_name},
                )
                with tracer.start_as_current_span(f"kue.{function_name}") as span:
                    if function_name in LEGACY_HANDLERS:
                        # Tools with no branch above run through the shared
                        # handlers in src/services/legacy_tool_shim.py, on this
                        # loop's tool connection (handlers that read the Brain
                        # open their own user- and partner-scoped connection).
                        tool_result = await _within_tool_limit(function_name, execute_legacy_tool(
                            function_name,
                            LegacyToolContext(
                                user_id=user_id,
                                partner_id=partner_id or "",
                                conversation_id=conversation.id,
                                map_id=map_id,
                                project_id=current_project_id,
                                conn=conn,
                                arguments=tool_args,
                            ),
                        ), turn.look_up_left())
                        await add_chat_completion_message(
                            ChatCompletionToolMessageParam(
                                role="tool",
                                tool_call_id=tool_call.id,
                                content=json.dumps(tool_result, default=str),
                            )
                        )

                    else:
                        # A name the model made up: tell it, instead of ending the turn.
                        tool_result = {
                            "status": "error",
                            "error": f"There is no tool named {function_name!r}.",
                        }
                        await add_chat_completion_message(
                            ChatCompletionToolMessageParam(
                                role="tool",
                                tool_call_id=tool_call.id,
                                content=json.dumps(tool_result),
                            )
                        )

            _rounds.finish()

        # Name the chat once Sage has answered in it (in the background; the list shows "New chat" until then).
        if conversation.title == PENDING_TITLE:
            name_conversation_later(conversation.id)


async def process_chat_interaction_task_safely(
    request: Request,
    map_id: str,
    session: UserContext,
    user_id: str,
    chat_args: ChatArgsProvider,
    map_state: MapStateProvider,
    conversation: Conversation,
    system_prompt_provider: SystemPromptProvider,
    connection_manager: PostgresConnectionManager,
    pydantic_tool_calls: PydanticToolRegistry,
    client_turn_id: str | None = None,
    user_message_id: str | None = None,
    add_model_context: Callable[[list[dict]], Awaitable[None]] | None = None,
    turn: chat_turns.Turn | None = None,
):
    """One turn, which always ends: with an answer, or with a line that says why there is none. The conversation is free for the
    next question only after that."""
    turn = turn or chat_turns.Turn(redis, conversation.id)
    async with turn.working():
        await _turn_to_its_end(request, map_id, session, user_id, chat_args, map_state, conversation, system_prompt_provider,
                               connection_manager, pydantic_tool_calls, client_turn_id=client_turn_id,
                               user_message_id=user_message_id, add_model_context=add_model_context, turn=turn)


async def _turn_to_its_end(
    request: Request,
    map_id: str,
    session: UserContext,
    user_id: str,
    chat_args: ChatArgsProvider,
    map_state: MapStateProvider,
    conversation: Conversation,
    system_prompt_provider: SystemPromptProvider,
    connection_manager: PostgresConnectionManager,
    pydantic_tool_calls: PydanticToolRegistry,
    *,
    client_turn_id: str | None,
    user_message_id: str | None,
    add_model_context: Callable[[list[dict]], Awaitable[None]] | None,
    turn: chat_turns.Turn,
):
    started_at = time.monotonic()
    closing_reply = UNFINISHED_TURN_REPLY

    async def clear_streaming_state() -> None:
        try:
            await kue_stream_token(conversation.id, "", done=True, turn_id=None)
        except Exception:
            logger.debug(
                "kue_stream_token done=True (safe wrapper) failed",
                exc_info=True,
            )

    try:
        async with asyncio.timeout(turn.left()):
            await process_chat_interaction_task(
                request,
                map_id,
                session,
                user_id,
                chat_args,
                map_state,
                conversation,
                system_prompt_provider,
                connection_manager,
                pydantic_tool_calls,
                client_turn_id=client_turn_id,
                user_message_id=user_message_id,
                add_model_context=add_model_context,
                turn=turn,
            )
        await health_metrics.count("sage_turns_total", {"outcome": "completed"})
        await health_metrics.observe("sage_turn_duration_seconds", time.monotonic() - started_at)
        capture_for_session(
            "backend_sage_message_completed",
            session,
            {
                "map_id": map_id,
                "conversation_id": conversation.id,
                "client_turn_id": client_turn_id,
                "message_id": user_message_id,
                "duration_ms": elapsed_ms(started_at),
            },
        )
    except asyncio.CancelledError:
        logger.warning(
            "Sage chat processing was cancelled for conversation %s",
            conversation.id,
        )
        await health_metrics.count("sage_turns_total", {"outcome": "cancelled"})
        capture_for_session(
            "backend_sage_message_failed",
            session,
            {
                "map_id": map_id,
                "conversation_id": conversation.id,
                "client_turn_id": client_turn_id,
                "message_id": user_message_id,
                "duration_ms": elapsed_ms(started_at),
                "error_type": "CancelledError",
            },
        )
        await clear_streaming_state()
        raise
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else "Sage could not process this request."
        logger.warning(
            "Sage chat processing failed for conversation %s: %s",
            conversation.id,
            detail,
        )
        await health_metrics.count("sage_turns_total", {"outcome": "failed"})
        await health_metrics.observe("sage_turn_duration_seconds", time.monotonic() - started_at)
        capture_for_session(
            "backend_sage_message_failed",
            session,
            {
                "map_id": map_id,
                "conversation_id": conversation.id,
                "client_turn_id": client_turn_id,
                "message_id": user_message_id,
                "duration_ms": elapsed_ms(started_at),
                "error_type": type(exc).__name__,
                "status_code": exc.status_code,
            },
        )
        await clear_streaming_state()
    except Exception as exc:
        too_long = isinstance(exc, TimeoutError) and turn.left() <= 0
        if too_long:
            closing_reply = TOO_LONG_TURN_REPLY
            logger.warning("Sage stopped after %.0f s in conversation %s", chat_turns.ANSWER_WITHIN_S, conversation.id)
        else:
            logger.exception("Sage chat processing crashed for conversation %s", conversation.id)
        await health_metrics.count("sage_turns_total", {"outcome": "too_long" if too_long else "failed"})
        await health_metrics.observe("sage_turn_duration_seconds", time.monotonic() - started_at)
        capture_for_session(
            "backend_sage_message_failed",
            session,
            {
                "map_id": map_id,
                "conversation_id": conversation.id,
                "client_turn_id": client_turn_id,
                "message_id": user_message_id,
                "duration_ms": elapsed_ms(started_at),
                "error_type": type(exc).__name__,
            },
        )
        await clear_streaming_state()
    finally:
        try:
            if await close_unfinished_turn(conversation.id, map_id, user_id, closing_reply):
                await health_metrics.count("sage_turns_closed_unfinished_total", {"source": "turn_end"})
        except Exception:  # noqa: BLE001 - the conversation stays as it is; logged for follow-up
            logger.warning("Closing the unfinished turn of conversation %s failed", conversation.id, exc_info=True)
            await kue_notify_error(conversation.id, closing_reply)  # the chat cannot hold it: said beside it


class MessageSendRequest(BaseModel):
    message: ChatCompletionUserMessageParam
    selected_feature: SelectedFeature | None
    viewport_bounds: list[float] | None = None  # [lon_min, lat_min, lon_max, lat_max]
    client_turn_id: str | None = Field(default=None, max_length=80)


class MessageSendResponse(BaseModel):
    conversation_id: int
    sent_message: SanitizedMessage
    message_id: str
    status: str


async def _save_model_context(description: str, said_before: list[dict], body: MessageSendRequest, *, map_id: str, user_id: str, partner_id: str | None,
                              project_id: str, conversation_id: int, asked_at: datetime, map_state: MapStateProvider) -> None:
    """What the model is told beside the question: the map and what the person looks at, and what Brain knows of it. Saved as if it
    had come just before the question (`asked_at`): the model reads the conversation in the order of time."""
    # viewport_bounds lets the provider anchor every spatial tool call to where the person looks (selected_feature → viewport → country).
    system_messages = await map_state.get_system_messages(said_before, description, body.selected_feature, body.viewport_bounds)

    # Inject a compact, query-aware Brain packet: semantic memory, spatial
    # memory without large payloads.
    try:
        from src.dependencies.brain_dep import get_brain_service
        from src.database.pool import get_async_db_connection
        from src.services.brain_context import (
            build_brain_context_packet,
        )

        brain_svc = get_brain_service()
        async with get_async_db_connection(user_id=user_id, partner_id=partner_id) as brain_conn:
            map_layer_ids_row = await brain_conn.fetchrow(
                "SELECT layers FROM user_mundiai_maps WHERE id = $1 AND soft_deleted_at IS NULL",
                map_id,
            )
            visible_layer_ids = (
                list(map_layer_ids_row["layers"] or [])
                if map_layer_ids_row
                else []
            )
            # Awaited before the model is called, so a slow Brain would delay every reply: bounded (audit R2-12).
            brain_text = await within(
                build_brain_context_packet(
                    brain_conn,
                    brain_svc,
                    query_text=extract_user_message_text(body.message),
                    said_before=said_before,
                    viewport_bounds=body.viewport_bounds,
                    visible_layer_ids=visible_layer_ids,
                ),
                timeout=BRAIN_PACKET_TIMEOUT_SECONDS,
            )
            if brain_text:
                system_messages.append({"role": "system", "content": brain_text})
    except asyncio.TimeoutError:
        logger.warning("Brain memory skipped for map %s: took longer than %.0f s", map_id, BRAIN_PACKET_TIMEOUT_SECONDS)
    except Exception:
        logger.warning("Brain memory skipped for map %s", map_id, exc_info=True)

    async with async_conn("send_map_message.other_chats", user_id=user_id) as conn:
        other_chats = await chat_memory.note_for_sage(conn, extract_user_message_text(body.message), person=user_id, project_id=project_id,
                                                      chat_id=conversation_id)
    if other_chats:
        system_messages.append({"role": "system", "content": other_chats})

    async with async_conn("send_map_message.model_context", user_id=user_id) as conn:
        await conn.executemany(
            """
            INSERT INTO chat_completion_messages
            (map_id, sender_id, message_json, conversation_id, created_at)
            VALUES ($1, $2, $3, $4, $5)
            """,
            [(map_id, user_id, json.dumps(ChatCompletionSystemMessageParam(role="system", content=message["content"])), conversation_id,
              asked_at - timedelta(milliseconds=len(system_messages) - n)) for n, message in enumerate(system_messages)],
        )


@router.post(
    "/conversations/{conversation_id}/maps/{map_id}/send",
    response_model=MessageSendResponse,
    operation_id="send_map_message",
    dependencies=[Depends(question_left)],  # before a conversation is made or locked for it
)
@expensive_limit
async def send_map_message(
    request: Request,
    map_id: str,
    body: MessageSendRequest,
    background_tasks: BackgroundTasks,
    await_end: bool = False,
    conversation: Conversation = Depends(get_or_create_conversation),
    session: UserContext = Depends(verify_session_required),
    postgis_provider: Callable = Depends(get_postgis_provider),
    layer_describer: LayerDescriber = Depends(get_layer_describer),
    chat_args: ChatArgsProvider = Depends(get_chat_args_provider),
    map_state: MapStateProvider = Depends(get_map_state_provider),
    system_prompt_provider: SystemPromptProvider = Depends(get_system_prompt_provider),
    connection_manager: PostgresConnectionManager = Depends(
        get_postgres_connection_manager
    ),
    pydantic_tool_calls: PydanticToolRegistry = Depends(get_pydantic_tool_calls),
):
    # get_conversation authenticates
    started_at = time.monotonic()
    logger.info("send_map_message called: conversation=%s map=%s", conversation.id, map_id)
    user_id = session.get_user_id()
    partner_id = session.get_org_id()
    capture_for_session(
        "backend_sage_message_received",
        session,
        {
            "map_id": map_id,
            "conversation_id": conversation.id,
            "client_turn_id": body.client_turn_id,
            "await_end": await_end,
            "has_selected_feature": body.selected_feature is not None,
            "has_viewport_bounds": body.viewport_bounds is not None,
        },
    )

    # One question at a time in one conversation
    try:
        turn = await chat_turns.Turn(redis, conversation.id).take_soon()
    except chat_turns.Busy:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=STILL_ANSWERING) from None
    try:
        try:
            redis.delete(_stop_key(conversation.id))  # a Stop pressed after the last answer does not stop this one
        except Exception:
            logger.warning("Redis unavailable: an older Stop may still stand in conversation %s", conversation.id)

        # Before any database work (the Brain memory packet below included): this request reads and writes only
        # the project's industry. The background turn runs in this request's context and keeps the same scope.
        await _scope_request_to_map_industry(map_id)
        # And to the project's organization, whichever one the user has active (Brain's partner-only notes).
        session = await _act_for_project(map_id, session)
        partner_id = session.get_org_id()

        async with allowances.question_claimed(user_id) as conn:
            # Add user's message to DB
            user_msg_db = await conn.fetchrow(
                """
                INSERT INTO chat_completion_messages
                (map_id, sender_id, message_json, conversation_id)
                VALUES ($1, $2, $3, $4)
                RETURNING id, conversation_id, map_id, sender_id, message_json, created_at
                """,
                map_id,
                user_id,
                json.dumps(body.message),
                conversation.id,
            )

        user_msg_dict = dict(user_msg_db)
        user_msg_dict["message_json"] = json.loads(user_msg_dict["message_json"])

        user_msg = MundiChatCompletionMessage(**user_msg_dict)
        sanitized_user_msg = convert_mundi_message_to_sanitized(user_msg)
        user_message_id = str(user_msg_db["id"])

        async def add_model_context(said_before: list[dict]) -> None:
            # Describing a map with many layers took 2 to 6 s before any answer began, also of those the code gives by itself
            # (2026-12-24). That the person may work on this map is known: get_or_create_conversation asked.
            description = await get_map_description(
                request,
                map_id,
                session,
                postgis_provider=postgis_provider,
                layer_describer=layer_describer,
                connection_manager=connection_manager,
            )
            await _save_model_context(bytes(description.body).decode("utf-8"), said_before, body, map_id=map_id, user_id=user_id, partner_id=partner_id,
                                      project_id=str(conversation.project_id), conversation_id=conversation.id, asked_at=user_msg.created_at, map_state=map_state)

        # Start processing either synchronously (await_end=True) or in background
        if await_end:
            async with turn.working():
                await process_chat_interaction_task(
                    request,
                    map_id,
                    session,
                    user_id,
                    chat_args,
                    map_state,
                    conversation,
                    system_prompt_provider,
                    connection_manager,
                    pydantic_tool_calls,
                    client_turn_id=body.client_turn_id,
                    user_message_id=user_message_id,
                    add_model_context=add_model_context,
                    turn=turn,
                )
        else:
            background_tasks.add_task(
                process_chat_interaction_task_safely,
                request,
                map_id,
                session,
                user_id,
                chat_args,
                map_state,
                conversation,
                system_prompt_provider,
                connection_manager,
                pydantic_tool_calls,
                client_turn_id=body.client_turn_id,
                user_message_id=user_message_id,
                add_model_context=add_model_context,
                turn=turn,
            )

        capture_for_session(
            "backend_sage_message_queued",
            session,
            {
                "map_id": map_id,
                "conversation_id": conversation.id,
                "client_turn_id": body.client_turn_id,
                "message_id": user_message_id,
                "await_end": await_end,
                "duration_ms": elapsed_ms(started_at),
            },
        )
        return MessageSendResponse(
            conversation_id=conversation.id,
            sent_message=sanitized_user_msg,
            message_id=str(user_msg_db["id"]),
            status="processing_started",
        )
    except allowances.Used as used:  # several questions sent at the same moment
        turn.end()
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(used)) from used
    except BaseException:  # nothing works on it: the next question need not wait
        turn.end()
        raise


class StopRequest(BaseModel):
    conversation_id: Optional[int] = None  # absent (an older page): the person's latest conversation on this map


@router.post(
    "/{map_id}/messages/cancel",
    operation_id="cancel_map_message",
    response_class=JSONResponse,
)
async def cancel_map_message(
    request: Request,
    map_id: str,
    body: Optional[StopRequest] = None,
    session: UserContext = Depends(verify_session_required),
):
    """Stop Sage in one of the person's own conversations on this map; nobody else's answer is touched."""
    asked = body.conversation_id if body else None
    async with async_conn("cancel_map_message", user_id=session.get_user_id()) as conn:
        # Authenticate and check map
        map_result = await conn.fetchrow(
            f"SELECT m.project_id, {MAP_WORK_COLUMNS} FROM user_mundiai_maps m "
            "JOIN user_mundiai_projects p ON p.id = m.project_id WHERE m.id = $1 AND m.soft_deleted_at IS NULL",
            map_id,
        )

        if not map_result:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Map not found"
            )

        if not can_work_on_map(map_result, session.get_user_id()):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # A turn that changes the map goes on in a newer version of it, so a named conversation is looked up by project.
        conversation_id = await conn.fetchval(
            """
            SELECT v.id FROM conversations v
            WHERE v.project_id = $1 AND v.owner_uuid = $2::uuid AND v.soft_deleted_at IS NULL
              AND CASE WHEN $3::int IS NOT NULL THEN v.id = $3::int
                  ELSE EXISTS (SELECT 1 FROM chat_completion_messages c WHERE c.conversation_id = v.id AND c.map_id = $4) END
            ORDER BY (SELECT max(c.id) FROM chat_completion_messages c WHERE c.conversation_id = v.id) DESC NULLS LAST
            LIMIT 1
            """,
            map_result["project_id"], session.get_user_id(), asked, map_id,
        )
        if asked is not None and conversation_id is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="You have no such chat on this map")

    if conversation_id is not None:
        try:
            redis.set(_stop_key(conversation_id), "true", ex=300)  # 5 minute expiry
        except Exception:
            logger.debug("Redis unavailable for message cancellation")

    # A running turn sees the flag and stops itself. One that is no longer running (it died with the server, or
    # ended without an answer) is closed here, or the screen would say "Sage working…" for ever.
    closed = False
    if conversation_id is not None and not chat_turns.running(redis, conversation_id):
        try:
            closed = await close_unfinished_turn(conversation_id, map_id, session.get_user_id(), STOPPED_TURN_REPLY,
                                                 older_than_seconds=STALE_TURN_SECONDS)
        except Exception:  # noqa: BLE001 - the flag above still stops a running turn
            logger.warning("Closing a stale turn on map %s failed", map_id, exc_info=True)
        if closed:
            await health_metrics.count("sage_turns_closed_unfinished_total", {"source": "stop"})
            try:
                redis.delete(_stop_key(conversation_id))
                await kue_stream_token(conversation_id, "", done=True, turn_id=None)
            except Exception:
                logger.debug("Clearing the stopped turn's stream failed", exc_info=True)
    return JSONResponse(content={"status": "cancelled", "closed": closed})

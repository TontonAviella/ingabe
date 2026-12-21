# Copyright (C) 2025 Ingabe Ltd.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.

"""Layer business logic extracted from route handlers.

Provides shared functions that multiple route modules need, without
introducing cross-route import dependencies.
"""

import json
from typing import Optional, Sequence

from fastapi import HTTPException, status

from src.services.project_people import MAP_WORK_COLUMNS, can_work_on_map
from src.dependencies.layer_describer import LayerDescriber
from src.structures import get_async_db_connection


async def describe_layer_internal(
    layer_id: str,
    layer_describer: LayerDescriber,
    session_user_id: str,
) -> str:
    """Generate a Markdown description of a layer, including its active style.

    Raises 404 if the layer does not exist, 403 if the caller does not own
    the map that contains it.
    """
    async with get_async_db_connection() as conn:
        layer = await conn.fetchrow(
            """
            SELECT layer_id, name, type, metadata, bounds, geometry_type,
                   created_on, last_edited, feature_count, s3_key, remote_url,
                   postgis_query, postgis_connection_id
            FROM map_layers
            WHERE layer_id = $1
            """,
            layer_id,
        )

        if not layer:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Layer not found"
            )

        # Check if the layer is associated with any maps via the layers array
        # Order by created_on DESC to get the most recently created map first
        map_result = await conn.fetchrow(
            f"""
            SELECT m.id, m.title, m.description, {MAP_WORK_COLUMNS}
            FROM user_mundiai_maps m
            JOIN user_mundiai_projects p ON p.id = m.project_id
            WHERE $1 = ANY(m.layers) AND m.soft_deleted_at IS NULL
            ORDER BY m.created_on DESC
            """,
            layer_id,
        )
        if map_result:
            if not can_work_on_map(map_result, session_user_id):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Only the map's owner and the project's editors can read the layer description",
                )

        # Use the injected LayerDescriber to generate the response
        markdown_response = await layer_describer.describe_layer(layer_id, dict(layer))

        # Fetch active style JSON if layer is associated with a map
        if map_result:
            style_result = await conn.fetchrow(
                """
                SELECT ls.style_json, ls.style_id
                FROM map_layer_styles mls
                JOIN layer_styles ls ON mls.style_id = ls.style_id
                WHERE mls.map_id = $1 AND mls.layer_id = $2
                """,
                map_result["id"],
                layer_id,
            )
            if style_result:
                # Add style information if available (for vector layers)
                style_section = f"\n## Style ID ({style_result['style_id']})\n"
                style_section += "```json\n"
                # Parse style_json if it's a string (asyncpg returns JSON as strings)
                style_json = style_result["style_json"]
                if isinstance(style_json, str):
                    style_section += style_json
                else:
                    style_section += json.dumps(style_json)
                style_section += "\n```"
                markdown_response += style_section

        return markdown_response


def put_on(layers: Sequence[Optional[str]], layer_id: str, before: Optional[Sequence[Optional[str]]]) -> list[str]:
    """A map's layers with this one on it. Where the version of the map before had it, it goes back to its place, so
    taking a layer off and putting it back leaves what is drawn over what as it was; a new one goes last, on top."""
    rest = [one for one in layers if one and one != layer_id]
    had = list(before or [])
    if layer_id not in had:
        return [*rest, layer_id]
    under = [one for one in had[: had.index(layer_id)] if one in rest]
    at = rest.index(under[-1]) + 1 if under else 0
    return [*rest[:at], layer_id, *rest[at:]]

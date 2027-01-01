"""Which layers Sage may read for the person who asks: the one rule for every tool of hers that opens a map's file.

Whoever may work on a map (its project's owner, or one of its editors) may have Sage read what lies on it, whoever uploaded the file
(Roger, 2026-12-28); until then ten tools each asked for the uploader's own account, and refused on every map somebody had shared. A
person's own layer is read wherever it lies. Putting another person's layer on a map takes the right to change that layer
(postgres_routes.add_layer_to_map), so a stranger cannot bring one onto a map of theirs to read it. An editor can, and what they put on
their own map stays theirs to see and to have read after they are taken off the first one: the same rule as for looking at the map.
"""

from __future__ import annotations

import functools
import json
import re
from typing import Any, Awaitable, Callable, Mapping, Optional

from src.services import field_flights
from src.structures import async_read_conn
from src.tools.pyd import IngabeToolCallMetaArgs

_NOT_FOR_YOU = "is not on this map, or not yours to read."

# The rule is asked for here in words of its own; the database's own rule for the person (map_layers_read) stands behind it.
_READABLE_SQL = """
SELECT l.layer_id, l.name, l.type, l.s3_key, l.bounds, l.metadata, l.size_bytes, l.created_on, l.owner_uuid = $2::uuid AS uploaded_it
  FROM map_layers l
 WHERE l.layer_id = ANY($1::text[])
   AND (l.owner_uuid = $2::uuid OR EXISTS (
        SELECT 1 FROM user_mundiai_maps m JOIN user_mundiai_projects p ON p.id = m.project_id
         WHERE m.id = $3 AND l.layer_id = ANY(m.layers)
           AND m.soft_deleted_at IS NULL AND p.soft_deleted_at IS NULL
           AND (p.owner_uuid = $2::uuid OR $2::uuid = ANY(p.editor_uuids))))
"""


async def read(meta: IngabeToolCallMetaArgs, *layer_ids: str) -> dict[str, Mapping[str, Any]]:
    """The rows of these layers that Sage may read in this chat, by layer_id; one she may not read is left out."""
    if not meta.user_uuid:
        raise PermissionError("Sage reads a layer for a person, and this call names none")  # an empty id would see every layer there is
    async with async_read_conn("sage_layers", user_id=meta.user_uuid) as conn:
        return {row["layer_id"]: row for row in await conn.fetch(_READABLE_SQL, list(layer_ids), meta.user_uuid, meta.map_id)}


def refused(layer_id: str) -> str:
    """What a tool answers for a layer it may not read. It is the same whether the layer exists or not, so nobody can find out."""
    return f"Layer {layer_id} {_NOT_FOR_YOU}"


def tells_the_day(tool: Callable[[Any, IngabeToolCallMetaArgs], Awaitable[dict[str, Any]]]
                  ) -> Callable[[Any, IngabeToolCallMetaArgs], Awaitable[dict[str, Any]]]:
    """A tool that measures a drone map says which day its figures are of: of 60 real answers 7 gave none (2027-01-01), all
    about a drone map. The day stands first, so it is read before the figures."""
    @functools.wraps(tool)
    async def told(args: Any, meta: IngabeToolCallMetaArgs) -> dict[str, Any]:
        result = await tool(args, meta)
        if result.get("error") or result.get("day"):
            return result
        row = (await read(meta, args.layer_id)).get(args.layer_id)
        if row is None:
            return result
        metadata = json.loads(row["metadata"]) if isinstance(row["metadata"], str) else dict(row["metadata"] or {})
        day = field_flights.map_day(metadata, row["created_on"])
        return {"day": day, **result} if day else result

    return told


_WHERE_IT_LIES = re.compile(r"\S*(?:://|/vsi|uploads/|\.tiff?\b)\S*", re.IGNORECASE)


def why(error: BaseException) -> str:
    """An error in words for Sage, without the file's place: it can hold a signed link, or the uploader's account number."""
    return _WHERE_IT_LIES.sub("the file", f"{type(error).__name__}: {error}")[:200]


def is_refused(error: Optional[str]) -> bool:
    return (error or "").endswith(_NOT_FOR_YOU)

"""Changing what is stored about a layer (map_layers.metadata), one fact at a time.

A drone map's preparation, the night's packing, the naming of its bands and a card that saves its choice all write facts about the
same layer, often at the same moment. Twelve places read all the facts, changed one and wrote all of them back, so the last one
wiped what the others had just stored. Here the database changes only the facts it is given, in one step."""

from __future__ import annotations

import json
from typing import Any, NamedTuple, Optional, Sequence


class Changed(NamedTuple):
    facts: dict[str, Any]
    bounds: Optional[list[float]]
    last_edited: Any


async def change(conn: Any, layer_id: str, put: dict[str, Any], drop: Sequence[str] = (), *,
                 new_version: bool = True) -> Optional[Changed]:
    """Stores the facts in `put`, forgets those in `drop` and leaves every other fact as it is. Returns all facts after it, None
    when the layer is gone. `new_version`: pieces drawn before it are not shown again (the layer's version is its last_edited)."""
    row = await conn.fetchrow(
        """
        UPDATE map_layers
        SET metadata = (CASE WHEN jsonb_typeof(metadata) = 'object' THEN metadata ELSE '{}'::jsonb END || $2::jsonb) - $3::text[],
            last_edited = CASE WHEN $4 THEN CURRENT_TIMESTAMP ELSE last_edited END
        WHERE layer_id = $1 RETURNING metadata, bounds, last_edited
        """,
        layer_id, json.dumps(put), list(drop), new_version,
    )
    if row is None:
        return None
    facts = json.loads(row["metadata"]) if isinstance(row["metadata"], str) else dict(row["metadata"])
    return Changed(facts, row["bounds"], row["last_edited"])

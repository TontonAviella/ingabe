"""The fields a person uploaded as outlines on their own map, each with how green it is: measured when asked, by the same rule and
words as a field on the cards (satellite_view.of_fields).

Until 2027-01-01 a job was to measure them every night. It looked for a mark on the file that nothing in the app could set, so it
measured nothing for as long as it ran, and Sage told people to set that mark.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Any, Optional, Sequence

import asyncpg
from shapely.geometry import shape

from src.fs_lru import layer_cache
from src.geoprocessing.vector_io import read_vector_feature_records
from src.database.pool import BorrowingConnection
from src.services import ground_area, satellite_view
from src.services.shown_maps import SHOWN_MAPS_SQL

logger = logging.getLogger(__name__)

MOST_LAYERS = 5
MOST_FIELDS = 200
NAMES = ("name", "title", "field", "field_name", "parcel", "parcel_name", "plot", "plot_name", "parcel_id", "upi", "id")
NONE_HERE = "There are no uploaded field outlines on this map. Registered parcels and drawn fields are measured by the cards."

_LAYERS_SQL = f"""
SELECT l.layer_id, l.name FROM map_layers l
 WHERE l.type = 'vector' AND COALESCE(l.s3_key, '') <> '' AND ($2::text IS NULL OR l.layer_id = $2)
   AND l.layer_id IN (SELECT unnest(s.layers) FROM ({SHOWN_MAPS_SQL}) s WHERE s.project_id = $1)
 ORDER BY l.created_on DESC LIMIT {MOST_LAYERS}
"""


def _named(properties: dict[str, Any], number: int) -> str:
    by_key = {str(key).lower(): value for key, value in properties.items()}
    return next((str(by_key[key]).strip() for key in NAMES if str(by_key.get(key) or "").strip()), f"Field {number}")


def _outlines(path: str) -> list[tuple[str, dict[str, Any]]]:
    """(name, outline) of each field in the file; points and lines are no fields."""
    return [(_named(record.properties, number), record.geometry) for number, record in enumerate(read_vector_feature_records(path), 1)
            if record.geometry and record.geometry.get("type") in ("Polygon", "MultiPolygon")]


def _measured(fields: Sequence[tuple[str, dict[str, Any]]], today: date) -> tuple[list[dict[str, Any]], Optional[str]]:
    """Each field with its size and greenness, and why there is none when that holds for all."""
    shapes = [shape(outline) for _, outline in fields]
    bbox = (min(s.bounds[0] for s in shapes), min(s.bounds[1] for s in shapes), max(s.bounds[2] for s in shapes), max(s.bounds[3] for s in shapes))
    wide = satellite_view.too_wide(bbox)
    said: dict[str, satellite_view.FieldWords] = {}
    if wide is None:
        satellite_view.view(bbox, today)
        said = satellite_view.of_fields(bbox, {str(n): outline for n, (_, outline) in enumerate(fields)})
    rows = []
    for n, (name, _) in enumerate(fields):
        words = said.get(str(n))
        rows.append({"parcel_name": name, "area_ha": round(ground_area.area_ha(shapes[n]), 2),
                     "ndvi": float(words.figure) if words and words.figure else None,
                     "seen_on": words.day.isoformat() if words and words.day else None,
                     "says": (words.ndvi or words.note) if words else None})
    why = ("These fields lie too far apart to be read at once. Ask about one file, or one field." if wide
           else None if said else "The satellite pictures could not be read just now.")
    return rows, why


async def figures(conn: asyncpg.Connection | BorrowingConnection, project_id: str, *, name: Optional[str] = None, layer_id: Optional[str] = None) -> dict[str, Any]:
    """What Sage is told of the uploaded fields on this map: all, or those whose own name or file's name holds `name`."""
    layers = await conn.fetch(_LAYERS_SQL, project_id, layer_id)
    found: list[dict[str, Any]] = []
    notes: list[str] = []
    asked = (name or "").strip().lower()
    for layer in layers:
        async with layer_cache().layer_filename(layer["layer_id"]) as path:
            fields = await asyncio.to_thread(_outlines, path)
        if asked and asked not in (layer["name"] or "").lower():
            fields = [one for one in fields if asked in one[0].lower()]
        if not fields:
            continue
        if len(fields) > MOST_FIELDS:
            notes.append(f"{layer['name']} has {len(fields)} fields; the first {MOST_FIELDS} were measured.")
        rows, why = await asyncio.to_thread(_measured, fields[:MOST_FIELDS], date.today())
        found += [{**row, "layer_id": layer["layer_id"], "file": layer["name"]} for row in rows]
        notes += [why] if why else []
    if not found:
        return {"status": "success", "parcel_ndvi_stats": [],
                "message": NONE_HERE if not asked else f"No uploaded field on this map is called {name}."}
    return {"status": "success", "count": len(found), "parcel_ndvi_stats": found, "note": " ".join(notes) or None,
            "source": "Sentinel-2, newest clear day over each field"}

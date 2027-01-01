import asyncio
import logging
import math
import time
from typing import Any, Dict

import requests
from pydantic import BaseModel, Field

from src.services import disk_memo
from src.tools.pyd import IngabeToolCallMetaArgs

logger = logging.getLogger(__name__)

_NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
_NOMINATIM_HEADERS = {"User-Agent": "mundi.ai/1.0 (contact@ingabe.rw)"}
# OpenStreetMap's Nominatim asks every user to keep its answers rather than ask again. Places barely move, so an
# answer is kept on disk for 30 days, then asked again in case the map was corrected.
_KEEP_S = 30 * 24 * 3600


_OTHER_PLACE_KM = 5.0


def _same_name(one: Dict[str, Any], other: Dict[str, Any]) -> bool:
    first, second = (str(place.get("display_name", "")).split(",")[0].strip().lower() for place in (one, other))
    return first == second


def _km_apart(one: Dict[str, Any], other: Dict[str, Any]) -> float:
    (lat_a, lon_a), (lat_b, lon_b) = ((float(place["lat"]), float(place["lon"])) for place in (one, other))
    return 111.32 * math.hypot(lat_a - lat_b, (lon_a - lon_b) * math.cos(math.radians(lat_a)))


class SearchLocationArgs(BaseModel):
    query: str = Field(
        ...,
        description="Place name to search for, e.g. 'Musanze district, Rwanda' or 'Kigali'",
    )


async def search_location(
    args: SearchLocationArgs, meta: IngabeToolCallMetaArgs
) -> Dict[str, Any]:
    """Search for a location by name and return its bounding box and coordinates. Use this when the user mentions a place name and you need geographic coordinates for satellite imagery tools."""
    query = args.query

    def _do_geocode():
        resp = requests.get(
            _NOMINATIM_URL,
            params={
                "q": query,
                "format": "json",
                "limit": 6,
                "addressdetails": 1,
                "polygon_geojson": 0,
            },
            headers=_NOMINATIM_HEADERS,
            timeout=10,
        )
        resp.raise_for_status()
        return resp.json()

    key = " ".join(query.lower().split())
    found, kept = await asyncio.to_thread(disk_memo.get, "nominatim_search_several", key)  # sqlite may wait for a lock
    if found and time.time() - kept["at"] < _KEEP_S:
        results = kept["results"]
    else:
        try:
            results = await asyncio.to_thread(_do_geocode)
        except Exception as e:
            logger.exception("Nominatim search failed for %r", query)
            return {"status": "error", "error": f"Geocoding failed: {e}"}
        if results:
            await asyncio.to_thread(disk_memo.put, "nominatim_search_several", key, {"at": time.time(), "results": results})

    if not results:
        return {"status": "error", "error": f"No results for '{query}'"}

    place = results[0]
    bbox_raw = place.get("boundingbox", [])

    if len(bbox_raw) == 4:
        south, north, west, east = [float(x) for x in bbox_raw]
        bbox = [west, south, east, north]
    else:
        lat = float(place["lat"])
        lon = float(place["lon"])
        bbox = [lon - 0.05, lat - 0.05, lon + 0.05, lat + 0.05]

    others = [{"name": other.get("display_name"), "latitude": float(other["lat"]), "longitude": float(other["lon"])}
              for other in results[1:] if _same_name(place, other) and _km_apart(place, other) > _OTHER_PLACE_KM]
    return {
        "status": "success",
        "name": place.get("display_name", query),
        "bbox": bbox,
        "latitude": float(place["lat"]),
        "longitude": float(place["lon"]),
        "osm_type": place.get("type"),
        **({"others_of_this_name": others, "note": "Several places have this name. Say which one you took, or ask which one is meant."}
           if others else {}),
    }

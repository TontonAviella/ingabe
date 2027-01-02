"""The satellite views of the drone photos in farm projects, made ahead each night.

A first view of a photo waits 30 to 60 seconds on files held far away (measured 2026-11-23: the search for
passes 8 s, their cloud maps 5 to 10 s, their bands 17 s, soil moisture 22 s; our own maths under 0.3 s). So
nobody should be the first: each night the pipelines' nightly_satellite_views goes through the photos and has
satellite_view.refresh keep a fresh view of each. On most nights that is one search a photo (about 4 s), because
a new pass comes every five days and FAO's soil moisture every ten.

After it comes the photo's year and its slope (land_maps.make_ahead): the first night about two minutes a photo, then the
passes since. No map gets a layer it does not have: a map goes on when its reader asks for it. One that is on a map is drawn
again when the satellite has seen the land since (draw_again), a village, cell, sector or district too (draw_places_again).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections import Counter
from datetime import date
from typing import Any, Callable, Iterable, Optional, Sequence

from src.services import admin_boundaries, industry, land_maps, photo_context, place_land, satellite_layers, satellite_view
from src.utils import get_async_s3_client, get_bucket_name

logger = logging.getLogger(__name__)

# The night's run shares the pipelines' one run slot with the 02:00 UTC jobs. Photos it does not reach in this time
# keep the view they have, or get one on the first ask, and are first in line the next night only by being stale.
BUDGET_MINUTES = 90
PLACES_BUDGET_MINUTES = 40  # for the places after them: a district's new month is minutes of reading

# A satellite passes over every farm at least every five days, clouds or not, and the archive has the pass a day later. When none
# of the farms has had one for this long it is the archive that has stopped, and nobody would notice: every map keeps its day.
QUIET_DAYS = 12

# Drone photos that are on the newest map of a farm project, neither deleted (a project keeps its older map
# versions; a photo taken off the map since is not made ahead). Read with no user set, so every owner's photos are
# seen (the tables' row rules let a connection with no app.user_id read all rows).
PHOTOS_SQL = """
    SELECT DISTINCT l.layer_id, l.bounds, l.metadata
    FROM map_layers l
    JOIN user_mundiai_maps m ON l.layer_id = ANY(m.layers)
    JOIN user_mundiai_projects p ON p.id = m.project_id
    WHERE l.type = 'raster'
      AND l.bounds IS NOT NULL
      AND m.soft_deleted_at IS NULL
      AND p.soft_deleted_at IS NULL
      AND m.id = p.maps[array_upper(p.maps, 1)]
      AND p.industry = ANY(%s)
    ORDER BY l.layer_id
"""
FARM_INDUSTRIES = sorted(industry.AGRICULTURE)


# The maps, among those, that have a satellite layer of a photo that is still on them.
DRAWN_SQL = """
    SELECT DISTINCT ON (m.id, photo.layer_id)
           m.id, m.project_id, l.owner_uuid::text, photo.layer_id, photo.name, photo.bounds, photo.metadata
    FROM map_layers l
    JOIN user_mundiai_maps m ON l.layer_id = ANY(m.layers)
    JOIN user_mundiai_projects p ON p.id = m.project_id
    JOIN map_layers photo ON photo.layer_id = l.metadata->>'source_layer_id' AND photo.layer_id = ANY(m.layers)
    WHERE l.metadata->>'analysis_kind' = ANY(%s)
      AND photo.bounds IS NOT NULL
      AND m.soft_deleted_at IS NULL
      AND p.soft_deleted_at IS NULL
      AND m.id = p.maps[array_upper(p.maps, 1)]
    ORDER BY m.id, photo.layer_id
"""
DRAWN_KINDS = list(satellite_layers.KINDS)


# The maps that have layers of a place of the country (tools/place_view.py), which place, and of which kinds.
PLACES_SQL = """
    SELECT l.metadata->>'source_layer_id', m.id, m.project_id, min(l.owner_uuid::text), array_agg(DISTINCT l.metadata->>'analysis_kind')
    FROM map_layers l
    JOIN user_mundiai_maps m ON l.layer_id = ANY(m.layers)
    JOIN user_mundiai_projects p ON p.id = m.project_id
    WHERE l.metadata->>'analysis_kind' = ANY(%s)
      AND l.metadata ? 'place_days'
      AND m.soft_deleted_at IS NULL
      AND p.soft_deleted_at IS NULL
      AND m.id = p.maps[array_upper(p.maps, 1)]
    GROUP BY l.metadata->>'source_layer_id', m.id, m.project_id
    ORDER BY l.metadata->>'source_layer_id', m.id
"""


async def draw_places_again(rows: Iterable[Sequence[Any]], today: date, *, clock: Callable[[], float] = time.monotonic,
                            budget_s: float = PLACES_BUDGET_MINUTES * 60) -> dict[str, Any]:
    """Each place of these rows (PLACES_SQL) looked at again, and its layers drawn again when the satellite has seen it since: a
    place is read once, however many maps show it. Returns {"places", "drawn", "failed": [codes], "not_reached"}."""
    started, drawn, failed = clock(), 0, []
    maps_of: dict[str, list[Sequence[Any]]] = {}
    for code, *on_map in rows:
        maps_of.setdefault(code, []).append(on_map)
    reached = 0
    # in another order each night: one that has no time for all of them leaves others behind than the night before
    for code, maps in sorted(maps_of.items(), key=lambda one: hashlib.sha256(f"{today}:{one[0]}".encode()).digest()):
        if clock() - started > budget_s:
            break
        reached += 1
        try:
            unit = await admin_boundaries.resolve_admin_geometry(**(admin_boundaries.unit_names(code) or {}))
            if unit["status"] != "success":
                raise LookupError(f"no such place: {unit['status']}")
            place = await asyncio.to_thread(place_land.of_unit, unit)
            shown = {land_maps.BY_KIND[kind].key for *_, kinds in maps for kind in kinds}
            seen, unread = await asyncio.to_thread(place_land.newest, place, today, [key for key in place_land.MEASURES if key in shown])
            land = land_maps.of_place(seen, today)
            for map_id, project_id, owner, kinds in maps:
                layers = await land_maps.put([land_maps.BY_KIND[kind].key for kind in kinds], land, photo_layer_id=code, photo_name=place.full_name, photo_key=None,
                                             photo_url=None, user_uuid=owner, map_id=map_id, project_id=project_id, only_there=True)
                drawn += sum(1 for layer in layers if not layer.reused)
            if unread:  # the others are drawn; this one stays on its old day, and the night says so
                raise satellite_view.NoPicture(f"{' and '.join(unread)} could not be read")
        except Exception:  # noqa: BLE001 - one place must not end the night for the others
            logger.exception("satellite views ahead: the place %s could not be drawn again", code)
            failed.append(code)
    return {"places": len(maps_of), "drawn": drawn, "failed": failed, "not_reached": len(maps_of) - reached}


def quiet_since(photos: Sequence[tuple[str, list[float]]], today: date) -> Optional[date]:
    """The day of the newest satellite pass over any of these photos, clear or not, when that is too long ago to be the weather;
    None while passes come, and when none is known."""
    passes = [view.plants.newest_pass for _, box in photos
              if (view := satellite_view.ready(box)) is not None and view.plants is not None and view.plants.newest_pass is not None]
    newest = max(passes, default=None)
    return newest if newest is not None and (today - newest).days > QUIET_DAYS else None


async def draw_again(rows: Iterable[Sequence[Any]], today: date) -> dict[str, Any]:
    """Each row's (DRAWN_SQL) satellite layers, drawn again from what the night has just made fresh, when that holds
    something newer than what is on the map. Until 2026-12-23 a layer kept the day it was first asked for: a map said 29
    November beside field cards that said 22 December. Returns {"maps", "drawn": layers drawn again, "failed": [map ids]}."""
    drawn, failed, maps = 0, [], 0
    s3 = await get_async_s3_client()
    for map_id, project_id, owner, photo_id, photo_name, bounds, metadata in rows:
        maps += 1
        try:
            photo_key, photo_url = await photo_context.stored_photo(s3, get_bucket_name(), metadata)
            layers = await land_maps.put([one.key for one in land_maps.MAPS], land_maps.ready(bounds, today, photo_key),
                                         photo_layer_id=photo_id, photo_name=photo_name, photo_key=photo_key, photo_url=photo_url,
                                         user_uuid=owner, map_id=map_id, project_id=project_id, only_there=True)
            drawn += sum(1 for layer in layers if not layer.reused)
        except Exception:  # noqa: BLE001 - one map must not end the night for the others
            logger.exception("satellite views ahead: the layers of map %s could not be drawn again", map_id)
            failed.append(map_id)
    return {"maps": maps, "drawn": drawn, "failed": failed}


def photo_boxes(rows: Iterable[Sequence[Any]]) -> list[tuple[str, list[float]]]:
    """(layer id, box) for each row of PHOTOS_SQL that is a finished photo with a place on the map; a box shared by
    several layers (the same photo on two maps, or uploaded twice) comes once: views are kept by box."""
    seen: set[tuple[float, ...]] = set()
    photos: list[tuple[str, list[float]]] = []
    for layer_id, bounds, metadata in rows:
        if isinstance(metadata, str):
            metadata = json.loads(metadata)
        metadata = metadata or {}
        if not bounds or not photo_context.is_photo_ready(metadata) or not photo_context.is_georeferenced(metadata, bounds):
            continue
        box = [float(v) for v in bounds]
        key = tuple(round(v, 5) for v in box)
        if key in seen:
            continue
        seen.add(key)
        photos.append((str(layer_id), box))
    return photos


def make_ahead(photos: Sequence[tuple[str, list[float]]], today: date, *,
               refresh: Callable[[Sequence[float], date], str] = satellite_view.refresh,
               clock: Callable[[], float] = time.monotonic, budget_s: float = BUDGET_MINUTES * 60) -> dict[str, Any]:
    """Have a fresh view kept for each photo, one after another, within the time budget.

    Returns what the night did: {"photos", "fresh", "done": {outcome: count}, "failed": [layer ids], "not_reached",
    "seconds"}; "fresh" counts the photos left with a fresh view on the cache volume. One photo's failure is logged
    and the night goes on to the next."""
    started = clock()
    done: Counter[str] = Counter()
    failed: list[str] = []
    reached = 0
    for layer_id, box in photos:
        if clock() - started > budget_s:
            break
        reached += 1
        try:
            done[refresh(box, today)] += 1
        except Exception:  # noqa: BLE001 - one photo must not end the night for the others
            logger.exception("satellite views ahead: photo %s could not be refreshed", layer_id)
            failed.append(layer_id)
    fresh = sum(count for outcome, count in done.items() if outcome in satellite_view.LEFT_FRESH)
    return {"photos": len(photos), "fresh": fresh, "done": dict(done), "failed": failed,
            "not_reached": len(photos) - reached, "seconds": round(clock() - started, 1)}

"""Sage's tool for the plants of a village, a cell, a sector or a district, from the satellite.

The measuring is place_land's, the words and the map land_maps' and land_days', as for a farm: this handler finds the one place that
is meant (admin_boundaries: a name several places share is asked about, never guessed), puts its map on the map and hands back the
facts. satellite_view.reply says them, with a model or without. A place nobody asked about before can take minutes: after WAIT_S the
reader is told so, and the reading goes on for whoever asks next.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import date
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from src.routes.websocket import kue_ephemeral_action
from src.services import admin_boundaries, background_jobs, land_days, land_maps, place_land, satellite_view
from src.structures import get_async_read_connection
from src.tools.pyd import IngabeToolCallMetaArgs

logger = logging.getLogger(__name__)

TOOL_NAME = "show_plants_of_a_place"
WAIT_S = 45.0  # as long as somebody is left waiting for a place; the tool's own limit (120 s) would stop the reading with it
_LOOKS = {10: "10 m squares", 20: "20 m squares", 40: "40 m squares"}


class ShowPlantsOfAPlaceArgs(BaseModel):
    name: str = Field(..., description="The name of the place, without its level: 'Kivumu', not 'Kivumu cell'.")
    level: Literal["village", "cell", "sector", "district", "auto"] = Field(
        ..., description="What kind of place it is; 'auto' when the question does not say.")
    district: Optional[str] = Field(..., description="The district it lies in, when that is known. Pass null otherwise.")
    sector: Optional[str] = Field(..., description="The sector it lies in, when that is known. Pass null otherwise.")
    cell: Optional[str] = Field(..., description="The cell it lies in, when that is known. Pass null otherwise.")
    months_back: Optional[list[int]] = Field(
        ..., description="When the question asks about an earlier time or a change over time: how many months back, each as a number. Last "
                         "month is [1], the last three months [3], last year [12]. Up to 13. Pass null when it asks how things are now.")
    day: Optional[date] = Field(
        ..., description="When the question names an earlier date instead: that date as YYYY-MM-DD, the 15th for a month. Pass null otherwise.")


async def the_place(args: ShowPlantsOfAPlaceArgs) -> dict[str, Any]:
    """The one unit that is meant, with its outline (admin_boundaries.resolve_admin_geometry), or why there is not one."""
    async with get_async_read_connection() as conn:
        found = await admin_boundaries.resolve_admin_boundary(conn, {
            "admin_level": args.level, "name": args.name, "district": args.district, "sector": args.sector, "cell": args.cell})
        if found["status"] != "success":
            return found
        level = str(found["admin_level"])
        if level not in place_land.LEVELS or found["feature_count"] != 1:
            return {"status": "error", "error": "Name one village, cell, sector or district."}
        within = found["within"]
        assert isinstance(within, dict)
        code = admin_boundaries.unit_code(level, str(found["admin_name"]), within)
        unit = await admin_boundaries.resolve_admin_geometry(**(admin_boundaries.unit_names(code) or {}), conn=conn)
        return {**unit, "code": code}


LATE_S = 300.0
_late: dict[str, tuple[float, str]] = {}  # a reading that failed after its reader had left: until when that is told to who asks next, and how


def _why_not(name: str, why: Exception) -> str:
    return str(why) if isinstance(why, satellite_view.NoPicture) else (
        f"The satellite's picture of {name} could not be made just now. Nothing was added to the map.")


def still_reading(name: str) -> dict[str, Any]:
    return {"status": "reading", "place": name, "says": f"I am still reading the satellite's pictures of {name}. The reading goes on by "
            "itself: ask again in a minute or two and its map will be ready."}


async def _read(unit: dict[str, Any], args: ShowPlantsOfAPlaceArgs, today: date) -> tuple[place_land.Place, Any, Any, Optional[dict[str, Any]]]:
    """(the place, what was seen of it, what that says or None, the comparison asked for). Raises satellite_view.NoPicture."""
    months = args.months_back or []
    place = await land_days.apart(place_land.of_unit, unit)
    land, wanted = await land_days.apart(land_days.of_place, place, today, months, args.day)
    told = land_maps.BY_KEY["plants"].told(land)
    compared = await land_days.apart(land_days.compared, land, "plants", wanted, place.full_name, None, months) if told and wanted else None
    return place, land, told, compared


async def show_plants_of_a_place(args: ShowPlantsOfAPlaceArgs, meta: IngabeToolCallMetaArgs) -> dict[str, Any]:
    """How green the plants of one village, cell, sector or district of Rwanda are (NDVI from the Sentinel-2 satellite), now or at any
    time in the last 13 months: puts its map on the map and returns what it says. The size of the place decides the picture: one
    clear day for a village, a cell or a sector, the clear days of a month together for a district. With `months_back` or `day` the
    answer is `compared`: that time beside the newest picture, over the ground both saw, and the map shows the earlier one. All
    land is counted, forest and towns too, not one crop; lakes are left out.

    WHEN TO USE: "how green is Kivumu cell", "NDVI of Karongi district last month", "how did the plants of this sector change since
    last year", crop health or greenness of one named place.
    WHEN NOT TO USE: the farm on a drone photo (show_plants_and_soil_from_satellite); several districts beside each other or a list
    week by week (get_ndvi_stats); a person's own parcels (get_parcel_ndvi_stats).
    Say the returned sentences in plain words, keep their dates and add no numbers of your own. status "ambiguous": several places
    have that name; ask which one is meant, naming where they are. status "reading": say what `says` says, and do not call this again
    in the same answer."""
    unit = await the_place(args)
    if unit["status"] != "success":
        return unit
    level, code = unit["admin_level"], unit["code"]
    name = f"{unit['admin_name']} {level}"
    today = date.today()
    reading, begun = f"place-view:{code}:{today}:{args.months_back}:{args.day}", time.monotonic()
    until, failed = _late.pop(reading, (0.0, ""))
    if begun < until:  # told once; the next question reads it again
        return {"status": "error", "place": name, "error": failed}

    async def read() -> Any:
        try:
            return await _read(unit, args, today)
        except Exception as why:
            if time.monotonic() - begun > WAIT_S:
                logger.warning("the plants of %s could not be read, %.0f s after they were asked for", code, time.monotonic() - begun, exc_info=True)
                for old in [key for key, (over, _) in _late.items() if over < time.monotonic()]:
                    _late.pop(old, None)
                _late[reading] = (time.monotonic() + LATE_S, _why_not(name, why))
            raise

    try:
        place, land, told, compared = await background_jobs.shared(reading, read, wait_s=WAIT_S)
    except background_jobs.StillRunning:
        logger.info("the plants of %s are not read after %.0f s; the reading goes on", code, WAIT_S)
        return still_reading(name)
    except Exception as why:  # noqa: BLE001 - told to the reader in plain words; the cause is in the log
        _late.pop(reading, None)  # this one hears it
        if not isinstance(why, satellite_view.NoPicture):
            logger.exception("the plants of %s could not be read", code)
        return {"status": "error", "place": name, "error": _why_not(name, why)}
    if told is None:
        return {"status": "error", "place": name,
                "error": f"The satellite has not seen enough of {name} without clouds in the last {place_land.MONTHS} months."}
    place_land.start_reading_rest(place, today)  # the days its date button offers

    then = compared["shown"] if compared else None
    layers = await land_maps.put(["plants"], land, photo_layer_id=code, photo_name=place.full_name, photo_key=None, photo_url=None,
                                 user_uuid=meta.user_uuid, map_id=meta.map_id, project_id=meta.project_id)
    for layer in layers:
        async with kue_ephemeral_action(meta.conversation_id, f"Showing {name}", layer_id=layer.layer_id, update_style_json=not layer.reused,
                                        bounds=list(land.bbox),
                                        show_land_map={"photo": code, "kind": layer.kind, **({"day": then["day"]} if then else {})}):
            await asyncio.sleep(0.2)
    return {
        "status": "success", "place": name, "within": unit["within"], "showing": "Plants" if layers else None, "one_tap_away": [],
        **({"compared": [{"key": "plants", **compared}], "map_shows": (then or compared["now"])["when"], "missing": []}
           if compared else {"map": {"says": told.says, "facts": list(told.facts)}, "missing": []}),
        "layers": [{"layer_id": layer.layer_id, "name": layer.name, "kind": layer.kind, "already_on_map": layer.reused} for layer in layers],
        "not_drawn": [] if layers else ["the plants map"],
        "sources": [f"Plants: Sentinel-2, {_LOOKS[place.side]}."],
    }

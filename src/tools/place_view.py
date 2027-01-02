"""Sage's tool for the land of a registered parcel, a village, a cell, a sector or a district, from the satellites: its plants, how much
greener they became, the water in their leaves, its soil moisture or its slope, the one the question asks for.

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
from src.services import admin_boundaries, background_jobs, land_days, land_maps, place_land, registered_parcels, satellite_view
from src.structures import get_async_read_connection
from src.tools import registered_parcel
from src.tools.pyd import IngabeToolCallMetaArgs

logger = logging.getLogger(__name__)

TOOL_NAME = "show_plants_of_a_place"
WAIT_S = 45.0  # as long as somebody is left waiting for a place; the tool's own limit (120 s) would stop the reading with it
Shown = Literal["plants", "growth", "leaf_water", "soil_moisture", "slope"]  # place_land.MEASURES


_FROM = {place_land.SOIL: "FAO WaPOR", place_land.SLOPE: "Copernicus GLO-30 heights"}


def _source(show: str, place: place_land.Place) -> str:
    return f"{land_maps.BY_KEY[show].name}: {_FROM.get(show, 'Sentinel-2')}, {place.square_of(show)} m squares."


class ShowPlantsOfAPlaceArgs(BaseModel):
    name: str = Field(..., description="The name of the place, without its level: 'Kivumu', not 'Kivumu cell'. Of a registered parcel its "
                                       "whole number (UPI): '3/01/11/04/1554'.")
    level: Literal["parcel", "village", "cell", "sector", "district", "auto"] = Field(
        ..., description="What kind of place it is; 'parcel' for a number of the land register; 'auto' when the question does not say.")
    district: Optional[str] = Field(..., description="The district it lies in, when that is known. Pass null otherwise.")
    sector: Optional[str] = Field(..., description="The sector it lies in, when that is known. Pass null otherwise.")
    cell: Optional[str] = Field(..., description="The cell it lies in, when that is known. Pass null otherwise.")
    show: Shown = Field(..., description="The map the question asks for: plants (greenness, NDVI, crop health), growth (how much "
                                         "greener it became in the last weeks), leaf_water (the water in the leaves, NDMI), soil_moisture (how wet or dry "
                                         "the soil is), slope (how steep the land is).")
    months_back: Optional[list[int]] = Field(
        ..., description="When the question asks about an earlier time or a change over time: how many months back, each as a number. Last "
                         "month is [1], the last three months [3], last year [12]. Up to 13. Pass null when it asks how things are now.")
    day: Optional[date] = Field(
        ..., description="When the question names an earlier date instead: that date as YYYY-MM-DD, the 15th for a month. Pass null otherwise.")


async def the_place(args: ShowPlantsOfAPlaceArgs) -> dict[str, Any]:
    """The one unit that is meant, with its outline (admin_boundaries.resolve_admin_geometry), or why there is not one."""
    numbers = registered_parcels.numbers_in(args.name)
    if args.level == "parcel" or numbers:
        if len(numbers) != 1:
            return {"status": "error", "error": registered_parcels.NO_NUMBER}
        return {**await admin_boundaries.resolve_admin_geometry(parcel=numbers[0]), "code": admin_boundaries.unit_code("parcel", numbers[0], {})}
    async with get_async_read_connection() as conn:  # no user: public maps of the country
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
    land, wanted = await land_days.apart(land_days.of_place, place, today, months, args.day, args.show)
    told = land_maps.BY_KEY[args.show].told(land)
    compared = await land_days.apart(land_days.compared, land, args.show, wanted, place.in_words, None, months) if told and wanted else None
    return place, land, told, compared


async def show_plants_of_a_place(args: ShowPlantsOfAPlaceArgs, meta: IngabeToolCallMetaArgs) -> dict[str, Any]:
    """The plants (NDVI), their growth, the water in their leaves (NDMI), the soil moisture or the slope of one village, cell, sector or
    district of Rwanda, or of one registered parcel by its number, now or at any time in the last 13 months, from satellites: puts the map
    `show` names on the map and returns what it says; the other four are one tap away. The size of the place decides the picture: one clear day for a parcel, a village, a cell or a sector, the clear days of a month
    together for a district; soil moisture is for ten days. With `months_back` or `day` the answer is `compared`: that time beside the
    newest picture, and the map shows the earlier one. All land is counted, forest and towns too, not one crop; lakes are left out.

    WHEN TO USE: "how green is Kivumu cell", "NDVI of Karongi district last month", "how did the plants of this sector change since
    last year", "how wet is the soil in Mugesera sector", "do the plants of Huye have enough water", "how steep is parcel 3/01/11/04/1554",
    crop health of one named place.
    WHEN NOT TO USE: the farm on a drone photo (show_plants_and_soil_from_satellite); several districts beside each other or a list
    week by week (get_ndvi_stats); a person's own parcels (get_parcel_ndvi_stats); where a parcel is or how large
    (show_registered_parcel).
    Say the returned sentences in plain words, keep their dates and add no numbers of your own. status "ambiguous": several places
    have that name; ask which one is meant, naming where they are. status "reading": say what `says` says, and do not call this again
    in the same answer."""
    unit = await the_place(args)
    if unit["status"] != "success":
        return unit
    code, name = unit["code"], place_land.called(unit)
    if unit["admin_level"] == "parcel":  # at once: the reading takes a while, and a small parcel has no figure
        await registered_parcel.open_on_map(unit, meta)
    today = date.today()
    reading, begun = f"place-view:{code}:{today}:{args.show}:{args.months_back}:{args.day}", time.monotonic()
    until, failed = _late.pop(reading, (0.0, ""))
    if begun < until:  # told once; the next question reads it again
        return {"status": "error", "place": name, "error": failed}

    async def read() -> Any:
        try:
            return await _read(unit, args, today)
        except Exception as why:
            if time.monotonic() - begun > WAIT_S:
                logger.warning("the %s of %s could not be read, %.0f s after they were asked for", args.show, code, time.monotonic() - begun, exc_info=True)
                for old in [key for key, (over, _) in _late.items() if over < time.monotonic()]:
                    _late.pop(old, None)
                _late[reading] = (time.monotonic() + LATE_S, _why_not(name, why))
            raise

    try:
        place, land, told, compared = await background_jobs.shared(reading, read, wait_s=WAIT_S)
    except background_jobs.StillRunning:
        logger.info("the land of %s is not read after %.0f s; the reading goes on", code, WAIT_S)
        return still_reading(name)
    except Exception as why:  # noqa: BLE001 - told to the reader in plain words; the cause is in the log
        _late.pop(reading, None)  # this one hears it
        if not isinstance(why, satellite_view.NoPicture):
            logger.exception("the %s of %s could not be read", args.show, code)
        return {"status": "error", "place": name, "error": _why_not(name, why)}
    if told is None:
        return {"status": "error", "place": name,
                "error": f"The satellite has not seen enough of {name} without clouds in the last {place_land.MONTHS} months."}
    place_land.start_reading_others(land.place, today)
    place_land.start_reading_months(land.place.place, today)

    then = compared["shown"] if compared else None
    layers = await land_maps.put([args.show], land, photo_layer_id=code, photo_name=place.full_name, photo_key=None, photo_url=None,
                                 user_uuid=meta.user_uuid, map_id=meta.map_id, project_id=meta.project_id)
    for layer in layers:
        async with kue_ephemeral_action(meta.conversation_id, f"Showing {name}", layer_id=layer.layer_id, update_style_json=not layer.reused,
                                        bounds=list(land.bbox),
                                        show_land_map={"photo": code, "kind": layer.kind, **({"day": then["day"]} if then else {})}):
            await asyncio.sleep(0.2)
    return {
        "status": "success", "place": name, "within": unit["within"], "showing": land_maps.BY_KEY[args.show].name if layers else None,
        "one_figure": land_maps.one_figure(place, args.show),  # one colour with its figure written on it: there is no hexagon to tap
        "one_tap_away": [one.name for one in land_maps.MAPS if one.key != args.show and one.key not in place.cannot],
        **({"compared": [{"key": args.show, **compared}], "map_shows": (then or compared["now"])["when"], "missing": []}
           if compared else {"map": {"says": told.says, "facts": list(told.facts)}, "missing": []}),
        "layers": [{"layer_id": layer.layer_id, "name": layer.name, "kind": layer.kind, "already_on_map": layer.reused} for layer in layers],
        "not_drawn": [] if layers else [f"the {land_maps.BY_KEY[args.show].name.lower()} map"],
        "sources": [_source(args.show, place)],
    }

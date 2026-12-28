"""Sage's tool for one registered parcel by its number: opens it on the map, as a tap on it does, and hands back what the land
register's public map says of it. The parcel and its words are registered_parcels'; its plants, the water in their leaves and its soil
are place_view's, as for a village or a cell."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Any

from pydantic import BaseModel, Field
from shapely.geometry import shape

from src.routes.websocket import kue_ephemeral_action
from src.services import registered_parcels
from src.tools.pyd import IngabeToolCallMetaArgs

TOOL_NAME = "show_registered_parcel"
_LEVELS = ("village", "cell", "sector", "district")


class ShowRegisteredParcelArgs(BaseModel):
    number: str = Field(..., description="The parcel's whole number (UPI) as the person wrote it: '3/01/11/04/1554'.")


async def open_on_map(unit: dict[str, Any], meta: IngabeToolCallMetaArgs) -> None:
    """The page goes to the parcel (registered_parcels.unit) and opens it."""
    async with kue_ephemeral_action(meta.conversation_id, f"Showing {registered_parcels.named(unit['admin_name']).lower()}",
                                    bounds=list(shape(unit["geometry"]).bounds), show_parcel=unit["admin_name"]):
        await asyncio.sleep(0.2)


async def show_registered_parcel(args: ShowRegisteredParcelArgs, meta: IngabeToolCallMetaArgs) -> dict[str, Any]:
    """Open one registered parcel of the land register on the map, by its number (UPI): its line, its registered size, the village,
    cell, sector and district it lies in, and what the land use plan has it for.

    WHEN TO USE: the question holds a parcel number and asks where it is, how large it is, or what it is.
    WHEN NOT TO USE: how green a parcel is or how wet its soil (show_plants_of_a_place, level "parcel"); which parcel a field on a drone
    photo lies on (get_drone_photo_findings, "land_register"). Who owns or rents a parcel is not in the public map: say so, never guess."""
    number = next(iter(registered_parcels.numbers_in(args.number)), None)
    if number is None:
        return {"status": "error", "error": registered_parcels.NO_NUMBER}
    unit = await asyncio.to_thread(registered_parcels.unit, number, date.today())
    if unit["status"] != "success":
        return unit
    said, read_on = unit["parcel"], unit["read_on"]
    await open_on_map(unit, meta)
    return {"status": "success", "parcel": number, "size_in_the_land_register": said["size"], "lies_in": unit["within"],
            "land_use_plan": said["use"], "centre_lat_lon": [said["at"][1], said["at"][0]], "map_shows": "the parcel, with its card open",
            "not_in_the_public_map": "who owns or rents it",
            "source": f"{registered_parcels.SOURCE}, read {read_on.day} {read_on:%b %Y}"}


def reply(result: dict[str, Any]) -> str:
    """The answer in words, in the shape of Sage's other answers: the finding in bold, a few short points, the source."""
    if result["status"] != "success":
        return str(result["error"])
    lies = ", ".join(f"{result['lies_in'][level]} {level}" for level in _LEVELS if result["lies_in"].get(level))
    size = result["size_in_the_land_register"]
    points = [*([f"- **Where:** {lies}"] if lies else []), *([f"- **Land use plan:** {result['land_use_plan']}"] if result["land_use_plan"] else [])]
    head = f"**{registered_parcels.named(result['parcel'])} is {size} in the land register.**" if size else (
        f"**{registered_parcels.named(result['parcel'])} has no size in the land register.**")
    return "\n\n".join([head, *(["\n".join(points)] if points else []), "It is open on the map.", f"Source: {result['source']}."])

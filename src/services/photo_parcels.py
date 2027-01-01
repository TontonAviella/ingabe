"""The land a drone photo's answers go by: its registered parcels.

Roger, 28 December 2026: "these Plots should be based on Parcel", and the cards with them. A parcel has a number, a size and a line that
an insurer can check; "Plot 5" is a number Ingabe made up. So where the land register has parcels on a photo, they are its plots
(drone_plots.PlotSet) for every card, count, download and answer of Sage. The plots Ingabe finds itself stand in only where there is
no parcel, or while the register's map cannot be read.

A parcel is land, not a crop: its houses, paths and trees are measured with it, and every answer that this changes says so. A field
that a person outlines stays a field on its parcel (field_taps), with its own card, and is no second piece of land here: nothing is
counted twice. Rules: docs/rules/REGISTERED_PARCELS_RULES.md.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections import Counter
from datetime import date
from typing import Any, Optional, Sequence

from shapely import STRtree
from shapely.geometry import box, mapping, shape
from shapely.ops import unary_union
from shapely.validation import make_valid

from src.services import admin_boundaries, drone_plots, ground_area, photo_shape, registered_parcels
from src.structures import async_read_conn

logger = logging.getLogger(__name__)

ON_PHOTO = 0.5  # of a parcel: with less than this on the photo, what the photo shows is not the parcel
DIVIDED = 0.9  # of a parcel: with this much of it under smaller parcels, it is those by now
_RULES = 2  # raise it when these rules give other land for the same register and photo: what is kept is then measured again
# Every reading of the register gives the same land the same number, so what people say of a parcel stays with it.
_FOUND_AT = "land-register"
_NO_LAND = re.compile(r"\b(?:roads?|water\s*bod(?:y|ies)|lakes?|rivers?|railways?)\b", re.IGNORECASE)  # of the land use plan
WAIT_S = 6.0  # how long a photo's answers wait for its parcels the first time anybody looks there
_reading: set[asyncio.Task[Any]] = set()


async def _square(square: registered_parcels.Square) -> registered_parcels.Parcels:
    async def districts() -> list[str]:
        async with async_read_conn("registered_parcels.district") as conn:  # no user: public maps of the country
            return await admin_boundaries.districts_in(conn, registered_parcels.border_box(square))

    return await registered_parcels.of_square(square, districts, date.today())


async def read_squares(squares: Sequence[registered_parcels.Square]) -> registered_parcels.Parcels:
    """The parcels of these squares of the map, kept or read now; registered_parcels.NotRead when one of them cannot be read."""
    return registered_parcels.joined(await asyncio.gather(*(_square(square) for square in squares)))


async def read_soon(bounds: Sequence[float], wait_s: float = WAIT_S) -> None:
    """Have the parcels around a photo read when they are not kept yet, and wait for that a moment. It goes on beside the request."""
    squares = registered_parcels.squares(bounds) if registered_parcels.enabled() else None
    if not squares or await asyncio.to_thread(registered_parcels.kept_within, bounds) is not None:
        return
    task = asyncio.create_task(read_squares(squares))
    _reading.add(task)

    def done(it: asyncio.Task[Any]) -> None:
        _reading.discard(it)
        if not it.cancelled() and (why := it.exception()) is not None:
            logger.warning("photo parcels: the parcels of a photo could not be read: %s", why)

    task.add_done_callback(done)
    await asyncio.wait({task}, timeout=wait_s)


def _size(parcel: dict[str, Any], outline_ha: float, whole: bool) -> float:
    """The parcel's size: the register's own, which is what is insured, where all of it is on the photo and its line says the same."""
    registered = (parcel["area_m2"] or 0) / 10_000
    return round(registered if whole and abs(registered - outline_ha) <= 0.1 * outline_ha else outline_ha, 4)


def _beside_smaller(i: int, shapes: Sequence[Any], tree: STRtree) -> tuple[Any, int]:
    """(what is left of a parcel beside the smaller ones that lie on it, how many those are). The register can hold a parcel together
    with the ones it was divided into (133 of 49,269 looked at on 28 December 2026): that land is theirs, and is counted once."""
    mine = shapes[i]
    on_it = [shapes[j] for j in tree.query(mine, predicate="intersects")
             if j != i and (shapes[j].area, j) < (mine.area, i) and shapes[j].intersection(mine).area > shapes[j].area / 2]
    on_it = [one for one in on_it if ground_area.in_metres(one, one.representative_point().y).area >= drone_plots.MIN_PLOT_M2]
    return (mine.difference(unary_union(on_it)), len(on_it)) if on_it else (mine, 0)


def _on(ground: Any, parcels: registered_parcels.Parcels) -> tuple[list[drone_plots.Redrawn], int]:
    """(the parcels of a photo, by number, each with the part of it that is on the photo; how many more only reach onto it)."""
    shapes = [make_valid(shape(p["geometry"])) for p in parcels.features]
    tree, here, reaching = STRtree(shapes), [], 0
    lat = ground.representative_point().y
    view = box(*ground.bounds)  # the satellite's picture is of this, more than the drone's photo shows
    for i in sorted(tree.query(ground, predicate="intersects")):
        said = parcels.features[i]["properties"]
        if _NO_LAND.search(said["use"] or "") or not shapes[i].area:
            continue
        land, smaller = _beside_smaller(i, shapes, tree)
        if land.area <= (1 - DIVIDED) * shapes[i].area:
            continue
        part = land.intersection(ground)
        share = part.area / land.area
        if share < ON_PHOTO or ground_area.in_metres(part, lat).area < drone_plots.MIN_PLOT_M2:
            reaching += 1
            continue
        whole = share >= registered_parcels.WHOLE_SHARE
        pieces = ground_area.pieces(land if whole else part)
        if pieces:
            seen = not whole and land.intersection(view).area >= registered_parcels.WHOLE_SHARE * land.area
            here.append((said, ground_area.together(pieces), share, whole, land, seen, smaller))
    own = Counter(said["number"] for said, *_ in here)
    out = []
    for said, outline, share, whole, all_of_it, seen, smaller in here:
        alone = own[said["number"]] == 1  # a photo over two cells can hold two parcels 12: those go by their whole number
        number = int(said["number"]) if alone else drone_plots.parcel_key(said["upi"])
        out.append(drone_plots.Redrawn(number, outline, {
            "parcel": said["upi"], "parcel_name": said["number"] if alone else said["upi"], "registered": said["size"],
            # all of it; area_ha is what the photo shows of it
            "land_ha": round((said["area_m2"] or 0) / 10_000 or ground_area.area_ha(all_of_it), 4),
            # its whole line, for the satellite (field_facts.from_above): so its card and its own answer say one figure
            "all_of_it": mapping(all_of_it) if seen else None,
            "area_ha": _size(said, ground_area.area_ha(outline), whole and not smaller), "on_photo": None if whole else round(share, 3),
            "smaller_on_it": smaller or None}))
    return sorted(out, key=lambda one: one.number), reaching


def _land(photo_key: str, cog_url: str) -> tuple[list[drone_plots.Redrawn], int, Optional[date]]:
    ground = photo_shape.of_photo(photo_key, cog_url)
    if ground is None or ground.is_empty:
        return [], 0, None
    parcels = registered_parcels.kept_within(ground.bounds)
    return (*_on(make_valid(ground), parcels), parcels.read_on) if parcels is not None else ([], 0, None)


_in_use: dict[str, str] = {}  # by photo: the version of its parcels last made; the one before it is read by nobody


async def of_photo(s3: Any, bucket: str, photo_key: str, cog_url: str) -> Optional[drone_plots.PlotSet]:
    """The registered parcels of a photo as its plots, measured once for the same lines and kept. None where there is none, or none is
    kept: the register is asked by read_soon, never here."""
    if not registered_parcels.enabled():
        return None
    try:
        land, reaching, read_on = await asyncio.to_thread(_land, photo_key, cog_url)
    except Exception as why:  # the plots Ingabe found still answer. No traceback: an error's words can hold the photo's signed link
        logger.error("photo parcels: the parcels of a photo could not be placed on it (%s)", type(why).__name__)
        return None
    if not land or read_on is None:
        return None
    none = drone_plots.PlotSet(geojson={"type": "FeatureCollection", "features": [], "reaching": reaching}, found_at=_FOUND_AT,
                               seconds=0.0, source=drone_plots.PARCELS, read_m_per_px=drone_plots.STATS_M_PER_PX)
    said = json.dumps([_RULES, reaching, [[one.number, mapping(one.outline), one.more] for one in land]], sort_keys=True)
    version = f"parcels:{hashlib.sha256(said.encode()).hexdigest()[:16]}"

    async def make() -> drone_plots.PlotSet:
        return await asyncio.to_thread(drone_plots.put_right, cog_url, none, land, (), version)

    try:
        plots = await drone_plots.load_version(s3, bucket, photo_key, version, make)
    except Exception as why:  # the land is known, only not measured now: never the old plots for one answer and the parcels for the next
        logger.error("photo parcels: the parcels of a photo could not be measured (%s)", type(why).__name__)
        return await asyncio.to_thread(drone_plots.put_right, None, none, land, (), f"{version}:unmeasured")
    before, _in_use[photo_key] = _in_use.get(photo_key), version
    if before and before != version:
        await drone_plots.forget_version(s3, bucket, photo_key, before)
    return plots


async def land_of(s3: Any, bucket: str, photo_key: str, cog_url: str) -> Optional[drone_plots.PlotSet]:
    """The plots of a photo before anything people said of them: its registered parcels, else those Ingabe found; None while there is
    neither."""
    return await of_photo(s3, bucket, photo_key, cog_url) or await drone_plots.load_plots(s3, bucket, photo_key)

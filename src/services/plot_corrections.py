"""The plots Ingabe found on a photo, as the people who know the land left them.

The person's word wins. A line they move to the true edge is the plot's line. A plot they take off is no plot. A field
they outline themselves (field_taps) is one more plot of the photo, and its land is taken out of the plots around it, so
no plant and no square metre is counted twice. Every answer, Sage and the downloads read the plots after this.

The plots Ingabe found are never changed (drone_plots keeps them for the image), so every correction can be taken back.
That is why this is not in drone_plots: corrections belong to one photo layer, never to the image, which the copies of a
layer share across projects; and to one search for plots (`found_at`), since a new search gives new outlines under the
old numbers. A plot keeps its number whatever its line, so what people said of it (its crop, its name) stays with it.

A registered parcel (photo_parcels) can be named or taken off too. Its line is the land register's and nobody moves it here, and a
field outlined on it takes no land from it: the field is a part of that parcel.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any, Collection, Iterable, Iterator, Optional, Sequence

from shapely.geometry import mapping, shape
from shapely.ops import unary_union
from shapely.validation import make_valid

from src.services import drone_plots, field_taps, ground_area, photo_parcels, stored_files

logger = logging.getLogger(__name__)

_STORE_PREFIX = "plot_corrections/v1"
# Two lines drawn along one edge never meet exactly: outlines that share less than this of the smaller one are neighbours,
# and both keep their lines.
NEIGHBOUR = 0.05
LEFT_OVER = 0.2  # of a plot, beside the outlines people drew on it: with less than this left, they drew that plot
PIECE = 0.05  # of a plot: a piece cut off it smaller than this is left out
_RULES = 1  # raise it when these rules give other outlines for the same words: the sets kept so far are then made again

LINE, OFF, NAME = "line", "off", "name"  # what a person can change of a plot


class OtherLand(Exception):
    """What a person said is of land that this photo does not go by any more."""


NOW_BY = {True: "This photo now goes by its registered parcels. The list has them: say it there again.",
          False: "The registered parcels cannot be read just now. Try again in a minute."}


def _key(photo_key: str, layer_id: str, found_at: str) -> str:
    of = hashlib.sha256(json.dumps([photo_key, layer_id, found_at]).encode()).hexdigest()[:32]
    return f"{_STORE_PREFIX}/{of}.json"


async def _load(s3: Any, bucket: str, key: str) -> dict[int, dict[str, Any]]:
    """What people changed, by what their plot is kept under (_kept_as): {"line": {"geometry"}, "off": {}, "name": {"name"}}, each with who and when."""
    return {int(number): changed for number, changed in (await stored_files.load_json(s3, bucket, key) or {}).items()}


def _kept_as(props: dict[str, Any]) -> int:
    """What people say of a plot is kept under its number; of a registered parcel, under its whole one."""
    return drone_plots.parcel_key(props["parcel"]) if props.get("parcel") else props["number"]


# per record: what the land is now is asked, changed and written as one step (one process serves the app)
_locks: dict[str, asyncio.Lock] = {}


async def put_right(s3: Any, bucket: str, photo_key: str, layer_id: str, cog_url: str, number: int,
                    said: dict[str, Any], user_id: str, of_parcel: bool = False) -> bool:
    """Keep what a person says of a plot Ingabe found; False when it found no such plot. `of_parcel`: whether a registered parcel was on
    their screen; OtherLand when the photo goes by the other kind now, since Plot 3 is not Parcel 3. `said` holds LINE (the corners of
    its line, moved by hand), OFF (true: it is no field) or NAME; None, false or "" takes their word back. TapError when
    it cannot be a line or a name."""
    found = await photo_parcels.land_of(s3, bucket, photo_key, cog_url)
    if found is not None and found.by_parcel != of_parcel:
        raise OtherLand(NOW_BY[found.by_parcel])
    if found is not None and found.by_parcel and said.get(LINE) is not None:
        raise field_taps.TapError("A registered parcel's line is the land register's. Outline a field on it instead.")
    as_found = {f["properties"]["number"]: f for f in found.geojson["features"]} if found is not None else {}
    if found is None or number not in as_found:
        return False
    key = _key(photo_key, layer_id, found.found_at)
    async with _locks.setdefault(key, asyncio.Lock()):
        now = (await as_left(s3, bucket, photo_key, layer_id, found, cog_url)).geojson["features"]
        words: dict[str, Optional[dict[str, Any]]] = {}
        if LINE in said:
            shown = next((f for f in now if f["properties"]["number"] == number), as_found[number])
            words[LINE] = None if said[LINE] is None else {
                "geometry": await asyncio.to_thread(_moved, said[LINE], shown["geometry"])}
        if OFF in said:
            words[OFF] = {} if said[OFF] else None
        if NAME in said:
            name = field_taps.clean_name(said[NAME] or "")
            beside = await field_taps.kept(s3, bucket, photo_key, layer_id) if found.by_parcel and field_taps.enabled() else []
            field_taps.refuse_taken(name, _names_of([*(f["properties"] for f in now if f["properties"]["number"] != number),
                                                     *({"field": row["number"], "field_name": row.get("name")} for row in beside)]))
            words[NAME] = {"name": name} if name else None
        by = {"by": user_id, "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds")}
        record = await _load(s3, bucket, key)
        under = _kept_as(as_found[number]["properties"])
        kept = {**record.get(under, {}), **{what: value if value is None else {**value, **by} for what, value in words.items()}}
        record[under] = {what: value for what, value in kept.items() if value is not None}
        body = json.dumps({str(n): changed for n, changed in sorted(record.items()) if changed})
        await s3.put_object(Bucket=bucket, Key=key, Body=body.encode(), ContentType="application/json")
    return True


def _moved(line: Sequence[Sequence[float]], was: dict[str, Any]) -> dict[str, Any]:
    """A plot's outline once a person moved its line. Of a plot in pieces that is the line of the largest, the first; the
    others stay as they are. What comes out is their word for the plot as they saw it, beside the fields outlined by
    then: a field removed later gives it no land back."""
    own = field_taps.redrawn_line(line, was)["geometry"]
    others = list(getattr(shape(was), "geoms", ()))[1:]
    return mapping(ground_area.together(ground_area.pieces(unary_union([shape(own), *others])))) if others else own


def _names_of(land: Iterable[dict[str, Any]]) -> Iterator[tuple[str, str]]:
    """(what it is called by number, its name) of each piece of land that has a name."""
    return ((f"Field {p['field']}" if p.get("field") else f"Parcel {p['parcel_name']}" if p.get("parcel") else f"Plot {p['number']}", p["field_name"])
            for p in land if p.get("field_name"))


async def name_field(s3: Any, bucket: str, photo_key: str, layer_id: str, cog_url: str, outline_id: str,
                     name: str) -> Optional[dict[str, Any]]:
    """field_taps.name_field, on a photo whose plots have names too: no two pieces of land on the map share one."""
    clean = field_taps.clean_name(name)
    found = await photo_parcels.land_of(s3, bucket, photo_key, cog_url) if clean else None
    if found is None:
        return await field_taps.name_field(s3, bucket, photo_key, layer_id, outline_id, clean)
    async with _locks.setdefault(_key(photo_key, layer_id, found.found_at), asyncio.Lock()):  # no plot is named meanwhile
        now = (await as_left(s3, bucket, photo_key, layer_id, found, cog_url)).plots()
        field_taps.refuse_taken(clean, _names_of(p for p in now if p.get("kept_id") != outline_id))
        return await field_taps.name_field(s3, bucket, photo_key, layer_id, outline_id, clean)


def _names(changed: dict[int, dict[str, Any]], fields: Sequence[dict[str, Any]], on_map: Collection[int]) -> dict[int, str]:
    """The name of each piece of land on the map, by its number in the plot set, no two alike. A plot can come back, put
    back or out from under a field, after its name was given to another piece of land: that one keeps it."""
    of_plots = sorted(((number, of_plot[NAME]) for number, of_plot in changed.items() if NAME in of_plot),
                      key=lambda said: said[1]["at"], reverse=True)
    said = [(drone_plots.FIELDS_FROM + row["number"], row.get("name", "")) for row in fields]
    names: dict[str, tuple[int, str]] = {}
    for number, name in [*said, *((number, kept["name"]) for number, kept in of_plots)]:
        if name and number in on_map:
            names.setdefault(name.casefold(), (number, name))
    return dict(names.values())


def _beside(plot: Any, drawn: Sequence[tuple[str, Any]]) -> tuple[Optional[Any], list[str]]:
    """(what is left of a plot beside the outlines people drew on it, the names of those), in metres. The plot itself
    when they only touch it; every piece of it worth having when they took a part, so a field drawn across its middle
    leaves both its ends; None when they drew nearly all of it."""
    on_it = [(who, outline) for who, outline in drawn
             if plot.intersection(outline).area >= NEIGHBOUR * min(plot.area, outline.area)]
    if not on_it:
        return plot, []
    left = [g for g in ground_area.beside(plot, [outline for _, outline in on_it]) if g.area >= PIECE * plot.area]
    if sum(g.area for g in left) < max(LEFT_OVER * plot.area, drone_plots.MIN_PLOT_M2):
        return None, [who for who, _ in on_it]
    return ground_area.together(left), [who for who, _ in on_it]


def redrawn(features: Sequence[dict[str, Any]], lines: dict[int, dict[str, Any]], off: frozenset[int],
            fields: Sequence[dict[str, Any]]) -> tuple[list[drone_plots.Redrawn], set[int]]:
    """(the outlines that are not as Ingabe found them, the plots that are gone). `lines`: the outlines people moved, by
    plot number, the first moved first; `fields`: the fields they outlined (field_taps rows). A field takes its land from
    every plot it lies on; a plot whose line was moved takes it from the plots nobody touched, or moved before it."""
    outlines = {f["properties"]["number"]: make_valid(shape(f["geometry"])) for f in features}
    gone = set(off) & set(outlines)
    moved = {n: make_valid(shape(line)) for n, line in lines.items() if n in outlines and n not in gone}
    own = {row["number"]: make_valid(shape(row["geometry"])) for row in fields}
    out = [drone_plots.Redrawn(drone_plots.FIELDS_FROM + row["number"], own[row["number"]],
                               {"field": row["number"], "kept_id": row["id"], "line": "yours"}) for row in fields]
    if not outlines or not (moved or own):
        return out, gone
    # the farm's metres are taken where no correction changes them: at a line that moves, every cut plot moved by a hair
    # with it, and its plants, kept under its outline, were counted again
    lat = next(iter(outlines.values())).representative_point().y
    of_fields = [(f"Field {n}", ground_area.in_metres(outline, lat)) for n, outline in own.items()]
    of_plots = [(f"Plot {n}", ground_area.in_metres(outline, lat)) for n, outline in moved.items()]
    turn = {number: i for i, number in enumerate(moved)}
    for number, outline in outlines.items():
        if number in gone:
            continue
        rest, gave_to = _beside(ground_area.in_metres(moved.get(number, outline), lat),
                                of_fields + of_plots[turn.get(number, -1) + 1:])
        if rest is None:
            gone.add(number)
        elif gave_to or number in moved:
            pieces = len(getattr(rest, "geoms", [rest]))
            out.append(drone_plots.Redrawn(number, ground_area.in_degrees(rest, lat) if gave_to else moved[number], {
                "gave_to": gave_to, "line": "yours" if number in moved else None, "pieces": pieces if pieces > 1 else None}))
    return out, gone


_in_use: dict[str, str] = {}  # per photo layer: the version last made; the one before it is read by nobody


async def as_left(s3: Any, bucket: str, photo_key: str, layer_id: str, found: drone_plots.PlotSet,
                  cog_url: str) -> drone_plots.PlotSet:
    """The plots of this photo (`found`: photo_parcels.land_of), as people left them; `found` itself while nobody changed anything."""
    said_of = await _load(s3, bucket, _key(photo_key, layer_id, found.found_at))
    changed = {p["number"]: said_of[_kept_as(p)] for p in found.plots() if _kept_as(p) in said_of}
    fields = await field_taps.kept(s3, bucket, photo_key, layer_id) if field_taps.enabled() and not found.by_parcel else []
    moved = sorted(((number, of_plot[LINE]) for number, of_plot in changed.items() if LINE in of_plot),
                   key=lambda one: one[1]["at"])
    lines = {number: line["geometry"] for number, line in moved}
    off = frozenset(number for number, of_plot in changed.items() if OFF in of_plot)

    def with_names(plots: drone_plots.PlotSet) -> drone_plots.PlotSet:
        return drone_plots.named(plots, _names(changed, fields, {p["number"] for p in plots.plots()}))

    if not (lines or off or fields):
        return with_names(found)
    # the register can move a parcel's line under the same number: `version` is of the lines themselves
    said = json.dumps([_RULES, found.version or found.found_at, list(lines.items()), sorted(off),
                       [[row["id"], row["number"], row["geometry"]] for row in fields]], sort_keys=True)
    version = hashlib.sha256(said.encode()).hexdigest()[:16]

    def with_theirs(url: Optional[str]) -> drone_plots.PlotSet:
        new, gone = redrawn(found.geojson["features"], lines, off, fields)
        return drone_plots.put_right(url, found, new, gone, version)

    async def make() -> drone_plots.PlotSet:
        return await asyncio.to_thread(with_theirs, cog_url)

    of_layer = f"corrections:{layer_id}:"
    try:
        plots = await drone_plots.load_version(s3, bucket, photo_key, of_layer + version, make)
        before = _in_use.get(of_layer)
        _in_use[of_layer] = version
        if before and before != version:
            await drone_plots.forget_version(s3, bucket, photo_key, of_layer + before)
    except Exception as why:  # what people drew holds all the same; what is measured inside it waits for the photo
        # no traceback: a storage error's words can hold the signed link to the photo
        logger.error("plot corrections: the plots of layer %s could not be measured again (%s)", layer_id, type(why).__name__)
        plots = await asyncio.to_thread(with_theirs, None)
    # a plot whose land people drew as fields of their own is gone too, but only what they took off can be put back
    return with_names(dataclasses.replace(plots, taken_off=tuple(sorted(off))))

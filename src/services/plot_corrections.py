"""The plots Ingabe found on a photo, as the people who know the land left them.

The person's word wins. A line they move to the true edge is the plot's line. A plot they take off is no plot. A field
they outline themselves (field_taps) is one more plot of the photo, and its land is taken out of the plots around it, so
no plant and no square metre is counted twice. Every answer, Sage and the downloads read the plots after this.

The plots Ingabe found are never changed (drone_plots keeps them for the image), so every correction can be taken back.
That is why this is not in drone_plots: corrections belong to one photo layer, never to the image, which the copies of a
layer share across projects; and to one search for plots (`found_at`), since a new search gives new outlines under the
old numbers. A plot keeps its number whatever its line, so what people said of it (its crop, its name) stays with it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

from shapely.geometry import shape
from shapely.ops import unary_union
from shapely.validation import make_valid

from src.services import drone_plots, field_taps, ground_area, stored_files

logger = logging.getLogger(__name__)

_STORE_PREFIX = "plot_corrections/v1"
# Two lines drawn along one edge never meet exactly: outlines that share less than this of the smaller one are neighbours,
# and both keep their lines.
NEIGHBOUR = 0.05
LEFT_OVER = 0.2  # of a plot, beside the outlines people drew on it: with less than this left, they drew that plot
SLIVER_M = 1.0  # a strip narrower than twice this along a line a person drew is two lines that do not meet, not land

LINE, OFF, NAME = "line", "off", "name"  # what a person can change of a plot


def _key(photo_key: str, layer_id: str, found_at: str) -> str:
    of = hashlib.sha256(json.dumps([photo_key, layer_id, found_at]).encode()).hexdigest()[:32]
    return f"{_STORE_PREFIX}/{of}.json"


async def _load(s3: Any, bucket: str, key: str) -> dict[int, dict[str, Any]]:
    """What people changed, by plot number: {"line": {"geometry"}, "off": {}, "name": {"name"}}, each with who and when."""
    return {int(number): changed for number, changed in (await stored_files.load_json(s3, bucket, key) or {}).items()}


_locks: dict[str, asyncio.Lock] = {}  # per record: read, change and write it as one step (one process serves the app)


async def put_right(s3: Any, bucket: str, photo_key: str, layer_id: str, cog_url: str, number: int,
                    said: dict[str, Any], user_id: str) -> bool:
    """Keep what a person says of a plot Ingabe found; False when it found no such plot. `said` holds LINE (the corners of
    its line, moved by hand), OFF (true: it is no field) or NAME; None, false or "" takes their word back. TapError when
    it cannot be a line or a name."""
    found = await drone_plots.load_plots(s3, bucket, photo_key)
    as_found = {f["properties"]["number"]: f for f in found.geojson["features"]} if found is not None else {}
    if found is None or number not in as_found:
        return False
    now = (await as_left(s3, bucket, photo_key, layer_id, found, cog_url)).geojson["features"]
    words: dict[str, Optional[dict[str, Any]]] = {}
    if LINE in said:
        shown = next((f for f in now if f["properties"]["number"] == number), as_found[number])
        words[LINE] = None if said[LINE] is None else {"geometry": (await asyncio.to_thread(
            field_taps.redrawn_line, said[LINE], shown["geometry"]))["geometry"]}
    if OFF in said:
        words[OFF] = {} if said[OFF] else None
    if NAME in said:
        name = field_taps.clean_name(said[NAME] or "")
        twin = next((f["properties"] for f in now if f["properties"]["number"] != number and name
                     and str(f["properties"].get("field_name", "")).casefold() == name.casefold()), None)
        if twin is not None:
            whose = f"Field {twin['field']}" if twin.get("field") else f"Plot {twin['number']}"
            raise field_taps.TapError(f"{whose} already has this name.")
        words[NAME] = {"name": name} if name else None
    key = _key(photo_key, layer_id, found.found_at)
    by = {"by": user_id, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    async with _locks.setdefault(key, asyncio.Lock()):
        record = await _load(s3, bucket, key)
        kept = {**record.get(number, {}), **{what: value if value is None else {**value, **by} for what, value in words.items()}}
        record[number] = {what: value for what, value in kept.items() if value is not None}
        body = json.dumps({str(n): changed for n, changed in sorted(record.items()) if changed})
        await s3.put_object(Bucket=bucket, Key=key, Body=body.encode(), ContentType="application/json")
    return True


def _beside(plot: Any, drawn: Sequence[tuple[str, Any]]) -> tuple[Optional[Any], list[str]]:
    """(what is left of a plot beside the outlines people drew on it, the names of those), in metres. The plot itself
    when they only touch it; its largest piece, without the slivers along the edges, when they took a part; None when
    they drew nearly all of it."""
    on_it = [(who, outline) for who, outline in drawn
             if plot.intersection(outline).area >= NEIGHBOUR * min(plot.area, outline.area)]
    if not on_it:
        return plot, []
    rest = plot.difference(unary_union([outline for _, outline in on_it]))
    rest = rest.buffer(-SLIVER_M).buffer(SLIVER_M).intersection(rest)
    pieces = [g for g in getattr(rest, "geoms", [rest]) if g.geom_type == "Polygon"]
    largest = max(pieces, key=lambda g: g.area, default=None)
    if largest is None or largest.area < max(LEFT_OVER * plot.area, drone_plots.MIN_PLOT_M2):
        return None, [who for who, _ in on_it]
    return largest, [who for who, _ in on_it]


def redrawn(features: Sequence[dict[str, Any]], lines: dict[int, dict[str, Any]], off: frozenset[int],
            fields: Sequence[dict[str, Any]]) -> tuple[list[drone_plots.Redrawn], set[int]]:
    """(the outlines that are not as Ingabe found them, the plots that are gone). `lines`: the outlines people moved, by
    plot number; `fields`: the fields they outlined (field_taps rows). A field takes its land from every plot it lies
    on; a plot whose line was moved takes it from the plots nobody touched."""
    outlines = {f["properties"]["number"]: make_valid(shape(f["geometry"])) for f in features}
    gone = set(off) & set(outlines)
    moved = {n: make_valid(shape(line)) for n, line in lines.items() if n in outlines and n not in gone}
    own = {row["number"]: make_valid(shape(row["geometry"])) for row in fields}
    out = [drone_plots.Redrawn(drone_plots.FIELDS_FROM + row["number"], own[row["number"]],
                               {"field": row["number"], "kept_id": row["id"], "line": "yours"}) for row in fields]
    if not (moved or own):
        return out, gone
    lat = next(iter((*moved.values(), *own.values()))).representative_point().y
    of_fields = [(f"Field {n}", ground_area.in_metres(outline, lat)) for n, outline in own.items()]
    of_plots = [(f"Plot {n}", ground_area.in_metres(outline, lat)) for n, outline in moved.items()]
    for number, outline in outlines.items():
        if number in gone:
            continue
        rest, gave_to = _beside(ground_area.in_metres(moved.get(number, outline), lat),
                                of_fields if number in moved else of_fields + of_plots)
        if rest is None:
            gone.add(number)
        elif gave_to:
            more = {"gave_to": gave_to, "line": "yours" if number in moved else None}
            out.append(drone_plots.Redrawn(number, ground_area.in_degrees(rest, lat), more))
        elif number in moved:
            out.append(drone_plots.Redrawn(number, moved[number], {"line": "yours"}))
    return out, gone


_in_use: dict[str, str] = {}  # per photo layer: the version last made; the one before it is read by nobody


async def as_left(s3: Any, bucket: str, photo_key: str, layer_id: str, found: drone_plots.PlotSet,
                  cog_url: str) -> drone_plots.PlotSet:
    """The plots Ingabe found on this photo, as people left them; `found` itself while nobody changed anything."""
    changed = await _load(s3, bucket, _key(photo_key, layer_id, found.found_at))
    fields = await field_taps.kept(s3, bucket, photo_key, layer_id) if field_taps.enabled() else []
    names = {number: of_plot[NAME]["name"] for number, of_plot in changed.items() if NAME in of_plot}
    names |= {drone_plots.FIELDS_FROM + row["number"]: row["name"] for row in fields if row.get("name")}
    lines = {number: of_plot[LINE]["geometry"] for number, of_plot in changed.items() if LINE in of_plot}
    off = frozenset(number for number, of_plot in changed.items() if OFF in of_plot)
    if not (lines or off or fields):
        return drone_plots.named(found, names)
    said = json.dumps([found.found_at, sorted(lines.items()), sorted(off),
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
    except Exception:  # what people drew holds all the same; what is measured inside it waits for the photo
        logger.exception("plot corrections: the plots of layer %s could not be measured again", layer_id)
        plots = await asyncio.to_thread(with_theirs, None)
    # a plot whose land people drew as fields of their own is gone too, but only what they took off can be put back
    return drone_plots.named(dataclasses.replace(plots, taken_off=tuple(sorted(off))), names)

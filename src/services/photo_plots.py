"""The plots of a drone photo: its registered parcels (photo_parcels) or, where there are none, those Ingabe found with the fields
people outlined among them; either way as people left them (plot_corrections). Who drew a line does not matter to a reader, so there is one set, and every question, Sage and the downloads use it.
Until 2026-12-22 a person could choose a map of their own, or their own fields alone, for everyone who opens the photo; in
two weeks nobody did, and what a choice left out was missing from every answer.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Optional

from shapely.geometry import shape

from src.services import drone_plots, drone_vision, field_facts, field_health, field_taps, photo_parcels, plot_corrections

logger = logging.getLogger(__name__)

_fields_version: dict[str, str] = {}  # per photo layer: the version of the outlined fields last measured


def photo_key(metadata: dict[str, Any]) -> str:
    """Copies of a photo layer point at the same stored image, so they share its plots."""
    return metadata["cog_key"]


async def outlined_plots(s3: Any, bucket: str, layer_id: str, metadata: dict[str, Any],
                         cog_url: str) -> Optional[drone_plots.PlotSet]:
    """The fields a person outlined on this photo, alone, as plots under their field numbers and names; None when there are
    none or the FIELD_TAPS switch is off. For a question about "Field 7": Field 7 and Plot 7 are different pieces of land.
    They belong to the layer, not to the stored image its copies share."""
    if not field_taps.enabled():
        return None
    key = photo_key(metadata)
    rows = await field_taps.kept(s3, bucket, key, layer_id)
    if not rows:
        return None
    said = json.dumps([[row["id"], row["number"], row["geometry"]] for row in rows], sort_keys=True)
    version = f"{drone_plots.OUTLINED_FIELDS}:{hashlib.sha256(said.encode()).hexdigest()[:16]}"
    # every field kept, removed or moved makes a new version; the one before it is measured plots nobody reads any more
    mine = f"{key}|{layer_id}"
    before = _fields_version.get(mine)
    if before and before != version:
        await drone_plots.forget_version(s3, bucket, key, before)
    _fields_version[mine] = version
    try:
        drawn = [drone_plots.Drawn(shape(row["geometry"]), row["number"]) for row in rows]
        plots = await drone_plots.load_drawn(s3, bucket, key, version, cog_url, drawn, drone_plots.OUTLINED_FIELDS_NAME)
    except Exception:  # what else is known is still said
        logger.exception("the outlined fields of %s could not be measured", layer_id)
        return None
    return drone_plots.named(plots, {row["number"]: row["name"] for row in rows if row.get("name")})


async def current_plots(s3: Any, bucket: str, layer_id: str, metadata: dict[str, Any], cog_url: str,
                        found: Optional[drone_plots.PlotSet] = None) -> Optional[drone_plots.PlotSet]:
    """The photo's plots, as the people of this layer left them: its registered parcels where the land register has them, else the plots
    Ingabe found; None while there is neither."""
    found = found or await photo_parcels.land_of(s3, bucket, photo_key(metadata), cog_url)
    return None if found is None else await plot_corrections.as_left(s3, bucket, photo_key(metadata), layer_id, found, cog_url)


async def outlines(s3: Any, bucket: str, layer_id: str, metadata: dict[str, Any], cog_url: str) -> dict[str, dict[str, Any]]:
    """field_health.key_of -> the outline a satellite figure is made of, for every plot of this photo and every field people outlined
    on it (field_facts.from_above)."""
    rows = await field_taps.kept(s3, bucket, photo_key(metadata), layer_id) if field_taps.enabled() else []
    plots = await current_plots(s3, bucket, layer_id, metadata, cog_url)
    return {field_health.key_of(one["geometry"]): field_facts.from_above(one) for one in [*rows, *(plots.geojson["features"] if plots else [])]}


@dataclass(frozen=True)
class Asked:
    """One piece of land a question is about: a plot of the photo, or a field a person outlined."""

    feature: Optional[dict[str, Any]]
    plots: Optional[drone_plots.PlotSet] = None  # the set it is in
    own: Optional[drone_plots.PlotSet] = None  # the fields people outlined, whichever was asked for
    why_not: Optional[str] = None  # without a feature: what to say

    @property
    def name(self) -> str:
        assert self.feature is not None
        return field_facts.name_of(self.feature["properties"], field_facts.outlined(self.plots))


async def asked_for(s3: Any, bucket: str, layer_id: str, metadata: dict[str, Any], cog_url: str, number: int,
                    outlined_field: bool) -> Asked:
    """Plot `number`, or the field of that number a person outlined: the same number can be two pieces of land."""
    own = await outlined_plots(s3, bucket, layer_id, metadata, cog_url)
    if outlined_field and own is None:
        return Asked(None, why_not="The person has outlined no field on this photo; ask which plot they mean.")
    plots = own if outlined_field else await current_plots(s3, bucket, layer_id, metadata, cog_url)
    if plots is None:
        return Asked(None, why_not="The plots of this photo are not found yet; open Answers on the map first.")
    feature = next((f for f in plots.geojson["features"] if f["properties"]["number"] == number), None)
    if feature is not None:
        return Asked(feature, plots, own)
    if outlined_field:
        numbers = ", ".join(str(f["properties"]["number"]) for f in plots.geojson["features"][:20])
        return Asked(None, plots, own, f"The person outlined no Field {number} on this photo (their fields: {numbers}).")
    if number in plots.taken_off:
        return Asked(None, plots, own, f"{drone_plots.called_off(plots, number)} is taken off: a person said it is no field. It can be put back in Fields.")
    if plots.by_parcel:
        same = [(p["parcel"], str(p["number"])) for p in plots.plots() if p["parcel"].endswith(f"/{number}")]
        same += [(gone.removeprefix("Parcel "), "taken off by a person") for n in plots.taken_off
                 if (gone := drone_plots.called_off(plots, n)).endswith(f"/{number}")]
        if same:  # of two cells
            return Asked(None, plots, own, f"More than one registered parcel {number} lies on this photo: ask which one is meant, then call again "
                                           f"with its plot_number: {', '.join(f'{upi} is {n}' for upi, n in same)}.")
        return Asked(None, plots, own, f"No registered parcel {number} lies on this photo by half or more. The answers of this photo go by "
                                       "its registered parcels, not by plot numbers.")
    last = max((p["number"] for p in plots.plots() if not p.get("field")), default=0)
    return Asked(None, plots, own, f"No plot {number} on this photo " + (f"(plots 1-{last})." if last else "(it has no plot)."))


# Names people give a field that a question about the whole farm also holds: "how healthy is the maize on this photo?" is not
# about the one field called Maize. Such a name counts only beside "field" or "plot".
_EVERYDAY = frozenset({"crop", "crops", "plant", "plants", "soil", "land", "farm", "photo", "map", "garden", "tree", "trees", "house",
                       "home", "road", "river", "water", "green", "north", "south", "east", "west"})
_CROP_WORDS = frozenset(word for crop in drone_vision.CROPS for word in crop.split("_")) | {"bean", "bananas", "potatoes", "corn"}


def _names(text: str, own: str) -> bool:
    """Whether these words name a piece of land by its own name."""
    word = rf"(?<!\w){re.escape(own)}(?!\w)"
    if set(re.findall(r"\w+", own.lower())) <= _EVERYDAY | _CROP_WORDS:
        word = rf"\b(?:field|plot)\s+{word}|{word}\s+(?:field|plot)\b"
    return re.search(word, text, re.IGNORECASE) is not None


async def named_in(text: str, s3: Any, bucket: str, layer_id: str, metadata: dict[str, Any], cog_url: str) -> Optional[tuple[int, bool]]:
    """(its number, whether a person outlined it) of the one piece of land these words name by the farm's own name for it; None
    when they name none, or more than one."""
    def named(plots: Optional[drone_plots.PlotSet]) -> list[int]:
        return [f["properties"]["number"] for f in (plots.geojson["features"] if plots else [])
                if (own := field_facts.own_name(f["properties"])) and _names(text, own)]

    fields = named(await outlined_plots(s3, bucket, layer_id, metadata, cog_url))
    if fields:
        return (fields[0], True) if len(fields) == 1 else None
    plots = named(await current_plots(s3, bucket, layer_id, metadata, cog_url))
    return (plots[0], False) if len(plots) == 1 else None

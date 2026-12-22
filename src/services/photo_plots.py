"""The plots of a drone photo: those Ingabe found, as people left them (plot_corrections), the fields they outlined among
them. Who drew a line does not matter to a reader, so there is one set, and every question, Sage and the downloads use it.
Until 2026-12-22 a person could choose a map of their own, or their own fields alone, for everyone who opens the photo; in
two weeks nobody did, and what a choice left out was missing from every answer.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, Optional

from shapely.geometry import shape

from src.services import drone_plots, field_taps, plot_corrections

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
    """The photo's plots, as the people of this layer left them; None while none were looked for yet."""
    found = found or await drone_plots.load_plots(s3, bucket, photo_key(metadata))
    return None if found is None else await plot_corrections.as_left(s3, bucket, photo_key(metadata), layer_id, found, cog_url)

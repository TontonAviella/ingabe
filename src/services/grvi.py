"""GRVI, the greenness index an RGB photo allows: one place for its formula and verdict bands.

GRVI = (Green - Red) / (Green + Red). Without a near-infrared band it is the
best vegetation signal an RGB drone orthophoto gives, roughly 70% as
informative as true NDVI. Values typically:
  -0.05 to +0.05  bare/dry
  +0.05 to +0.15  moderate canopy
  +0.15 to +0.30  healthy green canopy
  > +0.30         dense lush vegetation (or wet leaves at saturation)
These are coarser than NDVI ranges; GRVI saturates earlier than NDVI.
"""

from __future__ import annotations

from typing import Any

import numpy as np

# (lower bound, level, plain sentence), highest first.
GRVI_VERDICT_BANDS = [
    (0.20, "lush_canopy", "Dense, vigorous green canopy."),
    (0.10, "healthy_canopy", "Healthy green canopy. Looks normal for an established crop."),
    (0.03, "moderate_canopy", "Moderate canopy. Could be early growth, partially senescent, or under stress."),
    (-0.05, "sparse_or_stressed", "Sparse vegetation or stress signature. Worth inspecting."),
    (-1.0, "bare_or_dry", "Mostly bare soil or dry/dormant vegetation."),
]

# Below this a pixel is "low green": sparse, stressed or bare (the moderate_canopy lower bound).
LOW_GREEN = 0.03

# Below this a single pixel counts as bare ground (soil redder than it is green).
# A per-pixel cut, unlike the verdict bands above, which judge a whole field's mean:
# -0.05 per pixel missed most brown plots on Cyampirita. Chosen 2026-10-06 by checking
# the outlines against that photo by eye; not yet checked on the ground.
BARE_PIXEL = -0.01

# In low, golden sun everything is redder, leaves too, and GRVI reads a standing crop as soil: on Murambi (2026-12-16)
# it called 76% of a farm full of crops bare. The light's colour is read off the brightest 5% of the photo, the surfaces
# nearest to white; pixels at the camera's limit, and white filling round a map, say nothing of the light and are left
# out. Red over blue was 1.67 and 1.70 on two files of that flight and 1.03 to 1.45 on the six other farm photos on the
# server. The cut lies between; only one warm flight has been seen.
WARM_LIGHT = 1.55
_AT_THE_LIMIT = 250


def warm_light(red: Any, green: Any, blue: Any) -> bool:
    """Whether the photo was taken in light too warm to tell crop from soil by colour. 8-bit bands, may be masked."""
    r, g, b = (np.ma.filled(np.ma.asarray(v, dtype="float32"), np.nan) for v in (red, green, blue))
    light = r + g + b
    seen = (light > 0) & (np.maximum(np.maximum(r, g), b) < _AT_THE_LIMIT)  # False where a band is masked
    if not seen.any():
        return False
    brightest = seen & (light >= np.percentile(light[seen], 95))
    return bool(np.median(r[brightest] / np.maximum(b[brightest], 1.0)) > WARM_LIGHT)


def grvi_verdict(mean: float) -> tuple[str, str]:
    """(level, sentence) for a GRVI mean."""
    for threshold, level, message in GRVI_VERDICT_BANDS:
        if mean >= threshold:
            return level, message
    return GRVI_VERDICT_BANDS[-1][1], GRVI_VERDICT_BANDS[-1][2]


def grvi(red: Any, green: Any) -> Any:
    """GRVI per pixel as a float array; NaN where red + green is 0 or either band is masked."""
    r = np.ma.filled(np.ma.asarray(red, dtype="float32"), np.nan)
    g = np.ma.filled(np.ma.asarray(green, dtype="float32"), np.nan)
    denom = g + r
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(denom > 0, (g - r) / denom, np.nan)

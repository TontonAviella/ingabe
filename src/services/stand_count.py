"""What the plant counts of a sharp photo say, plot by plot: one sentence, a list that is also the legend, and the
plots coloured on the photo.

Reads the counts as every surface says them (field_facts.FieldFacts); nothing is counted or judged here. A plot whose
count is not given as a number (field_facts.no_number) is listed with the reason, never with the number.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Optional, Sequence

from src.services import sharp_plants
from src.services.field_facts import NO_NUMBER_SAID, FieldFacts, rate_said

MOST = 0.75  # "most plots" is at least this share of the plots counted
FEW = 5  # with fewer plots counted than this, all of them are said, not most
ON_THE_LAND = {sharp_plants.TOO_SMALL: "too small", sharp_plants.OTHER_GREEN: "other green"}  # there is little room there


@dataclass(frozen=True)
class Stand:
    counted: tuple[FieldFacts, ...]  # plots with a number, the fullest first
    without: dict[str, tuple[FieldFacts, ...]]  # why there is no number -> those plots, in their order


def of(fields: Sequence[FieldFacts]) -> Stand:
    counted = sorted((f for f in fields if f.plants_per_m2 is not None), key=lambda f: -(f.plants_per_m2 or 0))
    without = {why: tuple(f for f in fields if f.no_number == why) for why in NO_NUMBER_SAID}
    return Stand(tuple(counted), {why: plots for why, plots in without.items() if plots})


def _range(rates: Sequence[float]) -> tuple[float, float]:
    """The narrowest range that holds most of these rates (all of them when they are few), as they are said."""
    said = sorted(float(rate_said(rate)) for rate in rates)
    take = len(said) if len(said) < FEW else math.ceil(MOST * len(said))
    return min(((said[i], said[i + take - 1]) for i in range(len(said) - take + 1)), key=lambda r: (r[1] - r[0], r[0]))


def _plants_a_square_metre(low: float, high: float) -> str:
    if low == high:
        return f"about {low:g} plant{'' if low == 1 else 's'} a square metre"
    return f"{low:g} to {high:g} plants a square metre"


def sentence(stand: Stand, thing: str) -> Optional[str]:
    """The counts in one sentence; None when there is nothing to say yet. `thing`: "plot" or "field"."""
    n = len(stand.counted)
    if n:
        rate = _plants_a_square_metre(*_range([f.plants_per_m2 or 0 for f in stand.counted]))
        who = (stand.counted[0].name + " holds" if n == 1 else f"The {n} {thing}s counted hold" if n < FEW
               else f"Most of the {n} {thing}s counted hold")
        return f"{who} {rate}."
    if len(stand.without) == 1:
        return {sharp_plants.TOO_SMALL: "The plants are too small to count yet.",
                sharp_plants.OTHER_GREEN: "There is too much other green to count the plants."}[next(iter(stand.without))]
    return f"No {thing} can be counted yet." if stand.without else None


def fewest(stand: Stand, at_most: int = 3) -> list[FieldFacts]:
    """The plots that hold clearly fewer plants than most, the thinnest first: where to look first."""
    if len(stand.counted) < FEW:
        return []
    low, _ = _range([f.plants_per_m2 or 0 for f in stand.counted])
    return [f for f in reversed(stand.counted) if float(rate_said(f.plants_per_m2 or 0)) < low][:at_most]


def _shares(stand: Stand) -> dict[int, float]:
    """Each counted plot's plants a square metre against the fullest plot's: its colour and the length of its bar."""
    most = max((f.plants_per_m2 or 0 for f in stand.counted), default=0)
    return {f.number: round((f.plants_per_m2 or 0) / most, 3) if most else 0.0 for f in stand.counted}


def plot_list(stand: Stand, others: Sequence[tuple[str, Sequence[FieldFacts]]] = ()) -> dict[str, Any]:
    """The plots as a list: those with a number, the fullest first, then the others under the reason they have none."""
    shares = _shares(stand)
    apart = [(NO_NUMBER_SAID[why], plots) for why, plots in stand.without.items()]
    return {"columns": ["Plants a square metre", "Plants"],
            "rows": [{"number": f.number, "name": f.name, "share": shares[f.number],
                      "rate": rate_said(f.plants_per_m2 or 0), "value": f"{f.plants_about or 0:,}"} for f in stand.counted],
            "apart": [{"label": label[0].upper() + label[1:], "plots": [{"number": f.number, "name": f.name} for f in plots]}
                      for label, plots in [*apart, *others] if plots]}


def on_the_photo(stand: Stand, features: Sequence[dict[str, Any]], told: dict[int, str]) -> dict[str, Any]:
    """The plots for the map: each with its plants written on it and `share` for its colour; one without a number says
    why in a word or two, and is not coloured. `told`: the line each plot shows when tapped."""
    shares, by_number = _shares(stand), {f.number: f for f in stand.counted}
    why = {f.number: ON_THE_LAND[reason] for reason, plots in stand.without.items() for f in plots}

    def drawn(feature: dict[str, Any]) -> dict[str, Any]:
        number = feature["properties"]["number"]
        said = f"{by_number[number].plants_about or 0:,}" if number in by_number else why.get(number, "")
        extra: dict[str, Any] = {"said": said, "label": told.get(number, "")}
        if number in shares:
            extra["share"] = shares[number]
        return {**feature, "properties": {**feature["properties"], **extra}}

    return {"type": "FeatureCollection", "features": [drawn(f) for f in features]}

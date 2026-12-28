"""What people found when they checked a plot on the ground: the crop really in it, or the crops when it is mixed.

A mixed plot (beans with Irish potatoes, Murambi 2026-12-17) keeps its main crop first. It never teaches what one crop
looks like (`examples`) and never scores the model, which can name one crop only (`model_record`).

A check overrides the vision model for that plot in every card, and the checks together say how often the
model was right; nothing else in Ingabe can say that. Kept per project and plot set in object storage:
`field_checks/v2/<project id>/<sha of photo key | plot source | when the plots were found>.json`.

Checks are people's ground truth for one project. Since identical photos share their optimised file (and plots
and survey) across partners, checks must never be keyed by the photo alone (audit 2026-10-09, R1-7), and the plot
set is part of the key so a check never lands on a different polygon with the same number (R1-24).
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

from src.services import drone_plots, drone_vision

logger = logging.getLogger(__name__)

_STORE_PREFIX = "field_checks/v2"
# Crops a person can pick when checking (the model's lists, without its own "unsure" and "other").
CHECK_CROPS = [c for c in drone_vision.CROPS if c not in ("unsure",)]
ALONE = ("fallow_or_bare", "grass_or_pasture", "woodlot")  # what a plot is when no crop grows in it: never mixed
MAX_CROPS = 4  # crops a person can name in one plot


@dataclass(frozen=True)
class Check:
    number: int  # the plot
    crop: str  # the main crop
    at: str
    also: tuple[str, ...] = ()  # the crops grown among it

    @property
    def crops(self) -> tuple[str, ...]:
        return (self.crop, *self.also)


def options() -> list[dict[str, Any]]:
    """What a person can say grows in a plot; `alone` cannot be mixed with a crop."""
    return [{"id": c, "label": drone_vision.CROP_LABELS[c], "alone": c in ALONE} for c in CHECK_CROPS]


def said(crops: Sequence[str]) -> str:
    """The crops of a plot as they are said everywhere: "beans", "beans and Irish potato"."""
    words = [drone_vision.crop_word(c) for c in crops]
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def plot_set_id(photo_key: str, plots: Any) -> str:
    """The identity of one set of plot outlines on one photo."""
    return f"{photo_key}|{plots.source}|{plots.found_at}"


def checks_set_id(photo_key: str, plots: Any, layer_id: Optional[str] = None) -> str:
    """The plot set a person's checks and crop examples belong to. For plots Ingabe found or read from a map this is
    plot_set_id: a new search gives new polygons under the old numbers. The fields a reader outlined are different:
    a field's number is never given to another field, so its checks stay with it, whatever its line, when other fields
    are kept or removed (otherwise every new field would make the reader's checks vanish)."""
    if plots.source == drone_plots.OUTLINED_FIELDS_NAME:
        # the fields belong to one photo layer: a copy of the photo has its own fields under the same numbers
        if not layer_id:
            raise ValueError("a reader's outlined fields belong to a photo layer")
        return outlined_set_id(photo_key, layer_id)
    return plot_set_id(photo_key, plots)


def outlined_set_id(photo_key: str, layer_id: str) -> str:
    """The plot set of the fields a reader outlined on one photo layer (checks_set_id of those plots)."""
    return f"{photo_key}|{drone_plots.OUTLINED_FIELDS_NAME}|{layer_id}"


def kept_under(photo_key: str, plots: Any, layer_id: str, props: dict[str, Any]) -> tuple[str, int]:
    """(the plot set, the number) this plot's checks are kept under. A field a person outlined that joined the plots
    Ingabe found (plot_corrections) keeps its own: the field panel and the cards read the same check."""
    if props.get("field"):
        return outlined_set_id(photo_key, layer_id), props["field"]
    return checks_set_id(photo_key, plots, layer_id), _kept_as(props)


def _kept_as(props: dict[str, Any]) -> int:
    """A plot's checks are kept under its number; a registered parcel's under its whole one."""
    return drone_plots.parcel_key(props["parcel"]) if props.get("parcel") else props["number"]


def _key(project_id: str, plot_set: str) -> str:
    if not project_id:
        raise ValueError("field checks belong to a project")
    return f"{_STORE_PREFIX}/{project_id}/{hashlib.sha256(plot_set.encode()).hexdigest()[:32]}.json"


async def load_checks(s3: Any, bucket: str, project_id: Optional[str], plot_set: str) -> dict[int, Check]:
    """This project's checks on this plot set (none without a project)."""
    if not project_id:
        return {}
    try:
        response = await s3.get_object(Bucket=bucket, Key=_key(project_id, plot_set))
    except s3.exceptions.NoSuchKey:
        return {}
    async with response["Body"] as body:
        data = json.loads(await body.read())
    return {int(item["number"]): Check(number=int(item["number"]), crop=item["crop"], at=item["at"],
                                       also=tuple(item.get("also") or ()))
            for item in data.get("checks", [])}


async def of_plots(s3: Any, bucket: str, project_id: Optional[str], photo_key: str, plots: Any,
                   layer_id: Optional[str]) -> dict[int, Check]:
    """This project's checks on the plots of a set, each by the number its plot has in the set (kept_under). What was
    said of a plot that is off the map stays on record and counts for nothing until the plot is back."""
    on_map = {_kept_as(props): props["number"] for props in plots.plots()}
    kept = await load_checks(s3, bucket, project_id, checks_set_id(photo_key, plots, layer_id))
    checks = {on_map[n]: dataclasses.replace(check, number=on_map[n]) for n, check in kept.items() if n in on_map}
    joined = {props["field"]: props["number"] for props in plots.plots() if props.get("field")}
    if joined and layer_id:
        own = await load_checks(s3, bucket, project_id, outlined_set_id(photo_key, layer_id))
        checks |= {joined[n]: dataclasses.replace(check, number=joined[n]) for n, check in own.items() if n in joined}
    return checks


def said_of(checks: dict[int, Check]) -> dict[int, str]:
    """The crops people named, plot by plot, in the words every surface uses."""
    return {number: said(check.crops) for number, check in checks.items()}


def _valid(crops: Sequence[str]) -> tuple[str, ...]:
    """The crops named, each once, in the order given (the main crop first)."""
    named = tuple(dict.fromkeys(crops))
    unknown = [c for c in named if c not in CHECK_CROPS]
    if not named or unknown:
        raise ValueError(f"unknown crop {unknown[0]!r}" if unknown else "no crop was named")
    if len(named) > MAX_CROPS:
        raise ValueError(f"name at most {MAX_CROPS} crops in one plot")
    if len(named) > 1 and any(c in ALONE for c in named):
        raise ValueError("a plot with no crop in it cannot also hold a crop")
    return named


async def said_by_plot(s3: Any, bucket: str, project_id: Optional[str], plot_set: str) -> dict[int, str]:
    """The crops a person named in each plot of a set, in the words every surface uses."""
    return said_of(await load_checks(s3, bucket, project_id, plot_set))


async def _store(s3: Any, bucket: str, project_id: str, plot_set: str, checks: dict[int, Check]) -> None:
    body = json.dumps({"checks": [asdict(c) for c in sorted(checks.values(), key=lambda c: c.number)]}).encode()
    await s3.put_object(Bucket=bucket, Key=_key(project_id, plot_set), Body=body, ContentType="application/json")


async def add_check(s3: Any, bucket: str, project_id: str, plot_set: str, number: int, crop: str,
                    also: Sequence[str] = ()) -> dict[int, Check]:
    """Record the crop really in a plot, with the crops grown among it (a later check of the same plot replaces it);
    all checks are returned."""
    main, *others = _valid((crop, *also))
    checks = await load_checks(s3, bucket, project_id, plot_set)
    checks[number] = Check(number=number, crop=main, at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           also=tuple(others))
    await _store(s3, bucket, project_id, plot_set, checks)
    return checks


async def remove_check(s3: Any, bucket: str, project_id: str, plot_set: str, number: int) -> dict[int, Check]:
    """Take a person's answer for a plot off; the checks left are returned."""
    checks = await load_checks(s3, bucket, project_id, plot_set)
    if checks.pop(number, None) is not None:
        await _store(s3, bucket, project_id, plot_set, checks)
    return checks


async def keep(s3: Any, bucket: str, project_id: str, plot_set: str, feature: dict[str, Any], crops: Sequence[str],
               scope: str, cog_url: str) -> dict[int, Check]:
    """Keep what a person says grows in a plot, from the cards or from the field panel. A plot of one crop also gives
    a square of it as a reference for later looks in this `scope`."""
    main, *others = _valid(crops)
    checks = await add_check(s3, bucket, project_id, plot_set, feature["properties"]["number"], main, others)
    if teaches((main, *others)):
        try:
            square = await asyncio.to_thread(drone_vision.closeup_of_plot, cog_url, feature)
            await drone_vision.add_reference(s3, bucket, scope, main, square, "checked in the field")
        except Exception:  # the person's answer is kept; only the example for later looks is missing
            logger.exception("field checks: no reference square could be kept from plot %s", feature["properties"]["number"])
    return checks


def teaches(crops: Sequence[str]) -> bool:
    """Whether a plot named so shows what one crop looks like: one crop alone, and a crop with a name."""
    return len(crops) == 1 and crops[0] not in (*ALONE, "other")


def examples(checks: dict[int, Check]) -> dict[int, str]:
    """The crop of each checked plot that holds one crop alone. A mixed plot would teach a mixture as that crop."""
    return {n: check.crop for n, check in checks.items() if not check.also}


def apply(survey: Optional[drone_vision.Survey], checks: dict[int, Check]) -> Optional[drone_vision.Survey]:
    """The survey with checked plots' crops replaced by what was found, so every card uses them. A plot nobody looked at
    (a field outlined since, a line moved while the photo could not be read) has the person's word all the same."""
    if survey is None or not checks:
        return survey
    looks = dict(survey.looks)
    for number, check in checks.items():
        look = looks.get(number) or drone_vision.unseen(number)
        looks[number] = dataclasses.replace(look, main_crop=check.crop, candidates=(), confidence="high",
                                            other_crops=list(check.also))
    return dataclasses.replace(survey, looks=looks)


@dataclass(frozen=True)
class Record:
    """How the model did on the checked plots where it named a crop; `unsure` = checked plots it left unnamed."""

    right: int
    named: int
    unsure: int

    @property
    def share(self) -> Optional[float]:
        return self.right / self.named if self.named else None


def model_record(survey: Optional[drone_vision.Survey], checks: dict[int, Check]) -> Record:
    """Compare the model's own looks (before checks are applied) with the checks of plots that hold one crop: naming
    one crop of a mixed plot is neither right nor wrong."""
    right = named = unsure = 0
    for number, check in checks.items():
        if check.also:
            continue
        look = survey.look(number) if survey else None
        if look is None:
            continue
        if look.main_crop == "unsure":
            unsure += 1
            continue
        named += 1
        right += look.main_crop == check.crop
    return Record(right=right, named=named, unsure=unsure)

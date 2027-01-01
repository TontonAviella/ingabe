"""Drone question cards: the questions Ingabe asks about a drone photo, and the answers it draws on it.

People do not know what to ask a drone photo, so Ingabe asks first. Rules for
this domain (brief agreed with Roger, 2026-10-06):

- Every answer comes in one order: what and where, why it matters for the crop
  or the decision, what to do, how sure (with what would make it surer).
- Numbers are measured here, never by a language model. Sage explains later. The one answer an AI model gives, what
  someone should check on the ground (close_look), says so, and counts and measures nothing.
- No money in any card: readers judge the value themselves.
- A card that cannot be answered yet says why: it needs the reader's help, a
  second photo, a special camera, lab tests, or it is still being built.
- All 11 services of the Gabiro Agribusiness Hub demo have a card.
- Which cards come first depends on what the photo shows and what is missing;
  one card always teaches something.
- Every answer has one wording, for everybody; a hard word in it links to an explanation.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import random
import string
import zlib
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Mapping, Optional, Sequence

import numpy as np
import rasterio
from affine import Affine
from PIL import Image
from pyproj import Geod, Transformer
from rasterio.enums import Resampling
from rasterio.features import shapes
from rasterio.warp import transform_bounds
from shapely.geometry import box, mapping, shape
from shapely.ops import transform as reproject, unary_union

from src.services import (
    background_jobs,
    close_look,
    crop_fingerprints,
    drone_first_look,
    drone_plots,
    drone_vision,
    farm_records,
    field_checks,
    field_facts,
    field_health,
    field_taps,
    ground_area,
    parcel_words,
    place_readings,
    plant_finder,
    record_links,
    registered_parcels,
    satellite_view,
    sharp_plants,
    stand_count,
)
from src.services.card_status import (
    CANT_TELL,
    LEARN,
    NEEDS_CAMERA,
    NEEDS_FLIGHT,
    PARTLY,
    READY,
    TO_BUILD,
    WORKING,
)
from src.services.card_status import how_sure as _how_sure
from src.services import photo_bands
from src.services.grvi import BARE_PIXEL, grvi
from src.time_limit import within

logger = logging.getLogger(__name__)

# --- Services and statuses ---------------------------------------------------

SERVICES = {
    1: "Crop health",
    2: "Precision fertilizer",
    3: "Irrigation",
    4: "Pests and disease",
    5: "Field mapping",
    6: "Crop growth",
    7: "Stand count",
    8: "Yield prediction",
    9: "Spray planning",
    10: "Farm history",
    11: "Soil NPK",
}

# Status values: the vocabulary every set of cards shares (card_status); the labels are the drone cards' own.

STATUS_LABELS = {
    READY: "Answer ready",
    PARTLY: "Partly ready",
    NEEDS_FLIGHT: "Needs a second photo",
    NEEDS_CAMERA: "Needs a special camera",
    TO_BUILD: "Coming soon",
    LEARN: "Learn · 1 minute",
    WORKING: "Working on it",
    CANT_TELL: "Can't tell yet",
}

# How the cards are ranked: readiness first, then the situation, the moment of the season, what changed since the reader
# last looked, and a little chance so each day's deck differs. Cards that come out even keep the order of _CARDS.
_BASE_SCORE = {READY: 100, PARTLY: 60, WORKING: 55, NEEDS_FLIGHT: 40, NEEDS_CAMERA: 40, CANT_TELL: 20, TO_BUILD: 10,
               LEARN: 0}
# What matters at each moment of the season (crop_calendar.season_moment).
_SEASON_BOOST = {
    "planting": {"bare_ground": 25, "plant_count": 20, "field_outlines": 15, "soil": 15, "fertilizer": 12,
                 "crop_types": 10},
    "growing": {"weeds": 20, "plots_green": 18, "weak_spots": 15, "satellite": 15, "water": 15, "pests": 15,
                "plot_problems": 12, "plot_stage": 12, "growth": 12, "spray": 10},
    "harvest": {"yield": 25, "crop_types": 18, "history": 12, "plot_stage": 10, "growth": 10},
    "between": {"history": 20, "soil": 20, "field_outlines": 15, "fertilizer": 10, "bare_ground": 10},
}
_ANSWERABLE = (READY, PARTLY, WORKING)  # cards the season's boost applies to
CHANGED_BOOST = 45  # an answer that changed since the reader last looked comes first, marked new
SEEN_PENALTY = 40  # a question the reader opened in the last day gives way to others
_SITUATION_BOOST = 30
BARE_SHARE_WORTH_ASKING = 0.03  # bare ground on 3% of the photo or more moves its card up
FOR_YOU_COUNT = 6  # cards shown first, the learning card included

# --- Bare ground measurement ---------------------------------------------------

BARE_SAMPLE_LONG_SIDE = 2048  # pixels read on the long side of the photo
BARE_BLOCK_M = 13.0  # bare share is smoothed over blocks this wide on the ground
BARE_SMOOTHED_CUT = 0.62  # an area is bare when this share of its neighbourhood is bare
MIN_PATCH_HA = 0.1  # smaller bare patches are not outlined or counted

MULTISPECTRAL_MIN_BANDS = 5  # RGB photos have 3 bands, 4 with transparency

_GEOD = Geod(ellps="WGS84")


@dataclass(frozen=True)
class BareGround:
    area_ha: float  # total of the outlined patches
    patches: int
    geojson: dict[str, Any]  # one feature per patch, largest first, in WGS84


@dataclass(frozen=True)
class PhotoAnalysis:
    layer_id: str
    look: drone_first_look.FirstLook
    band_count: int
    bounds: list[float]  # WGS84 [west, south, east, north]
    bare: BareGround
    zones: dict[str, Any]  # 3 x 3 zones of the photo in WGS84, named like the first look's zones

    @property
    def camera(self) -> str:
        named = self.look.bands.kind == photo_bands.MULTISPECTRAL  # the file names a near-infrared or red-edge band
        return "multispectral" if named or self.band_count >= MULTISPECTRAL_MIN_BANDS else "colour"

    @property
    def centre(self) -> tuple[float, float]:
        west, south, east, north = self.bounds
        return (west + east) / 2, (south + north) / 2


@dataclass(frozen=True)
class Here:
    """What else is known about the photo's place: how many photos of it, and its plots."""

    photos: int = 1
    # each plot's own facts (field_facts): what the field panel and Sage say of it too
    fields: tuple[field_facts.FieldFacts, ...] = ()
    plots: Optional[drone_plots.PlotSet] = None
    plot_job: Optional[background_jobs.Job] = None
    survey: Optional[drone_vision.Survey] = None  # the vision model's look at each plot
    survey_job: Optional[background_jobs.Job] = None
    # Whether the vision model looks at each plot (DRONE_VISION_SURVEY). Off, `survey` holds no looks
    # (drone_vision.no_looks): crops come from fingerprints and checks, and stage, weeds and problems cannot be told.
    vision_looks: bool = True
    spots: Optional[dict[str, Any]] = None  # bare soil inside plots seen with gaps (GeoJSON), when measured
    spots_job: Optional[background_jobs.Job] = None  # measuring those spots, while it runs
    records: tuple[farm_records.FarmDocument, ...] = ()  # the project's soil reports and harvest records
    # each row of those documents with the plot it belongs to, joined by place and never by a matching number
    linked: tuple[record_links.Linked, ...] = ()
    on_parcels: tuple[dict[str, Any], ...] = ()  # the fields people outlined, where the photo goes by its parcels (record_links.beside_parcels)
    checked: frozenset[int] = frozenset()  # plots whose crop someone checked on the ground (already in `survey`)
    crops_named: Mapping[int, tuple[str, ...]] = field(default_factory=dict)  # the crops they named there, by plot number
    record: Optional[field_checks.Record] = None  # how the model did on those plots
    # How the crop calls agree with the plots people named from the drone pictures (each with its own name hidden):
    # agreement with people's reading of the pictures, not a check in the field.
    picture_record: Optional[field_checks.Record] = None
    # Plots with a kept fingerprint (None: none kept yet; 0: kept, but no plot holds a whole square) and the job
    # making them (running or failed; None when not started) while none are kept. Read only with the looks off:
    # then a plot nobody checked is named from its fingerprint or not at all.
    fingerprinted: Optional[int] = None
    fingerprint_job: Optional[background_jobs.Job] = None
    count_job: Optional[background_jobs.Job] = None  # counting the plots of a sharp photo (plant_finder.ensure_counted)
    # what an AI model saw on the photo when a person asked for a close look, or how that stands; None: none can be taken
    look: Optional[close_look.FieldLook] = None
    # zones inside the fields from a photo with a near-infrared band (photo_context): {"geojson", "zoned", "even",
    # "by", "bare_m2"}; None while not measured, on a colour photo, or on raw camera values
    zones: Optional[dict[str, Any]] = None
    # The photo's satellite view (plants and soil moisture) when a fresh one is kept (satellite_view.ready), and the
    # job making it while none is (running, or failed). The same view Sage puts on the map and the fields read.
    satellite: Optional[satellite_view.View] = None
    satellite_job: Optional[background_jobs.Job] = None
    # What open sources say of the place itself (soil, water used), once read, and the job reading them.
    readings: place_readings.Readings = place_readings.Readings()
    readings_job: Optional[background_jobs.Job] = None
    seed: int = 0  # picks the wording of each question and shuffles the deck; 0 keeps both fixed
    moment: Optional[str] = None  # the moment of the season (crop_calendar.season_moment); None: not weighed
    seen: frozenset[str] = frozenset()  # cards the reader opened in the last day
    changed: frozenset[str] = frozenset()  # cards whose answer changed since the reader last saw the deck


def _to_wgs84(crs: Any) -> Callable[..., Any]:
    return Transformer.from_crs(crs, "EPSG:4326", always_xy=True).transform


def _ground_metres_per_pixel(ds: Any, sample_width: int) -> float:
    west, south, east, north = transform_bounds(ds.crs, "EPSG:4326", *ds.bounds)
    lat = (south + north) / 2
    return _GEOD.inv(west, lat, east, lat)[2] / sample_width


def _smoothed(mask: np.ndarray, block: int) -> np.ndarray:
    """Share of True pixels around each pixel, over blocks of `block` pixels."""
    h, w = mask.shape
    hb, wb = max(1, h // block), max(1, w // block)
    trimmed = mask[:hb * block, :wb * block].astype("float32")
    frac = trimmed.reshape(hb, block, wb, block).mean(axis=(1, 3))
    image = Image.fromarray((frac * 255).astype("uint8")).resize((w, h), Image.BILINEAR)
    return np.asarray(image).astype("float32") / 255


def measure_bare_ground(ds: Any) -> BareGround:
    """Bare patches of at least MIN_PATCH_HA in an RGB photo, outlined in WGS84."""
    factor = max(1, max(ds.width, ds.height) // BARE_SAMPLE_LONG_SIDE)
    rows, cols = max(1, ds.height // factor), max(1, ds.width // factor)
    bands = ds.read(photo_bands.of(ds).red_green, out_shape=(2, rows, cols), resampling=Resampling.average, masked=True)
    nodata = np.ma.getmaskarray(bands).any(axis=0)
    bare_pixels = (grvi(bands[0], bands[1]) < BARE_PIXEL) & ~nodata

    block = max(2, round(BARE_BLOCK_M / _ground_metres_per_pixel(ds, cols)))
    bare_area = (_smoothed(bare_pixels, block) > BARE_SMOOTHED_CUT) & ~nodata

    transform = ds.transform * Affine.scale(ds.width / cols, ds.height / rows)
    to_wgs84 = _to_wgs84(ds.crs)
    patches = []
    for geom, _ in shapes(bare_area.astype("uint8"), mask=bare_area, transform=transform):
        outline = reproject(to_wgs84, shape(geom).simplify(abs(transform.a)))
        area = ground_area.area_ha(outline)
        if area >= MIN_PATCH_HA:
            patches.append((area, outline))
    patches.sort(key=lambda p: p[0], reverse=True)
    features = [
        {"type": "Feature", "geometry": mapping(outline),
         "properties": {"rank": i + 1, "area_ha": round(area, 2), "label": f"Bare patch {i + 1}: {_ha(area)}"}}
        for i, (area, outline) in enumerate(patches)
    ]
    return BareGround(
        area_ha=sum(area for area, _ in patches),
        patches=len(patches),
        geojson={"type": "FeatureCollection", "features": features},
    )


def photo_zones(ds: Any, look: drone_first_look.FirstLook) -> dict[str, Any]:
    """The first look's 3 x 3 zones as WGS84 rectangles, each with its low-green share."""
    to_wgs84 = _to_wgs84(ds.crs)
    features = []
    zones = iter(look.green.zones)
    for i in range(3):
        for j in range(3):
            zone = next(zones)
            x0, y0 = ds.transform * (j * ds.width / 3, i * ds.height / 3)
            x1, y1 = ds.transform * ((j + 1) * ds.width / 3, (i + 1) * ds.height / 3)
            rect = reproject(to_wgs84, box(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
            features.append({"type": "Feature", "geometry": mapping(rect),
                             "properties": {"name": zone.name, "low_share": round(zone.low_share, 3)}})
    return {"type": "FeatureCollection", "features": features}


def _measure_photo(cog_url: str, look: drone_first_look.FirstLook) -> tuple[BareGround, dict[str, Any], list[float]]:
    with rasterio.open(cog_url) as ds:
        bounds = list(transform_bounds(ds.crs, "EPSG:4326", *ds.bounds))
        return measure_bare_ground(ds), photo_zones(ds, look), bounds


# One analysis per photo version; the photo never changes once uploaded.
_CACHE_SIZE = 16
_cache: "OrderedDict[tuple[str, str], PhotoAnalysis]" = OrderedDict()
_locks: dict[tuple[str, str], asyncio.Lock] = {}


async def analyse_layer(conn: Any, layer: dict[str, Any], cog_url: str) -> Optional[PhotoAnalysis]:
    """Measure a drone photo layer (layer_id, name, bounds, metadata with cog_key); None if not an RGB photo."""
    key = (layer["layer_id"], layer["metadata"].get("cog_key") or "")
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        if key in _cache:
            return _cache[key]
        look = await drone_first_look.look_at_layer(conn, layer, cog_url)
        if look is None:
            return None
        bare, zones, bounds = await within(asyncio.to_thread(_measure_photo, cog_url, look), timeout=120)
        analysis = PhotoAnalysis(layer_id=layer["layer_id"], look=look,
                                 band_count=int(layer["metadata"].get("band_count") or 0),
                                 bounds=bounds, bare=bare, zones=zones)
        _cache[key] = analysis
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
        return analysis


# --- Words -------------------------------------------------------------------------

_ha = field_facts.area_said  # a size is worded in one place for every surface


def _pct(share: float) -> str:
    if 0 < share < 0.01:
        return "under 1%"
    return f"{round(share * 100)}%"


def _plot_bare(plot: dict[str, Any]) -> str:
    """A plot's bare soil in whole percent, on the same side of the 'mostly soil' cut as the plot's group."""
    share = plot["bare_share"]
    if 0 < share < 0.01:
        return "under 1%"
    return f"{drone_plots.bare_percent(share, plot['group'] == drone_plots.MOSTLY_SOIL)}%"


def _soil_digits(value: float) -> int:
    """Decimals for about three significant figures: 167, 10.6, 1.44."""
    return 0 if value >= 100 else 1 if value >= 10 else 2


def _camera_label(analysis: PhotoAnalysis) -> str:
    return "Multispectral camera" if analysis.camera == "multispectral" else "Normal colour camera"


# The hard words, explained once, in words anyone can read, with the exact name of what is meant for those who look it up.
# Until 2026-12-22 every answer had up to four versions (farmer, insurer, agronomist, scientist) and seven roles to choose
# from. Four people in five never chose, and read the agronomist's: "mean GRVI 0.061", "scout the north-east". Roger: "our
# goal was to make information easy to be understood and read by everyone".
TERMS: dict[str, dict[str, str]] = {
    "bare_ground": {
        "word": "Bare ground",
        "simple": "Soil with no crop on it that the camera can see. It can be a field just harvested, ready for planting, or "
                  f"left empty this season. Patches smaller than {MIN_PATCH_HA} ha are left out.",
        "why": "It shows quickly which fields are not growing a crop right now, so you know where to go and ask why.",
    },
    "colour_camera": {
        "word": "Normal colour camera",
        "simple": "A camera that sees what your eyes see: red, green and blue.",
        "why": "It shows where the crop is green and where it is not. It cannot see stress that still looks green.",
    },
    "near_infrared": {
        "word": "Near-infrared light",
        "simple": "A light our eyes cannot see. Healthy leaves send a lot of it back; stressed and dying leaves send less.",
        "why": "A special camera that sees it can show trouble before the leaves change colour.",
    },
    "greenness": {
        "word": "Greenness",
        "simple": "How green the photo is at each spot, worked out from its red and green (an index called GRVI).",
        "why": "Less green can mean plants short of water or food, fewer plants, or bare soil.",
    },
    "hectare": {
        "word": "Hectare (ha)",
        "simple": "A square of land 100 metres by 100 metres. A football pitch is about 0.7 ha.",
        "why": "Field sizes, harvests and inputs are usually counted per hectare.",
    },
    "soil_estimate": {
        "word": "Soil estimate",
        "simple": "A guess of the soil's nutrients, 30 m by 30 m and down to 20 cm, made by a computer model for all of Africa "
                  "(iSDAsoil).",
        "why": "It shows what the soil may be short of before you test. A lab test of real samples decides.",
    },
    "vision_model": {
        "word": "AI vision model",
        "simple": "A computer program that looks at a photo and says what it sees, as a person would.",
        "why": "It can look at hundreds of plots in minutes, but it makes mistakes: check a few plots it named before you "
               "rely on it.",
    },
    "ndvi": {
        "word": "NDVI",
        "simple": "A number from the satellite for how much living green leaf covers the ground: near 0 on bare soil, 0.6 and "
                  "more under a full crop.",
        "why": "It rises as a crop fills in and falls when it thins, dries or is harvested, so two dates show which way the "
               "crop is going.",
    },
    "soil_moisture": {
        "word": "Soil moisture",
        "simple": "How wet the soil around the roots is, as a share of the most it can hold, estimated from satellite for "
                  "squares 100 metres wide (FAO's WaPOR).",
        "why": "It shows the level of the season, wet or dry. It is not a reading of one field this week.",
    },
    "water_use": {
        "word": "Water use",
        "simple": "How much water plants and soil give off to the air each day, measured from satellite for squares 100 metres "
                  "wide (FAO's WaPOR).",
        "why": "One millimetre is one litre on each square metre. When it drops while a crop is growing, the crop may be short "
               "of water.",
    },
}


def _terms(ids: list[str]) -> list[dict[str, str]]:
    return [{"id": term_id, "word": TERMS[term_id]["word"], "simple": TERMS[term_id]["simple"], "why": TERMS[term_id]["why"]}
            for term_id in ids]


# --- The cards -------------------------------------------------------------------------

@dataclass(frozen=True)
class _CardDef:
    id: str
    service: int
    questions: tuple[str, ...]  # the same question in other words; the deck's seed picks one
    # Wordings once the farmer's own documents answer it (a lab report, harvest records): before that,
    # "What does the soil test say?" would promise a test nobody has added.
    with_records: tuple[str, ...] = ()
    # Wordings that ask what changed: only while the answer has an earlier look to compare with.
    with_change: tuple[str, ...] = ()

    @property
    def question(self) -> str:
        return self.questions[0]


# In the order a person new to the farm would ask them: the land and what stands on it, how it is doing, what is under it and
# around it, and what comes later. The words are for whoever opens the map: "the crop", never "my crop".
_CARDS = [
    _CardDef("field_outlines", 5, ("How many plots are there, and how big?", "Where are the plots, and how big is each?")),
    _CardDef("plant_count", 7, ("How many plants came up?", "How many plants does each plot hold?")),
    _CardDef("crop_types", 5, ("What is growing in each plot?", "Which crops are planted here, and how much of each?",
                               "How much land is under each crop?")),
    _CardDef("plots_green", 1, ("Which plots are the least green?", "Which plots look paler than their neighbours?",
                                "Where is the crop thinnest right now?")),
    _CardDef("weak_spots", 1, ("Which parts of the crop look weak?", "Is any part of this photo falling behind?")),
    _CardDef("satellite", 1, ("How are the plants and the soil doing, seen from the satellite?",
                              "What does the satellite see over this photo?"),
             with_change=("Is the crop greener or thinner than a few weeks ago?",)),
    _CardDef("bare_ground", 1, ("Which fields are bare right now?", "How much land is not planted yet?")),
    _CardDef("close_look", 1, ("What should someone check on the ground?", "What stands out when you look up close?")),
    _CardDef("plot_problems", 4, ("What problems show from the air?", "Where are gaps, yellow leaves or standing water?",
                                  "Which plots should someone walk to first?")),
    _CardDef("plot_stage", 6, ("Which plots are behind their neighbours?", "Which plots were planted late?",
                               "Is every plot of the same crop at the same stage?")),
    _CardDef("weeds", 9, ("Which plots need weeding first?", "Where are weeds taking over?",
                          "Where should the weeding team go this week?")),
    _CardDef("water", 3, ("How much water is this land using?", "How much water did the crops use these last weeks?")),
    _CardDef("soil", 11, ("Is the soil here acid?", "What is the soil like here?"),
             with_records=("What does the soil test say?", "What does the lab report show?")),
    _CardDef("fertilizer", 2, ("Which zones need more fertilizer?", "Where would fertilizer help most?")),
    _CardDef("pests", 4, ("Where might pests or disease be starting?", "Is anything eating or killing the crop?")),
    _CardDef("growth", 6, ("Is the crop growing on schedule?", "Has the crop grown since the last flight?")),
    _CardDef("yield", 8, ("How much will this field yield?", "What harvest can we expect?")),
    _CardDef("spray", 9, ("Where should we spray, and where not?", "Can we spray less and still protect the crop?")),
    _CardDef("history", 10, ("How did this field do in past seasons?", "Has this land been farmed well before?"),
             with_records=("What did each plot harvest before?", "Which plots harvested least, and why?")),
    _CardDef("learn_camera", 1, ("Is the crop sick, or just less green?", "What can this camera see, and what not?")),
]
_CARD_BY_ID = {card.id: card for card in _CARDS}


def general_questions() -> dict[str, str]:
    """Each card's general question (card id -> question), for reading what people ask (asked_questions)."""
    return {card.id: card.question for card in _CARDS}


def wordings() -> dict[str, tuple[str, ...]]:
    """Every wording of each card's question (card id -> questions), for knowing one that is typed in the chat (card_questions)."""
    return {card.id: (*card.questions, *card.with_records, *card.with_change) for card in _CARDS}


def _asked_here(here: Here) -> list[_CardDef]:
    """The questions of this photo: all of them, without the close look where none can be taken."""
    return [card for card in _CARDS if card.id != "close_look" or (here.look is not None and here.look.state != "off")]


_PLOT_CARDS = ("field_outlines", "plots_green")


def _plot_status(here: Here) -> str:
    if here.plots is not None:
        return READY if here.plots.count else CANT_TELL
    if here.plot_job is not None and here.plot_job.state == "running":
        return WORKING
    return PARTLY


def _no_plot(here: Here) -> Optional[tuple[str, str]]:
    """(why no question that is answered plot by plot has an answer, what a person can do) on a photo without a plot; None
    while there is one, or the plots are still being looked for."""
    plots = here.plots
    if plots is None or plots.count:
        return None
    if plots.taken_off:
        return "Every plot was taken off this photo.", "In Fields you can put one back, or outline a field."
    return "Ingabe found no plot on this photo.", "In Fields you can outline one."


_SURVEY_CARDS = ("crop_types", "plot_problems", "plot_stage", "weeds")
# Cards only the vision model's look at each plot can answer, and that look is switched off: asked about weeds, the model
# said yes to 289 of 290 candidates (2026-10-12). They say what cannot be told yet, and what to do instead: nothing that
# another answer cannot give on every photo either.
_LOOK_ONLY_CARDS = {
    "plot_stage": ("judge how far along each plot is",
                   "Ask when each plot was planted: a plot planted with its neighbours and smaller than them is behind."),
    "weeds": ("tell weeds from young crop", "Walk the plots known to be weedy first."),
    "plot_problems": ("tell yellow leaves, gaps or standing water in each plot",
                      "Walk the land, and look at the leaves and the soil up close."),
}
CANT_TELL_WORDS = "Can't tell yet from this photo."


def _fingerprints_pending(here: Here) -> bool:
    """With the looks off and no plot fingerprinted yet, only the checked plots can be named."""
    return not here.vision_looks and not here.fingerprinted


def _running(job: Optional[background_jobs.Job]) -> bool:
    return job is not None and job.state == "running"


def _names_unchecked(here: Here) -> bool:
    """Whether plots nobody checked can be named from how they look: by the looks or kept fingerprints, or once the
    fingerprints being made are kept."""
    return not _fingerprints_pending(here) or _running(here.fingerprint_job)


def _fingerprint_job_words(here: Here) -> str:
    """With the looks off and no plot fingerprinted yet: where naming the plots from how they look stands."""
    job = here.fingerprint_job
    if here.fingerprinted == 0:
        return (f"No plot holds a whole {crop_fingerprints.SIDE_M:g} m square, so none can be compared by how it "
                "looks.")
    if job is None:
        return "Ingabe has not compared how the plots look yet."
    if job.state == "failed":
        return "Naming plots from their look did not work this time."
    left = job.minutes_left
    if not job.parts_done:
        return "Ingabe is comparing how each plot looks. It takes a few minutes."
    return (f"Ingabe is comparing how each plot looks ({job.parts_done} of {job.parts} plots done"
            + (f", about {left} minute{'s' if left != 1 else ''} left)." if left is not None else ")."))


def _naming_promise(here: Here) -> str:
    """What naming a few plots leads to, said only while it can come true."""
    return (f" Once {crop_fingerprints.MIN_EXAMPLES} plots of a crop are named, Ingabe names the plots that look like "
            "them." if _names_unchecked(here) else "")


def _survey_status(here: Here) -> str:
    if here.survey is None:
        jobs = (here.plot_job, here.survey_job)
    elif not _fingerprints_pending(here):
        return READY
    else:  # the looks are off and no plot has a fingerprint yet: only the checked plots are named
        jobs = (here.fingerprint_job,)
    return WORKING if any(_running(job) for job in jobs) else PARTLY


def countable(analysis: PhotoAnalysis) -> bool:
    """Whether plants are counted on this photo: the counters were taught and tested at certain pixel sizes only."""
    size = analysis.look.resolution_cm
    return analysis.camera == "colour" and size is not None and plant_finder.counts_pixels(round(size / 100, 4))


def counted_by_itself(analysis: PhotoAnalysis) -> bool:
    """Whether every plot is counted without anyone asking (a sharp photo: plant_finder.ensure_counted)."""
    return countable(analysis) and plant_finder.is_sharp(round((analysis.look.resolution_cm or 0) / 100, 4))


def _countable_plots(here: Here) -> list[dict[str, Any]]:
    """The plots small enough to count (the counter refuses a larger one)."""
    return [p for p in here.plots.plots() if p["area_ha"] <= plant_finder.MAX_PLOT_HA] if here.plots is not None else []


def _satellite_stopped(analysis: PhotoAnalysis, here: Here) -> Optional[str]:
    """Why no satellite view is coming for this photo, in plain words; None while one is kept or being made."""
    wide = satellite_view.too_wide(analysis.bounds)
    if wide:
        return wide
    if here.satellite_job is not None and here.satellite_job.state == "failed":
        return "The satellites could not be read for this photo just now."
    return None


def _satellite_preview(analysis: PhotoAnalysis, here: Here) -> str:
    seen = here.satellite
    if seen is None:
        return _satellite_stopped(analysis, here) or "Reading the satellites over this photo: a few minutes the first time."
    said = satellite_view.words(seen)
    plants, soil = said["plants"], said["soil"]
    parts = []
    if plants:
        parts.append(f"{_pct(plants['green'])} of {plants['land']} is green with plants" + {
            "rose": ", and rising", "fell": ", and falling", "steady": ", and steady"}.get(plants["direction"] or "", ""))
    if soil and seen.soil is not None:
        parts.append(f"soil moisture {soil['median']:.0f}% for {satellite_view.period_words(seen.soil.period, seen.today)}")
    return "; ".join(parts) + "."


# Answers read off the photo's red and green: none is given for a photo taken in golden sun (grvi.warm_light).
_COLOUR_CARDS = ("weak_spots", "bare_ground", "plots_green")


def _status(card_id: str, analysis: PhotoAnalysis, here: Here) -> str:
    if card_id in _COLOUR_CARDS and analysis.look.warm_light:
        return CANT_TELL
    if card_id in ("weak_spots", "bare_ground"):
        return READY
    if card_id == "satellite":
        if here.satellite is not None:
            return READY
        return CANT_TELL if _satellite_stopped(analysis, here) else WORKING
    if card_id in _PLOT_CARDS:
        return _plot_status(here)
    if card_id in _LOOK_ONLY_CARDS and not here.vision_looks:
        return CANT_TELL
    if card_id in _SURVEY_CARDS:
        status = CANT_TELL if _no_plot(here) else _survey_status(here)
        # with no crop named on any plot the card asks the reader to name some: that is not an answer yet
        nameless = card_id == "crop_types" and here.survey is not None and all(
            look.main_crop == "unsure" for look in here.survey.looks.values())
        return PARTLY if status == READY and nameless else status
    if card_id == "soil" and farm_records.soil_samples(list(here.records)):
        return READY
    if card_id == "history" and farm_records.harvests(list(here.records)):
        return READY
    if card_id == "history" and here.photos < 2:
        return NEEDS_FLIGHT  # one photo and no harvest records: no past season to show
    if card_id in ("water", "soil") and getattr(here.readings, card_id) is None and _running(here.readings_job):
        return WORKING
    if card_id in ("water", "history", "soil"):
        return PARTLY
    if card_id == "fertilizer":
        if analysis.look.bands.nir is None:
            return NEEDS_CAMERA if analysis.camera == "colour" else TO_BUILD  # extra bands, none named near-infrared
        if here.zones is not None:
            return PARTLY  # zones, and no rate: the rate is the agronomist's
        return WORKING if here.plots is not None and here.plots.count else CANT_TELL
    if card_id == "growth":
        return NEEDS_FLIGHT if here.photos < 2 else TO_BUILD
    if card_id == "plant_count":
        if not countable(analysis):
            return CANT_TELL
        if here.plots is None:  # a count is of one plot: none yet
            return WORKING if _running(here.plot_job) else CANT_TELL
        can = len(_countable_plots(here))
        if can and counted_by_itself(analysis):
            done = sum(1 for f in here.fields if f.plants_said)
            return READY if done >= can else WORKING if _running(here.count_job) else PARTLY
        return PARTLY if can else CANT_TELL
    if card_id == "learn_camera":
        return LEARN
    if card_id == "close_look" and here.look is not None:
        return {"ready": READY, "working": WORKING}.get(here.look.state, PARTLY)
    return TO_BUILD


def _held_back(card_id: str, status: str, analysis: PhotoAnalysis, here: Here) -> Optional[str]:
    """Why a question has no answer on this photo, in words that fit every question the same thing holds back; None
    when it has one, or when Ingabe does not answer it anywhere yet (that is Ingabe's to do, not the photo's)."""
    if status in (NEEDS_CAMERA, LEARN):
        return "This camera sees colour, not what is inside a leaf."
    if status == NEEDS_FLIGHT:
        return "This is the only photo of this place, so there is nothing to compare it with."
    if status != CANT_TELL:
        return None
    if card_id in _COLOUR_CARDS and analysis.look.warm_light:
        return "The photo was taken in warm, low sun, so its colours cannot be judged."
    if card_id in _LOOK_ONLY_CARDS and not here.vision_looks:
        return "Ingabe has no tested way to tell these from a photo yet."
    if card_id == "satellite":
        return _satellite_stopped(analysis, here)
    if card_id == "plant_count" and not countable(analysis):
        return "Ingabe's plant counters have not been tested on photos like this one."
    if (none := _no_plot(here)) is not None:
        return " ".join(none)
    if here.plots is None:
        return _plot_job_words(here.plot_job)
    return "The plots in this photo are too large to count plant by plant."


def _only_wants_a_plot(card_id: str, analysis: PhotoAnalysis, here: Here) -> bool:
    """There is no plot on this photo, and nothing else keeps this question from an answer."""
    none = _no_plot(here)
    return none is not None and _held_back(card_id, _status(card_id, analysis, here), analysis, here) == " ".join(none)


def _later(cards: Sequence[dict[str, Any]], analysis: PhotoAnalysis, here: Here) -> list[dict[str, Any]]:
    """The questions this photo cannot answer, under the reason, said once: seven cards that each read "Can't tell yet"
    told a reader nothing (2026-12-21)."""
    groups: dict[str, list[str]] = {}
    for card in cards:
        why = _held_back(card["id"], card["status"], analysis, here)
        if why is not None:
            groups.setdefault(why, []).append(card["id"])
    return [{"why": why, "cards": ids} for why, ids in groups.items()]


def _plot_job_words(job: Optional[background_jobs.Job]) -> str:
    if job is None:
        return "Ingabe has not looked for the plots in this photo yet."
    if job.state == "failed":
        return "Finding the plots did not work this time."
    left = job.minutes_left
    return ("Finding the plots in this photo" + (f": about {left} minute{'s' if left != 1 else ''} left."
                                                 if left is not None else ". It takes a few minutes."))


def _survey_job_words(here: Here) -> str:
    if here.plots is None:
        return _plot_job_words(here.plot_job) + (" The plots are looked at once found." if here.vision_looks else "")
    job = here.survey_job
    if job is None:
        return "Ingabe's AI vision model has not looked at the plots yet."
    if job.state == "failed":
        return "Looking at the plots did not work this time."
    left = job.minutes_left
    return (f"Ingabe's AI vision model is looking at each plot ({job.parts_done} of {job.parts} done"
            + (f", about {left} minute{'s' if left != 1 else ''} left)." if left is not None else ")."))


def _preview(card_id: str, analysis: PhotoAnalysis, here: Here) -> str:
    look, bare, plots = analysis.look, analysis.bare, here.plots
    if (none := _no_plot(here)) is not None and _only_wants_a_plot(card_id, analysis, here):
        return none[0]
    if card_id in _COLOUR_CARDS and look.warm_light:
        return CANT_TELL_WORDS
    if card_id in _PLOT_CARDS and plots is None:
        return _plot_job_words(here.plot_job)
    if card_id in _LOOK_ONLY_CARDS and not here.vision_looks:
        return CANT_TELL_WORDS
    if card_id in _SURVEY_CARDS:
        if here.survey is None or plots is None:
            return _survey_job_words(here)
        if card_id == "crop_types" and _fingerprints_pending(here) and here.fingerprint_job is not None:
            return _fingerprint_job_words(here)
        return _survey_preview(card_id, plots, here.survey)
    if card_id == "plots_green" and plots is not None:
        least = _least_green(plots)
        if not least:
            return f"{_count(plots.count, 'plot')} found; too few with a crop to compare."
        return f"Of the plots with a crop, {_plots_said(least[:3])} {'is' if len(least) == 1 else 'are'} the least green."
    if card_id == "weak_spots":
        hot = look.green.hotspots
        if hot:
            return f"The {' and '.join(z.name for z in hot)} {'looks' if len(hot) == 1 else 'look'} less green than the rest."
        greenest = look.green.greenest
        return "No part stands out." + (f" The {greenest.name} is greenest." if greenest else "")
    if card_id == "satellite":
        return _satellite_preview(analysis, here)
    if card_id == "close_look" and here.look is not None:
        return _close_look_preview(here.look)
    if card_id == "bare_ground":
        if not bare.patches:
            return f"No bare patches larger than {MIN_PATCH_HA} ha."
        return f"About {_ha(bare.area_ha)} is bare ground, in {_count(bare.patches, 'patch', 'patches')}."
    if card_id == "fertilizer":
        if here.zones is not None:
            return (f"{here.zones['zoned']} field{'s' if here.zones['zoned'] != 1 else ''} split into zones; "
                    "the rate for each is for an agronomist to set.")
        return ("Needs a photo from a special camera, and soil tests of each part of the field." if analysis.camera == "colour"
                else "Zones inside each field, and a file for an agronomist.")
    if card_id == "water":
        if (water := here.readings.water) is not None:
            return f"About {_litres_a_day(water)}, over the last six weeks."
        return _not_read(here, "satellite's figure for this place")
    if card_id == "pests":
        return "Spots that look different, ranked; a leaf close-up names the cause."
    if card_id == "field_outlines" and plots is not None:
        return _outlined_of_the_photo(analysis, plots)
    if card_id == "growth":
        return ("This is the only photo of this place, so there is nothing to compare it with yet."
                if here.photos < 2 else "Height and greenness against the photo before.")
    if card_id == "plant_count":
        if not countable(analysis):
            return "Plants cannot be counted on this photo yet."
        if here.plots is None:
            return "Plants are counted plot by plot, once the plots are found."
        if not _countable_plots(here):
            return f"Every plot here is larger than {plant_finder.MAX_PLOT_HA} ha; outline a smaller field to count."
        if counted_by_itself(analysis):
            return (stand_count.sentence(stand_count.of(here.fields))
                    or ("The plants of each plot are being counted now." if _running(here.count_job)
                        else "The plants of each plot, counted from the photo."))
        counted = [f for f in here.fields if f.plants_said]
        if counted:
            return (f"{counted[0].name}: {counted[0].plants_said}"
                    + (f", and {len(counted) - 1} more counted" if len(counted) > 1 else "") + ". An estimate you can check.")
        return "An estimate, one field at a time, with a ring on each plant; you can check it yourself."
    if card_id == "yield":
        return "A harvest range for each field that narrows through the season."
    if card_id == "spray":
        return "Spray zones and the area to treat. Today: weeds, grass and bush drawn field by field, on request."
    if card_id == "history":
        rows = farm_records.harvests(list(here.records))
        if rows:
            return _harvest_summary(rows)
        return f"{here.photos} photo{'s' if here.photos != 1 else ''} of this place kept so far."
    if card_id == "soil":
        samples = farm_records.soil_samples(list(here.records))
        if samples:
            flagged = [s for _, s in samples if _soil_flags(s)]
            return f"The lab report: {len(flagged)} of {_count(len(samples), 'sample')} {'needs' if len(flagged) == 1 else 'need'} attention."
        if here.readings.soil is None:
            return _not_read(here, "soil estimate for this place")
        acidity = _acidity(here.readings.soil.get("ph"))
        return f"{acidity} A first estimate." if acidity else "A first estimate of the soil here."
    return "This camera sees colour, not health. See what a special camera adds."


def _not_read(here: Here, what: str) -> str:
    return f"Reading the {what}." if _running(here.readings_job) else f"The {what} could not be read just now. Open this to try again."


def _has_records(card_id: str, here: Here) -> bool:
    """Whether the farmer's documents answer this card (soil: lab samples; history: harvests)."""
    records = list(here.records)
    if card_id == "soil":
        return bool(farm_records.soil_samples(records))
    if card_id == "history":
        return bool(farm_records.harvests(records))
    return False


def _wording(definition: _CardDef, here: Here) -> str:
    """The question in the wording the seed picks (the first when the seed is 0). A card answered from the farm's own
    documents asks about them."""
    if definition.with_records and _has_records(definition.id, here):
        words = definition.with_records
    else:
        words = definition.questions
    plants = here.satellite.plants if here.satellite is not None else None
    if definition.with_change and plants is not None and plants.change is not None:
        words = (*words, *definition.with_change)
    if not here.seed:
        return words[0]
    return words[(here.seed + zlib.crc32(definition.id.encode())) % len(words)]


def has_result(answer: dict[str, Any]) -> bool:
    """Whether an answer says something of this photo, not only what it waits for or how to ask. "Partly ready" is both: soil and
    water have their reading then or have none, and every other card in that state has no answer of its own yet."""
    if answer["status"] in (PARTLY, WORKING):
        return answer["id"] == "water" and bool(answer["facts"]) or answer["id"] == "soil" and len(answer["how_sure"]["because"]) > 1
    return answer["status"] in (READY, LEARN)


def _card(card_id: str, analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    definition = _CARD_BY_ID[card_id]
    status = _status(card_id, analysis, here)
    # nothing is known until a person asks for it, who must be one who may change this map
    must_ask = card_id == "close_look" and status == PARTLY
    return {
        "id": card_id,
        "service": definition.service,
        "service_name": SERVICES[definition.service],
        "question": _wording(definition, here),
        "preview": _preview(card_id, analysis, here),
        "status": status,
        "status_label": STATUS_LABELS[status],
        "new": card_id in here.changed and not must_ask,  # its answer changed since the reader last looked
        "must_ask": must_ask,
    }


SHUFFLE_POINTS = 30  # with a seed, each card gets up to this many extra points at random, so the deck changes


def _score(card: dict[str, Any], analysis: PhotoAnalysis, here: Here) -> float:
    score: float = _BASE_SCORE[card["status"]]
    if card["status"] in _ANSWERABLE:  # the season never lifts a question Ingabe cannot answer yet
        score += _SEASON_BOOST.get(here.moment or "", {}).get(card["id"], 0)
    if card["new"]:
        score += CHANGED_BOOST
    if card["id"] in here.seen:
        score -= SEEN_PENALTY
    if here.seed:
        score += random.Random(f"{here.seed}:{card['id']}").uniform(0, SHUFFLE_POINTS)
    look_area = analysis.look.area_ha
    bare_share = analysis.bare.area_ha / look_area if look_area and not analysis.look.warm_light else 0.0
    if card["id"] == "bare_ground" and bare_share >= BARE_SHARE_WORTH_ASKING:
        score += _SITUATION_BOOST
    if card["id"] == "weak_spots" and analysis.look.green.hotspots:
        score += _SITUATION_BOOST
    return score


def _least_green(plots: drone_plots.PlotSet) -> list[dict[str, Any]]:
    """The least green fifth of the plots, least green first."""
    least = [p for p in plots.plots() if p["group"] == drone_plots.LEAST_GREEN]
    return sorted(least, key=lambda p: p["greenness"])


def _plot_name(plot: dict[str, Any]) -> str:
    """A plot in a list of plots ("plots 3, 5 and 9"): the reader's own name for it when it has one, else its number, or
    "Field 7" for a field they outlined among the plots Ingabe found."""
    return field_facts.own_name(plot) or (f"Field {plot['field']}" if plot.get("field") else plot.get("parcel_name") or str(plot["number"]))


def _plots_said(plots: Sequence[dict[str, Any]]) -> str:
    """Plots as a sentence names them: "plots 5, 3 and 1", "plot 5"; and each in full, "plot 5, Field 1 and plot 3", when
    a field a person outlined is among them."""
    names = [_plot_name(p) for p in plots]
    if any(p.get("field") for p in plots):
        return _listed([f"plot {name}" if name.isdigit() else name for name in names])
    return ("plot " if len(names) == 1 else "plots ") + _listed(names)


def _listed(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _plot_label(plot: dict[str, Any]) -> str:
    """How a plot is named on its label on the photo: as the field panel and Sage name it, so a field a person outlined
    is "Field 7" everywhere."""
    return field_facts.name_of(plot)


def statuses(analysis: PhotoAnalysis, here: Here) -> dict[str, str]:
    """Each card's status now (for card_memory: what changed since the reader last looked)."""
    return {card.id: _status(card.id, analysis, here) for card in _asked_here(here)}


def _count(n: int, thing: str, more: Optional[str] = None) -> str:
    """'1 plot', '2 plots'; with what more than one is called, '1 patch', '2 patches'."""
    return f"{n} {thing if n == 1 else more or thing + 's'}"


def _by_parcel(here: Here) -> bool:
    return here.plots is not None and here.plots.by_parcel


def build_deck(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    """The photo's summary, the cards to show first, and every card grouped by service."""
    deck = _deck(analysis, here)
    return parcel_words.of_parcels(deck) if _by_parcel(here) else deck


def _deck(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    cards = [_card(card.id, analysis, here) for card in _asked_here(here)]
    learn = next(card for card in cards if card["status"] == LEARN)
    ranked = sorted((card for card in cards if card is not learn),
                    key=lambda card: _score(card, analysis, here), reverse=True)
    steady = dataclasses.replace(here, seed=0, seen=frozenset())
    in_order = sorted(cards, key=lambda card: _score(card, analysis, steady), reverse=True)
    look = analysis.look
    summary = [f"About {_ha(look.area_ha)}" if look.area_ha is not None else None, _camera_label(analysis),
               f"detail of {look.resolution_cm:.1f} cm" if look.resolution_cm is not None else None]
    return {
        "photo": {
            "summary": " · ".join(part for part in summary if part),
            "layer_id": analysis.layer_id,
            "name": look.layer_name,
            "place": look.place,
            "area_ha": look.area_ha,
            "resolution_cm": look.resolution_cm,
            "camera": analysis.camera,
            "camera_label": _camera_label(analysis),
            "bounds": analysis.bounds,
            "photos_here": here.photos,
        },
        "moment": here.moment,
        "for_you": ranked[:FOR_YOU_COUNT - 1] + [learn],
        # every question, best first, in an order that stays put: not shuffled by the day, and a question that was
        # opened keeps its place (the drawer's list: a reader finds it where they left it)
        "order": [card["id"] for card in in_order],
        "later": _later(in_order, analysis, here),
        "ask_sage": _deck_asks(analysis, here),
        "seed": here.seed,
        # the roles to choose from were here until 2026-12-22; a tab left open since then reads the list and would break
        # without one. To remove in January 2027.
        "audiences": [],
        "services": [
            {"service": number, "name": name, "cards": [card for card in cards if card["service"] == number]}
            for number, name in SERVICES.items()
        ],
    }


# --- The answers -----------------------------------------------------------------------

def _answer(card_id: str, analysis: PhotoAnalysis, here: Here, *, what: str, why: str, todo: str,
            how_sure: dict[str, Any], terms: list[str],
            overlay: Optional[dict[str, Any]] = None, facts: Optional[list[dict[str, str]]] = None,
            items: Optional[list[dict[str, Any]]] = None, downloads: Optional[list[dict[str, str]]] = None,
            progress: Optional[dict[str, Any]] = None,
            upload: Optional[dict[str, str]] = None, field_check: Optional[dict[str, Any]] = None,
            plot_list: Optional[dict[str, Any]] = None, put_right: Optional[dict[str, Any]] = None,
            look: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """One answer. items: places to go, each with a point; progress: set while the answer is still being worked
    out; field_check: plots the reader can say the real crop of; plot_list: the plots drawn on the photo as a list
    beside it; put_right: what a person can correct in those plots; look: what the close look saw, or how it stands."""
    card = _card(card_id, analysis, here)
    return {**card, "what": what, "why": why, "todo": todo, "how_sure": how_sure,
            "overlay": overlay, "facts": facts or [], "terms": _terms(terms),
            "items": items or [], "downloads": downloads or [], "progress": progress,
            "upload": upload, "field_check": field_check, "plot_list": plot_list, "put_right": put_right, "look": look}


def _weak_spots(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    green = analysis.look.green
    hot = green.hotspots
    zone_features = analysis.zones["features"]
    if hot:
        names = [z.name for z in hot]
        pale = " and ".join(f"{_pct(z.low_share)} of the {z.name}" for z in hot)
        what = (f"The {' and '.join(names)} of the photo {'looks' if len(hot) == 1 else 'look'} less green than the rest: {pale} "
                f"is pale or bare, against {_pct(green.low_share)} of the whole photo.")
        todo = f"Walk to the {names[0]} part first and look at the leaves and the soil."
        shown = [f for f in zone_features if f["properties"]["name"] in names]
        overlay = {"kind": "attention", "legend": "Less green than the rest",
                   "geojson": {"type": "FeatureCollection", "features": shown}}
    else:
        greenest = green.greenest
        what = (f"No part of the photo stands out: what is pale or bare is spread over it ({_pct(green.low_share)} of the photo)."
                + (f" The {greenest.name} is the greenest part." if greenest else ""))
        todo = ("Nothing to chase first. Use the bare-ground question to find empty fields.")
        shown = [f for f in zone_features if greenest and f["properties"]["name"] == greenest.name]
        overlay = ({"kind": "good", "legend": "Greenest part of the photo",
                    "geojson": {"type": "FeatureCollection", "features": shown}} if shown else None)
    why = ("Less green can mean plants short of water or food, fewer plants, or bare soil. Roofs and roads "
           "are not green either.")
    how_sure = _how_sure("medium", [
        "Measured from colour: greenness, not health",
        "Not checked on the ground",
        "Roofs, roads and paths count as pale or bare",
    ], "Check one weak part on foot and mark what you see.")
    return _answer("weak_spots", analysis, here, what=what, why=why, todo=todo, how_sure=how_sure,
                   terms=["greenness", "colour_camera"], overlay=overlay)


def _warm_light(card_id: str, analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    return _answer(
        card_id, analysis, here, what=f"{CANT_TELL_WORDS} {drone_first_look.WARM_LIGHT_SAID}",
        why="A standing crop would be called bare ground, and a healthy field pale.",
        todo="Outline a field on the photo to get its size, or ask about the satellite's greenness for this place.",
        how_sure=_how_sure("low", ["Not answered: the light of this photo is too warm to judge by colour"], None),
        terms=["colour_camera"])


def _bare_ground(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    bare, area = analysis.bare, analysis.look.area_ha
    if not bare.patches:
        what = f"No bare patches larger than {MIN_PATCH_HA} ha in this photo."
        overlay = None
    else:
        of_photo = f" of the {_ha(area)} in this photo" if area is not None else ""
        what = f"About {_ha(bare.area_ha)}{of_photo} is bare ground right now, in {_count(bare.patches, 'patch', 'patches')}, outlined on the photo."
        overlay = {"kind": "bare", "legend": "Bare ground right now", "geojson": bare.geojson}
    why = ("Bare now can mean just harvested, ready to plant, or not planted this season. One photo cannot tell which, nor a "
           "crop that was lost from one never planted: an earlier photo or the planting records can.")
    todo = "Tap a patch to see its size. Walk to the largest ones and note which it is."
    how_sure = _how_sure("medium", [
        "Measured from colour only",
        "Not checked on the ground",
        "The cut between bare and green was checked by eye on one photo",
    ], "Mark what you find at 3 patches.")
    return _answer("bare_ground", analysis, here, what=what, why=why, todo=todo, how_sure=how_sure,
                   terms=["bare_ground", "hectare", "colour_camera"], overlay=overlay)


def _no_close_look(state: str) -> tuple[str, str, str]:
    """While there is no close look to read, by how it stands: (its line in the list, what it says when opened, what to do)."""
    who = close_look.LOOKED_BY
    if state == "working":
        return (f"{who} is looking at this photo. It takes a few minutes.",
                f"{who} is looking at this photo now. It takes a few minutes, and goes on if you leave this page.",
                "Come back in a few minutes.")
    if state == "failed":
        stopped = "The close look did not work this time."
        return stopped, stopped, "Ask for it again."
    if state == "spent":
        no_more = "Ingabe has taken all the close looks it can for today."
        return no_more, f"{no_more} Ask again tomorrow.", "Ask again tomorrow."
    return (f"{who} can look for it when someone asks.",
            f"Nobody has asked for this yet. {who} can look at the whole photo and, up close, at up to "
            f"{close_look.SQUARES} places of it.", "Ask for a close look.")


def _close_look_preview(look: close_look.FieldLook) -> str:
    if look.result is None:
        return _no_close_look(look.state)[0]
    things, places = len(close_look.to_check(look.result)), len(look.result["squares"])
    if not things:
        return "Nothing stood out."
    return f"{_count(things, 'thing')} to check" + (f", and {_count(places, 'place')} seen up close." if places else ".")


def _close_look(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    """What an AI model would have someone check on the ground, with the places it saw up close. Until 2026-12-22 what there
    was to check was shown nowhere, and the places were numbered circles on the map beside the numbers of the plots."""
    state, result = (here.look.state, here.look.result) if here.look is not None else ("none", None)
    href, who = f"/api/layer/{analysis.layer_id}/close-look", close_look.LOOKED_BY
    why = ("It points at what the measurements miss: soil washing away, a worn track, a roof that is gone, plants that look "
           "different.")
    if result is None:
        _, what, todo = _no_close_look(state)
        return _answer(
            "close_look", analysis, here, what=what, why=why, todo=todo,
            how_sure=_how_sure("low", ["Not looked at yet"], None), terms=[],
            look={"state": state, "href": href, "checks": [], "places": []})
    checks, squares = close_look.to_check(result), result["squares"]
    side = f"{close_look.SQUARE_M:.0f}"
    seen = f" and, up close, at {_count(len(squares), 'place')} of {side} by {side} metres" if squares else ""
    return _answer(
        "close_look", analysis, here,
        what=((f"{_count(len(checks), 'thing')} to check on the ground." if checks
               else "Nothing stood out that someone should go and check.")
              + f" {who}, an AI, looked at the whole photo{seen}."),
        why=why,
        todo=("Start with the one nearest to you, and see for yourself what is there." if checks else "Nothing to chase first."),
        how_sure=_how_sure("low", ["An AI model's reading of the photo: nothing here is measured or counted",
                                   "Nobody has checked these on the ground",
                                   *(f"It could not tell: {thing}" for thing in close_look.could_not_tell(result))],
                           "Go and see what is there."),
        terms=[],
        # lettered, because the plots on the same land are numbered
        look={"state": state, "href": href, "checks": checks, "places": [
            {"mark": mark, "name": f"Place {mark}", "lon": square["lon"], "lat": square["lat"],
             "ground": close_look.ground_of(square), "picture": f"{href}/squares/{square['n']}.jpg",
             "said": close_look.seen_in(square)}
            for mark, square in zip(string.ascii_uppercase, squares)]})


def _acidity(ph: Optional[dict[str, Any]]) -> Optional[str]:
    """Whether the soil is acid, said for sure only when the whole likely range says so; None without a range."""
    value, likely = (ph or {}).get("value"), (ph or {}).get("likely_range")
    if value is None or not likely:
        return None
    acid = "The soil here is probably acid" if likely[1] < SOIL_GUIDE["ph"] else (
        "The soil here is probably not acid" if likely[0] >= SOIL_GUIDE["ph"] else "The soil here may be acid")
    return f"{acid}: pH about {value:.1f}."


def _soil_said(ph: Optional[dict[str, Any]]) -> str:
    """The estimate in words, with where it is for and what it cannot say."""
    where = "in the middle of this photo, in the top 20 cm"
    acidity = _acidity(ph)
    if acidity is None:
        return f"This is a first estimate of the soil {where}."
    return f"{acidity} This is a first estimate {where}; only a lab test says how much lime or fertilizer it needs."


def _soil(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    """What the estimate of this place says: whether the soil is acid. The figures go with how sure it is: until
    2026-12-22 the question was "What is this soil likely short of?" and a table gave nitrogen, phosphorus and potassium
    with not a word on whether they are little or much. No guide fits these estimates yet: Rwanda's own trials set the
    limit for phosphorus at 6 to 9 ppm by another lab method (Bray I; the estimates follow Mehlich 3), and phosphorus is
    among the figures the map is least sure of."""
    props = here.readings.soil or place_readings.soil(*analysis.centre, date.today()) or {}
    figures = []
    for key, name in place_readings.SOIL.items():
        entry = props.get(key) or {}
        if entry.get("value") is None:
            continue
        unit = f" {entry['unit']}" if entry.get("unit") else ""
        digits = _soil_digits(entry["value"])
        value = f"{entry['value']:.{digits}f}{unit}"
        if entry.get("likely_range"):
            low, high = entry["likely_range"]
            value += f" (likely {low:.{digits}f}-{high:.{digits}f})"
        figures.append(f"{name}: {value}")
    what = _soil_said(props.get("ph")) if figures else "The soil estimate could not be read right now. Try again in a moment."
    return _answer(
        "soil", analysis, here, what=what,
        why="Many crops grow poorly in acid soil, and lime can put that right.",
        todo=("Take soil samples where the land looks different, and have a lab test them. Add the lab's report here and "
              "Ingabe reads its figures."),
        how_sure=_how_sure("low", [
            "Worked out by a computer model for all of Africa, in squares of 30 metres: nobody measured the soil here",
            *figures,
            *(["Whether that is enough depends on the crop and on the lab's own scale, so it is not judged here"] if figures else []),
        ], "A lab test of samples from this land."),
        terms=["soil_estimate"])


def _water(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    water = here.readings.water or place_readings.water(*analysis.centre, date.today())
    facts = []
    if water is not None:
        what = (f"The crops and soil here used about {_litres_a_day(water)}, over the last six weeks. It is one figure for the "
                "land around this photo: it cannot show a dry patch in a field.")
        facts = [{"label": "Water used", "value": f"{water.mm_a_day:.1f} mm a day"},
                 {"label": "Weeks", "value": f"{water.start.day} {water.start:%b} to {water.end.day} {water.end:%b %Y}"}]
    else:
        what = "There is no satellite reading of water use for this place yet."
    return _answer(
        "water", analysis, here, what=what,
        why="A growing crop that uses less water than before can be short of it.",
        todo="Compare it with the rain of the same weeks, or with when the field was watered.",
        how_sure=_how_sure("low", [
            "The satellite sees squares of 100 metres: this is the area, not each field",
            "Estimated from satellite pictures and the weather (FAO's WaPOR), not measured on the ground",
        ], "The rain and the watering of the same weeks, written down."),
        terms=["water_use"], facts=facts)


def _litres_a_day(water: place_readings.Water) -> str:
    """Water use as anyone can picture it: a millimetre is a litre on each square metre."""
    return f"{water.mm_a_day:.1f} litres of water a day on each square metre"


SATELLITE_ON_MAP = "Show it on the map"  # the first question for Sage on the satellite card: it puts plants on


def _satellite(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    """What the satellite sees of the plants and the soil: the sentences are satellite_view's own, the ones Sage says when it
    puts plants on the map; nothing is measured or worded again here. Words come first, then the figures; the
    index behind them (NDVI) is under "More about this answer"."""
    seen = here.satellite
    if seen is None:
        stopped = _satellite_stopped(analysis, here)
        return _answer(
            "satellite", analysis, here,
            what=stopped or ("Ingabe is reading the satellites over this photo: it can take a few minutes the first "
                             "time. This fills in by itself."),
            why="The satellite passes every few days, so it shows which way the crop is going between two flights.",
            todo=("Keep the photo open, or come back later: the view is kept once made." if not stopped
                  else "Check where this photo sits on the map, or add it again with its position."
                  if stopped == satellite_view.NOT_A_BOX
                  else "Ask about a smaller photo: this one is wider than one farm." if satellite_view.too_wide(analysis.bounds)
                  else "Open this question again to try once more."),
            how_sure=_how_sure("low", ["Not answered yet"], None), terms=["ndvi", "soil_moisture"],
            progress=None if stopped else {"done": 0, "parts": 1, "minutes_left": None})
    said = satellite_view.words(seen)
    plants, soil = said["plants"], said["soil"]
    told: list[Optional[str]] = []
    facts, because = [], []
    if plants:
        green = plants["parts"]["green"]
        if plants["land"] == satellite_view.THIS_LAND:  # the other says itself whose view it is
            green = f"Seen from the satellite, {green[0].lower()}{green[1:]}"
        told += [green, plants["parts"].get("change")]
        shares = [(name, plants[key]) for name, key in (("Green with plants", "green"), ("Thin plants", "thin"),
                                                        ("Bare soil", "bare")) if plants[key]]
        facts += [{"label": name, "value": _pct(share)} for name, share in shares] if len(shares) > 1 else []
        facts.append({"label": "Plants seen", "value": ", ".join(plants["seen_said"][:2])
                      + ("; the rest earlier" if len(plants["seen_said"]) > 2 else "")})
        because += [caution.rstrip(".") for caution in plants["care"]]
        because += [f"The satellite sees squares of {satellite_view.SQUARE_M} metres: each mixes whatever is in it, and roofs and "
                    "paths count as thin or bare", plants["parts"]["number"].rstrip(".")]
    told.append(said["together"] or (soil["parts"].get("year") if soil else None))  # "together" says how wet the soil is
    if soil and seen.soil is not None:
        when = satellite_view.period_words(seen.soil.period, seen.today)
        facts.append({"label": "Soil moisture", "value": f"{soil['median']:.0f}% for {when}"})
        if soil["position"] is not None:
            facts.append({"label": "Over the past year", "value": f"{seen.soil.year_low:.0f}% to {seen.soil.year_high:.0f}%"})
        because.append(f"Soil moisture is a satellite estimate by the FAO, in squares of {satellite_view.SOIL_SQUARE_M} metres. "
                       + soil["parts"]["limits"].rstrip("."))
        if "first" in soil["parts"]:
            because.append(soil["parts"]["first"].rstrip("."))
    with_figure = sum(1 for f in here.fields if f.satellite_said and not f.satellite_mixed)
    mixed = sum(1 for f in here.fields if f.satellite_mixed)
    if with_figure < len(here.fields):  # a plot is too small for one more often than not
        because.append((f"{with_figure or 'None'} of the {len(here.fields)} plots {'has' if with_figure < 2 else 'have'} a satellite "
                        f"figure of {'its' if with_figure < 2 else 'their'} own: " if len(here.fields) > 1 else
                        "The plot has no satellite figure of its own: ") +
                       f"it takes {satellite_view.FIELD_SQUARES} whole squares inside the plot")
    if mixed:
        because.append(("The plot's figure is" if len(here.fields) == 1 else f"The figure of {mixed} smaller plots is" if mixed > 1 else
                        "The figure of 1 smaller plot is") + f" {satellite_view.MIXED_SAID}")
    because.append("Not checked on the ground")
    why = ("Greenness from the satellite rises as a crop fills in and falls when it thins, dries or is harvested. The "
           "soil's moisture shows whether that comes in a wet or a dry part of the year.")
    todo = f"Tap \"{SATELLITE_ON_MAP}\" below" + (", and walk first to where it is least green." if plants else ".")
    return _answer("satellite", analysis, here, what=" ".join(part for part in (*told, *said["missing"]) if part), why=why, todo=todo,
                   how_sure=_how_sure("medium", because, "Walk to one green place and one thin one, and look again after the "
                                                         "satellite's next clear pass."),
                   terms=["ndvi", "soil_moisture"], facts=facts)


def _photo_outline(analysis: PhotoAnalysis) -> dict[str, Any]:
    west, south, east, north = analysis.bounds
    return {"kind": "outline", "legend": "This photo",
            "geojson": {"type": "FeatureCollection", "features": [
                {"type": "Feature", "geometry": mapping(box(west, south, east, north)), "properties": {}}]}}


def _plots_pending(card_id: str, analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    """A plot card while the plots are still being found, or after finding them failed."""
    job = here.plot_job
    failed = job is not None and job.state == "failed"
    progress = None if job is None or failed else {
        "done": job.parts_done, "parts": job.parts, "minutes_left": job.minutes_left}
    return _answer(
        card_id, analysis, here,
        what=_plot_job_words(job) + ("" if failed else " This fills in by itself."),
        why="Every answer can then be given plot by plot, each with its own size, greenness and bare ground.",
        todo=("Open this question again to try once more." if failed
              else "Keep the photo open, or come back later: the plots are kept once found."),
        how_sure=_how_sure("low", ["Not answered yet"], None),
        terms=["hectare"], overlay=_photo_outline(analysis), progress=progress)


def _without_plots(card_id: str, analysis: PhotoAnalysis, here: Here, none: tuple[str, str]) -> dict[str, Any]:
    """A card that is answered plot by plot, on a photo without a plot (_no_plot). In Fields the plots taken off are still
    there to put back."""
    return _answer(
        card_id, analysis, here, what=none[0], why="This is answered plot by plot, so it needs one plot at least.",
        todo=none[1], how_sure=_how_sure("low", ["Not answered: there is no plot to answer it for"], None), terms=[],
        overlay=_photo_outline(analysis),
        put_right=_put_right(analysis, here, here.plots) if card_id == "field_outlines" and here.plots is not None else None)


def _plot_downloads(analysis: PhotoAnalysis) -> list[dict[str, str]]:
    base = f"/api/layer/{analysis.layer_id}/plots"
    return [{"label": "Excel table", "href": f"{base}.xlsx"},
            {"label": "Shapefile", "href": f"{base}.zip"},
            {"label": "GeoJSON", "href": f"{base}.geojson"}]


def _reaching_said(plots: drone_plots.PlotSet) -> str:
    """The parcels that only reach onto the photo: too little of them is seen to answer for them."""
    more = plots.geojson.get("reaching") or 0
    return f" {more} more {'reaches' if more == 1 else 'reach'} onto its edge by less than half and {'is' if more == 1 else 'are'} left out." if more else ""


# What a parcel's figures hold besides its crop, said with every answer that this changes.
PARCEL_IS_LAND = "A parcel is measured whole, with the houses, paths and trees on it"
PARCEL_LINES = (f"The lines are the land register's. They can lie about {registered_parcels.LINES_M:g} m off on the photo, which matters most "
                "for the smallest parcels")


def _plot_source(plots: drone_plots.PlotSet) -> str:
    return (f"The lines were drawn by a computer model ({drone_plots.FIELD_MODEL_NAME}) that read the photo at "
            f"{plots.read_m_per_px:g} m a pixel" + ("; the lines a person drew or moved are theirs" if plots.version else ""))


def _outlined_of_the_photo(analysis: PhotoAnalysis, plots: drone_plots.PlotSet) -> str:
    """How much of the photo the plots cover. On Murambi they were 0.86 of 2.9 ha, and "17 plots" alone read as every
    plot there is (2026-12-21)."""
    area = analysis.look.area_ha
    return (f"{_count(plots.count, 'registered parcel' if plots.by_parcel else 'plot')}: {_ha(plots.total_ha)} "
            + (f"of the {_ha(area)} in this photo." if area is not None else "in all."))


def _plot_rows(analysis: PhotoAnalysis, here: Here, plots: drone_plots.PlotSet) -> list[dict[str, Any]]:
    """The plots as the list beside the map shows them, the largest first: each with its size, what else is known of it,
    and, for a plot Ingabe found, what a person can put right."""
    largest = max((field_facts.land_ha(p) for p in plots.plots()), default=0.0)
    facts = {f.number: f for f in here.fields}
    rows = []
    for p in sorted(plots.plots(), key=lambda p: -field_facts.land_ha(p)):
        known = facts.get(p["number"]) or field_facts.FieldFacts(p["number"], _plot_label(p), field_facts.land_ha(p), field_facts.size_of(p))
        counting = _running(here.count_job) and known.plants_said is None and p["area_ha"] <= plant_finder.MAX_PLOT_HA
        more = [field_facts.in_a_row(known), "plants being counted…" if counting else ""]
        rows.append({
            "number": p["number"], "name": _plot_label(p), "share": round(field_facts.land_ha(p) / largest, 3) if largest else 0.0,
            "rate": None, "value": known.area_said, "more": " · ".join(part for part in more if part), "counting": counting,
            "facts": field_facts.for_card(known, here.crops_named.get(p["number"], ())),
            "own_name": field_facts.own_name(p), "field_id": p.get("kept_id"),
            "line_moved": _line_moved(p), "size_note": _size_note(p), "upi": p.get("parcel"),
            "called": f"Parcel {p['parcel_name']}" if p.get("parcel") else f"Plot {p['number']}"})
    return rows


def _line_moved(plot: dict[str, Any]) -> bool:
    """A person moved the line of this plot Ingabe found; their own field has their line from the start."""
    return plot.get("line") == "yours" and not plot.get("field")


def _size_note(plot: dict[str, Any]) -> Optional[str]:
    """What a person's hand has done to a plot's size, for its card: the line is theirs, or some of its land is in another. Of a
    registered parcel: how much of it the photo shows, where that is not all of it."""
    if plot.get("parcel"):
        said = field_facts.part_said(plot)
        return said[0].upper() + said[1:] if said else None
    said = ["line drawn by hand"] if _line_moved(plot) else []
    if plot.get("pieces", 1) > 1:
        said.append(f"in {plot['pieces']} pieces")
    if plot.get("gave_to"):
        said.append(f"without the land in {_listed(plot['gave_to'])}")
    note = ", ".join(said)
    return note[0].upper() + note[1:] if note else None


def _of_land(analysis: PhotoAnalysis, plots: drone_plots.PlotSet) -> str:
    """Where what a person says of a plot is sent. It names the kind of land they see: Plot 3 and Parcel 3 are two pieces of land."""
    return f"/api/layer/{analysis.layer_id}/{'parcels' if plots.by_parcel else 'plots'}/{{number}}"


def _put_right(analysis: PhotoAnalysis, here: Here, plots: drone_plots.PlotSet) -> dict[str, Any]:
    """What a person can put right in the plots, and where it is sent (plot_corrections)."""
    return {"href": _of_land(analysis, plots), "lines": field_taps.enabled() and not plots.by_parcel,
            "crops": field_checks.options(), "most_crops": field_checks.MAX_CROPS,
            "counted_by_itself": counted_by_itself(analysis),
            "counting": _running(here.count_job),
            "taken_off": [{"number": n, "name": drone_plots.called_off(plots, n)} for n in plots.taken_off]}


def _field_outlines(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    plots = here.plots
    if plots is None:
        return _plots_pending("field_outlines", analysis, here)
    areas = sorted(field_facts.land_ha(p) for p in plots.plots())
    what = _outlined_of_the_photo(analysis, plots) + (_reaching_said(plots) if plots.by_parcel else
                                                      " The rest is homes, paths, trees and plots not outlined yet.")
    if len(areas) > 1:
        what += f" Half the plots are smaller than {field_facts.sizes_said(areas)[len(areas) // 2]}."
    sizes = {"columns": ["", "Size"], "apart": [], "rows": _plot_rows(analysis, here, plots)}
    told = {facts.number: field_facts.said(facts) for facts in here.fields}  # one line a field, as on every surface
    features = [{**f, "properties": {**f["properties"],
                                     "label": told.get(f["properties"]["number"])
                                     or f"{_plot_label(f['properties'])} · {field_facts.size_of(f['properties'])}"}}
                for f in plots.geojson["features"]]
    because = ["Some plots are missed or joined, mostly where neighbours look alike",
               "Checked by eye on one photo, not against surveyed edges", "Sizes are measured from the lines",
               _plot_source(plots)]
    why = "Every answer can then be given plot by plot, each with its own size."
    todo = ("Check the outlines of plots you know. Where one is not right, open Fields and pick the plot: you can move its "
            "line, or take it off when it is no field. Where one is missing, outline it there. Every answer then follows you.")
    if plots.by_parcel:
        because = [PARCEL_LINES, PARCEL_IS_LAND, "The sizes are the land register's, where the whole parcel is on the photo"]
        todo = ("Tap a parcel to see what is known of it. In Fields you can say what grows on it, or take it off when it is no farm "
                "land. To follow one crop on it, outline that field.")
    return _answer(
        "field_outlines", analysis, here, what=what, why=why, todo=todo,
        how_sure=_how_sure("medium", because, "Walk the edges of a few plots with a phone GPS and compare."),
        terms=["hectare"], downloads=_plot_downloads(analysis),
        overlay={"kind": "plots", "legend": "Registered parcels" if plots.by_parcel else "Plots, numbered from the north-west",
                 "geojson": {"type": "FeatureCollection", "features": features}},
        plot_list=sizes, put_right=_put_right(analysis, here, plots))


def _plots_green(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    plots = here.plots
    if plots is None:
        return _plots_pending("plots_green", analysis, here)
    least = _least_green(plots)
    with_crop = [p for p in plots.plots() if p["group"] in (drone_plots.LEAST_GREEN, drone_plots.BETWEEN,
                                                            drone_plots.GREENEST)]
    soil = [p for p in plots.plots() if p["group"] == drone_plots.MOSTLY_SOIL]
    group_label = {drone_plots.LEAST_GREEN: "least green", drone_plots.GREENEST: "greenest",
                   drone_plots.BETWEEN: "in between", drone_plots.MOSTLY_SOIL: "mostly soil showing",
                   drone_plots.UNKNOWN: "not measured"}

    features = [{**f, "properties": {**(p := f["properties"]),
                                     "label": f"{_plot_label(p)} · {field_facts.size_of(p)} · {group_label[p['group']]}"}}
                for f in plots.geojson["features"]]
    for f in features:
        if f["properties"]["group"] == drone_plots.LEAST_GREEN:
            f["properties"]["badge"] = "Pale"
    overlay = {"kind": "plot_groups", "legend": "Least green fifth of the plots with a crop",
               "geojson": {"type": "FeatureCollection", "features": features},
               "spotlight": _spotlight(analysis, plots, {p["number"] for p in least})}
    if not least:
        return _answer(
            "plots_green", analysis, here,
            what=f"{_count(plots.count, 'plot')} found, but too few have a crop to compare them.",
            why="Comparing needs at least 5 plots with a crop that lie fully on the photo.",
            todo="Ask about the whole photo instead.",
            how_sure=_how_sure("low", ["Too few plots measured"], None),
            terms=["greenness"], overlay=overlay)
    first = least[:3]
    least_ha = sum(p["area_ha"] for p in least)
    what = (f"Of the {len(with_crop)} plots with a crop, {len(least)} {'is' if len(least) == 1 else 'are'} the least green "
            f"({_ha(least_ha)}), filled on the photo{'' if len(least) == 1 else '. Least green first'}: {_plots_said(least[:5])}.")
    if soil:
        one = len(soil) == 1
        what += (f" {len(soil)} more {'plot shows' if one else 'plots show'} mostly bare "
                 f"{'ground (soil, houses or paths)' if plots.by_parcel else 'soil (just prepared, planted or harvested)'} "
                 f"and {'is' if one else 'are'} shaded lightly; the bare-ground question covers {'it' if one else 'them'}.")
    why = ("Less green can mean plants short of water or food, missing plants, or weeds cleared. A crop planted later than its "
           "neighbours is also less green, and so is one just harvested, so look before acting.")
    todo = f"Walk to {_plots_said(first)} first and look at the plants and the soil. Tap a plot to see its name."
    items = [_plot_item(analysis, p, field_facts.size_of(p) + (f" · {_plot_bare(p)} bare {'ground' if plots.by_parcel else 'soil'}" if p["bare_share"] else ""))
             for p in least[:5]]
    return _answer(
        "plots_green", analysis, here, what=what, why=why, todo=todo,
        how_sure=_how_sure("medium", [
            *([PARCEL_IS_LAND] if plots.by_parcel else []),
            "Greenness from a colour camera, not health",
            "Compared only with the other plots with a crop in this photo",
            "Not checked on the ground",
        ], f"Look at {_plots_said(first)} on foot and note what you find."),
        terms=["greenness", "colour_camera"], overlay=overlay, items=items,
        downloads=_plot_downloads(analysis))


# --- What the AI vision model saw in each plot ------------------------------------------------

_NOT_A_CROP = {"unsure", "fallow_or_bare", "grass_or_pasture", "woodlot"}
PROBLEM_BADGES = {"yellowing": "Yellowing", "gaps": "Gaps", "standing_water": "Water", "wilting": "Wilting",
                  "lodging": "Fallen", "damage": "Damage"}
WEEDY_FIRST = 3  # plots listed first in the weeding and problem answers


def _looked(plots: drone_plots.PlotSet, survey: drone_vision.Survey) -> list[tuple[dict[str, Any], drone_vision.PlotLook]]:
    """(plot, look) for every plot the model looked at, in plot order."""
    return [(p, look) for p in plots.plots() if (look := survey.look(p["number"])) is not None]


def _crop_totals(pairs: list[tuple[dict[str, Any], drone_vision.PlotLook]]) -> list[tuple[str, int, float]]:
    """(crop, plots, hectares) for each main crop named, most plots first; 'not sure' last."""
    totals: dict[str, list[float]] = {}
    for plot, look in pairs:
        entry = totals.setdefault(look.main_crop, [0, 0.0])
        entry[0] += 1
        entry[1] += plot["area_ha"]
    ordered = sorted(totals.items(), key=lambda kv: (kv[0] == "unsure", -kv[1][0]))
    return [(crop, int(n), ha) for crop, (n, ha) in ordered]


def _behind(pairs: list[tuple[dict[str, Any], drone_vision.PlotLook]]) -> tuple[list[tuple[dict[str, Any], drone_vision.PlotLook, str]], int]:
    """Plots at an earlier stage than most plots of the same crop: (plot, look, usual stage), and how many
    plots could be compared. A crop needs 3 plots named with a known stage to have a usual stage."""
    by_crop: dict[str, list[tuple[dict[str, Any], drone_vision.PlotLook]]] = {}
    for plot, look in pairs:
        if look.main_crop not in _NOT_A_CROP and look.stage in drone_vision.STAGE_ORDER:
            by_crop.setdefault(look.main_crop, []).append((plot, look))
    behind, compared = [], 0
    for crop_pairs in by_crop.values():
        if len(crop_pairs) < 3:
            continue
        compared += len(crop_pairs)
        stages = [look.stage for _, look in crop_pairs]
        usual = max(set(stages), key=stages.count)
        behind += [(plot, look, usual) for plot, look in crop_pairs
                   if drone_vision.STAGE_ORDER[look.stage] < drone_vision.STAGE_ORDER[usual]]
    behind.sort(key=lambda t: drone_vision.STAGE_ORDER[t[2]] - drone_vision.STAGE_ORDER[t[1].stage], reverse=True)
    return behind, compared


def _crop_words(crop: str) -> str:
    return drone_vision.crop_word(crop) if crop != "unsure" else "not sure"


def _crop_source(survey: drone_vision.Survey) -> str:
    """What named the crops on this photo: "fingerprints" (the calls), "checks" (only the plots checked on the
    ground: no looks and no calls yet) or "vision" (the looks)."""
    sources = {look.source for look in survey.looks.values()}
    return "fingerprints" if "fingerprints" in sources else "checks" if "checks" in sources else "vision"


def _survey_preview(card_id: str, plots: drone_plots.PlotSet, survey: drone_vision.Survey) -> str:
    pairs = _looked(plots, survey)
    if card_id == "crop_types":
        named = [(c, n) for c, n, _ in _crop_totals(pairs) if c != "unsure"]
        if not named:
            return ("No crop named yet: say what grows in a few plots." if _crop_source(survey) == "checks"
                    else "The AI vision model could not tell the crops apart in this photo.")
        return "Mostly " + " and ".join(f"{_crop_words(c)} ({_count(n, 'plot')})" for c, n in named[:2]) + "."
    if card_id == "plot_problems":
        seen = [p for p, look in pairs if look.problems]
        return f"Possible problems seen in {_count(len(seen), 'plot')}." if seen else "No problems seen from the air."
    if card_id == "weeds":
        weedy = [p for p, look in pairs if look.weeds == "many"]
        return f"{_count(len(weedy), 'plot')} {'looks' if len(weedy) == 1 else 'look'} weedy." if weedy else "No plot looks very weedy."
    behind, compared = _behind(pairs)
    if not compared:
        return "Too few plots with a named crop and stage to compare."
    return f"{len(behind)} {'plot looks' if len(behind) == 1 else 'plots look'} younger than most of their crop." if behind else "Plots of each crop look at a similar stage."


def _survey_pending(card_id: str, analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    job = here.survey_job if here.plots is not None else here.plot_job
    failed = job is not None and job.state == "failed"
    progress = None if job is None or failed else {
        "done": job.parts_done, "parts": job.parts, "minutes_left": job.minutes_left}
    return _answer(
        card_id, analysis, here,
        what=_survey_job_words(here) + ("" if failed else " This fills in by itself."),
        why=("Each plot is looked at once; the crop, stage, weeds and problems then answer several questions."
             if here.vision_looks else "Once the plots are found, each plot's crop is named from the plots people check."),
        todo=("Open this question again to try once more." if failed
              else "Keep the photo open, or come back later: what is seen is kept."),
        how_sure=_how_sure("low", ["Not answered yet"], None),
        terms=["vision_model"] if here.vision_looks else [], overlay=_photo_outline(analysis),
        progress=progress)


def _cant_tell(card_id: str, analysis: PhotoAnalysis, here: Here, why: str) -> dict[str, Any]:
    """A card only the looks at each plot answer, while the looks are switched off."""
    needs, todo = _LOOK_ONLY_CARDS[card_id]
    return _answer(
        card_id, analysis, here,
        what=f"{CANT_TELL_WORDS.rstrip('.')}: Ingabe has no tested way to {needs}.",
        why=why, todo=todo,
        how_sure=_how_sure("low", ["Left unanswered rather than guessed"], None),
        terms=[], overlay=_photo_outline(analysis))


FIELD_CHECKS_FOR_MEDIUM = 10  # checked plots (with ≥ 90% right) before a crop answer can say "medium"
FIELD_CHECKS_FOR_HIGH = 30  # and ≥ 95% right for "high"


def _vision_how_sure(survey: drone_vision.Survey, unsure: int, extra: list[str], here: Here,
                     crops: bool = False) -> dict[str, Any]:
    record = here.record
    source = _crop_source(survey)
    fingerprinted = crops and source == "fingerprints"
    if crops and source == "checks":
        named = sum(1 for look in survey.looks.values() if look.main_crop != "unsure")
        because = ([f"Named only in the {named} plot{'s' if named != 1 else ''} checked on the ground"] if named
                   else ["No plot is checked on the ground yet"])
        if not _names_unchecked(here):  # else "what to do" says when the others are named
            because.append(_fingerprint_job_words(here).rstrip("."))
        return _how_sure("high" if named else "low", because + extra,
                         "Say what really grows in the plots listed below.")
    if fingerprinted:
        because = [f"Each plot compared with the plots people named, on the ground or from the drone pictures "
                   f"({crop_fingerprints.MODEL_NAME}): a crop is named only when the "
                   f"{crop_fingerprints.NEIGHBOURS} most similar named plots mostly agree and at least "
                   f"{crop_fingerprints.MIN_EXAMPLES} plots of that crop are named"]
        if unsure:
            because.append(f"{_count(unsure, 'plot')} {'stays' if unsure == 1 else 'stay'} 'not sure': unlike the named plots, too few plots of their crop "
                           "named, or too small to compare")
        pictures = here.picture_record
        if pictures is not None and pictures.named:
            because.append(f"Agrees with the plots people named from the drone pictures in {pictures.right} of "
                           f"{pictures.named} (each judged with its own name hidden); that is agreement with "
                           "people's reading of the pictures, not a check in the field")
    elif crops:
        because = ["Two separate looks by an AI vision model at each plot; a crop is named only where "
                   "both looks name the same one"]
        if unsure:
            because.append(f"{_count(unsure, 'plot')} {'stays' if unsure == 1 else 'stay'} 'not sure': the looks disagreed or could not tell")
    else:
        because = ["Seen by an AI vision model in the photo only"]
    level = "low"
    if not crops:  # field checks say what the crop is, not whether a problem or a stage was seen right
        because.append("Not checked against what is really in the plots")
        return _how_sure(level, because + extra, "Walk to the plots listed and look: a close-up phone photo helps.")
    if record is not None and record.named:
        because.append(f"Checked on the ground: the model was right in {record.right} of {record.named} plots"
                       + (" (each judged with its own check hidden)" if fingerprinted else ""))
        share = record.share or 0
        if record.named >= FIELD_CHECKS_FOR_HIGH and share >= 0.95:
            level = "high"
        elif record.named >= FIELD_CHECKS_FOR_MEDIUM and share >= 0.9:
            level = "medium"
    else:
        because.append("Not yet checked against what is really in the plots")
    surer = None if level == "high" else (
        "Say what really grows in the plots listed below; Ingabe then says how often the model is right.")
    return _how_sure(level, because + extra, surer)


FIELD_CHECK_PLOTS = 8  # plots offered for a field check at a time


def _field_check(analysis: PhotoAnalysis, plots: drone_plots.PlotSet, survey: drone_vision.Survey,
                 here: Here) -> Optional[dict[str, Any]]:
    """Plots to say the real crop of: those the looks disagreed on first, then the largest plot of each named
    crop (so every crop the model names gets checked), skipping plots already checked."""
    pairs = [(p, look) for p, look in _looked(plots, survey) if p["number"] not in here.checked]
    disputed = sorted([(p, look) for p, look in pairs if look.candidates], key=lambda t: -t[0]["area_ha"])
    by_crop: dict[str, tuple[dict[str, Any], drone_vision.PlotLook]] = {}
    for p, look in sorted(pairs, key=lambda t: -t[0]["area_ha"]):
        if look.main_crop not in ("unsure",) and look.main_crop not in by_crop:
            by_crop[look.main_crop] = (p, look)
    chosen = (disputed[: FIELD_CHECK_PLOTS // 2] + list(by_crop.values()))[:FIELD_CHECK_PLOTS]
    named_by_checks = _crop_source(survey) == "checks"
    if not chosen and named_by_checks:  # nothing named but the checks: the largest plots with a crop first
        chosen = sorted(pairs, key=lambda t: (t[0].get("group") == drone_plots.MOSTLY_SOIL,
                                              -t[0]["area_ha"]))[:FIELD_CHECK_PLOTS]
    if not chosen:
        return None

    def guess(look: drone_vision.PlotLook) -> str:
        if look.source == "checks":
            return "Not named yet."
        if look.source == "fingerprints":
            if look.main_crop != "unsure":
                return f"Looks most like the plots people named {_crop_words(look.main_crop)}."
            if len(look.candidates) > 1:
                return (" or ".join(_crop_words(c) for c in look.candidates).capitalize()
                        + "? Its most similar named plots disagree.")
            if look.candidates:
                return (f"{_crop_words(look.candidates[0]).capitalize()}? Too few "
                        f"{_crop_words(look.candidates[0])} plots are named to name it.")
            return "Not like any named plot yet."
        if len(look.candidates) > 1:
            return " or ".join(_crop_words(c) for c in look.candidates).capitalize() + "? The two looks disagreed."
        if look.candidates:
            return f"{_crop_words(look.candidates[0]).capitalize()}? Only one of the two looks could name it."
        if look.main_crop == "unsure":
            return "The model could not tell."
        return f"The model says {_crop_words(look.main_crop)}."

    return {
        "title": "What really grows here?",
        # what naming a few plots leads to stands in "What to do", right above
        "detail": ("Tap the crops you find in each plot, the main one first, then Save."
                   + ("" if named_by_checks else " Your answer replaces the model's, and shows how often it is right.")),
        "plots": [{**_plot_item(analysis, p, guess(look)), "number": p["number"]} for p, look in chosen],
        "options": field_checks.options(),
        "max_crops": field_checks.MAX_CROPS,
        "href": f"{_of_land(analysis, plots)}/check",
        "checked": len(here.checked),
    }


def _spotlight(analysis: PhotoAnalysis, plots: drone_plots.PlotSet, numbers: set[int]) -> Optional[dict[str, Any]]:
    """The photo with holes where the plots that matter are: drawn dark, so those plots stand out."""
    if not numbers:
        return None
    west, south, east, north = analysis.bounds
    holes = unary_union([shape(f["geometry"]) for f in plots.geojson["features"] if f["properties"]["number"] in numbers])
    dimmed = box(west, south, east, north).difference(holes)
    return {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": mapping(dimmed), "properties": {}}]}


def _flag_overlay(analysis: PhotoAnalysis, plots: drone_plots.PlotSet, flagged: dict[int, str], legend: str,
                  badges: dict[int, str]) -> dict[str, Any]:
    """All plots outlined; flagged plots filled, labelled with a short badge, and the rest of the photo dimmed."""
    features = []
    for f in plots.geojson["features"]:
        p = f["properties"]
        reason = flagged.get(p["number"])
        label = f"{_plot_label(p)} · {field_facts.size_of(p)}" + (f" · {reason}" if reason else "")
        props = {**p, "flag": reason is not None, "label": label}
        if p["number"] in badges:
            props["badge"] = badges[p["number"]]
        features.append({**f, "properties": props})
    return {"kind": "plot_flags", "legend": legend, "geojson": {"type": "FeatureCollection", "features": features},
            "spotlight": _spotlight(analysis, plots, set(flagged))}


def _plot_item(analysis: PhotoAnalysis, plot: dict[str, Any], detail: str) -> dict[str, Any]:
    """A plot to go to, with the picture of it the vision model is shown (none of a field beside the photo's parcels)."""
    item = {"id": str(plot["number"]), "title": _plot_label(plot), "detail": detail, "lon": plot["lon"], "lat": plot["lat"]}
    if plot["number"] > 0:
        # a browser keeps it for a day: Parcel 12 must not be shown with the picture it has of Plot 12
        item["picture"] = f"/api/layer/{analysis.layer_id}/plots/{plot['number']}/picture.jpg" + (f"?of={plot['parcel']}" if plot.get("parcel") else "")
    return item


MAX_SPOT_PLOTS = 300  # plots whose bare spots are measured for the problems answer, most problems first
# A plot the model flagged for gaps counts as gappy only where open soil (patches of 1 m² or more, measured)
# covers this share of it, and at least GAP_MIN_M2. Seeing the photo at full detail, the model also called the
# soil between young plants "gaps": 222 of 445 Cyampirita plots, half of them under 5% open soil; 89 at 10%+.
GAP_CONFIRM_SHARE = 0.10
GAP_MIN_M2 = 2.0


def _problem_plots(plots: drone_plots.PlotSet, survey: drone_vision.Survey) -> list[tuple[dict[str, Any], drone_vision.PlotLook]]:
    """Plots where the model saw a problem, most problems first."""
    return sorted([(p, look) for p, look in _looked(plots, survey) if look.problems],
                  key=lambda t: (len(t[1].problems), t[1].confidence != "low"), reverse=True)


@dataclass(frozen=True)
class _Bare:
    measured: frozenset[int]  # plots whose bare soil was measured
    m2: dict[int, float]  # measured bare soil per plot, m²


def _bare_by_plot(spots: Optional[dict[str, Any]]) -> Optional[_Bare]:
    """Measured bare soil per plot from the spots GeoJSON (each spot keeps its plot's number); None if not measured."""
    if spots is None:
        return None
    m2: dict[int, float] = {}
    for feature in spots.get("features", []):
        number = feature["properties"]["number"]
        m2[number] = m2.get(number, 0.0) + feature["properties"]["area_m2"]
    return _Bare(measured=frozenset(spots.get("measured_plots") or m2), m2=m2)


def plots_to_measure_spots(card_id: str, here: Here) -> list[dict[str, Any]]:
    """The plot features whose bare soil the problems answer shows: plots where the model saw gaps."""
    if card_id != "plot_problems" or here.plots is None or here.survey is None:
        return []
    numbers = [p["number"] for p, look in _problem_plots(here.plots, here.survey) if "gaps" in look.problems]
    keep = set(numbers[:MAX_SPOT_PLOTS])
    return [f for f in here.plots.geojson["features"] if f["properties"]["number"] in keep]


def _crop_types(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    plots, survey = here.plots, here.survey
    if plots is None or survey is None:
        return _survey_pending("crop_types", analysis, here)
    pairs = _looked(plots, survey)
    named_by_checks = _crop_source(survey) == "checks"
    totals = _crop_totals(pairs)
    unsure = next((n for c, n, _ in totals if c == "unsure"), 0)
    crops = [(c, n, ha) for c, n, ha in totals if c not in _NOT_A_CROP]
    no_crop = sum(n for c, n, _ in totals if c in _NOT_A_CROP and c != "unsure")
    if crops:
        what = (f"The crop is named in {sum(n for _, n, _ in crops)} of {len(pairs)} plots: "
                + ", ".join(f"{_crop_words(c)} in {_count(n, 'plot')} ({_ha(ha)})" for c, n, ha in crops[:4])
                + "." + (f" {no_crop} more look fallow, bare, grass or woodland." if no_crop else "")
                + (f" {_count(unsure, 'plot')} {'is' if unsure == 1 else 'are'} 'not sure' rather than a guess." if unsure else ""))
    elif named_by_checks:
        what = (f"No crop is named yet in the {_count(len(pairs), 'plot')}: Ingabe names a crop only from what people "
                "find on the ground.")
    else:
        what = f"No crop could be named with certainty in the {len(pairs)} plots looked at."
    if here.checked:
        what += f" {len(here.checked)} plot{'s' if len(here.checked) != 1 else ''} checked on the ground."
    told: dict[str, int] = {}  # the mixed plots a person named, by their crops
    for p, look in pairs:
        if look.other_crops and p["number"] in here.checked:
            crops_said = field_checks.said((look.main_crop, *look.other_crops))
            told[crops_said] = told.get(crops_said, 0) + 1
    if told:
        what += (" Mixed crops: " + "; ".join(f"{words} in {n} plot{'s' if n != 1 else ''}"
                                               for words, n in sorted(told.items(), key=lambda kv: -kv[1])[:3]) + ".")
    mixed = sum(1 for p, look in pairs if look.other_crops and p["number"] not in here.checked)
    if mixed:
        what += f" {mixed} plot{'s' if mixed != 1 else ''} look{'s' if mixed == 1 else ''} intercropped."
    pending, job = _fingerprints_pending(here), here.fingerprint_job
    if pending:
        what += " " + _fingerprint_job_words(here)
    looks = {p["number"]: look for p, look in pairs}
    features = []
    for f in plots.geojson["features"]:
        p = f["properties"]
        look = looks.get(p["number"])
        crop = look.main_crop if look else "unsure"
        checked = p["number"] in here.checked
        extra = f" + {', '.join(_crop_words(c) for c in look.other_crops)}" if look and look.other_crops else ""
        stage = f" · {look.stage.replace('_', ' ')}" if look and look.stage not in (None, "unsure") else ""
        named = (" or ".join(drone_vision.CROP_LABELS[c] for c in look.candidates) + "?" if look and look.candidates
                 else drone_vision.CROP_LABELS[crop])
        label = (f"{_plot_label(p)} · {named}{extra}{stage} · {field_facts.size_of(p)}"
                 + (" · checked on the ground" if checked else ""))
        props = {**p, "crop": crop, "label": label, "checked": checked}
        if crop not in _NOT_A_CROP:
            # only a person's answer puts a second crop on the map; the model's guess at one stays in the label
            others = "".join(f" + {_crop_words(c)}" for c in look.other_crops) if checked and look else ""
            props["badge"] = ("✓ " if checked else "") + drone_vision.CROP_LABELS[crop] + others
        features.append({**f, "properties": props})
    told_apart = any(c != "unsure" for c, _, _ in totals)  # else one colour, and nothing for a key or a table to say
    overlay = {"kind": "crop_map", "legend": "Crop seen in each plot",
               "legend_items": [{"key": c, "label": drone_vision.CROP_LABELS[c], "count": n}
                                for c, n, _ in totals if told_apart],
               "geojson": {"type": "FeatureCollection", "features": features}}
    facts = [{"label": drone_vision.CROP_LABELS[c], "value": f"{n} plot{'s' if n != 1 else ''}, {_ha(ha)}"}
             for c, n, ha in totals[:7] if told_apart]
    why = "Knowing what grows where lets every answer talk about the crop: its stage, its needs, its harvest."
    todo = ("Walk to the plots listed below and tap what you find." + _naming_promise(here) if named_by_checks else
            "Walk to the plots listed below and tap what you find: the 'not sure' plots first. Each answer "
            "replaces the model's guess and shows how often it is right.")
    if pending and job is not None and job.state == "failed":
        todo = "Open this question again to try once more. " + todo
    progress = ({"done": job.parts_done, "parts": job.parts, "minutes_left": job.minutes_left}
                if pending and job is not None and job.state == "running" else None)
    return _answer(
        "crop_types", analysis, here, what=what, why=why, todo=todo,
        how_sure=_vision_how_sure(survey, unsure, [], here, crops=True),
        terms=["vision_model"] if here.vision_looks else [], overlay=overlay, facts=facts,
        downloads=_plot_downloads(analysis), progress=progress,
        field_check=_field_check(analysis, plots, survey, here))


def _plot_problems(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    why = "Gaps, yellowing or standing water found early can still be fixed this season."
    if not here.vision_looks:
        return _cant_tell("plot_problems", analysis, here, why)
    plots, survey = here.plots, here.survey
    if plots is None or survey is None:
        return _survey_pending("plot_problems", analysis, here)
    pairs = _looked(plots, survey)
    bare = _bare_by_plot(here.spots)
    flagged_gaps = [p["number"] for p, look in pairs if "gaps" in look.problems]
    area_m2 = {p["number"]: p["area_ha"] * 10_000 for p, _ in pairs}
    unconfirmed = {n for n in flagged_gaps if bare is not None and n in bare.measured
                   and (bare.m2.get(n, 0) < GAP_MIN_M2 or bare.m2.get(n, 0) < GAP_CONFIRM_SHARE * area_m2[n])}
    seen = [(p, dataclasses.replace(look, problems=[x for x in look.problems
                                                   if not (x == "gaps" and p["number"] in unconfirmed)]))
            for p, look in _problem_plots(plots, survey)]
    seen = sorted([(p, look) for p, look in seen if look.problems],
                  key=lambda t: (len(t[1].problems), bare.m2.get(t[0]["number"], 0) if bare else 0), reverse=True)
    counts: dict[str, int] = {}
    for _, look in seen:
        for problem in look.problems:
            counts[problem] = counts.get(problem, 0) + 1
    flagged = {p["number"]: ", ".join(drone_vision.PROBLEM_LABELS[x] for x in look.problems) for p, look in seen}
    if seen:
        what = (f"The AI vision model saw possible problems in {len(seen)} of {len(pairs)} plots: "
                + ", ".join(f"{drone_vision.PROBLEM_LABELS[k]} in {n}" for k, n in sorted(counts.items(), key=lambda kv: -kv[1]))
                + f". First to look at: {_plots_said([p for p, _ in seen[:WEEDY_FIRST]])}.")
        todo = (f"Walk to {_plots_said([p for p, _ in seen[:WEEDY_FIRST]])} and look closely: what shows from the "
                "air needs a check on the ground. A phone close-up of a leaf can name a pest or disease.")
    else:
        what = f"The AI vision model saw no problems from the air in the {len(pairs)} plots it looked at."
        todo = "Nothing to chase from this photo."
    items = [_plot_item(analysis, p, flagged[p["number"]] + (f" · {look.note}" if look.note else "")) for p, look in seen[:5]]
    overlay = _flag_overlay(analysis, plots, flagged, "Possible problems seen from the air",
                            {p["number"]: PROBLEM_BADGES[look.problems[0]] for p, look in seen})
    progress = None
    if bare is None and flagged_gaps and here.spots_job is not None and here.spots_job.state != "failed":
        job = here.spots_job
        progress = {"done": job.parts_done, "parts": job.parts, "minutes_left": job.minutes_left}
        what += (f" The open soil in the {len(flagged_gaps)} plots flagged for gaps is being measured to confirm them; "
                 "this answer updates by itself.")
    if bare is not None and flagged_gaps:
        confirmed = len(flagged_gaps) - len(unconfirmed)
        what += (f" The model flagged gaps in {_count(len(flagged_gaps), 'plot')}; measured open soil covers "
                 f"{GAP_CONFIRM_SHARE:.0%} or more of {confirmed} of them, so only those count as gaps (in the rest it "
                 "is likely the normal soil between young plants).")
    shown = {p["number"] for p, _ in seen}
    spots = [f for f in (here.spots or {}).get("features", []) if f["properties"]["number"] in shown]
    if spots:
        overlay["spots"] = {"type": "FeatureCollection", "features": spots}
        overlay["spots_legend"] = "Bare soil inside those plots, measured from the photo"
        what += f" The bare soil inside them is filled in bright on the photo ({_count(len(spots), 'spot')} of 1 m² or more)."
    return _answer(
        "plot_problems", analysis, here, what=what, why=why, todo=todo,
        how_sure=_vision_how_sure(survey, 0, ["A colour photo shows signs, not causes"], here),
        terms=["vision_model", "colour_camera"],
        overlay=overlay, items=items, progress=progress,
        facts=[{"label": drone_vision.PROBLEM_LABELS[k].capitalize(), "value": _count(n, "plot")} for k, n in counts.items()])


def _weeds(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    why = "Weeds take the water and food meant for the crop, most of all while the crop is young."
    if not here.vision_looks:
        return _cant_tell("weeds", analysis, here, why)
    plots, survey = here.plots, here.survey
    if plots is None or survey is None:
        return _survey_pending("weeds", analysis, here)
    pairs = _looked(plots, survey)
    # Weeding is for plots with a crop (or one the model could not name); fallow, grass and woodland are left out.
    cropped = [(p, look) for p, look in pairs if look.main_crop not in _NOT_A_CROP - {"unsure"}]
    weedy = sorted([(p, look) for p, look in cropped if look.weeds == "many"], key=lambda t: -t[0]["area_ha"])
    some = sum(1 for _, look in cropped if look.weeds == "few")
    flagged = {p["number"]: "many weeds" for p, _ in weedy}
    weedy_ha = sum(p["area_ha"] for p, _ in weedy)
    if weedy:
        what = (f"{len(weedy)} of {len(cropped)} plots with a crop look weedy ({_ha(weedy_ha)}), filled on the photo; "
                f"{some} more have a few weeds. Largest first: {_plots_said([p for p, _ in weedy[:WEEDY_FIRST]])}.")
        todo = (f"Weed {_plots_said([p for p, _ in weedy[:WEEDY_FIRST]])} first. Weeding before fertilizer "
                "means the crop, not the weeds, gets it.")
    else:
        what = f"No plot with a crop looks very weedy; {some} of {len(cropped)} have a few weeds."
        todo = "No urgent weeding seen from the air. Check again after the next rains."
    items = [_plot_item(analysis, p, field_facts.size_of(p) + (f" · {look.note}" if look.note else "")) for p, look in weedy[:5]]
    return _answer(
        "weeds", analysis, here, what=what, why=why, todo=todo,
        how_sure=_vision_how_sure(survey, 0, ["Young weeds and young crop can look alike from above"], here),
        terms=["vision_model"], overlay=_flag_overlay(analysis, plots, flagged, "Plots that look weedy", {n: "Weeds" for n in flagged}),
        items=items, facts=[{"label": "Look weedy", "value": f"{_count(len(weedy), 'plot')}, {_ha(weedy_ha)}"},
                            {"label": "A few weeds", "value": _count(some, "plot")}])


def _plot_stage(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    why = "A plot behind its neighbours was planted later or is held back; either way it changes when it can be harvested."
    if not here.vision_looks:
        return _cant_tell("plot_stage", analysis, here, why)
    plots, survey = here.plots, here.survey
    if plots is None or survey is None:
        return _survey_pending("plot_stage", analysis, here)
    pairs = _looked(plots, survey)
    behind, compared = _behind(pairs)
    stage_words = {s: s.replace("_", " ") for s in drone_vision.STAGES}
    flagged = {p["number"]: f"{stage_words[look.stage]}; most {_crop_words(look.main_crop)} is {stage_words[usual]}"
               for p, look, usual in behind}
    if not compared:
        what = "Too few plots with a named crop and stage to compare (each crop needs 3 or more)."
        todo = "Check the crop question first: once more plots have a named crop, they can be compared."
    elif behind:
        what = (f"Of {compared} plots compared within their crop, {len(behind)} look younger than most of the "
                f"same crop: {_plots_said([p for p, _, _ in behind[:WEEDY_FIRST]])} first.")
        todo = (f"Ask when {_plots_said([p for p, _, _ in behind[:WEEDY_FIRST]])} "
                f"{'was' if len(behind) == 1 else 'were'} planted. If on time, "
                "look for a cause: water, soil, seed or pests.")
    else:
        what = f"The {compared} plots compared look at a similar stage to the rest of their crop."
        todo = "Nothing behind from this photo."
    items = [_plot_item(analysis, p, flagged[p["number"]]) for p, _, _ in behind[:5]]
    return _answer(
        "plot_stage", analysis, here, what=what, why=why, todo=todo,
        how_sure=_vision_how_sure(survey, 0, ["Stage judged from one photo, without planting dates"], here),
        terms=["vision_model"], overlay=_flag_overlay(analysis, plots, flagged, "Younger than most of their crop", {n: "Behind" for n in flagged}),
        items=items)


def _history(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    return _answer(
        "history", analysis, here,
        what=f"Ingabe keeps {here.photos} photo{'s' if here.photos != 1 else ''} of this place in this project.",
        why="Comparing seasons shows which fields keep doing well or badly, and why.",
        todo="Photos of this place added to this project are kept side by side. A timeline for each field, with findings and harvests, is coming.",
        how_sure=_how_sure("high", ["Counted from the photos in this project"], None),
        terms=[])


def _learn_camera(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    colour = analysis.camera == "colour"
    health = analysis.look.health
    if health is not None:  # measured from this photo's own near-infrared band
        facts = [{"label": "Health index (NDVI) across the photo", "value": f"{health.ndvi_mean:.2f}"},
                 {"label": "Most of it lies between", "value": f"{health.ndvi_p10:.2f} and {health.ndvi_p90:.2f}"}
                 ] if health.reflectance else []
        if health.reflectance and health.ndre_mean is not None:
            facts.append({"label": "Leaf green (NDRE) across the photo", "value": f"{health.ndre_mean:.2f}"})
        low = health.lowest
        return _answer(
            "learn_camera", analysis, here,
            what=("This photo comes from a special (multispectral) camera, which also sees near-infrared light. "
                  + drone_first_look.health_said(health)),
            why="Healthy leaves send back a light our eyes cannot see. It drops before the leaves change colour.",
            todo=((f"Look at the {low[0]} first: it sends back the least of that light. A road, roofs or bare ground there "
                   "would do the same. " if low else "") + "In Fields, each plot shows its own."),
            how_sure=_how_sure("medium", ["Worked out from this photo's own near-infrared light",
                                          "It is given with no verdict: no line between healthy and stressed has been tested"],
                               "Plants checked on the ground where it is lowest and where it is highest."),
            facts=facts, terms=["colour_camera", "near_infrared"])
    return _answer(
        "learn_camera", analysis, here,
        what=("This photo comes from a normal colour camera. It sees green, but a leaf can be stressed and still look "
              "green." if colour else "This photo comes from a special (multispectral) camera, which also sees near-infrared light."),
        why="Healthy leaves send back a light our eyes cannot see. It drops before the leaves change colour.",
        todo=("Read greenness here as colour, not as health. The satellite sees that light too: its question shows how green "
              "this land is." if colour else "This file does not say which of its bands is near-infrared, so Ingabe uses only "
                                             "its colours."),
        how_sure=_how_sure("high", ["How leaves reflect light is well established"], None),
        terms=["colour_camera", "near_infrared"])


# Cards not answered yet: what they will show, why that matters, and what they need.
_COMING = {
    "fertilizer": ("the field split into a few zones, each with its own rate, and a file for the spreader",
                   "Each part of the field gets what it needs: no shortage where the crop is weak, no waste where it is strong.",
                   "a photo from a special (multispectral) camera, which shows how much nitrogen the leaves hold, soil tests "
                   "of each part, and an agronomist's rates"),
    "pests": ("spots that look different from their neighbours, ranked, and the likely pest or disease named from a "
              "close-up photo of a leaf",
              "An outbreak found while it is small can be stopped before it spreads across the field.",
              "a drone photo, a phone close-up of a leaf, and a check on foot before spraying"),
    "growth": ("height and greenness compared with the photo before and with the stage the crop should be at",
               "A crop falling behind its stage is an early warning you can still act on.",
               "two or more photos of the same place, ground visible for height, and a ruler on a few plants"),
    "yield": ("an expected harvest range for each field, which narrows as the season goes on",
              "Knowing the harvest early helps plan labour, storage and transport.",
              "plant counts, growth, weather, and past harvests to learn from"),
    "spray": ("spray zones and the area to treat, with a route or file for the sprayer",
              "Spraying only where it is needed protects the crop, the workers and the water around the field.",
              "the map of green that is not the crop (Ingabe already draws it field by field: ask Sage where the "
              "weeds are in a field), turned into zones, and a check on foot before spraying"),
}


def _coming(card_id: str, analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    shows, why, needs = _COMING[card_id]
    status = _status(card_id, analysis, here)
    prefix = ("This is the only photo of this place, so there is nothing to compare yet. "
              if card_id == "growth" and status == NEEDS_FLIGHT else "")
    return _answer(
        card_id, analysis, here, what=f"{prefix}When this is ready, Ingabe will show {shows}.",
        why=why, todo=f"What it needs: {needs}.",
        how_sure=_how_sure("low", [f"Not answered yet: {STATUS_LABELS[status].lower()}"], None),
        terms=["near_infrared"] if card_id == "fertilizer" else [])


def _fertilizer(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    """Zones inside the fields from the leaf index, with no rate: where the leaves hold less, not what to apply."""
    zones = here.zones
    if zones is None:
        return _coming("fertilizer", analysis, here)
    red_edge = zones["by"] == "ndre"
    by = "how much green the leaves hold (NDRE)" if red_edge else "how much living leaf covers the ground (NDVI)"
    zoned, even = zones["zoned"], zones["even"]
    features = zones["geojson"]["features"]
    totals = {zone: sum(f["properties"]["area_m2"] for f in features if f["properties"]["zone"] == zone)
              for zone in field_health.ZONES}
    what = (f"{zoned} field{'s are' if zoned != 1 else ' is'} split into three zones each, by {by}."
            if zoned else "No field on this photo is both large and uneven enough to split into zones.")
    if even:
        what += f" {even} field{'s are' if even != 1 else ' is'} too even to split."
    if zones.get("bare_m2"):
        what += (f" About {_ha(zones['bare_m2'] / 10_000)} inside the fields reads as bare ground, shadow or road and "
                 "is left out of the zones.")
    facts = [{"label": f"{field_health.ZONE_SAID[zone].capitalize()} of the index, all fields",
              "value": _ha(totals[zone] / 10_000)} for zone in field_health.ZONES if totals[zone]]
    return _answer(
        "fertilizer", analysis, here, what=what,
        why="The zones show where the leaves hold less and where more, so an agronomist can decide what each part needs.",
        todo=("Give the zones file to an agronomist: the rate for each zone is theirs. Ingabe gives no rate. A zone "
              "shows where the leaves hold less, not why: it can be nitrogen, water, a pest, or thinner soil. Look at "
              "a lower zone on foot before spending on it."),
        how_sure=_how_sure("medium", ["Worked out from the photo's own bands, field by field",
                                      "The zones are thirds of each field's own index, and ground under an index "
                                      f"of {field_health.SOIL_NDVI} is taken as bare: choices, not yet tested against yield",
                                      *([] if red_edge else ["This camera has no red-edge band, which follows the nitrogen in "
                                                             "the leaves more closely"])],
                           "Soil tests in each zone, and one strip of the field left at the old rate to compare."),
        terms=["near_infrared"], facts=facts,
        downloads=[{"label": "Zones (GeoJSON)", "href": f"/api/layer/{analysis.layer_id}/zones.geojson"}] if zoned else [],
        overlay=({"kind": "plot_groups", "legend": "Lower third of each field's index", "geojson": zones["geojson"]}
                 if zoned else None))


def _stand_count(analysis: PhotoAnalysis, here: Here, plots: drone_plots.PlotSet) -> dict[str, Any]:
    """The plants of every plot of a sharp photo, counted by itself: said in one sentence, listed, and on the land."""
    stand = stand_count.of(here.fields)
    small = {p["number"] for p in _countable_plots(here)}
    waiting = [f for f in here.fields if f.number in small and not f.plants_said]
    counting = _running(here.count_job)
    parts = [stand_count.sentence(stand) or "No plot is counted yet."]
    others = sum(len(without) for without in stand.without.values())
    if stand.counted and others:
        parts.append(f"{_count(others, 'other plot')} {'has' if others == 1 else 'have'} no number yet.")
    if waiting and counting:
        parts.append(f"{_count(len(waiting), 'plot')} {'is' if len(waiting) == 1 else 'are'} being counted now.")
    thin = stand_count.fewest(stand)
    # of a parcel the square metres hold its houses and paths too: no figure to set beside the seeds that were sown
    todo = "" if plots.by_parcel else "Compare this with the seeds you sowed a square metre."
    if thin:
        todo += (f" {_listed([f.name for f in thin])} {'has' if len(thin) == 1 else 'have'} the fewest on each square metre: look "
                 f"there first. It can be {'a house or a path on it, ' if plots.by_parcel else ''}gaps, wider rows or another crop.")
    todo = todo.strip() or "Tap a parcel to see its own number."
    told = {f.number: field_facts.said(f) for f in here.fields}
    return _answer(
        "plant_count", analysis, here, what=" ".join(parts),
        why="Knowing early how many plants came up tells you whether to fill the gaps while there is time.", todo=todo,
        how_sure=_how_sure("medium", [
            f"Counted from the photo. On one farm, nine fields came within {sharp_plants.MEASURED_WITHIN:.0%} of careful "
            "counting by eye",
            "A plot gets a number only when at least half of its green is known to be crop plants",
            *([f"{PARCEL_IS_LAND}: they make the number to the square metre smaller", "Not measured on whole parcels yet"]
              if plots.by_parcel else []),
        ], "A count of a few rows on the ground."),
        terms=["hectare"],
        overlay={"kind": "plant_density", "legend": "Plants a square metre of the whole parcel" if plots.by_parcel else "Plants a square metre",
                 "geojson": stand_count.on_the_photo(stand, plots.geojson["features"], told)},
        plot_list=stand_count.plot_list(stand, [
            ("being counted now" if counting else "not counted yet", waiting),
            (f"larger than {plant_finder.MAX_PLOT_HA} ha, too large to count", [f for f in here.fields if f.number not in small])]))


def _plant_count(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    """Stand count as it exists today: every plot of a sharp photo, counted by itself; on a photo of about 3 cm a
    pixel an estimate for one field at a time, on request, that the reader can check."""
    size = analysis.look.resolution_cm
    if not countable(analysis):
        why_not = ("it is not a normal colour photo" if analysis.camera != "colour"
                   else ("it shows " + (f"detail of {size:.1f} cm" if size is not None else "an unknown detail")
                         + ", and plants are counted only on photos with detail of about 0.3 cm or about 3 cm"))
        return _answer(
            "plant_count", analysis, here,
            what=f"Plants cannot be counted on this photo yet: {why_not}.",
            why="The plant counters were taught and tested on photos of those two kinds. On any other they are untested, so "
                "they give no number.",
            todo="Outline a field on the photo to get its size. The count opens here once a counter is tested on photos "
                 "like this one.",
            how_sure=_how_sure("low", ["Not counted on this photo"], None), terms=[])
    if here.plots is None or not _countable_plots(here):
        what = ("Plants are counted one plot at a time, and the plots of this photo are not found yet."
                if here.plots is None else
                f"Plants are counted one plot at a time, in plots of up to {plant_finder.MAX_PLOT_HA} ha, and every plot "
                "on this photo is larger.")
        return _answer(
            "plant_count", analysis, here, what=what,
            why="A count over a large area takes too long to answer while you wait, so it is given for small plots.",
            todo=f"Outline a field of up to {plant_finder.MAX_PLOT_HA} ha by tapping it, then ask Sage how many plants it holds.",
            how_sure=_how_sure("low", ["Not counted on this photo"], None), terms=["hectare"])
    if counted_by_itself(analysis):
        return _stand_count(analysis, here, here.plots)
    counted = [f for f in here.fields if f.plants_said]
    facts = [{"label": f.name, "value": f.plants_said} for f in counted]
    facts += [{"label": f"{f.name}, checked by hand", "value": f.checked_said} for f in counted if f.checked_said]
    can, total = len(_countable_plots(here)), here.plots.count
    of_them = (f"All {total} plots here are small enough." if can == total and total > 1 else
               "The one here is small enough." if total == 1 else f"{can} of the {total} plots here are small enough.")
    return _answer(
        "plant_count", analysis, here,
        what=(f"Plants are counted one field at a time, when you ask, in fields of up to {plant_finder.MAX_PLOT_HA} ha. "
              f"{of_them} The answer is \"about N plants\", a ring drawn on each plant counted, and "
              "the share of the field that could be counted. Parts where single plants cannot be told apart (leaves that "
              "touch, pasture, bush) are left out and said."),
        why="Knowing early how many plants came up tells you whether to fill the gaps while there is time.",
        todo=("Ask Sage how many plants are in one of them. Then tap that field and press Check the count: Ingabe "
              "chooses a small part, you mark the rings that are not plants and the plants it missed, and it tells you "
              "both counts."),
        how_sure=_how_sure("medium", [
            "An estimate: measured on one farm's photo, the total came within 18%",
            "About 1 ring in 5 was not a crop plant, and about 1 plant in 10 was missed",
            "Not measured on other farms or crops",
        ], "A check of the count on a few parts of the field."),
        terms=["hectare"], facts=facts)


# --- The farm's own records: soil lab reports and harvests ------------------------------------

# Common guide values for East African soils (0-20 cm); a lab's own guide or the agronomist decides.
SOIL_GUIDE = {"ph": 5.5, "phosphorus_mg_kg": 15.0, "potassium_cmol_kg": 0.2, "nitrogen_percent": 0.10,
              "organic_carbon_percent": 1.5}
_SOIL_FLAG_WORDS = {"ph": "Acidic", "phosphorus_mg_kg": "Low phosphorus", "potassium_cmol_kg": "Low potassium",
                    "nitrogen_percent": "Low nitrogen", "organic_carbon_percent": "Low organic carbon"}
# Numbers a model copied from a document: the reading can be wrong, so never more than medium.
_RECORDS_SURE = "medium"
RECORD_TYPES = ".pdf,.jpg,.jpeg,.png,.webp,.xlsx,.xls,.csv"
RECORD_TYPES_SAID = "PDF, photo or spreadsheet"


def _soil_flags(sample: farm_records.SoilSample) -> list[str]:
    """What a lab sample is below the guide in, in short words (Acidic, Low phosphorus, ...)."""
    return [_SOIL_FLAG_WORDS[key] for key, guide in SOIL_GUIDE.items()
            if (value := getattr(sample, key)) is not None and value < guide]


def _plot_of(here: Here, linked: Optional[record_links.Linked]) -> Optional[dict[str, Any]]:
    """The photo's plot a document row is linked to, if it is linked to one."""
    if here.plots is None or linked is None or linked.number is None:
        return None
    return next((p for p in (*here.plots.plots(), *here.on_parcels) if p["number"] == linked.number), None)


def _where(here: Here, linked: Optional[record_links.Linked]) -> str:
    """Where a document row sits: its field's name, or that it is not linked yet."""
    plot = _plot_of(here, linked)
    if plot is not None:
        return _plot_label(plot)
    return "not on a field of this photo" if linked is not None and linked.elsewhere else record_links.NOT_LINKED


def _in_record(here: Here, name: Optional[str], link: Optional[record_links.Linked], document: str) -> str:
    """A place as a document names it, said as the document's own name (its "Plot 3" is not the photo's Plot 3),
    with the photo's field beside it once the row is linked."""
    plot = _plot_of(here, link)
    quoted = f'"{name}" in the {document}' if name else f"a row of the {document}"
    return f"{quoted} ({_plot_label(plot)} on the photo)" if plot is not None else quoted


def _waiting(here: Here, placed: Sequence[tuple[Any, Any, Optional[record_links.Linked]]]) -> int:
    """Rows a reader can still link on this photo: on no plot here, and not placed on other land."""
    return sum(1 for _, _, link in placed if _plot_of(here, link) is None and not (link is not None and link.elsewhere))


def _not_linked_note(count: int, of: int, what: str) -> str:
    if not count:
        return ""
    which, link = (("It is", "link it, so that it") if of == 1 else
                   (f"{count} of the {of} {what} {'is' if count == 1 else 'are'}", "link them, so each one"))
    return (f" {which} {record_links.NOT_LINKED}: open a field on the photo and {link} sits on its own land. A matching number "
            "is not used: the document's numbers and the photo's are not the same numbering.")


def _upload(analysis: PhotoAnalysis, label: str) -> dict[str, str]:
    return {"label": label, "href": f"/api/layer/{analysis.layer_id}/records", "accept": RECORD_TYPES, "takes": RECORD_TYPES_SAID}


def _num(value: Optional[float], digits: int) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def _soil_card(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    samples = farm_records.soil_samples(list(here.records))
    if not samples:
        answer = _soil(analysis, here)
        answer["upload"] = _upload(analysis, "Add a soil lab report")
        return answer
    documents = {d.id: d for d, _ in samples}
    report = next(iter(documents.values()))
    flagged = [(d, s, _soil_flags(s)) for d, s in samples if _soil_flags(s)]
    counts: dict[str, int] = {}
    for _, _, words in flagged:
        for word in words:
            counts[word] = counts.get(word, 0) + 1
    # The model sometimes copies the whole header ("Lab; Client: ...; Report no: ..."): keep the lab.
    lab = (report.source or report.title or "").split(";")[0].strip()
    source = ", ".join(x for x in (lab, report.date) if x)
    what = (f"The lab report{f' ({source})' if source else ''} has {_count(len(samples), 'sample')}. "
            + (", ".join(f"{n} {word.lower()}" for word, n in sorted(counts.items(), key=lambda kv: -kv[1]))
               + " against common guide values." if counts else "All of them are within common guide values."))
    placed = record_links.soil(here.records, here.linked)
    if here.plots is not None:
        what += _not_linked_note(_waiting(here, placed), len(placed), "samples")
    facts = []
    items = []
    flags_by_plot: dict[int, str] = {}
    for _, sample, link in placed:
        words = _soil_flags(sample)
        label = " · ".join(x for x in (sample.sample, sample.place) if x) or "Sample"
        facts.append({"label": f"{label} · {_where(here, link)}", "value": record_links.soil_said(sample)})
        plot = _plot_of(here, link)
        if plot is not None and words:
            flags_by_plot[plot["number"]] = ", ".join(words)
            items.append(_plot_item(analysis, plot, f"{', '.join(words)} · pH {_num(sample.ph, 1)}"))
    named = [(_in_record(here, s.place or s.sample, link, "lab report"), _soil_flags(s)) for _, s, link in placed]
    acidic = [where for where, w in named if "Acidic" in w]
    low_p = [where for where, w in named if "Low phosphorus" in w]
    steps = []
    if acidic:
        steps.append(f"lime {', '.join(acidic)} before planting (pH below {SOIL_GUIDE['ph']})")
    if low_p:
        steps.append(f"add phosphorus on {', '.join(low_p)}")
    todo = ("Next: " + "; ".join(steps) + ". An agronomist sets the rates." if steps
            else "Keep the same practice and test again in two or three seasons.")
    overlay = (_flag_overlay(analysis, here.plots, flags_by_plot, "Plots whose lab sample is below the guide",
                             {n: w.split(", ")[0] for n, w in flags_by_plot.items()})
               if here.plots is not None and flags_by_plot else None)
    warnings = [link.note for _, _, link in placed if link is not None and link.note and not link.elsewhere]
    warnings += [w for d in documents.values() for w in d.warnings]
    because = ["Measured in a lab" + (f" ({samples[0][1].phosphorus_method} for phosphorus)" if samples[0][1].phosphorus_method else ""),
               "Read from the report by an AI vision model: check the numbers against it",
               "Guide values are common ones for East African soils; the lab's own guide may differ"]
    return _answer(
        "soil", analysis, here, what=what,
        why="Acid soil and too little phosphorus hold back maize and beans more than anything else in Rwanda's hills.",
        todo=todo, how_sure=_how_sure(_RECORDS_SURE, because + warnings[:2], None),
        terms=["vision_model"], facts=facts, items=items, overlay=overlay,
        upload=_upload(analysis, "Add another lab report"))


def _harvest_summary(rows: list[tuple[farm_records.FarmDocument, farm_records.Harvest]]) -> str:
    yields = [h.tonnes_per_ha for _, h in rows if h.tonnes_per_ha is not None]
    seasons = sorted({h.season for _, h in rows if h.season})
    if not yields:
        return f"{_count(len(rows), 'harvest')} recorded" + (f" for {', '.join(seasons)}" if seasons else "") + "."
    return (f"{', '.join(seasons) or 'Recorded'}: {sum(yields) / len(yields):.1f} t/ha on average over "
            f"{_count(len(yields), 'harvest record')}.")


def _history_card(analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    rows = farm_records.harvests(list(here.records))
    if not rows:
        answer = _history(analysis, here)
        answer["upload"] = _upload(analysis, "Add harvest records")
        return answer
    placed = record_links.harvests(here.records, here.linked)
    measured = sorted([t for t in placed if t[1].tonnes_per_ha is not None], key=lambda t: -(t[1].tonnes_per_ha or 0))
    total_kg = sum(h.harvest_kg or 0 for _, h in rows)
    area = sum(h.area_ha or 0 for _, h, _ in measured)
    crops = sorted({h.crop for _, h in rows if h.crop})
    seasons = sorted({h.season for _, h in rows if h.season})
    what = (f"The farm's records: {_count(len(rows), 'harvest')} of {', '.join(crops) or 'the crop'}"
            + (f" in {', '.join(seasons)}" if seasons else "") + f", {total_kg / 1000:.1f} t in all")
    if measured:
        mean = sum(total for total in (h.harvest_kg or 0 for _, h, _ in measured)) / 1000 / area if area else None
        (_, best, best_link), (_, low, low_link) = measured[0], measured[-1]
        what += (f" on {_ha(area)}, {mean:.1f} t/ha overall. Best: "
                 f"{_in_record(here, best.plot, best_link, 'harvest record')} ({best.tonnes_per_ha:.1f} t/ha); lowest: "
                 f"{_in_record(here, low.plot, low_link, 'harvest record')} ({low.tonnes_per_ha:.1f} t/ha)."
                 ) if mean is not None else "."
        # what the other records say about the lowest plots: only where both rows are linked to the same field
        samples: dict[int, list[farm_records.SoilSample]] = {}
        for _, s, link in record_links.soil(here.records, here.linked):
            if link is not None and link.number is not None and _soil_flags(s):
                samples.setdefault(link.number, []).append(s)
        notes = []
        for _, h, link in measured[-2:]:
            below = samples.get(link.number, []) if link is not None and link.number is not None else []
            # a field with several samples: the most acidic one below the guide is the one said
            sample = min(below, key=lambda s: s.ph if s.ph is not None else 99.0, default=None)
            if sample is not None:
                notes.append(f"{_where(here, link)} also tested {', '.join(_soil_flags(sample)).lower()} "
                             f"(pH {_num(sample.ph, 1)})")
        if notes:
            what += " " + "; ".join(notes) + ": the soil may explain part of the gap."
    else:
        what += "."
    if here.plots is not None:
        what += _not_linked_note(_waiting(here, placed), len(placed), "harvests")
    facts = [{"label": f"{' · '.join(x for x in (h.plot, h.farmer) if x) or 'Harvest'} · {_where(here, link)}",
              "value": f"{_num(h.harvest_kg, 0)} kg" + (f" · {h.tonnes_per_ha:.1f} t/ha" if h.tonnes_per_ha is not None else "")}
             for _, h, link in (measured or placed)[:12]]
    items = []
    for _, h, link in measured[-3:]:
        plot = _plot_of(here, link)
        if plot is not None:
            items.append(_plot_item(analysis, plot, f"{h.tonnes_per_ha:.1f} t/ha last harvest"))
    warnings = [link.note for _, _, link in placed if link is not None and link.note and not link.elsewhere]
    warnings += [w for d, _ in rows for w in d.warnings]
    return _answer(
        "history", analysis, here, what=what,
        why="Harvests by plot show which plots keep doing badly, so the next season's effort goes where it pays back in crop.",
        todo=("Walk the lowest plots with this season's photo: are they behind again? Add each new season's records "
              "to see the trend."),
        how_sure=_how_sure(_RECORDS_SURE,
                           ["From the farm's own records", "Read from the document by an AI vision model: check the numbers"]
                           + warnings[:2], None),
        terms=["hectare", "vision_model"], facts=facts, items=items,
        upload=_upload(analysis, "Add more harvest records"))


_ANSWERS: dict[str, Callable[[PhotoAnalysis, Here], dict[str, Any]]] = {
    "fertilizer": _fertilizer,
    "plots_green": _plots_green,
    "crop_types": _crop_types,
    "plot_problems": _plot_problems,
    "weeds": _weeds,
    "plot_stage": _plot_stage,
    "weak_spots": _weak_spots,
    "satellite": _satellite,
    "bare_ground": _bare_ground,
    "close_look": _close_look,
    "soil": _soil_card,
    "water": _water,
    "field_outlines": _field_outlines,
    "history": _history_card,
    "learn_camera": _learn_camera,
    "plant_count": _plant_count,
}


# --- Questions for Sage --------------------------------------------------------------------

ASKS_PER_ANSWER = 3
ASKS_PER_DECK = 3


def _context(analysis: PhotoAnalysis) -> str:
    look = analysis.look
    return f'On my drone photo "{look.layer_name}"' + (f" ({look.place})" if look.place else "")


def _main_crop(here: Here) -> Optional[str]:
    """The crop the vision model named in most plots, if it named any."""
    if here.plots is None or here.survey is None:
        return None
    named = [c for c, _, _ in _crop_totals(_looked(here.plots, here.survey)) if c not in _NOT_A_CROP]
    return _crop_words(named[0]) if named else None


def _sage_finds(plot: dict[str, Any]) -> str:
    """The number Sage finds a plot by. A field the person outlined and a plot Ingabe found can carry the same one: the
    question says whose it is (CountPlantsArgs.outlined_field)."""
    return f"a field I outlined, number {plot['field']}" if plot.get("field") else f"plot number {plot['number']}"


def _asks(card_id: str, analysis: PhotoAnalysis, here: Here, items: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Follow-up questions for Sage, written from what this answer found, with the photo and place named.

    Sage can then bring in what a drone photo cannot show: rain, satellite history, soil, the season."""
    ctx = _context(analysis)
    crop = _main_crop(here) or "the crop"
    # Items are plots, by number. A name given in Ingabe is left out here: Sage finds a plot by its number.
    by_id = {str(p["number"]): {**p, "field_name": None} for p in here.plots.plots()} if here.plots is not None else {}
    shown = [by_id[item["id"]] for item in items[:3] if item["id"] in by_id]
    said = _plots_said(shown) if shown else None
    first = _plot_label(shown[0]).split(" · ")[0] if shown else None
    are = "is" if len(shown) == 1 else "are"
    rain = ("Has it rained enough here?", f"{ctx}: how much rain fell here in the last 30 days compared with "
                                          f"normal for this season, and is {crop} short of water?")
    asks: dict[str, list[tuple[str, str]]] = {
        "plots_green": ([(f"Why {are} {said} paler?", f"{ctx}, {said} {are} the least green of the plots "
                         "with a crop. What could explain it here (rain, soil, planting date, pests), and what should "
                         "be checked first?")] if said else []) + [rain],
        "weak_spots": [("What could hold this crop back?", f"{ctx}: some parts look less green. What could hold "
                        f"{crop} back here this season, and what should a farmer check?"), rain],
        "plot_problems": ([(f"What could cause this in {first}?", f"{ctx}, {first} shows {items[0]['detail'].split(' · ')[0]} "
                            f"from the air. What are the likely causes for {crop} in this area and season, and what "
                            "should the farmer check on the ground?")] if first else [])
        + [(f"Which pests threaten {crop} now?", f"{ctx}: which pests or diseases are a risk for {crop} in this "
            "district at this time of the season, and what are the first signs to look for?")],
        # with no crop named yet there is no "most plots grow ...": Sage is not told a finding nobody made
        "crop_types": [(f"How is {crop} doing this season?", (f"{ctx}, most plots the model could name grow {crop}. "
                                                              if _main_crop(here) else f"{ctx}: ")
                        + f"How is {crop} doing this season around this photo, in its cell: rain, satellite greenness "
                        "and risks?"),
                       ("Which crop suits this soil best?", f"{ctx}: what does the soil here suit best, and what is it "
                        "short of?")],
        "plot_stage": ([(f"Why {are} {said} behind?", f"{ctx}, {said} {'looks' if len(shown) == 1 else 'look'} younger "
                         "than most plots of the same crop. Did the rains start late or unevenly here this season? What "
                         "can still be done?")] if said else []) + [rain],
        "weeds": [(f"When should {crop} be weeded?", f"{ctx}: when and how should {crop} be weeded at this stage, and "
                   "which herbicide, if any, is safe for it?")],
        # worded so that Sage answers it from the satellite view with no model (sage_routing.build_project_fast_tool_call:
        # crop health on a farm's drone photo; naming NDVI would send it to the model instead, tested): the same
        # sentences, and plants on the map (one map of the land shows at a time)
        "satellite": [(SATELLITE_ON_MAP, f"{ctx}: show crop health and soil moisture on this photo."), rain],
        "bare_ground": [("Was this land planted last season?", f"{ctx}: some land is bare now. Using satellite "
                         "greenness for the past seasons, was this land planted before, and when?")],
        "soil": [("What fertilizer does this soil need?", f"{ctx}: from the soil here, which fertilizer and how much "
                  f"would suit {crop}, and when should it go on?")],
        "water": [rain, ("Is a dry spell coming?", f"{ctx}: what is the rain forecast here for the next 10 days?")],
        "field_outlines": [("Which sector are these plots in?", f"{ctx}: which sector and cell is this, and how much "
                            "of the sector's land is farmed?")],
        "history": [("How green was this place in past seasons?", f"{ctx}: compare satellite greenness here over the "
                     "last seasons. Were any seasons clearly worse?")],
    }
    # A document's own plot names are not the photo's: Sage is told the photo's field only for a linked row.
    not_here = "which is not linked to a field on this photo, so its name is the document's own, not a plot of the photo"
    acid = [(s, link) for _, s, link in record_links.soil(here.records, here.linked) if s.ph is not None]
    if acid:
        worst, link = min(acid, key=lambda t: t[0].ph or 0)
        if worst.ph is not None and worst.ph < SOIL_GUIDE["ph"]:
            plot = _plot_of(here, link)
            short = (_plot_label(plot) if plot is not None
                     else f"sample {worst.sample or worst.place or 'with the lowest pH'} of the lab report")
            where = f"{short} ({_sage_finds(plot)})" if plot is not None else f"{short}, {not_here}"
            asks["soil"] = [(f"How much lime for pH {worst.ph:.1f} in {short}?",
                             f"{ctx}: the lab report shows pH {worst.ph:.1f}, phosphorus {_num(worst.phosphorus_mg_kg, 1)} "
                             f"mg/kg and potassium {_num(worst.potassium_cmol_kg, 2)} cmol/kg in {where}. How much lime and "
                             f"which fertilizer would suit {crop} there, and when should they go on?")] + asks["soil"]
    harvested = [(h, link) for _, h, link in record_links.harvests(here.records, here.linked) if h.tonnes_per_ha is not None]
    if harvested:
        low, link = min(harvested, key=lambda t: t[0].tonnes_per_ha or 0)
        plot = _plot_of(here, link)
        short = _plot_label(plot) if plot is not None else f'"{low.plot}" in the harvest record'
        where = f"{short} ({_sage_finds(plot)})" if plot is not None else f"{short}, {not_here},"
        asks["history"] = [(f"Why did {short} harvest only {low.tonnes_per_ha:.1f} t/ha?",
                            f"{ctx}: {where} harvested {low.tonnes_per_ha:.1f} t/ha of {low.crop or 'the crop'} in "
                            f"{low.season or 'the last season'}. Using rain, satellite greenness and soil for this place, "
                            "what most likely held it back?")] + asks["history"]
    if card_id == "plant_count":  # asked of Sage only where a count can be given, and for a plot that can be counted
        no_number = {f.number for f in here.fields if f.no_number}
        first = (min((p for p in _countable_plots(here) if p["number"] not in no_number), key=lambda p: p["number"], default=None)
                 if countable(analysis) else None)
        if first is None:
            return []
        named = _plot_label(first)
        asked = f"{ctx}: how many plants are in {named} ({_sage_finds(first)})?"
        # a sharp photo's numbers are on the answer already: what Sage adds is each plant on the map
        asks["plant_count"] = [(f"Show each plant counted in {named}", f"{asked} Show each one on the map.")
                               if counted_by_itself(analysis) else (f"How many plants are in {named}?", asked)]
    if card_id == "close_look":
        if here.look is None or here.look.result is None or not close_look.to_check(here.look.result):
            return []
        asks["close_look"] = [("Which of these matters most now?", f"{ctx}: a close look at it lists things to check on the "
                               "ground. Which of them matter most here at this time of the season, and what should someone "
                               "look for at each?")]
    chosen = asks.get(card_id) or [(f"Ask Sage: {_CARD_BY_ID[card_id].question.lower()}",
                                    f"{ctx}: {_CARD_BY_ID[card_id].question}")]
    return [{"label": label, "prompt": prompt} for label, prompt in chosen[:ASKS_PER_ANSWER]]


def _deck_asks(analysis: PhotoAnalysis, here: Here) -> list[dict[str, str]]:
    """A few questions for Sage built from what this photo shows, those about its own plots first; a seed gives another few."""
    found: dict[str, dict[str, str]] = {}  # by label: two cards can ask the same
    for card_id in ("plot_problems", "plot_stage", "plots_green", "crop_types", "water", "bare_ground", "soil", "history"):
        if card_id in _SURVEY_CARDS and here.survey is None or card_id in _PLOT_CARDS and here.plots is None:
            continue
        items: list[dict[str, Any]] = []
        if card_id in ("plot_problems", "plot_stage", "plots_green"):
            items = answer_card(card_id, analysis, here)["items"]
            if not items:
                continue
        for ask in _asks(card_id, analysis, here, items)[:1]:
            found.setdefault(ask["label"], ask)
    asks = list(found.values())
    if here.seed:
        random.Random(here.seed).shuffle(asks)
    return asks[:ASKS_PER_DECK]


def answer_card(card_id: str, analysis: PhotoAnalysis, here: Here) -> dict[str, Any]:
    """The answer to one card; KeyError for one this photo has not. Soil and water read external data (blocking)."""
    if card_id not in {card.id for card in _asked_here(here)}:
        raise KeyError(card_id)
    none = _no_plot(here)
    answer = (_without_plots(card_id, analysis, here, none) if none and _only_wants_a_plot(card_id, analysis, here)
              else _warm_light(card_id, analysis, here) if card_id in _COLOUR_CARDS and analysis.look.warm_light
              else _ANSWERS[card_id](analysis, here) if card_id in _ANSWERS
              else _coming(card_id, analysis, here))
    answer["ask_sage"] = _asks(card_id, analysis, here, answer["items"])
    return parcel_words.of_parcels(answer) if _by_parcel(here) else answer


_DOCUMENT_CARDS = {"soil": farm_records.SOIL_REPORT, "history": farm_records.HARVEST_RECORDS}


def documents(card_id: str, analysis: PhotoAnalysis, here: Here) -> list[dict[str, str]]:
    """The farm's documents this card reads, each with where it is removed. A document that was neither a soil report
    nor harvest records feeds no card; it is listed on both so it can still be taken out. Not part of a card's
    answer: the route adds the list only for a reader who may remove a document (file names are the farm's own)."""
    kind = _DOCUMENT_CARDS.get(card_id)
    if kind is None:
        return []
    out = []
    for doc in here.records:
        if doc.kind not in (kind, "other"):
            continue
        rows = (f"{len(doc.soil_samples)} soil sample{'' if len(doc.soil_samples) == 1 else 's'}"
                if doc.kind == farm_records.SOIL_REPORT
                else f"{len(doc.harvests)} harvest{'' if len(doc.harvests) == 1 else 's'}"
                if doc.kind == farm_records.HARVEST_RECORDS else "not a soil report or harvest records: no card uses it")
        lab = (doc.source or doc.title or "").split(";")[0].strip()
        out.append({"id": doc.id, "label": " · ".join(x for x in (doc.filename, lab, doc.date) if x),
                    "detail": f"{rows} · added {doc.added_at[:10]}",
                    "href": f"/api/layer/{analysis.layer_id}/records/{doc.id}"})
    return out

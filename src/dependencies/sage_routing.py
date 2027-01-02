"""Sage routing: pre-classify the user turn so we can skip the heavy tool
schema and send the request to a faster, cheaper model when nothing is at
stake.

Why this exists
---------------
Every Sage turn ships ~6.7K tokens of system prompt and ~13.4K tokens of
tool schemas (60 tools) to the LLM. On a 31B model hosted in another
continent, the prefill alone dominates time-to-first-token even for "hi".

Two levers here:

1. **Small-talk fast-path** — if the user said something trivial (greeting,
   thanks, ack), there is no possible tool call. We bypass the tool list
   entirely, replace the system prompt with a one-liner, and route the
   request to the local Gemma 4 brain model instead of the transatlantic
   31B. This is the bulk of the win.

2. **Tool subsetting** — if the user is clearly in one domain (map edit,
   agriculture, user-raster analysis, brain), trim the tool list to that
   domain plus a small always-on set. The LLM still sees 1-15 tools, not
   60. We only do this when classification is high-confidence; otherwise
   we send the full list (current behavior).

The router is intentionally regex-based and dependency-free. A misroute
costs the user one extra "what?" round-trip; a subtle ML model costs us
more latency than the problem we're trying to solve.
"""

from __future__ import annotations

import calendar
import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import date
from typing import Iterable, Sequence

from src.llm_defaults import DEFAULT_SMALL_TALK_MODEL
from src.services import card_questions, industry, photo_context, registered_parcels
from src.services.admin_boundaries import ON_THE_MAP, RWANDA_DISTRICTS
from src.services.raster_object_candidates import DEFAULT_MAX_SAMPLE_PIXELS

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Tool category map
# ---------------------------------------------------------------------------
# Categories used by the router. ALWAYS_ON tools are included in every
# non-small-talk turn regardless of classification.
ALWAYS_ON = "always_on"
MAP_EDIT = "map_edit"
SATELLITE = "satellite"
AGRICULTURE = "agriculture"
USER_RASTER = "user_raster"
BRAIN = "brain"
SPATIAL_INSIGHT = "spatial_insight"
TOWERS = "towers"


@dataclass(frozen=True)
class FastToolCall:
    """Deterministic tool route that can bypass the LLM safely."""

    tool_name: str
    arguments: dict[str, object]
    reason: str


@dataclass(frozen=True)
class GeospatialEvidenceDecision:
    """Evidence-first route for geospatial questions.

    This is intentionally separate from `FastToolCall`: a decision may point to
    an engine that should be wired next, but should not be fast-routed until the
    concrete backend tool exists.
    """

    source_kind: str
    task: str
    primary_tool: str | None
    evidence_level: str
    should_fast_route: bool
    reason: str
    supporting_tools: tuple[str, ...] = ()


RASTER_OBJECT_CANDIDATES_TOOL = "analyze_raster_object_candidates"
ADMIN_BOUNDARY_TOOL = "show_admin_boundary"
RASTER_H3_CONTEXT_TOOL = "create_raster_h3_context_layer"
RASTER_FACT_TOOL = "describe_user_raster"
# In a farm project a question about the crops on a drone photo is answered from the satellite (NDVI over the
# whole photo, and soil moisture), not from the photo's colours (Roger, 2026-11-22).
SATELLITE_VIEW_TOOL = "show_plants_and_soil_from_satellite"
# The same for one village, cell, sector or district named in the question, with or without a photo (Roger, 2026-12-24).
PLACE_PLANTS_TOOL = "show_plants_of_a_place"
# One registered parcel, named by its number in the land register (Roger, 2026-12-28).
PARCEL_TOOL = "show_registered_parcel"
# No tool of the model's: the question card that answers a question about the drone photo, said in the chat (card_questions).
PHOTO_CARD = "drone_cards"

# Tools that build_fast_tool_call can return and that message_routes runs
# deterministically, without a model call, when the map state allows it.
FAST_PATH_TOOLS = frozenset({
    ADMIN_BOUNDARY_TOOL,
    RASTER_H3_CONTEXT_TOOL,
    RASTER_OBJECT_CANDIDATES_TOOL,
    RASTER_FACT_TOOL,
    SATELLITE_VIEW_TOOL,
    PLACE_PLANTS_TOOL,
    PARCEL_TOOL,
    PHOTO_CARD,
})

# Map tool name -> category. Tools not in this dict are treated as
# "uncategorized" and included whenever we cannot rule them out (i.e.
# whenever we fall back to the full list). Category labels reflect what
# the tool is *for*, not which file it lives in.
#
# Fail-open contract: when a new tool is added to `tools.json` or the
# Pydantic registry without a matching entry here, the router will keep
# it in the filtered set. That means new tools work immediately at the
# cost of slightly looser filtering until they are categorized. This
# trades some latency for correctness — the alternative (silently
# dropping uncategorized tools) is the failure mode we never want.
_TOOL_CATEGORIES: dict[str, str] = {
    # --- Always available: trivial display + geocoding ---
    # Keep this set intentionally small. Satellite tools are not always-on:
    # plain "show me Nyamagabe" should prefer admin boundaries/locations, not
    # drift into imagery unless the user asks for imagery or an index.
    "zoom_to_bounds": ALWAYS_ON,
    "create_point_layer": ALWAYS_ON,
    "search_location": ALWAYS_ON,
    "reverse_geocode_coordinates": ALWAYS_ON,
    "list_admin_units": ALWAYS_ON,
    "add_layer_to_map": ALWAYS_ON,
    # Show results that other tools return (flood polygons, saved layers).
    "display_layer": ALWAYS_ON,
    "display_geojson_layer": ALWAYS_ON,
    # --- Map editing / postgis / generic geoprocessing ---
    "new_layer_from_postgis": MAP_EDIT,
    "set_layer_style": MAP_EDIT,
    "add_land_cover_layer": MAP_EDIT,
    # --- Satellite imagery ---
    "search_satellite_imagery": SATELLITE,
    "display_satellite_layer": SATELLITE,
    "compute_spectral_index": SATELLITE,
    # --- Agricultural data products ---
    "get_field_health": AGRICULTURE,
    "show_plants_and_soil_from_satellite": AGRICULTURE,
    "show_plants_of_a_place": AGRICULTURE,
    "show_registered_parcel": ALWAYS_ON,  # it finds a place, as search_location does
    "get_ndvi_stats": AGRICULTURE,
    "get_cell_ndvi_stats": AGRICULTURE,
    "get_soil_properties": AGRICULTURE,
    "get_parcel_ndvi_stats": AGRICULTURE,
    "get_agri_indices": AGRICULTURE,
    "query_worldcover_stats": AGRICULTURE,
    "get_anomaly_alerts": AGRICULTURE,
    "get_yield_risk": AGRICULTURE,
    "get_drought_status": AGRICULTURE,
    "get_farm_emissions": AGRICULTURE,
    "get_crop_growth_stage": AGRICULTURE,
    "get_weather_stats": AGRICULTURE,
    "get_forecast": AGRICULTURE,
    "get_forecast_accuracy": AGRICULTURE,
    "get_soil_moisture": AGRICULTURE,
    "get_evapotranspiration": AGRICULTURE,
    "detect_dry_spells": AGRICULTURE,
    "get_insurance_accuracy": AGRICULTURE,
    "get_insurance_intelligence": AGRICULTURE,
    "predict_ndvi_from_sar": AGRICULTURE,
    "detect_flood_extent": AGRICULTURE,
    # --- User-uploaded raster (drone, COG) analysis ---
    "describe_user_raster": USER_RASTER,
    "compute_zonal_stats": USER_RASTER,
    "interpret_raster_health": USER_RASTER,
    "analyze_rgb_field": USER_RASTER,
    "read_pixel_at": USER_RASTER,
    "get_value_distribution": USER_RASTER,
    "find_stress_zones": USER_RASTER,
    "compare_rasters": USER_RASTER,
    "evaluate_insurance_trigger": USER_RASTER,
    "get_drone_photo_findings": USER_RASTER,
    "count_plants_in_plot": USER_RASTER,
    # --- H3/city/environment insight layers ---
    "create_raster_h3_context_layer": SPATIAL_INSIGHT,
    "analyze_raster_object_candidates": SPATIAL_INSIGHT,
    # --- Knowledge graph / Brain ---
    "search_brain": BRAIN,
    "get_entity": BRAIN,
    "add_observation": BRAIN,
    "brain_graph_query": BRAIN,
    "brain_trajectory": BRAIN,
    # --- Telecom towers (TOWERS): a photo inspection's equipment counted by a person (switch TOWERS) ---
    "get_tower_inspection_findings": TOWERS,
    "tower_photos_needing_review": TOWERS,
}


# ---------------------------------------------------------------------------
# Small-talk detection
# ---------------------------------------------------------------------------
# Tight allowlist of patterns. We only trigger on clear, short, tool-free
# turns. Anything that mentions a place, a layer, a number, or a verb that
# could imply data work falls through to the normal path.
_SMALL_TALK_MAX_LEN = 80

_SMALL_TALK_PATTERNS = [
    re.compile(r"^(hi+|hey+|hello+|yo|sup|howdy)\b[\s!.,?]*$", re.IGNORECASE),
    re.compile(r"^(good\s+(morning|afternoon|evening|day))[\s!.,?]*$", re.IGNORECASE),
    re.compile(
        r"^(thanks?|thank\s+you|thx|ty|cheers|merci|murakoze)[\s!.,?]*$", re.IGNORECASE
    ),
    re.compile(
        r"^(ok|okay|cool|nice|great|awesome|got\s+it|sounds\s+good)[\s!.,?]*$",
        re.IGNORECASE,
    ),
    re.compile(r"^(yes|no|yep|nope|sure|maybe)[\s!.,?]*$", re.IGNORECASE),
    re.compile(
        r"^(how\s+(are\s+you|r\s+u|is\s+it\s+going)|what's\s+up|whats\s+up)[\s!.,?]*$",
        re.IGNORECASE,
    ),
    re.compile(r"^(bye|goodbye|see\s+you|see\s+ya|later|cya)[\s!.,?]*$", re.IGNORECASE),
    re.compile(
        r"^(who\s+are\s+you|what\s+are\s+you|what\s+can\s+you\s+do)\??$", re.IGNORECASE
    ),
]

# Words that, if present, override the small-talk match. The user might
# *open* with "hi" but follow with a real ask; we only fire on pure
# small-talk turns.
_DOMAIN_BLOCKERS = re.compile(
    r"\b("
    r"map|layer|field|farm|province|district|sector|cell|village|parcel|"
    r"admin|administrative|boundary|boundaries|location|"
    r"ndvi|ndwi|nbr|sar|ndre|raster|drone|satellite|cog|"
    r"insurance|harvest|yield|crop|soil|weather|forecast|drought|flood|"
    r"rainfall|temperature|moisture|"
    r"rwanda|kigali|musanze|huye|kayonza|gicumbi|nyagatare|nyabihu|"
    r"nyamagabe|rulindo|ruhanga|gasabo|rusizi|"
    r"show|display|plot|render|zoom|find|search|analyze|analyse|compute|"
    r"upload|download|export|"
    r"yesterday|today|tomorrow|week|month|season|year|january|february|"
    r"march|april|may|june|july|august|september|october|november|december"
    r")\b",
    re.IGNORECASE,
)


# Trailing chars to strip before matching small-talk patterns. Users hit
# any of these as typos or stylistic flourishes after a greeting:
#   "hi'"  "hi!"  "hi."  "hi..."  "hi ?"  "hi !!"  "hi 😀"
# Stripping them widens the regex's catch radius without rewriting it.
# Emoji + miscellaneous Unicode punctuation get the same treatment via
# the str.isalnum() filter in _normalize_for_smalltalk_match.
_SMALL_TALK_TRAILING_STRIP = r"""!.,?'"`~*_-…—:;)]}>/\\"""


def _normalize_for_smalltalk_match(text: str) -> str:
    """Strip whitespace + trailing non-word punctuation/emoji before matching.

    The small-talk regex needs an exact-end anchor (`$`) so it doesn't
    accidentally match phrases that *start* with a greeting. But that
    same anchor makes `hi'`, `hi!`, `hi 😀` slip through to the slow
    path. Normalize-then-match keeps the regex strict while accepting
    the common typo / decoration patterns users actually send.
    """
    s = text.strip()
    # Drop trailing whitespace + any chars in our explicit strip set.
    s = s.rstrip(_SMALL_TALK_TRAILING_STRIP + " \t")
    # Drop trailing non-alphanumeric chars (catches emoji, smart quotes,
    # zero-width joiners, etc.). Loop is bounded by str length.
    while s and not s[-1].isalnum():
        s = s[:-1]
    return s


def detect_small_talk(text: str) -> bool:
    """Return True if `text` is pure small-talk that needs no tools.

    Conservative by design: the cost of a false negative (treating a real
    ask as small-talk) is a useless reply, and the cost of a false
    positive (treating small-talk as a real ask) is one slow turn. We
    skew toward false positives.
    """
    if not text:
        return False
    stripped = text.strip()
    if len(stripped) > _SMALL_TALK_MAX_LEN:
        return False
    if _DOMAIN_BLOCKERS.search(stripped):
        return False
    normalized = _normalize_for_smalltalk_match(stripped)
    if not normalized:
        return False
    return any(p.match(normalized) for p in _SMALL_TALK_PATTERNS)


# ---------------------------------------------------------------------------
# Tower and telecom equipment
# ---------------------------------------------------------------------------
# English, French (antenne, pylône, mât, parabole = dish, faisceau hertzien = microwave link, abri = shelter,
# station de base, unité radio, télécom) and Kinyarwanda (umunara / iminara = tower, "ku munara" = on the tower,
# antene = antenna, itumanaho = telecommunication); the French and Kinyarwanda terms need native-speaker review.
# "sector" alone is not here: it is also Rwanda's umurenge. Antenna sectors are found by their antenna or panel
# word. Bounded by letters and digits only, so a word inside a layer name joined by "_" ("Mast_site_Kicukiro") is
# found. Literal alternatives only, so the search stays linear (CODING_STANDARDS 2026-10-11): ~0.1-0.4 s on a
# crafted 1 MB message, measured; the helpers below read at most _ROUTED_CHARS.
_TOWER_WORDS = re.compile(
    r"(?<![^\W_])(?:"
    r"towers?|masts?|monopoles?|pyl[oô]ne?s?|antenn?(?:a|ae|as|e|es)|"
    r"rrus?|rrhs?|radio\s+(?:units?|heads?)|microwaves?|dish(?:es)?|panels?|shelters?|"
    r"base\s+stations?|bts|cell\s+sites?|telcos?|t[eé]l[eé]com(?:munications?|s)?|"
    r"mâts?|paraboles?|faisceaux?\s+hertziens?|abris?|stations?\s+de\s+base|unit[eé]s?\s+radio|micro-?ondes?|"
    r"[ui]?m[ui]nara|itumanaho|"
    r"bolts?|boulons?"
    r")(?![^\W_])",
    re.IGNORECASE,
)


# A question to Sage is far shorter; a pasted document is read only this far by the word checks below.
_ROUTED_CHARS = 20_000


def mentions_tower_equipment(text: str) -> bool:
    """True when a message talks about masts, antennas, dishes or other telecom equipment."""
    return bool(_TOWER_WORDS.search(str(text or "")[:_ROUTED_CHARS]))


# What the tower tools answer: how many parts, the equipment or inventory, or which photos still need checking.
# Tower words alone (a storm before tower climbs, "describe the tower photo", a flood near a mast, damage on a mast)
# name the towers category but are not answered by its tools, so they never narrow the list to them
# (`categories_answering`). English, French and Kinyarwanda ("-ngahe" = how many, ibikoresho = equipment, "genzur-" =
# check); the French and Kinyarwanda terms need native-speaker review. Literal alternatives and bounded repeats only,
# so the searches stay linear (CODING_STANDARDS 2026-10-11).
_TOWER_COUNT_WORDS = re.compile(
    r"(?<![^\W_])(?:"
    r"how\s+many|count(?:s|ed|ing)?|number\s+of|inventor(?:y|ies)|equipment|"
    r"combien|nombre|compter|comptez|comptage|inventaires?|[ée]quipements?|"
    r"[a-z]{0,3}ngahe|ibikoresho"
    r")(?![^\W_])",
    re.IGNORECASE,
)
_PHOTO_WORDS = re.compile(r"(?<![^\W_])(?:photos?|pictures?|images?|foto|amafoto)(?![^\W_])", re.IGNORECASE)
_CHECK_WORDS = re.compile(
    r"(?<![^\W_])(?:check(?:s|ed|ing)?|unchecked|review(?:s|ed|ing)?|v[ée]rifi(?:er|[ée]e?s?)|"
    r"[a-z]{0,6}genzur[a-z]{0,4})(?![^\W_])",
    re.IGNORECASE,
)


# The defects the inspection tools answer: missing or loose bolts on a tower.
_DEFECT_WORDS = re.compile(r"(?<![^\W_])(?:bolts?|boulons?)(?![^\W_])", re.IGNORECASE)


def asks_about_tower_work(text: str) -> bool:
    """True when a message asks what the inspection tools answer: a count, the equipment, the bolt defects,
    or photos to check."""
    head = str(text or "")[:_ROUTED_CHARS]
    return bool(_TOWER_COUNT_WORDS.search(head) or _DEFECT_WORDS.search(head)
                or (_PHOTO_WORDS.search(head) and _CHECK_WORDS.search(head)))


# ---------------------------------------------------------------------------
# Intent classification
# ---------------------------------------------------------------------------
# Weather and hazard words select the agriculture category, where the weather and flood tools are filed, but those
# tools serve every industry (industry.CAPABILITIES): on a Telecom project such a question is not a
# farm question.
_WEATHER_HAZARD_WORDS = re.compile(
    r"\b(flood|water|rain(?:fall|s|ed|y|ing)?|precip|weather|forecast|temperature)\b",
    re.IGNORECASE,
)


def asks_about_weather_or_hazards(text: str) -> bool:
    """True when a message asks about rain, weather, forecasts, temperature, water or floods."""
    return bool(_WEATHER_HAZARD_WORDS.search(str(text or "")[:_ROUTED_CHARS]))


# Farm and vegetation words, whose tools are agriculture-only (industry.CAPABILITIES): crops, farms, harvests, soil,
# drought and dry spells, crop insurance, farm data products, and vegetation indices. The agriculture category is also
# selected by words said in every industry ("field team", "yield", "alarm trigger", "Season A") and by data sources
# ("SAR", "CHIRPS"); those are kept apart below and are not farm questions.
_FARM_WORDS = re.compile(
    r"\b(farm|crop|harvest|drought|soil|evapo|ndre|insurance|payout|wapor|food\s+security|fewsnet|"
    r"maize|beans|rice|cassava|coffee|tea|sorghum|wheat|growing\s+season|dry\s+spell)\b",
    re.IGNORECASE,
)
_VEGETATION_WORDS = re.compile(r"\b(ndvi|ndwi|evi|savi|vegetation)\b", re.IGNORECASE)


def asks_about_farming(text: str) -> bool:
    """True when a message names crops, farms, harvests, soil, vegetation, drought or crop insurance."""
    head = str(text or "")[:_ROUTED_CHARS]
    return bool(_FARM_WORDS.search(head) or _VEGETATION_WORDS.search(head))


# Map keyword regex -> categories to enable. Multi-match is fine; we union.
_INTENT_KEYWORDS: list[tuple[re.Pattern[str], frozenset[str]]] = [
    # Rwanda administrative boundaries / plain place display.
    (
        re.compile(
            r"\b("
            r"admin(?:istrative)?|boundar(?:y|ies)|"
            r"province|district|sector|cell|village|"
            r"intara|akarere|umurenge|akagari|umudugudu|"
            r"show\s+me|show|display|locate|where\s+is|find|zoom\s+to"
            r")\b",
            re.IGNORECASE,
        ),
        frozenset({MAP_EDIT}),
    ),
    # Map / layer editing
    (
        re.compile(
            r"\b(layer|style|symbology|postgis|sql|geojson|flatgeobuf|"
            r"reproject|buffer|dissolve|merge|clip|intersect|join|grid|"
            r"zonal|aggregate|h3|hex|hexagon|whitebox|geolibre|rust|terrain|runoff|"
            r"housing|house|houses|building|buildings|open\s+buildings|"
            r"settlement|city|urban|"
            r"infrastructure|road|roads|bridge|drainage|culvert|environment|"
            r"pollution|erosion)\b",
            re.IGNORECASE,
        ),
        frozenset({MAP_EDIT, SPATIAL_INSIGHT}),
    ),
    # Satellite imagery (Earth Search, Sentinel-2)
    (
        re.compile(
            r"\b(sentinel|sentinel-?2|landsat|tci|true\s*color|"
            r"satellite\s+(image|imagery|scene)|cog\s+tile|"
            r"ndvi|ndwi|nbr|spectral\s+index|natural\s+color|s2|"
            r"satellite|imagery|optical\s+(?:image|scene)s?)\b",
            re.IGNORECASE,
        ),
        frozenset({SATELLITE}),
    ),
    # Vegetation questions. The NDVI-by-place and anomaly tools are filed under
    # agriculture, so "NDVI for Nyagatare" offered only the imagery tools and
    # Sage could not answer it (2026-10-08 picker test: 27 of 216 right tools dropped).
    (_VEGETATION_WORDS, frozenset({SATELLITE, AGRICULTURE})),
    (re.compile(r"\b(indices|anomal(?:y|ies|ous))\b", re.IGNORECASE), frozenset({SATELLITE, AGRICULTURE})),
    # Greenness indices made from red, green and blue only fit a drone photo.
    (
        re.compile(r"\b(greenness|grvi|vari|exg|rgb\s+ind(?:ex|ices))\b", re.IGNORECASE),
        frozenset({USER_RASTER, SATELLITE}),
    ),
    # Agriculture / insurance
    (_FARM_WORDS, frozenset({AGRICULTURE})),
    # Words said in every industry, and data sources, whose tools are filed under agriculture.
    (
        re.compile(r"\b(field|yield|moisture|emission|trigger|sar|alos|cygnss|chirps|season\s*[abc])\b",
                   re.IGNORECASE),
        frozenset({AGRICULTURE}),
    ),
    # Weather and hazards: their tools are filed under agriculture.
    (_WEATHER_HAZARD_WORDS, frozenset({AGRICULTURE})),
    # User-uploaded raster (drone ortho, custom COG). Layer names join words with "_" ("Cyampirita_Orthophoto"),
    # so "ortho" and "drone" match inside a name; plots, plants and weeds are only seen on drone photos.
    (
        re.compile(
            r"(?<![A-Za-z0-9])(?:ortho(?:photo|mosaic)?|drone)|"
            r"\b(my\s+(field|raster|cog|drone|ortho|image)|"
            r"this\s+(raster|drone|ortho|image|cog|photo)|"
            r"uploaded|tiff|geotiff|plots?|umurima|imirima|plants?|weed(?:s|ing|y)?|stand\s+count|"
            r"what\s+is\s+growing|"
            r"stress\s+zone|pixel|histogram|distribution|"
            r"what\s+(is|are)\s+(happening|we\s+seeing)\s+(in|on|with)\s+(this|my)\s+(raster|drone|ortho|image|map)|"
            r"what'?s\s+(happening|visible|going\s+on)\s+(in|on|with)\s+(this|my)\s+(raster|drone|ortho|image|map)|"
            r"compare\s+(raster|image)|similar\s+tile|find\s+similar|"
            r"rasters?|flights?|plot\s*\d+|field\s*\d+)\b",
            re.IGNORECASE,
        ),
        frozenset({USER_RASTER, SPATIAL_INSIGHT}),
    ),
    # A layer named like an upload ("Plot9_NDVI", "Farm_A_Orthophoto"): the
    # underscore hides the word from the \b patterns above.
    (
        re.compile(r"[a-z0-9]_(?:ndvi|ortho\w*|rgb|dsm|dtm)\b", re.IGNORECASE),
        frozenset({USER_RASTER, SPATIAL_INSIGHT}),
    ),
    # H3-first spatial intelligence for housing, infrastructure, environment,
    # city, and drone/basemap analysis.
    (
        re.compile(
            r"\b(h3|hex|hexagon|spatial\s+insight|insight\s+layer|"
            r"housing|house|houses|building|buildings|open\s+buildings|"
            r"settlement|city|urban|"
            r"infrastructure|road|roads|bridge|bridges|drainage|culvert|"
            r"environment|pollution|erosion|runoff|whitebox|geolibre|rust|terrain|"
            r"drone\s+analysis|basemap|satellite\s+basemap)\b",
            re.IGNORECASE,
        ),
        frozenset({SPATIAL_INSIGHT, MAP_EDIT, USER_RASTER}),
    ),
    # Masts, antennas, dishes and other telecom equipment.
    (_TOWER_WORDS, frozenset({TOWERS})),
    # Knowledge graph / Brain
    (
        re.compile(
            r"\b(brain|entity|observation|knowledge|"
            r"who\s+is|what\s+is\s+the\s+(rab|minagri|bk|bnr|naeb)|"
            r"institution|cooperative|government|ministry|partner|"
            r"notes?|remember|field\s+visit|log\s+(?:a|an|this|that)|what\s+do\s+we\s+know)\b",
            re.IGNORECASE,
        ),
        frozenset({BRAIN}),
    ),
]


def classify_intent(text: str) -> frozenset[str]:
    """Return the set of tool categories likely needed for this turn.

    Returns an empty frozenset when classification is uncertain — caller
    should treat that as "send the full tool list" (current behavior).
    Always-on tools are added by `filter_tools_by_categories`, not here.
    """
    if not text:
        return frozenset()
    cats: set[str] = set()
    for pattern, categories in _INTENT_KEYWORDS:
        if pattern.search(text):
            cats.update(categories)
    return frozenset(cats)


_ADMIN_ANALYSIS_BLOCKERS = re.compile(
    r"\b("
    r"ndvi|ndwi|nbr|evi|savi|ndre|ndbi|index|indices|satellite|sentinel|"
    r"weather|forecast|rain|rainfall|temperature|drought|flood\w*|soil|crop|"
    r"yield|harvest|insurance|risk|analy[sz]e|analysis|statistics?|stats|"
    r"zonal|land\s*cover|worldcover|emissions?|food\s+security|"
    # Data, imagery and asset requests about a place are not boundary displays.
    r"imagery|images?|optical|photos?|ortho\w*|raster|radar|sar|layers?|"
    r"exposure|buildings?|houses?|ponds?|reservoirs?|water\w*|"
    # Natural features are not admin units; geocode them (search_location).
    r"lakes?|parks?|forests?|rivers?|wetlands?|mountains?|volcano\w*|national"
    r")\b",
    re.IGNORECASE,
)

_ADMIN_DISPLAY_ACTION_RE = (
    r"show|display|locate|find|draw|outline|map|put|"
    r"zoom(?:\s+to)?|go\s+to|where\s+is|see|view|look\s+at"
)

_ADMIN_DISPLAY_REQUEST_RE = (
    rf"(?:(?:i|we)\s+)?"
    rf"(?:(?:want|would\s+like|would\s+love)\s+to\s+|wanna\s+)?"
    rf"(?:{_ADMIN_DISPLAY_ACTION_RE})"
)


_DISTRICTS_LOWER = {d.lower() for d in RWANDA_DISTRICTS}
_ADMIN_UNITS_RE = r"(?:villages|cells|sectors)"

# Rewrites into the English display phrasing the parser below understands.
# Order matters: language translations first, then request shapes. Names are
# kept verbatim. Kinyarwanda and French terms need native-speaker review.
_ADMIN_PROMPT_REWRITES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)^(?:(?:please|kindly|(?:can|could)\s+you)\s+)+"), ""),
    # French: "Montre-moi les secteurs de Huye sur la carte"
    (re.compile(r"(?i)\b(?:montre[sz]?|affiche[sz]?)(?:[-\s]moi)?\b"), "show me"),
    (re.compile(r"(?i)\bsur\s+la\s+carte\b"), "on the map"),
    (re.compile(r"(?i)\b(?:les\s+)?secteurs\s+(?:de|du|d')\s*"), "the sectors of "),
    (re.compile(r"(?i)\b(?:les\s+)?cellules\s+(?:de|du|d')\s*"), "the cells of "),
    (re.compile(r"(?i)\b(?:les\s+)?villages\s+(?:de|du|d')\s*"), "the villages of "),
    (re.compile(r"(?i)\b(?:le\s+)?district\s+(?:de|du|d')\s*([A-Za-z'-]+)"), r"\1 district"),
    # Kinyarwanda: "Nyereka akarere ka Nyanza ku ikarita"
    (re.compile(r"(?i)\b(?:nyereka|twereka|erekana)\b"), "show me"),
    (re.compile(r"(?i)\bku\s+ikarita\b"), "on the map"),
    (re.compile(r"(?i)\bakarere\s+ka\s+([A-Za-z'-]+)"), r"\1 district"),
    (re.compile(r"(?i)\bumurenge\s+wa\s+([A-Za-z'-]+)"), r"\1 sector"),
    (re.compile(r"(?i)\bakagari\s+ka\s+([A-Za-z'-]+)"), r"\1 cell"),
    (re.compile(r"(?i)\bumudugudu\s+wa\s+([A-Za-z'-]+)"), r"\1 village"),
    # "Nyagatare district with its cells" -> "the cells of Nyagatare district"
    (re.compile(rf"(?i)\b([A-Za-z'-]+)\s+district\s+with\s+(?:its|the|all)\s+(?:the\s+)?({_ADMIN_UNITS_RE})\b"),
     r"the \2 of \1 district"),
    # "take me to Kirehe"
    (re.compile(r"(?i)^(?:please\s+)?(?:take|bring)\s+(?:me|us)\s+to\s+"), "show me "),
    # Listing or counting units is answered by displaying them:
    # "list the sectors in X", "which sectors are in X district",
    # "how many sectors does X have", "tell me the sectors of X".
    (re.compile(rf"(?i)^(?:please\s+)?(?:list|name|tell\s+(?:me|us)|give\s+(?:me|us)|"
                rf"what\s+are|which|how\s+many)\s+(?:all\s+)?(?:the\s+)?({_ADMIN_UNITS_RE})\s+"
                rf"(?:are\s+(?:there\s+)?in|does|do|in|of|within)\s+"), r"show the \1 in "),
    (re.compile(r"(?i)\s+(?:have|has|contain|contains)\s*([?.!]*)$"), r"\1"),
    # A bare "cells of X"
    (re.compile(rf"(?i)^(?:the\s+)?({_ADMIN_UNITS_RE})\s+(of|in)\s+"), r"show the \1 \2 "),
)


def _normalize_admin_prompt(text: str) -> str:
    prompt = " ".join(str(text or "").strip().split())
    for pattern, replacement in _ADMIN_PROMPT_REWRITES:
        prompt = pattern.sub(replacement, prompt)
    # Only these words go: "Ngoma on map from Huye" still says Huye.
    prompt = " ".join(ON_THE_MAP.sub(" ", prompt).split())
    # "Karushuga, Nyagatare": a place name followed by a known district.
    place_in_district = re.match(r"^([A-Za-z][A-Za-z' -]{1,40}?)\s*,\s*([A-Za-z'-]+)\s*[?.!]*$", prompt)
    if place_in_district and place_in_district.group(2).lower() in _DISTRICTS_LOWER:
        prompt = f"show me {place_in_district.group(1)} in {place_in_district.group(2)}"
    return " ".join(prompt.split())


def detect_admin_boundary_display(text: str) -> bool:
    """True for pure Rwanda admin boundary/location display requests."""
    stripped = _normalize_admin_prompt(text)
    if not stripped or _ADMIN_ANALYSIS_BLOCKERS.search(stripped):
        return False

    if re.search(
        r"\b(province|district|sector|cell|village|admin(?:istrative)?|"
        r"boundar(?:y|ies)|intara|akarere|umurenge|akagari|umudugudu)\b",
        stripped,
        re.IGNORECASE,
    ):
        return bool(
            re.search(
                rf"\b(?:{_ADMIN_DISPLAY_REQUEST_RE})\b",
                stripped,
                re.IGNORECASE,
            )
        )

    return bool(
        re.match(
            r"(?i)^(?:please\s+)?(?:again\s+)?"
            rf"(?:{_ADMIN_DISPLAY_REQUEST_RE})"
            r"\s+(?:me|us\s+)?(?:the\s+)?[a-z][a-z\s.'-]{1,60}"
            r"(?:\s+on\s+the\s+map)?[?.!]*$",
            stripped,
        )
    )


def _clean_admin_boundary_candidate(value: str) -> str:
    cleaned = " ".join(str(value or "").strip().split())
    cleaned = re.sub(r"(?i)\b(on|onto)\s+the\s+map\b.*$", "", cleaned)
    cleaned = re.sub(r"(?i)\b(boundary|boundaries|outline)\b", "", cleaned)
    cleaned = re.sub(
        r"(?i)^\s*(?:please\s+)?(?:again\s+)?"
        rf"(?:{_ADMIN_DISPLAY_REQUEST_RE})\s+",
        "",
        cleaned,
    )
    cleaned = re.sub(r"(?i)^\s*(?:me|us)\s+", "", cleaned)
    cleaned = re.sub(r"(?i)^\s*(?:the|a|an|all|every)\s+", "", cleaned)
    cleaned = re.sub(r"(?i)^\s*(?:around|for|of|in|at)\s+", "", cleaned)
    return cleaned.strip(" \t\r\n,.;:!?\"'`")


_ADMIN_PLACEHOLDER_NAMES = {
    "a",
    "all",
    "an",
    "any",
    "every",
    "me",
    "my",
    "our",
    "please",
    "show",
    "that",
    "the",
    "this",
    "us",
    "your",
    # Of the map, not of the country: "show me the plants" looked for a place called "plants", "where is the sector?" for one called "sector".
    *"village villages cell cells sector sectors district districts province provinces boundary border map maps plant plants plot plots parcel parcels".split(),
    *"field fields farm land place area growth slope level colours where is are it".split(),
}


def _is_admin_boundary_placeholder_name(value: str) -> bool:
    words = re.sub(r"[^a-z]+", " ", str(value or "").lower()).split()
    return not words or all(word in _ADMIN_PLACEHOLDER_NAMES for word in words)


# Units a smaller unit can be asked "in", smallest first.
_ADMIN_PARENT_LEVELS = ("cell", "sector", "district")
_ADMIN_SIZE_ORDER = ("village", *_ADMIN_PARENT_LEVELS, "province")


def _admin_parents(rest: str, level: str) -> dict[str, str]:
    """Parents named after the requested unit, so one unit is asked for, not every unit of that name:
    "in Gasabo district", ", Ruganda cell, Gatare sector", "of Gasabo" (a known district)."""
    larger = _ADMIN_SIZE_ORDER[_ADMIN_SIZE_ORDER.index(level) + 1:]
    parents: dict[str, str] = {}
    for match in re.finditer(
        r"(?i)(?:\b(?:in|of|from|within|inside|under)\b|,)\s+(?:the\s+)?([A-Za-z][A-Za-z0-9' -]*?)\s+(cell|sector|district)\b",
        rest,
    ):
        parent_level = match.group(2).lower()
        if parent_level in larger and parent_level not in parents:
            parents[parent_level] = match.group(1).strip()
    if "district" in larger and "district" not in parents:
        for match in re.finditer(r"(?i)(?:\b(?:in|of|from)\b|,)\s+([A-Za-z'-]+)\b", rest):
            if match.group(1).lower() in _DISTRICTS_LOWER:
                parents["district"] = match.group(1)
                break
    return parents


def build_admin_boundary_tool_args(text: str) -> dict[str, object] | None:
    """Build deterministic args for a pure admin-boundary display prompt."""
    if not detect_admin_boundary_display(text):
        return None
    prompt = _normalize_admin_prompt(text)

    child_match = re.search(
        rf"(?i)\b(?:{_ADMIN_DISPLAY_REQUEST_RE})?"
        r"\s*(?:me|us)?\s*(?:all|the|every)?\s*"
        r"(villages|cells|sectors)\s+"
        r"(?:in|of|within|under|inside)\s+(.+?)\s+"
        r"(district|sector|cell)\b",
        prompt,
    )
    if child_match:
        child_level = child_match.group(1).lower().rstrip("s")
        parent_name = _clean_admin_boundary_candidate(child_match.group(2))
        parent_level = child_match.group(3).lower()
        if parent_name:
            args: dict[str, object] = {"admin_level": child_level, "name": "*"}
            args[parent_level] = parent_name
            return {**args, **_admin_parents(prompt[child_match.end():], parent_level)}

    implicit_child_match = re.search(
        rf"(?i)\b(?:{_ADMIN_DISPLAY_REQUEST_RE})?"
        r"\s*(?:me|us)?\s*(?:all|the|every)?\s*"
        r"(villages|cells|sectors)\s+"
        r"(?:in|of|within|under|inside)\s+(.+?)"
        r"(?:\s+on\s+the\s+map)?[?.!]*$",
        prompt,
    )
    if implicit_child_match:
        child_level = implicit_child_match.group(1).lower().rstrip("s")
        parent_name = _clean_admin_boundary_candidate(implicit_child_match.group(2))
        # "the cells of Busasamana in Nyanza": the district says which Busasamana.
        in_district = re.match(r"(?i)^(.+?)\s+(?:in|from|,)\s+([A-Za-z'-]+)$", parent_name)
        if in_district and in_district.group(2).lower() in _DISTRICTS_LOWER and child_level != "sector":
            return {
                "admin_level": child_level,
                "name": "*",
                {"cell": "sector", "village": "cell"}[child_level]: in_district.group(1).strip(),
                "district": in_district.group(2),
            }
        parent_level = (
            "district" if parent_name.lower() in _DISTRICTS_LOWER
            else {"sector": "district", "cell": "sector", "village": "cell"}.get(child_level)
        )
        if parent_level and not _is_admin_boundary_placeholder_name(parent_name):
            args = {"admin_level": child_level, "name": "*"}
            args[parent_level] = parent_name
            return args

    for level in ("village", "cell", "sector", "district", "province"):
        explicit = re.search(rf"(?i)(.+?)\b{level}s?\b", prompt)
        if explicit:
            name = _clean_admin_boundary_candidate(explicit.group(1))
            # "Murambi in Rangiro sector": the level word names the parent, not the unit.
            inside = re.match(r"(?i)^(.+?)\s+(?:in|of|from|within|inside|under)\s+(.+)$", name)
            if inside and level in _ADMIN_PARENT_LEVELS and not _is_admin_boundary_placeholder_name(inside.group(1)):
                unit, unit_level = inside.group(1).strip(), "auto"
                # "Remera sector in Kimironko cell": the unit says its own level.
                own_level = re.match(r"(?i)^(.+?)\s+(village|cell|sector|district)$", unit)
                if own_level:
                    unit, unit_level = own_level.group(1).strip(), own_level.group(2).lower()
                size = "village" if unit_level == "auto" else unit_level
                larger = _ADMIN_SIZE_ORDER[_ADMIN_SIZE_ORDER.index(size) + 1:]
                return {
                    "admin_level": unit_level,
                    "name": unit,
                    **({level: inside.group(2).strip()} if level in larger else {}),
                    **_admin_parents(prompt[explicit.end():], size),
                }
            if name and not _is_admin_boundary_placeholder_name(name):
                if level == "province" and name.lower() not in {
                    "kigali",
                    "kigali city",
                }:
                    if not name.lower().endswith("province"):
                        name = f"{name} Province"
                return {"admin_level": level, "name": name, **_admin_parents(prompt[explicit.end():], level)}

    simple = re.match(
        r"(?i)^(?:please\s+)?(?:again\s+)?"
        rf"(?:{_ADMIN_DISPLAY_REQUEST_RE})"
        r"\s+(?:me|us\s+)?(?:the\s+)?(.+?)(?:\s+on\s+the\s+map)?[?.!]*$",
        prompt,
    )
    if simple:
        name = _clean_admin_boundary_candidate(simple.group(1))
        # "Busasamana in Nyanza": the tool matches names exactly, so pass the
        # district as a filter instead of inside the name.
        within = re.match(r"(?i)^(.+?)\s+(?:in|from|,)\s+([A-Za-z'-]+)$", name)
        if within and within.group(2).lower() in _DISTRICTS_LOWER:
            return {"admin_level": "auto", "name": within.group(1).strip(), "district": within.group(2)}
        if name and not _is_admin_boundary_placeholder_name(name):
            return {"admin_level": "auto", "name": name}

    where = re.match(r"(?i)^where\s+is\s+(.+?)[?.!]*$", prompt)
    if where:
        name = _clean_admin_boundary_candidate(where.group(1))
        if name and not _is_admin_boundary_placeholder_name(name):
            return {"admin_level": "auto", "name": name}

    return None


_RASTER_AREA_KEYWORDS = re.compile(
    r"\b(hectares?|ha|area|acreage|size|coverage|covers?|covering|"
    r"footprint|extent|how\s+(?:big|large|many\s+hectares))\b",
    re.IGNORECASE,
)

_RASTER_OBJECT_KEYWORDS = re.compile(
    r"\b(raster|drone|ortho(?:photo|mosaic)?\d*|orthophoto\d*|image|cog|"
    r"tiff|geotiff|layer|file|upload(?:ed)?|field)\b",
    re.IGNORECASE,
)

# An explicit reference to imagery. Generic words ("layer", "field", "file")
# are not enough: "buffer the roads layer" is not a raster question.
_RASTER_REFERENCE_KEYWORDS = re.compile(
    r"\b(raster|drone|ortho(?:photo|mosaic)?\d*|orthophoto\d*|images?|imagery|photo|"
    r"cog|tiff|geotiff|mosaic)\b",
    re.IGNORECASE,
)

# Requests that belong to another tool even when they mention a raster: NDVI
# rasters (stress zones, change), RGB greenness, vector operations and styling,
# grids and H3 layers, precision-ag outputs, insurance, land cover, attribute
# queries and brain notes.
_RASTER_FAST_PATH_BLOCKERS = re.compile(
    r"\b(ndvi|ndwi|grvi|green(?:ness)?|buffer|clip|dissolve|reproject|style|"
    r"colou?r|paint|grid|hexagons?|h3|management\s+zones?|prescription|sampling|"
    r"insurance|trigger|payout|land\s*cover|worldcover|features?|parcels?|"
    r"observation|visit|log|note|record)\b",
    re.IGNORECASE,
)

_RASTER_CONTEXT_KEYWORDS = re.compile(
    r"\b(analy[sz]e|analysis|where|most|many|cluster|concentrat(?:e|ed|ion)?|"
    r"visible|happening|seeing|inspect|attention|priority|zone|zones|"
    r"risk|damage|problem|issue|context|summary|summari[sz]e|density|"
    r"densities|hotspot|hotspots|areas?|built[-\s]?up|builtup|"
    r"something|describe|overview|about)\b",
    re.IGNORECASE,
)

_RASTER_ZONE_SUMMARY_KEYWORDS = re.compile(
    r"\b(cluster|clusters|concentrat(?:e|ed|ion)?|density|densities|"
    r"hotspot|hotspots|zone|zones|summary|summari[sz]e|"
    r"built[-\s]?up|builtup|where\s+(?:there'?s\s+)?(?:more|most))\b",
    re.IGNORECASE,
)

_RASTER_CONTEXT_DOMAIN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "housing",
        re.compile(
            r"\b(house|houses|housing|building|buildings|settlement|"
            r"roof|roofs|village|urban|built[-\s]?up|builtup)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "infrastructure",
        re.compile(
            r"\b(infrastructure|road|roads|drainage|drain|culvert|"
            r"bridge|bridges|canal|path|paths)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "environment",
        re.compile(
            r"\b(environment|environmental|erosion|runoff|water|wet|"
            r"flood|pollution|bare\s+soil)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "agriculture",
        re.compile(
            r"\b(agriculture|agricultural|farm|farms|field|fields|crop|"
            r"crops|vegetation|stress|ndvi|plant|plants)\b",
            re.IGNORECASE,
        ),
    ),
]

_RASTER_BUILDING_ASSET_KEYWORDS = re.compile(
    r"\b(house|houses|home|homes|housing|building|buildings|roof|roofs|"
    r"settlement|settlements|amazu|inzu)\b",
    re.IGNORECASE,
)

_RASTER_OBJECT_TARGET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "building",
        re.compile(
            r"\b(house|houses|home|homes|housing|building|buildings|roof|roofs|"
            r"settlement|settlements|amazu|inzu)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "road",
        re.compile(
            r"\b(road|roads|track|tracks|path|paths|street|streets|lane|lanes)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "tree_canopy",
        re.compile(
            r"\b(tree|trees|canopy|canopies|orchard|orchards)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "crop_patch",
        re.compile(
            r"\b(crop|crops|cropland|(?<!playing\s)(?<!sports\s)fields?(?!\s+boundar(?:y|ies))|plant|plants)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "linear_boundary",
        re.compile(
            r"\b(field\s+boundar(?:y|ies)|farm\s+boundar(?:y|ies)|"
            r"parcel\s+boundar(?:y|ies)|boundary|boundaries|fence|fences)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "vegetation_patch",
        re.compile(
            r"\b(vegetation|green\s+patch|green\s+patches)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "bare_rectangle",
        re.compile(
            r"\b(court|courts|playground|playgrounds|playing\s+areas?|playing\s+fields?|"
            r"sports\s+field|bare\s+rectangle|empty\s+rectangle)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "water",
        re.compile(
            r"\b(water|wetness|pond|ponds|lake|lakes|stream|streams)\b", re.IGNORECASE
        ),
    ),
)

_RASTER_OBJECT_ACTION_KEYWORDS = re.compile(
    r"\b(detect|segment|count|counts|counted|how\s+many|where|find|identify|"
    r"recognize|extract|visible|most|concentrat(?:e|ed|ion)?|locate|"
    r"show|display|map|show\s+me\s+where)\b",
    re.IGNORECASE,
)

_RASTER_SURFACE_ANALYSIS_KEYWORDS = re.compile(
    r"\b(stress|health|ndvi|ndre|index|indices|greenness|wet\s+soil|"
    r"crop\s+condition|vegetation\s+condition|damage|risk|priority|attention)\b",
    re.IGNORECASE,
)

_RASTER_EXACT_COUNT_KEYWORDS = re.compile(
    r"\b(how\s+many|count|counts|counted|number\s+of|total|exact|"
    r"confirmed|enumerate|quantity|bara)\b",
    re.IGNORECASE,
)

_BASEMAP_ONLY_KEYWORDS = re.compile(
    r"\b(basemap|base\s+map|background\s+map|satellite\s+basemap|"
    r"esri|google\s+maps?|mapbox\s+satellite|world\s+imagery)\b",
    re.IGNORECASE,
)

_SATELLITE_PRODUCT_KEYWORDS = re.compile(
    r"\b(sentinel|sentinel-?2|landsat|planetary\s+computer|earth\s+search|"
    r"stac|satellite\s+(?:image|imagery|scene|data|product)|"
    r"ndvi|ndwi|nbr|evi|savi|ndre|spectral\s+index)\b",
    re.IGNORECASE,
)


def raster_object_target_classes(text: str) -> list[str]:
    """Return object classes Sage should screen for in an uploaded raster."""
    prompt = str(text or "")
    targets = [
        target
        for target, pattern in _RASTER_OBJECT_TARGET_PATTERNS
        if pattern.search(prompt)
    ]
    if re.search(
        r"\b(objects?|everything|all\s+visible|anything\s+visible)\b",
        prompt,
        re.IGNORECASE,
    ):
        for target in (
            "building",
            "road",
            "linear_boundary",
            "tree_canopy",
            "crop_patch",
            "bare_rectangle",
            "water",
        ):
            if target not in targets:
                targets.append(target)
    return targets


def detect_raster_object_candidate_question(text: str) -> bool:
    prompt = str(text or "")
    if not _RASTER_OBJECT_KEYWORDS.search(_normalize_raster_name(prompt)):
        return False
    targets = raster_object_target_classes(prompt)
    if not targets:
        return False
    if detect_raster_building_count_question(prompt):
        return True
    if _RASTER_OBJECT_ACTION_KEYWORDS.search(prompt):
        return True
    return False


def choose_geospatial_evidence_path(text: str) -> GeospatialEvidenceDecision:
    """Choose the evidence engine before choosing a map layer.

    Users should not need to know H3, GeoLibre, Open Buildings, or
    satellite products. This function captures the decision we expect Sage to
    make from the wording of the question. The returned tool is a recommended
    engine, not automatically a safe fast path.
    """
    prompt = " ".join(str(text or "").strip().split())
    if not prompt:
        return GeospatialEvidenceDecision(
            source_kind="unknown",
            task="clarify",
            primary_tool=None,
            evidence_level="unknown",
            should_fast_route=False,
            reason="empty_prompt",
        )

    if detect_raster_area_question(prompt):
        return GeospatialEvidenceDecision(
            source_kind="uploaded_raster",
            task="measure_area",
            primary_tool="describe_user_raster",
            evidence_level="metadata_or_valid_pixel_area",
            should_fast_route=True,
            reason="uploaded_raster_area",
        )

    is_basemap_only = bool(_BASEMAP_ONLY_KEYWORDS.search(prompt))
    mentions_satellite_product = bool(_SATELLITE_PRODUCT_KEYWORDS.search(prompt))
    mentions_uploaded_raster = bool(
        _RASTER_OBJECT_KEYWORDS.search(_normalize_raster_name(prompt))
    )
    wants_building_count = detect_raster_building_count_question(prompt)
    wants_object_candidates = detect_raster_object_candidate_question(prompt)
    raster_context_args = build_raster_context_tool_args(prompt)
    wants_zone_summary = bool(_RASTER_ZONE_SUMMARY_KEYWORDS.search(prompt))

    if mentions_satellite_product and not is_basemap_only:
        spectral_tool = (
            "compute_spectral_index"
            if re.search(
                r"\b(ndvi|ndwi|nbr|evi|savi|ndre|spectral\s+index)\b",
                prompt,
                re.IGNORECASE,
            )
            else "search_satellite_imagery"
        )
        return GeospatialEvidenceDecision(
            source_kind="satellite_product",
            task="spectral_or_scene_analysis",
            primary_tool=spectral_tool,
            evidence_level="requires_satellite_product_pixels",
            should_fast_route=False,
            reason="satellite_product_requested",
            supporting_tools=("display_satellite_layer",),
        )

    if wants_building_count and mentions_uploaded_raster and not is_basemap_only:
        return GeospatialEvidenceDecision(
            source_kind="uploaded_raster",
            task="object_candidate_count",
            primary_tool=RASTER_OBJECT_CANDIDATES_TOOL,
            evidence_level="candidate_count_until_validated",
            should_fast_route=True,
            reason="raster_house_count_uses_object_candidates",
            supporting_tools=(
                "create_raster_h3_context_layer",
                "search_satellite_imagery",
                "compute_spectral_index",
                "display_satellite_layer",
            ),
        )

    if (
        raster_context_args
        and wants_zone_summary
        and mentions_uploaded_raster
        and not is_basemap_only
    ):
        return GeospatialEvidenceDecision(
            source_kind="uploaded_raster",
            task="raster_zone_summary",
            primary_tool="create_raster_h3_context_layer",
            evidence_level="screening_cells",
            should_fast_route=True,
            reason="uploaded_raster_zone_summary",
            supporting_tools=(
                RASTER_OBJECT_CANDIDATES_TOOL,
                "search_satellite_imagery",
                "compute_spectral_index",
                "display_satellite_layer",
            ),
        )

    if (
        wants_object_candidates
        and mentions_uploaded_raster
        and not is_basemap_only
        and not (
            raster_context_args
            and raster_context_args.get("domain") == "agriculture"
            and _RASTER_SURFACE_ANALYSIS_KEYWORDS.search(prompt)
            and not _RASTER_EXACT_COUNT_KEYWORDS.search(prompt)
        )
    ):
        return GeospatialEvidenceDecision(
            source_kind="uploaded_raster",
            task="object_candidate_screening",
            primary_tool=RASTER_OBJECT_CANDIDATES_TOOL,
            evidence_level="candidate_screening_until_validated",
            should_fast_route=True,
            reason="uploaded_raster_object_candidates",
            supporting_tools=(
                "create_raster_h3_context_layer",
                "search_satellite_imagery",
                "compute_spectral_index",
                "display_satellite_layer",
            ),
        )

    if (
        raster_context_args
        and raster_context_args.get("domain") == "housing"
        and not is_basemap_only
    ):
        return GeospatialEvidenceDecision(
            source_kind="uploaded_raster",
            task="object_candidate_screening",
            primary_tool=RASTER_OBJECT_CANDIDATES_TOOL,
            evidence_level="candidate_screening_until_validated",
            should_fast_route=True,
            reason="raster_housing_uses_object_candidates",
            supporting_tools=(
                "create_raster_h3_context_layer",
                "search_satellite_imagery",
                "compute_spectral_index",
                "display_satellite_layer",
            ),
        )

    if raster_context_args:
        return GeospatialEvidenceDecision(
            source_kind="uploaded_raster",
            task="raster_surface_screening",
            primary_tool="create_raster_h3_context_layer",
            evidence_level="screening_cells",
            should_fast_route=True,
            reason="uploaded_raster_surface_context",
            supporting_tools=(
                "search_satellite_imagery",
                "compute_spectral_index",
                "display_satellite_layer",
            ),
        )

    if wants_building_count or (
        is_basemap_only and _RASTER_BUILDING_ASSET_KEYWORDS.search(prompt)
    ):
        return GeospatialEvidenceDecision(
            source_kind="external_footprints",
            task="building_count_or_exposure",
            # No building-footprint source is wired: Sage must say it cannot
            # count buildings from basemap pixels rather than guess.
            primary_tool=None,
            evidence_level="requires_building_footprints",
            should_fast_route=False,
            reason="basemap_is_not_analyzable_pixels",
            supporting_tools=("search_location",),
        )

    admin_args = build_admin_boundary_tool_args(prompt)
    if admin_args:
        return GeospatialEvidenceDecision(
            source_kind="admin_boundary",
            task="display_boundary",
            primary_tool="show_admin_boundary",
            evidence_level="official_boundary",
            should_fast_route=True,
            reason="admin_boundary_display",
        )

    return GeospatialEvidenceDecision(
        source_kind="unknown",
        task="clarify_or_full_toolset",
        primary_tool=None,
        evidence_level="unknown",
        should_fast_route=False,
        reason="no_high_confidence_evidence_path",
    )


_RASTER_NAME_STOPWORDS = {
    "a",
    "an",
    "area",
    "cog",
    "current",
    "drone",
    "field",
    "file",
    "geotiff",
    "ha",
    "hectare",
    "hectares",
    "image",
    "layer",
    "map",
    "my",
    "of",
    "ortho",
    "orthomosaic",
    "orthophoto",
    "raster",
    "size",
    "the",
    "this",
    "tiff",
    "uploaded",
}


def _normalize_raster_name(value: str) -> str:
    text = re.sub(r"[_/.-]+", " ", str(value or "").lower())
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def detect_raster_area_question(text: str) -> bool:
    """True for simple area/hectare questions about a user raster layer."""
    prompt = " ".join(str(text or "").strip().split())
    if not prompt:
        return False
    normalized_prompt = _normalize_raster_name(prompt)
    if not _RASTER_AREA_KEYWORDS.search(normalized_prompt):
        return False
    if _RASTER_FAST_PATH_BLOCKERS.search(normalized_prompt):
        return False
    return bool(_RASTER_OBJECT_KEYWORDS.search(normalized_prompt))


def raster_context_domain(text: str) -> str:
    """Return the user-intended domain for a raster context question."""
    prompt = " ".join(str(text or "").strip().split())
    for domain, pattern in _RASTER_CONTEXT_DOMAIN_PATTERNS:
        if pattern.search(prompt):
            return domain
    return "mixed"


def detect_raster_context_question(text: str) -> bool:
    """True when a user asks for analysis of an uploaded raster/orthophoto.

    This is the deterministic route for questions like "where are most houses
    in this orthophoto?" The first pass must use the user's raster pixels. Exact
    asset counts can use Open Buildings later, but should not block the first
    map answer.
    """
    prompt = " ".join(str(text or "").strip().split())
    if not prompt:
        return False
    normalized_prompt = _normalize_raster_name(prompt)
    if not _RASTER_REFERENCE_KEYWORDS.search(normalized_prompt):
        return False
    if _RASTER_FAST_PATH_BLOCKERS.search(normalized_prompt):
        return False
    if _RASTER_CONTEXT_KEYWORDS.search(prompt):
        return True
    return any(
        pattern.search(prompt) for _domain, pattern in _RASTER_CONTEXT_DOMAIN_PATTERNS
    )


def detect_raster_building_count_question(text: str) -> bool:
    """True when the user wants confirmed house/building counts from a raster.

    RGB drone/orthophoto pixels can support fast visual screening, but they are
    not a building-footprint source. This detector lets the fast path keep that
    distinction visible instead of presenting H3 proxy cells as asset counts.
    """
    prompt = " ".join(_PHOTO_QUOTED.sub('""', str(text or "")).split())  # a photo called "Houses count map" asks for no count
    if not prompt:
        return False
    return bool(
        _RASTER_BUILDING_ASSET_KEYWORDS.search(prompt)
        and _RASTER_EXACT_COUNT_KEYWORDS.search(prompt)
    )


def build_raster_context_tool_args(text: str) -> dict[str, object] | None:
    if not detect_raster_context_question(text):
        return None
    domain = raster_context_domain(text)
    goals = {
        "housing": "screen likely house or settlement concentration from uploaded orthophoto pixels",
        "infrastructure": "screen likely road, drainage, or infrastructure attention zones from uploaded raster pixels",
        "environment": "screen environmental surface attention zones from uploaded raster pixels",
        "agriculture": "screen vegetation condition and field attention zones from uploaded raster pixels",
        "mixed": "screen visual context and priority inspection zones from uploaded raster pixels",
    }
    return {
        "domain": domain,
        "analysis_goal": goals.get(domain, goals["mixed"]),
        # Base 10 creates an overview plus zoom-adaptive 11/12 cells inside the tool.
        "h3_resolution": 10,
        "max_hexes": 12000,
        "max_sample_pixels": 60000,
        "render_map": True,
        "render_3d": False,
    }


def raster_layer_match_score(question: str, layer_name: str) -> float:
    """Score how clearly `question` refers to `layer_name`.

    The caller still owns ambiguity handling. This helper deliberately gives
    no credit for generic words like "orthophoto" or "raster" unless the full
    normalized layer name appears in the question.
    """
    q_norm = _normalize_raster_name(question)
    layer_norm = _normalize_raster_name(layer_name)
    if not q_norm or not layer_norm:
        return 0.0
    if f" {layer_norm} " in f" {q_norm} ":  # whole words: a photo called "Farm" is not named by "farmland"
        return 1.0

    q_tokens = set(q_norm.split())
    name_tokens = [
        token
        for token in layer_norm.split()
        if len(token) > 2 and token not in _RASTER_NAME_STOPWORDS
    ]
    if not name_tokens:
        return 0.0

    hits = sum(1 for token in name_tokens if token in q_tokens)
    if hits == 0:
        return 0.0
    return hits / len(name_tokens)



def select_fast_raster_layer(question: str, rows: list) -> dict | None:
    """The raster the question points at, or None to fall back.

    ``rows`` are the raster layers on the map (mappings with a ``name``).
    The fast paths go through select_ready_fast_raster_layer, which also
    checks the raster can be read.
    """
    if not rows:
        return None

    quoted = card_questions.photo_named(question)  # the page's own words: that photo and no other
    if quoted is not None:
        # the only one on the map is meant also under the name it had before (the page keeps that a while)
        named = [row for row in rows if str(row["name"] or "") == quoted] or (rows if len(rows) == 1 else [])
        return dict(named[0]) if len(named) == 1 else None
    # A name written out in the question decides: the longest, for "Murambi" stands in "Murambi June" too. Of two photos with one
    # name nobody can say which is meant.
    asked = f" {_normalize_raster_name(question)} "
    written = [(len(name), row) for row in rows if (name := _normalize_raster_name(str(row["name"] or ""))) and f" {name} " in asked]
    if written:
        longest = max(length for length, _ in written)
        named = [row for length, row in written if length == longest]
        return dict(named[0]) if len(named) == 1 else None

    scored: list[tuple[float, object]] = []
    for row in rows:
        scored.append((raster_layer_match_score(question, str(row["name"] or "")), row))
    scored.sort(key=lambda item: item[0], reverse=True)
    top_score, top_row = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else 0.0

    if top_score >= 0.5 and top_score > second_score:
        return dict(top_row)

    # "this raster/orthophoto" is safe only when the map has exactly one raster.
    if len(rows) == 1:
        return dict(rows[0])
    return None


def select_ready_fast_raster_layer(question: str, rows: list) -> dict | None:
    """The raster a raster fast path may read, or None to let the model plan the turn: the one the question
    points at (select_fast_raster_layer), and only when it has a place on the map and its optimised copy (COG)
    is ready. A phone picture of a mast has no place on the map, and a photo still being optimised cannot be
    read yet. ``rows`` also carry each raster's ``metadata`` and ``bounds``. Used by message_routes' fast-path
    handlers and the routing eval."""
    layer = select_fast_raster_layer(question, rows)
    if layer is None:
        return None
    metadata = layer.get("metadata") or {}
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
    if not photo_context.is_photo_ready(metadata):
        logger.info("sage_routing: no raster fast path, %s has no ready COG (cog_status=%s)",
                    layer.get("layer_id"), metadata.get("cog_status"))
        return None
    if not photo_context.is_georeferenced(metadata, layer.get("bounds")):
        logger.info("sage_routing: no raster fast path, %s has no place on the map", layer.get("layer_id"))
        return None
    return layer

# Questions about the plots, plants and crops on a drone photo are answered from its question cards: by _question_card
# where one card answers the whole question, else by the model, which reads what the cards found (get_drone_photo_findings)
# and counts plants (count_plants_in_plot). The fast paths' masks and cells cannot answer them: "count the plants in plot 42"
# used to draw house masks.
_DRONE_PLOT_QUESTION = re.compile(
    # a numbered field, or one the person outlined, is theirs on the photo: "count the maize in my field 3" drew
    # object masks before this (routing eval, 2026-11-19)
    r"\b(plots?|fields?\s*\d+|outlined\s+fields?|fields?\s+i\s+outlined|umurima|imirima|stand\s+count|"
    r"weed(?:s|ing|y)?|gaps?|per\s+hectare|"
    r"(?:how\s+many|count(?:\s+the)?)\s+(?:\w+\s+)?plants|plants?\s+(?:per|in|on)\b|"
    r"what\s+(?:is|'s)\s+growing|which\s+crops?|"
    r"how\s+(?:is|are)\s+(?:my|the)\s+(?:crops?|maize|cassava|beans|bananas?|farm|field))\b",
    re.IGNORECASE,
)


def is_drone_plot_question(text: str) -> bool:
    return bool(_DRONE_PLOT_QUESTION.search(str(text or "")))


def build_fast_tool_call(text: str) -> FastToolCall | None:
    decision = choose_geospatial_evidence_path(text)
    if decision.should_fast_route and decision.primary_tool == "show_admin_boundary":
        args = build_admin_boundary_tool_args(text)
        if args:
            return FastToolCall(ADMIN_BOUNDARY_TOOL, args, "fast:admin_boundary")
    # The fast paths' house masks, screening cells and area facts cannot answer questions about masts, antennas
    # or dishes: "how many antennas are on this tower photo?" drew screening cells.
    if is_drone_plot_question(text) or mentions_tower_equipment(text):
        return None
    if decision.should_fast_route and decision.primary_tool == "describe_user_raster":
        return FastToolCall(RASTER_FACT_TOOL, {}, "fast:raster_area")
    if (
        decision.should_fast_route
        and decision.primary_tool == RASTER_OBJECT_CANDIDATES_TOOL
    ):
        targets = raster_object_target_classes(text) or ["building"]
        building_only = targets == ["building"]
        return FastToolCall(
            RASTER_OBJECT_CANDIDATES_TOOL,
            {
                "target_classes": targets,
                "max_candidates": 1_500,
                "max_sample_pixels": DEFAULT_MAX_SAMPLE_PIXELS,
                "min_area_m2": 8.0,
                "max_area_m2": _raster_object_max_area_m2(targets),
                "confidence_threshold": 0.65 if building_only else 0.42,
                "engine_preference": "fastsam",
                "render_map": True,
            },
            f"fast:{decision.task}",
        )
    raster_context_args = build_raster_context_tool_args(text)
    if raster_context_args:
        return FastToolCall(
            RASTER_H3_CONTEXT_TOOL,
            raster_context_args,
            "fast:raster_context",
        )
    return None


# The answers read from a drone photo, or shown on it.
PHOTO_TOOLS = frozenset({RASTER_FACT_TOOL, RASTER_OBJECT_CANDIDATES_TOOL, RASTER_H3_CONTEXT_TOOL, SATELLITE_VIEW_TOOL, PHOTO_CARD})
_PHOTO_QUOTED = re.compile(r'(?<=\bdrone photo )"[^"]*"')  # as the page writes it before a question (drone_cards, DroneCards.tsx)
# Characters. What is longer says more than one plain thing, and the model reads it. Some of the patterns here look at every two words
# together: 120,000 characters pasted into the box held the whole app for 15 seconds (2027-01-02); this many take a few milliseconds.
LONGEST_PLAIN = 1000
# The weather, what to put on the land, and what makes a crop sick: no photo and no satellite map answers that. "How much rain
# fell here, and are the beans short of water?" drew cells on the photo, and "which fertilizer?" showed how green the plants are.
_NOT_FROM_A_PICTURE = re.compile(
    r"\b(rain\w*|weather|forecasts?|dry\s+spells?|droughts?|fertili[sz]\w*|manure|compost|lime(?!\s+trees?\b)|liming|urea|dap|npk|"
    r"(?:herbi|pesti|fungi|insecti)cides?|spray\w*|pests?|insects?|diseases?|blight|mildew|check\s+on\s+the\s+ground|imvura|ifumbire)\b",
    re.IGNORECASE)
# A name is the photo's where a photo can stand: "on East field map", "how big is it?". In "where are the village houses?" it is not.
_WHERE_A_PHOTO_STANDS = (r"(\b(?:on|in|of|at|for|from|about|is)\s+(?:(?:the|my|our)\s+)?|\b(?:show|open|describe)\s+(?:me\s+)?|"
                         r"[,:;(\"'“]\s*|^\s*)")


def _without_photo_names(text: str, photos: Sequence[str]) -> str:
    """The question with no photo called by the name its map gives it. A name of one word stays: a photo called "Houses" is
    not meant by every question about houses. So does the name of a piece of land: "in Field 1" asks of the field, on a photo
    called "Field 1" too."""
    for words in sorted((re.findall(r"[^\W_]+", name) for name in photos), key=len, reverse=True):
        if len(words) > 1 and not card_questions.names_land(" ".join(words)):
            called = _WHERE_A_PHOTO_STANDS + r"[\W_]+".join(words) + r"(?![^\W_])"  # typed as people type it: "murambi_field_map"
            text = re.sub(called, r"\1this drone photo", text, flags=re.IGNORECASE)
    return text


def build_project_fast_tool_call(text: str, project_industry: str | None, today: date | None = None,
                                 photos: Sequence[str] = ()) -> FastToolCall | None:
    """The quick answer a question asks for in a project of this industry; `photos`: the names of the photos on its map.

    What a photo is called says nothing of what is asked. "Murambi field map" holds a field and a map, and with it every
    question about beans was taken for "mark the crops on this photo", the fertilizer question of the soil card too
    (2026-12-28). So an answer about a photo is chosen by the words around its name."""
    if len(text) > LONGEST_PLAIN:
        return None
    text = _PHOTO_QUOTED.sub('""', text)
    fast = _fast_tool_call(text, project_industry, today)
    if fast is None or fast.tool_name not in PHOTO_TOOLS or (unnamed := _without_photo_names(text, photos)) == text:
        return fast
    fast = _fast_tool_call(unnamed, project_industry, today)
    return fast if fast is not None and fast.tool_name in PHOTO_TOOLS else None


def _fast_tool_call(text: str, project_industry: str | None, today: date | None = None) -> FastToolCall | None:
    """build_fast_tool_call, kept only when the project's industry may use its tool (industry.serves; an industry that
    could not be found gets only the tools every industry may use)."""
    opened, own = _open_land(text)
    if industry.available(PLACE_PLANTS_TOOL, project_industry):
        asked = _plants_of_a_place(own, today or date.today(), opened)
        if asked is not None:
            return FastToolCall(PLACE_PLANTS_TOOL, asked, "fast:plants_of_a_place")
    if industry.available(PARCEL_TOOL, project_industry):
        number = _parcel_asked_for(own, opened)
        if number is not None:
            return FastToolCall(PARCEL_TOOL, {"number": number}, "fast:registered_parcel")
    if opened is None and industry.available(SATELLITE_VIEW_TOOL, project_industry):
        asked = _measure_of_the_farm(text, today or date.today())
        if asked is not None:
            return FastToolCall(SATELLITE_VIEW_TOOL, asked, "fast:plants_and_soil_from_satellite")
    if opened and (where := _where_it_is(own, opened)):
        return where
    fast = build_fast_tool_call(own)
    if opened and (fast is None or fast.tool_name != ADMIN_BOUNDARY_TOOL):
        if opened["level"] != "parcel":
            return None  # a card or a mark on the drone photo tells of the farm, not of the cell it lies in
        fast = build_fast_tool_call(text)
        fast = None if fast and fast.tool_name == ADMIN_BOUNDARY_TOOL else fast  # a place called "Parcel 3/01/11/04/1554: where"
    if fast is None or fast.tool_name == ADMIN_BOUNDARY_TOOL:  # "show me the plots" is no place called "plots"
        fast = _question_card(text, project_industry) or fast
    if fast is None:
        return None
    if not industry.available(fast.tool_name, project_industry):
        return None
    if fast.tool_name in PHOTO_TOOLS - {PHOTO_CARD, RASTER_FACT_TOOL} and _NOT_FROM_A_PICTURE.search(text):
        return None  # a card answers only a question it answers whole (card_questions.asked), and how big a photo is stays true
    crop_screening = fast.tool_name == RASTER_H3_CONTEXT_TOOL and fast.arguments.get("domain") == "agriculture"
    asks_greenness_or_soil_water = (
        fast.tool_name in (RASTER_H3_CONTEXT_TOOL, RASTER_OBJECT_CANDIDATES_TOOL)
        and (_PLANTS_OR_SOIL_WATER.search(text) or (_GREW.search(text) and _CROPS.search(text)))
    )
    if (crop_screening or asks_greenness_or_soil_water) and industry.available(SATELLITE_VIEW_TOOL, project_industry):
        asks = "soil_moisture" if _SOIL_WATER.search(text) else "growth" if _GREW.search(text) else None
        shown = asks if asks and not _GREENNESS.search(text) else "plants"
        today = today or date.today()
        months, dated = _months_back(text)
        day, rest = _day_named(dated, today)
        if (months and day) or _ANOTHER_TIME.search(rest):
            return None  # a time these words do not settle ("in October last year"): today's map would answer another question
        if shown == "growth":
            shown, months, day = _growth_since(dated, months, day, today)
        return FastToolCall(SATELLITE_VIEW_TOOL, {"show": shown, "months_back": months or None, "day": day.isoformat() if day else None},
                            "fast:plants_and_soil_from_satellite")
    return fast


def _question_card(text: str, project_industry: str | None) -> FastToolCall | None:
    """The card of the drone photo that answers a question whole (card_questions). The satellite's card is a map: that is shown."""
    asked = card_questions.asked(text) if industry.available(PHOTO_CARD, project_industry) else None
    if asked is None:
        return None
    if asked.card_id != card_questions.SATELLITE:
        return FastToolCall(PHOTO_CARD, {"card_id": asked.card_id, "land": asked.land}, "fast:question_card")
    if not industry.available(SATELLITE_VIEW_TOOL, project_industry):
        return None
    show = "growth" if _ANOTHER_TIME.search(text) else "plants"  # "greener or thinner than a few weeks ago?"
    return FastToolCall(SATELLITE_VIEW_TOOL, {"show": show, "months_back": None, "day": None}, "fast:plants_and_soil_from_satellite")


_NUMBER_WORDS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve")
_COUNT = rf"(?P<{{}}>\d{{{{1,2}}}}|{'|'.join(_NUMBER_WORDS)})"
# "2 months" alone may be the age of the crop, or the months to come: only a word that looks back makes it a time to show.
_MONTHS = re.compile(
    rf"\b(?:since\s+)?(?:(?P<year>(?:this\s+time\s+)?(?:last|past|previous)\s+year(?:\s+at\s+this\s+time)?|(?<!half )(?:a|one)\s+year\s+(?:ago|back))"
    rf"|(?:the\s+)?(?:last|past|previous)\s+{_COUNT.format('last')}\s+months?|{_COUNT.format('ago')}\s+months?\s+(?:ago|back)"
    rf"|(?P<month>(?:last|past|previous)\s+month|a\s+month\s+(?:ago|back)))\b", re.IGNORECASE)
_MONTH_NAMES = (r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|"
                r"dec(?:ember)?")
# A month with a number after it ("October 23") is a day these words do not read.
_NAMED = re.compile(rf"\b(?:(?:in|since|from|during|on|(?P<last>last))\s+(?:the\s+)?(?:(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?)?|"
                    rf"(?P<alone>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?)(?P<month>{_MONTH_NAMES})(?:\s+(?P<year>20\d\d))?\b"
                    r"(?!,?\s+(?:the\s+)?\d)", re.IGNORECASE)
# Any other word of time that is left once those are taken out: the model reads it. Without its month "may" is a verb.
_ANOTHER_TIME = re.compile(
    rf"\b(?:20\d\d|(?<!this )(?:years?|seasons?|months?|weeks?|quarters?)|(?<!these )days?|ago|yesterday|previous(?:ly)?|earlier|before|"
    rf"since|until|history|over\s+time|used\s+to|\d{{1,2}}/\d{{1,2}}|(?!may\b)(?:{_MONTH_NAMES})|(?:and|to|early|late|mid|end\s+of)[\s-]+may)\b",
    re.IGNORECASE)
_MONTHS_KEPT = 13  # how far back the satellite's year of a farm goes
_GROWTH_REACHES = 62  # days: the growth map compares with a look two weeks to two months before (satellite_season.growth)
_WHERE_MOST = re.compile(r"\b(where|which|most|best|least|fast\w*|slow\w*)\b", re.IGNORECASE)


def _growth_since(text: str, months: list[int], day: date | None, today: date) -> tuple[str, list[int], date | None]:
    """(the map, the months back and the day) that say how much greener land became in the time the question names (`text`, as _day_named
    read it). The growth map tells of some weeks, the last ones or those up to a day: "in November" is up to its last day. Since a day, and
    over longer, the two ends are compared."""
    if day is None:
        return ("growth", [], None) if months in ([], [1]) else ("plants", months, day)
    named = next(_NAMED.finditer(text))
    if named.group(0).lower().startswith(("since", "from")):
        if _WHERE_MOST.search(text) and (today - day).days <= _GROWTH_REACHES:
            return "growth", [], None  # "where did it grow most since November?" asks for the map of it, not for two figures
        return "plants", months, day
    if named.group("day") or named.group("alone"):
        return "growth", [], day
    return "growth", [], min(today, day.replace(day=calendar.monthrange(day.year, day.month)[1]))


_A_TIME, _A_PARCEL = " · ", " # "  # no words: they stand where a question named its time, or a parcel by its number


def _months_back(text: str) -> tuple[list[int], str]:
    """How many months back a question goes, each once, and the question without those words. "NDVI last month and a year ago" is
    [1, 12]; one that goes back further than is kept stays in the words, for the model."""
    months: list[int] = []

    def take(found: re.Match[str]) -> str:
        count = found.group("last") or found.group("ago") or ""
        back = 12 if found.group("year") else 1 if found.group("month") else int(count) if count.isdigit() else _NUMBER_WORDS.index(count.lower()) + 1
        if not 1 <= back <= _MONTHS_KEPT:
            return found.group(0) + " years"
        if back not in months:
            months.append(back)
        return _A_TIME

    return months, _MONTHS.sub(take, text)


# In a farm project these words about a drone photo ask for the satellite view even when the surface screening
# would file the question under water or environment ("is the soil wet enough under this photo?") or the
# object finder would take "show plant greenness" for a request to outline plants.
_GREEN_WORDS = r"ndvi|crop\s+health|plant\s+health|greenness"
_SOIL_WATER_WORDS = r"soil\s+moisture|moisture|soil\b[^.?!]*\b(wet|dry|moist)\w*|(wet|dry|moist)\w*\b[^.?!]*\bsoil"
# Growth over time, not the crop's growing at all: "which crops grow badly here?" asks how the plants are, and "growth stage"
# what the crop is doing.
_GREW = re.compile(
    r"\b(grew|grown)\b|\bgrowth\b(?!\s+stage)|\bgrow(?:ing)?\s+(?:the\s+)?(?:most|more|best|least|less|fast\w*|slow\w*)\b"
    r"|\bdid\b[^.?!]*\bgrow\b|\bgrow(?:ing)?\b[^.?!]*\bsince\b", re.IGNORECASE)
_CROPS = re.compile(r"\b(crops?|plants?|fields?|plots?)\b", re.IGNORECASE)
_GREENNESS = re.compile(rf"\b({_GREEN_WORDS})\b", re.IGNORECASE)
_SOIL_WATER = re.compile(rf"\b({_SOIL_WATER_WORDS})\b", re.IGNORECASE)
_PLANTS_OR_SOIL_WATER = re.compile(rf"\b({_GREEN_WORDS}|{_SOIL_WATER_WORDS})\b", re.IGNORECASE)


def _day_named(text: str, today: date) -> tuple[date | None, str]:
    """The one date a question names, and the question without it: "on 23 October" is the last 23 October, "in October" the 15th
    of the last one. Two dates, one that is none, or one longer ago than is kept stay in the words, for the model."""
    named = list(_NAMED.finditer(text))
    if len(named) != 1:
        return None, text + (" years" if named else "")
    found = named[0]
    month = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec").index(found.group("month")[:3].lower()) + 1
    number = found.group("day") or found.group("alone")
    if not number and month == today.month and not found.group("last") and int(found.group("year") or today.year) == today.year:
        return min(today, today.replace(day=15)), text[:found.start()] + _A_TIME + text[found.end():]  # this month, which has only begun
    try:
        day = date(int(found.group("year") or today.year), month, int(number or 15))
        # "last December", asked in December, is the one before
        if not found.group("year") and (day > today or (found.group("last") and month == today.month)):
            day = day.replace(year=day.year - 1)
    except ValueError:  # 31 June
        return None, text + " years"
    if not 0 <= (today - day).days <= _MONTHS_KEPT * 31:
        return None, text + " years"
    return day, text[:found.start()] + _A_TIME + text[found.end():]


_PLACE_NAMED = re.compile(r"\b(?P<name>[a-z][a-z'-]*)\s+(?P<level>village|cell|sector|district)\b", re.IGNORECASE)
_HOW_GREEN = re.compile(rf"\b({_GREEN_WORDS}|(?:(?:getting|become|became)\s+)?green(?:er)?)\b", re.IGNORECASE)
_HOW_STEEP = re.compile(r"\b(slopes?|sloping|steep(?:ness)?|hilly|flat)\b", re.IGNORECASE)
_HOW_GROWN, _DID_GROW = re.compile(r"\b(grew|grown|growth|grow)\b", re.IGNORECASE), re.compile(r"\b(grew|grown|growth(?!\s+stage))\b|\bdid\b[^.?!]*\bgrow\b", re.IGNORECASE)
_WHAT_GROWS = re.compile(r"\b(what|which)\b[^.?!]*\b(grow|grown|grew)\b", re.IGNORECASE)  # asks for the crop
_LEAF_WATER = re.compile(r"\b(ndmi|leaf\s+water|water\s+(?:is\s+)?in\s+(?:the\s+|its\s+|their\s+)?leaves|water\s+content\s+of\s+(?:the\s+)?leaves)\b", re.IGNORECASE)
_HOW_WET = re.compile(r"\b(soil\s+(?:moisture|water|wetness)|moisture\s+(?:of|in)\s+(?:the\s+)?soil|(?:how\s+)?(?:wet|dry|moist)|wetter|drier|dryer|soils?)\b", re.IGNORECASE)
_DRYING = re.compile(r"\bdid\b.*\b(?:dry|wet)\b", re.IGNORECASE)  # "did the soil dry": a change, and no time to compare with
_SOIL_WORD, _WETNESS = re.compile(r"\bsoils?\b", re.IGNORECASE), re.compile(r"\b(moisture|water|wetness|wet|dry|moist|wetter|drier|dryer)\b", re.IGNORECASE)
# The open land's five maps stand over the question box by name. "Plants" alone asks for the map of that name there; "what plants" for the crop.
_THE_PLANTS, _WHAT_PLANTS = re.compile(r"\bplants\b", re.IGNORECASE), re.compile(r"\bwhat|\bwhich\b", re.IGNORECASE)
_THAN_BEFORE = re.compile(r"\b(greener|wetter|drier|dryer)\b", re.IGNORECASE)  # asks for a change, whether or not it says since when
_BECAME = re.compile(r"\b(?:getting|become|became)\s+green", re.IGNORECASE)
# "greener than last month" compares land with itself; "than Ruganda sector", "compared to parcel 3/01/11/04/2" with other land, and
# the answer told of one of the two alone (found in the review of 2027-01-02): the model reads it.
_THAN_OTHER_LAND = re.compile(rf"\b(?:than|compared)\b(?!(?:\s+(?:to|with|it|was|were|is|in|on|the|that|at|from|of))*\s*(?:{_A_TIME.strip()}|now\b|today\b))",
                              re.IGNORECASE)


def _measure_asked(text: str) -> tuple[str, str] | None:
    """(which map of a place a question asks for, the question without the words that say so); None when it names none of them, or two."""
    asked = [(show, words) for show, words, there in (("leaf_water", _LEAF_WATER, True), ("soil_moisture", _HOW_WET, bool(_SOIL_WORD.search(text) and _WETNESS.search(text) and not _DRYING.search(text))),
                                                      ("slope", _HOW_STEEP, True), ("growth", _HOW_GROWN, bool(_DID_GROW.search(text) and not _WHAT_GROWS.search(text))),
                                                      ("plants", _HOW_GREEN, True)) if there and words.search(text)]
    return (asked[0][0], asked[0][1].sub(" ", text)) if len(asked) == 1 else None
# All a question may hold beside the place, the time and the greenness. One more word can change what is asked ("the maize of",
# "which part of", "compare it with", "and the rain"), and then the model reads it.
_PLAIN_WORDS = frozenset("""show open me us give tell put see can could you please may i we want to the a what whats what's is are was were how did do does
    have has it its look looks like for of in on at over during from by with map maps right now today currently current latest newest satellite layer colours
    level index plants plant in much there hold holds""".split())
# They ask for two times: plain only beside the time to compare with ("how has it changed" names none).
_CHANGE_WORDS = frozenset(("change", "changed", "changing", "than", "more", "less", "compared"))
# What the parcel or the place is called whose name the page puts before the question, where a question without one would be about the farm.
_THIS_LAND = frozenset("this that here whole land ground place area".split())


def _called(opened: dict[str, object]) -> frozenset[str]:
    """What people call the open land. The word of another level is another land: "how green is the village?", asked under a parcel, was
    answered with the parcel's figure (found in the review of 2027-01-02)."""
    return _THIS_LAND | (frozenset(("parcel", "plot", "field")) if opened["level"] == "parcel" else {str(opened["level"])})


_NO_NAMES = frozenset("""this that these those my our your his her their each every any all whole entire same other another which one per by next
    nearest whose administrative""".split())


# As people write it, and as the page does before a question asked with a parcel open: "Parcel 3/01/11/04/1554: How green is it?"
_PARCEL_NAMED = re.compile(r"(?:\b(?:registered\s+)?(?:parcel|plot|land)\s+)?(?:\b(?:upi|number|no\.?)\s*:?\s*)?[1-5](?:\s*/\s*\d{1,6}){4}", re.IGNORECASE)
# The page puts the land that stands over the question box before a question (landAbout, lib/landMaps.ts): "Parcel 3/01/11/04/1554:", "Kivumu cell,
# Ruganda sector, Karongi district:". A question that names a place itself is about that place. A name is written as the country's lists write
# it ("Mont Kigali II", "Kabuga ii", "C. Rushaki", "Nyamata y' umujyi", at most four words), so the start of a typed sentence is none: "Tell me
# about Kivumu cell: how green is it?".
_A_NAME = (r"(?!(?:About|And|At|Compare|For|Give|How|In|Is|My|On|Please|Show|Tell|The|This|What|Where)\b)"
           r"[A-Z][\w.'’-]*(?: +(?:[A-Z\d][\w.'’-]*|i{1,3}|[ab]|ya|y['’]|umujyi|-commun)){0,3}")
_OPEN_LAND = re.compile(rf"^(?:Parcel (?P<parcel>[1-5](?:/\d{{1,6}}){{4}})|(?P<place>{_A_NAME} (?:village|cell|sector|district)"
                        rf"(?:, {_A_NAME} (?:cell|sector|district)){{0,3}})):\s*(?=\S)")
_WHERE_WORDS = frozenset("where find open zoom go located location lie lies show put".split())
_PARCEL_ASKS = _WHERE_WORDS | frozenset("big large size tell about number upi".split())
_PARCEL_WORDS = _PARCEL_ASKS | {"parcel", "land"}
_A_MAPS_WORDS = frozenset("satellite layer colours level index plants plant".split())  # "show me the satellite map" asks for no border
_ON_THE_MAP = re.compile(r"\bon\s+(?:(?:the|a|my|our|this)\s+)?map\b", re.IGNORECASE)


def _open_land(text: str) -> tuple[dict[str, object] | None, str]:
    """(the parcel or the place a question was asked under, as show_plants_of_a_place names it, the question itself); None where there is none."""
    found = _OPEN_LAND.match(text)
    if found is None:
        return None, text
    named = {"parcel": found["parcel"]} if found["parcel"] else {level: name for name, level in (one.rsplit(" ", 1) for one in found["place"].split(", "))}
    level = next(iter(named))  # the smallest comes first
    return {"name": named.pop(level), "level": level, **{parent: named.get(parent) for parent in _ADMIN_PARENT_LEVELS}}, text[found.end():]


def _with_its_parcel(text: str) -> tuple[str | None, str]:
    """(the one registered parcel a question names by its number, the question without it); None and the text when it names none, or two."""
    numbers = registered_parcels.numbers_in(text)
    if len(numbers) != 1:
        return None, text
    return numbers[0], _PARCEL_NAMED.sub(_A_PARCEL, text)


def _parcel_asked_for(text: str, opened: dict[str, object] | None = None) -> str | None:
    """The number of the parcel that a question asks to be shown, or where or how large it is, and nothing more: the one it names, or the open one."""
    number, rest = _with_its_parcel(text)
    words = re.findall(r"[a-z'-]+|\d+", rest.lower())
    if not _A_MAPS_WORDS.isdisjoint(words):
        return None
    if number is None and opened and opened["level"] == "parcel" and not _PARCEL_ASKS.isdisjoint(words):  # not "what do you see?"
        return str(opened["name"]) if all(word in _PLAIN_WORDS | _PARCEL_WORDS | _called(opened) for word in words) else None
    return number if number and all(word in _PLAIN_WORDS | _PARCEL_WORDS for word in words) else None


def _where_it_is(text: str, opened: dict[str, object]) -> FastToolCall | None:
    """The border of the place a question was asked under, when it asks where that is and nothing more."""
    words = re.findall(r"[a-z'-]+|\d+", _ON_THE_MAP.sub(" ", text.lower()))
    if opened["level"] == "parcel" or _WHERE_WORDS.isdisjoint(words) or not (_A_MAPS_WORDS | {"map", "maps"}).isdisjoint(words):
        return None
    if any(word not in _PLAIN_WORDS | _WHERE_WORDS | _called(opened) for word in words):
        return None
    within = {parent: opened[parent] for parent in _ADMIN_PARENT_LEVELS if opened[parent]}
    return FastToolCall(ADMIN_BOUNDARY_TOOL, {"admin_level": opened["level"], "name": opened["name"], **within}, "fast:admin_boundary")


def _measure_and_time(text: str, today: date) -> tuple[str, list[int], date | None, str] | None:
    """(which of the five maps a question asks for, how many months back, the day it names, the question without the words that say so).
    None when it asks for none of them, for two, or for a time these words do not settle."""
    asked = _measure_asked(text)
    if asked is None:
        return None
    changed, became = bool(_THAN_BEFORE.search(text)), bool(_BECAME.search(text))
    show, text = asked
    months, dated = _months_back(text)
    day, rest = _day_named(dated, today)
    if (months and day) or _ANOTHER_TIME.search(rest) or _THAN_OTHER_LAND.search(rest) or (show == "slope" and (months or day)):
        return None
    if changed and not (months or day):
        if show != "plants":
            return None  # "is the soil wetter?" does not say than when
        show = "growth"  # how green it became in the last weeks
    if show == "growth" or (day and became):
        show, months, day = _growth_since(dated, months, day, today)
    return show, months, day, rest


# The farm on the drone photo, by what people call it. Of a field or a plot the model finds out which one is meant.
_THE_FARM = re.compile(r"\b(farm|photo|orthophoto|drone\s+(?:image|picture)|(?:my|our)\s+(?:land|crops?|plants))\b", re.IGNORECASE)
_CALLED_THE_FARM = frozenset("this my our whole land ground area farm drone photo orthophoto image picture crop crops".split())


def _measure_of_the_farm(text: str, today: date) -> dict[str, object] | None:
    """The arguments of the satellite's view of a farm's drone photo for a question that asks for one of its five measures, now or at a time
    that is plain, and nothing more: "how steep is my farm?". None for any other."""
    if not _THE_FARM.search(text) or (asked := _measure_and_time(text, today)) is None:
        return None
    show, months, day, rest = asked
    plain = _PLAIN_WORDS | _CALLED_THE_FARM | (_CHANGE_WORDS if months or day else frozenset())
    if any(word not in plain for word in re.findall(r"[a-z'-]+|\d+", rest.lower())):
        return None
    return {"show": show, "months_back": months or None, "day": day.isoformat() if day else None}


def _plants_of_a_place(text: str, today: date, opened: dict[str, object] | None = None) -> dict[str, object] | None:
    """The arguments of show_plants_of_a_place for a question that asks for one of its five measures of one named place or registered parcel, or of the land it
    was asked under (`opened`), now or at a time that is plain, and nothing more: "NDVI of Kivumu cell in Karongi last month". None for any other."""
    parcel, text = _with_its_parcel(text)
    asked = _measure_and_time(text, today)
    if asked is None and opened and _THE_PLANTS.search(text) and not _WHAT_PLANTS.search(text):
        asked = _measure_and_time(_THE_PLANTS.sub(" ndvi ", text), today)
    if asked is None:
        return None
    show, months, day, rest = asked
    places = [found for found in _PLACE_NAMED.finditer(rest) if not (opened and found["name"].lower() in _PLAIN_WORDS | _THIS_LAND)]
    named = {found["level"].lower(): found["name"] for found in places}
    if len(named) != len(places):
        return None  # two of one kind
    for found in reversed(places):
        rest = rest[:found.start()] + " " + rest[found.end():]
    words = re.findall(r"[a-z'-]+|\d+", rest.lower())
    districts = [word for word in words if word in _DISTRICTS_LOWER]
    if districts and (len(districts) > 1 or "district" in named):
        return None
    if districts:
        named["district"] = districts[0].capitalize()
    plain = _PLAIN_WORDS | _CHANGE_WORDS if months or day else _PLAIN_WORDS
    if opened and not parcel and not named:
        asks_no_more = all(word in plain | _called(opened) for word in words)
        return {**opened, "show": show, "months_back": months or None, "day": day.isoformat() if day else None} if asks_no_more else None
    if parcel and not named and not any(word not in plain | {"parcel"} for word in words):
        return {"name": parcel, "level": "parcel", **dict.fromkeys(_ADMIN_PARENT_LEVELS), "show": show, "months_back": months or None,
                "day": day.isoformat() if day else None}
    if parcel or not named or any(word not in plain for word in words if word not in districts):
        return None
    if any(name.lower() in _PLAIN_WORDS | _NO_NAMES for name in named.values()):
        return None  # "this cell", "in the district"
    level = min(named, key=_ADMIN_SIZE_ORDER.index)
    return {"name": named.pop(level), "level": level, **{parent: named.get(parent) for parent in _ADMIN_PARENT_LEVELS},
            "show": show, "months_back": months or None, "day": day.isoformat() if day else None}


def _raster_object_max_area_m2(targets: list[str]) -> float:
    broad_targets = {
        "road",
        "linear_boundary",
        "crop_patch",
        "vegetation_patch",
        "bare_rectangle",
        "water",
    }
    if any(target in broad_targets for target in targets):
        return 25_000.0
    return 1500.0


def filter_tools_by_categories(
    tools: list[dict],
    categories: Iterable[str],
    excluded_tool_names: Iterable[str] = (),
) -> list[dict]:
    """Return the subset of `tools` whose names map to one of `categories`,
    plus all ALWAYS_ON tools and any uncategorized tools.

    Uncategorized tools (names not in `_TOOL_CATEGORIES`) are kept by
    default so we don't accidentally drop newly-added tools the router
    hasn't been taught about yet.
    """
    cat_set = set(categories)
    cat_set.add(ALWAYS_ON)
    excluded = set(excluded_tool_names)
    out: list[dict] = []
    for tool in tools:
        name = tool.get("function", {}).get("name", "")
        if not name:
            out.append(tool)
            continue
        if name in excluded:
            continue
        cat = _TOOL_CATEGORIES.get(name)
        if cat is None or cat in cat_set:
            out.append(tool)
    return out


def categories_with_tools(project_industry: str | None) -> frozenset[str]:
    """The categories holding a tool a project of this industry may use now (industry.available: TOWERS only for
    Telecom projects, and only while the TOWERS switch is on)."""
    return frozenset(category for name, category in _TOOL_CATEGORIES.items()
                     if industry.available(name, project_industry))


def offered_categories(tools: Iterable[dict]) -> frozenset[str]:
    """The categories of the tools a turn is offered (its industry's, with switched-off tools left out)."""
    return frozenset(_TOOL_CATEGORIES[name] for tool in tools
                     if (name := tool.get("function", {}).get("name", "")) in _TOOL_CATEGORIES)


def categories_answering(text: str, named: frozenset[str]) -> frozenset[str]:
    """The named categories whose tools can answer the question: all of them, except towers when the question does
    not ask what the tower tools answer (asks_about_tower_work). A weather, flood or description question that also
    says "tower" keeps the tools that answer it: towers then only adds its tools to what other words select."""
    if TOWERS in named and not asks_about_tower_work(text):
        return named - {TOWERS}
    return named


def tool_category_for_name(tool_name: str) -> str:
    """Return the router category for a tool name.

    This is intentionally exported for observability: PostHog can then compare
    the route Sage selected for a turn with the tool the model actually called.
    """
    return _TOOL_CATEGORIES.get(tool_name, "uncategorized")


def routing_alignment_for_tool(
    tool_name: str,
    selected_categories: Iterable[str],
) -> str:
    """Describe whether a called tool matched the router-selected categories."""
    category = tool_category_for_name(tool_name)
    selected = set(selected_categories)
    if not selected:
        return "full_toolset"
    if category == ALWAYS_ON:
        return "always_on"
    if category == "uncategorized":
        return "uncategorized_kept"
    if category in selected:
        return "matched"
    return "mismatch"


# ---------------------------------------------------------------------------
# RoutingDecision
# ---------------------------------------------------------------------------
# One-liner system prompt for small-talk turns. The big prompt has 380
# lines explaining tool routing, identifier hierarchy, Rwanda admin
# boundaries, etc. — none of which matter for "hi".
SMALL_TALK_SYSTEM_PROMPT = (
    "You are Sage, a friendly AI GIS assistant for Ingabe (mundi.ai), "
    "a precision agriculture platform for Rwanda. Reply in 1-2 short "
    "sentences. If the user has a real question about maps, fields, "
    "satellite data, or agriculture, ask them to clarify."
)


# Default fast model for small-talk turns. Local container, no transatlantic
# RTT. Override via env if the deployment has something better.
def _small_talk_model() -> str:
    return os.environ.get("SAGE_SMALL_TALK_MODEL", DEFAULT_SMALL_TALK_MODEL)


@dataclass(frozen=True)
class RoutingDecision:
    """Result of routing a single user turn.

    Fields:
        is_small_talk: When True, caller should drop tools, swap in
            `SMALL_TALK_SYSTEM_PROMPT`, and use `primary_model_override`.
        selected_categories: When non-empty AND `is_small_talk` is False,
            caller should filter the tools list by these categories. When
            empty, caller should send the full tools list (current path).
        primary_model_override: When set, caller should use this model
            as the head of the fallback chain instead of OPENAI_MODEL.
        reason: Short human-readable label for logs and observability.
        excluded_tool_names: Tool names to remove even when their category is
            selected. Used when a proxy/rendering tool would be misleading for
            the question's evidence requirement.
        named_categories: Every category the question's words named, also one
            with no tool offered to this turn (TOWERS outside Telecom projects or
            with the switch off) or whose tools do not answer it (towers words
            in a weather question), which selected_categories leaves out. The
            abdication guard reads it (with categories_answering).
    """

    is_small_talk: bool
    selected_categories: frozenset[str]
    primary_model_override: str | None
    reason: str
    excluded_tool_names: frozenset[str] = frozenset()
    named_categories: frozenset[str] = frozenset()


def _tool_round_in_flight(history: list[dict] | None) -> bool:
    """True if the most recent assistant message issued tool_calls and the
    LLM has not yet produced a follow-up text message. In this state the
    user's "ok" might mean "yes proceed" rather than chitchat, so we must
    not strip tools from the request.

    A completed earlier tool round (assistant tool_calls -> tool responses
    -> assistant text) does NOT count: that round is closed, and a
    "thanks" or "ok" reply afterward is genuine small-talk that should
    take the fast-path. We look at the *most recent* assistant message
    only, because OpenAI's chat protocol guarantees any pending tool_calls
    live there (the LLM cannot start a new turn while older tool_calls
    remain).
    """
    if not history:
        return False
    for msg in reversed(history):
        if not isinstance(msg, dict):
            continue
        if msg.get("role") == "assistant":
            return bool(msg.get("tool_calls"))
    return False


def route_chat(
    user_message: str,
    history: list[dict] | None = None,
    offered: frozenset[str] | None = None,
) -> RoutingDecision:
    """Decide how to handle one Sage turn.

    Args:
        user_message: The latest user message text (content only, no
            roles or metadata). Empty string is allowed.
        history: Prior messages in OpenAI chat format (list of dicts
            with "role" and "content"/"tool_calls"). Used to suppress
            small-talk routing when a tool round is in progress.
        offered: The categories of the tools this turn is offered
            (offered_categories). A named category narrows the list only
            when it is offered a tool; None: every category with a tool.

    Returns:
        A RoutingDecision the caller can act on.
    """
    if detect_small_talk(user_message) and not _tool_round_in_flight(history):
        return RoutingDecision(
            is_small_talk=True,
            selected_categories=frozenset(),
            primary_model_override=_small_talk_model(),
            reason="small_talk",
        )

    evidence_decision = choose_geospatial_evidence_path(user_message)
    excluded_tool_names: frozenset[str] = frozenset()
    if evidence_decision.task in {
        "object_candidate_count",
        "object_candidate_screening",
        "building_count_or_exposure",
    }:
        # H3 is a rendering/indexing layer, not an object detector. Keep it out
        # of house/building count turns so Sage cannot present proxy cells as
        # evidence.
        excluded_tool_names = frozenset({RASTER_H3_CONTEXT_TOOL})

    cats = classify_intent(user_message)
    # A category narrows the list only when this turn is offered one of its tools (TOWERS: Telecom projects with the
    # switch on) and its tools answer the question (categories_answering: towers only for a count, the equipment or
    # photos to check); otherwise the full list is sent, which holds the tower tools wherever they are offered.
    with_tools = set(_TOOL_CATEGORIES.values()) if offered is None else offered
    if categories_answering(user_message, cats) & with_tools:
        return RoutingDecision(
            is_small_talk=False,
            selected_categories=cats,
            primary_model_override=None,
            reason=f"intent:{','.join(sorted(cats))}",
            excluded_tool_names=excluded_tool_names,
            named_categories=cats,
        )

    # "intent:towers;no_tools_yet": the question names only categories this turn is offered no tool of;
    # "intent:towers;named_only": it names towers, whose tools do not answer it (a storm before tower climbs).
    named_only = "no_tools_yet" if not cats & with_tools else "named_only"
    return RoutingDecision(
        is_small_talk=False,
        selected_categories=frozenset(),
        primary_model_override=None,
        reason=f"intent:{','.join(sorted(cats))};{named_only}" if cats else "default",
        excluded_tool_names=excluded_tool_names,
        named_categories=cats,
    )


def extract_last_user_text(messages: list[dict]) -> str:
    """Pull the text of the last user message out of an OpenAI chat-style
    list. Tool messages and assistant messages are skipped.

    Returns empty string when no user message is present.
    """
    for msg in reversed(messages):
        if not isinstance(msg, dict):
            continue
        if msg.get("role") != "user":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            # OpenAI multi-part content: list of {type, text} dicts.
            parts: list[str] = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    txt = part.get("text")
                    if isinstance(txt, str):
                        parts.append(txt)
            return "\n".join(parts)
    return ""

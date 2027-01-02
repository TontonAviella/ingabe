"""What the satellites say of the land on a drone photo, as layers of the map: plants, growth, leaf water, soil moisture, slope.

One of a photo shows at a time (land_maps, and useHiddenLayers.ts in the app). satellite_view, satellite_season and land_slope
measure; this module draws what they measured, as hexagons like the app's other findings. Each
layer holds its picture in up to three hexagon sizes, and the map shows one size at a time: wide ones from afar,
smaller ones as it is zoomed in, so a weak patch can be followed down to where it sits.

- Plants: filled hexagons in ndvi_classes' shades, strong so a colour on the map is the colour in the
  legend. One moment is in colour: a hexagon whose look is two weeks or more from the photo's main one, older or
  newer, is drawn in grey, darker where it was
  greener: in colour it read as a sick patch beside the fresh part.
- Soil moisture: calm blues, darker where wetter, with the reading in small figures at the middle.
- Growth, leaf water and slope: one row of colours each (Shades), lightest where there is least.

Each legend carries its dates: a reader must not have to open anything to learn how old the picture is. A legend
is more than a list of colours (the map's key, MapLegends.tsx): the plants' is one strip of the shades with the
photo's own typical square marked on it; soil moisture's is one figure and a gauge of where the photo's readings
sit in the range of the year before.

A photo keeps one layer of each kind on a map. Asked again while the satellites have nothing newer, the layers
already there are used; when there is something newer, the new layer takes the old one's place.

Roger, 2026-11-23, on the first drawing (10 m squares at 0.72 and 0.3 opacity under navy-outlined 100 m squares
with a number on each): the colours were ugly and could not be traced. Fading had made colours the legend did
not hold, and 135 outlined squares hid the plants.

Roger, the same evening, on the hexagons: the legend (two lists of thirteen swatches) and soil moisture (rims 4.5
pixels wide in five blues, bold black figures on white) looked immature; everything must be professional and
minimal, with few things asking for the eye, and say what it has to say in a creative way. Across one photo soil moisture
spans a point or two of its bands, so its legend says where the figure sits in its year.

Roger, 2026-12-23, on the calmer colours and the other maps: "we loved this so much, it tell the story".
"""

from __future__ import annotations

import asyncio
import logging
import math
import weakref
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Collection, Mapping, Optional, Sequence

import h3

from src.postgis_tiles import MVT_LAYER_NAME
from src.services import ndvi_classes, satellite_view
from src.services.h3_layer_persistence import h3_resolution_filter, save_analysis_layer
from src.structures import get_async_read_connection

logger = logging.getLogger(__name__)

PLANTS_KIND = "satellite_plants"
SOIL_KIND = "satellite_soil_moisture"
GROWTH_KIND, WATER_KIND, SLOPE_KIND = "satellite_growth", "satellite_leaf_water", "land_slope"
KINDS = (PLANTS_KIND, GROWTH_KIND, WATER_KIND, SOIL_KIND, SLOPE_KIND)  # the maps of a photo's land: one shows at a time


def not_seen_first(on_the_map: Sequence[tuple[str, Mapping[str, Any]]], photos: Collection[str] = ()) -> set[str]:
    """Of a map's layers, in its own order as (layer id, metadata): the maps of the land a person does not see when the map opens. One
    shows at a time, as in the page (landMaps.ts `landShown`): of a farm whose drone photo is on the map (`photos`) the first in KINDS;
    with no drone photo, of several places that of the layer that came last; and with no place either, a farm's whose photo was taken off.
    Home's picture of a map showed all five on top of one another until 2027-01-02: Murambi was blue there and green when it opened."""
    lands: dict[str, dict[str, str]] = {}
    last: list[str] = []
    for layer_id, facts in on_the_map:
        kind, land = facts.get("analysis_kind"), facts.get("source_layer_id")
        if kind in KINDS and land:
            lands.setdefault(land, {})[kind] = layer_id
            last = [land] if ":" in land else last  # a place is known by its name: "cell:Karongi:Ruganda:Kivumu"
    opened = [land for land in lands if land in photos] if photos else last or list(lands)
    first = {lands[land][next(kind for kind in KINDS if kind in lands[land])] for land in opened}
    return {layer_id for kinds in lands.values() for layer_id in kinds.values()} - first


# Part of each layer's stamp: a layer drawn another way, or whose key or hexagons say something else, is made again, not reused
DRAWING = "hexagons-7"
# Tiles are cut to this zoom and stretched beyond it. A tile's grid is 4,096 steps wide: 0.3 m at zoom 15, against
# a smallest plants hexagon 9 m on a side; 1.2 m at zoom 13, against a smallest soil hexagon 66 m on a side.
PLANTS_MAXZOOM = 15
SOIL_MAXZOOM = 13
# A smaller size takes over once its hexagons are this wide on the screen. Soil moisture switches much later, so
# its hexagons stay several times wider than the plants' and hold their number. Seen on the Cyampirita photo,
# 2026-11-23: at 90 pixels the smaller soil hexagons came in over mid-sized plants ones, and a hundred rims and
# numbers hid the plants.
PLANTS_PIXELS_ACROSS = 20
SOIL_PIXELS_ACROSS = 160
ZOOM_0_METRES_A_PIXEL = 78271.517  # at the equator, on the 512-pixel tiles the map counts its zoom in
# A hexagon this wide on the screen has room for its figure, small; twice as wide, at full size. The first is a farm of 3 ha
# held whole on a phone.
FIGURE_PIXELS_ACROSS = 26
OLDER_LIGHT, OLDER_DARK = "#f3f4f6", "#4b5563"  # an older look: grey, from NDVI 0 to 0.8
OLDER_IN_LEGEND = "#9ca3af"
FIGURE_EDGE = "rgba(11,9,8,0.75)"  # around the figures on the ground, soft
SOIL_INK = "#1c232a"  # around soil moisture's figures
LABEL_FONT = ["Open Sans Semibold"]  # the font the app's own map labels use


@dataclass(frozen=True)
class OnMap:
    layer_id: str
    name: str
    kind: str
    reused: bool  # the layer was already on the map with this same data
    bounds: Optional[list[float]]


def plants_stamp(plants: satellite_view.Plants) -> str:
    """Changes when a newer pass changes any square's day."""
    days = sorted({int(day) for day in plants.seen[plants.seen > 0].ravel()})
    return DRAWING + ":" + ",".join(date.fromordinal(day).isoformat() for day in days)


def soil_stamp(soil: satellite_view.Soil) -> str:
    """Changes with the ten-day period, and when FAO's first estimate has been replaced."""
    return f"{DRAWING}:{soil.period}:{'first' if soil.first_estimate else 'final'}"


def _zoom_where(size: int, latitude: float, pixels_across: float) -> float:
    """The zoom at which hexagons of this size are pixels_across wide on the screen."""
    across_m = 2 * float(h3.average_hexagon_edge_length(size, unit="m"))
    return math.log2(ZOOM_0_METRES_A_PIXEL * math.cos(math.radians(latitude)) * pixels_across / across_m)


def zoom_bands(sizes: Sequence[int], latitude: float, pixels_across: float) -> list[dict[str, Any]]:
    """Which hexagon size the map draws at which zoom, widest size first: [{"h3_resolution", "minzoom",
    "maxzoom"}], the shape the app's other hexagon layers record. The widest size is drawn from zoom 0; each
    smaller one takes over at the half zoom where its hexagons become pixels_across wide."""
    starts = [0.0]
    for size in sizes[1:]:
        starts.append(max(starts[-1] + 0.5, round(_zoom_where(size, latitude, pixels_across) * 2) / 2))
    ends = starts[1:] + [24.0]
    return [{"h3_resolution": size, "minzoom": start, "maxzoom": end} for size, start, end in zip(sizes, starts, ends)]


def _in_band(layer_id: str, band: dict[str, Any], also: Optional[list[Any]] = None) -> dict[str, Any]:
    """What every style layer of one hexagon size shares: its source, its size's filter and its zooms."""
    by_size = h3_resolution_filter(band["h3_resolution"])
    base: dict[str, Any] = {"source": layer_id, "source-layer": MVT_LAYER_NAME, "filter": ["all", by_size, also] if also else by_size}
    if band["minzoom"] > 0:
        base["minzoom"] = band["minzoom"]
    if band["maxzoom"] < 24:
        base["maxzoom"] = band["maxzoom"]
    return base


def _day(day: date) -> str:
    return f"{day.day} {day:%b %Y}"


def plants_legend(plants: satellite_view.Plants, hexagons: Optional[Sequence[dict[str, Any]]] = None) -> dict[str, Any]:
    """The plants' key. "title" and "items" list every shade in words (what a screen reader and a plain list read);
    "scale" is the same shades as one strip from bare to dense, with the photo's typical square marked on it.

    hexagons: the layer's features as drawn. The key names a grey only when a hexagon is drawn in it: a hexagon
    takes the day most of its squares were seen, so a few squares of another day scattered through the photo
    turn no hexagon grey, and the key must not promise one. Without them (nothing drawn yet) the squares decide."""
    main = plants.main_day
    legend = ndvi_classes.shade_legend(f"Plants from the satellite (NDVI), seen {_day(main)}")
    shades = ndvi_classes.NDVI_SHADES
    step = shades[2][0] - shades[1][0]
    middle = round(satellite_view.middle_ndvi(plants), 2)
    legend.update({
        "name": "Plants · NDVI", "when": _day(main),
        "scale": {
            "colors": [shade for _, shade in shades], "low": round(shades[1][0] - step, 2), "high": round(shades[-1][0] + step, 2),
            "low_word": "bare", "high_word": "dense",
            # where the classes' words change (ndvi_classes.NDVI_CLASSES): cropland from 0.3, dense from 0.6
            "ticks": [{"at": cls.min_ndvi, "label": f"{cls.min_ndvi:g}"} for cls in ndvi_classes.NDVI_CLASSES[2:]],
            "mark": {"at": middle, "says": f"A typical square of this photo reads {middle:.2f}."},
        },
        **_read(PLANTS_KIND, middle, f"{middle:.2f}"),
    })
    if hexagons is not None:
        older = any(feature["properties"].get("older") for feature in hexagons)
        newer = any(feature["properties"].get("newer") for feature in hexagons)
    else:
        apart = satellite_view.OLDER_AFTER_DAYS
        older = bool(((plants.seen > 0) & (plants.seen <= main.toordinal() - apart)).any())
        newer = bool(((plants.seen > 0) & (plants.seen >= main.toordinal() + apart)).any())
    if older or newer:
        # one moment is in colour (the day in the title); what is grey is said by which side of it lies
        what = "seen on another day" if older and newer else "seen earlier" if older else "seen later"
        legend["items"].append({"label": f"Grey: {what}, darker where greener (tap it for its day)", "color": OLDER_IN_LEGEND})
        legend["notes"] = [{"label": f"Grey: {what}", "color": OLDER_IN_LEGEND}]
    return legend


def plants_style(layer_id: str, legend: dict[str, Any], bands: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    older = ["interpolate", ["linear"], ["coalesce", ["get", "ndvi"], 0], 0, OLDER_LIGHT, 0.8, OLDER_DARK]
    colour = ["case", ["any", ["==", ["get", "older"], True], ["==", ["get", "newer"], True]], older, ndvi_classes.shade_colour()]
    return [layer for band in bands for layer in _filled(layer_id, band, "satellite-plants", colour, legend, NOT_A_FIGURE)] + _figures(
        layer_id, "satellite-plants", bands)


def soil_legend(soil: satellite_view.Soil) -> dict[str, Any]:
    """Soil moisture's key: the photo's typical square on a strip from dry to wet, the spread across the photo and, when the year
    before is known, where that lies in it. The same numbers the sentences say (satellite_view.soil_facts)."""
    when = satellite_view.period_words(soil.period)
    estimate = FAO_SAYS[soil.first_estimate]
    middle, low, high = satellite_view.soil_spread(soil)
    spread = f"{low:.0f}-{high:.0f}% across the photo" if round(low) != round(high) else "the same across the photo"
    title = f"Soil moisture, {when} (FAO estimate from {satellite_view.SOIL_SQUARE_M} m readings)" + (", first estimate" if soil.first_estimate else "")
    place = satellite_view.soil_year_place(soil)
    where = [f"{satellite_view.YEAR_PLACE_WORDS[place]}."] if place is not None else []
    notes = [SOIL_ENDS, *(f"{words[0].upper()}{words[1:]}" for words in (*where, spread)), f"{estimate}, {satellite_view.SOIL_SQUARE_M} m squares"]
    return {**shades_legend(SOIL_KIND, "Soil moisture", when, notes, middle, f"{middle:.0f}%"), "title": title}


FAO_SAYS = {True: "FAO's first estimate", False: "FAO estimate"}
SOIL_ENDS = "At 0% plants wilt; at 100% the soil holds all the water it can."  # satellite_view.SOIL_BANDS says whose definition that is


def soil_style(layer_id: str, legend: dict[str, Any], bands: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """From sand to slate, darker where wetter, with each hexagon's figure on it. Until 2026-12-23 an outline over the plants; one map
    of the land shows at a time now, so soil moisture has the ground to itself."""
    colour: list[Any] = ["step", ["coalesce", ["get", "moisture"], 0], satellite_view.SOIL_BANDS[0][1]]
    for low, shade in satellite_view.SOIL_BANDS[1:]:
        colour += [low, shade]
    layers: list[dict[str, Any]] = []
    for band in bands:
        size = band["h3_resolution"]
        layers += [
            *_filled(layer_id, band, "satellite-soil", colour, legend, NOT_A_FIGURE),
            {**_in_band(layer_id, band, ["has", "reading"]), "id": f"satellite-soil-reading-{layer_id}-r{size}", "type": "symbol",
             "layout": {"text-field": ["get", "reading"], "text-font": LABEL_FONT, "text-size": 12,
                        "text-letter-spacing": 0.02, "text-allow-overlap": True, "text-ignore-placement": True},
             "paint": {"text-color": "#ffffff", "text-halo-color": SOIL_INK, "text-halo-width": 1.4}},
        ]
    return layers


NOT_A_FIGURE = ["!", ["has", "reading"]]


def _figures(layer_id: str, name: str, bands: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each hexagon's figure, written on it from the zoom where it has room: until then the key says the farm's own. A figure
    gives way to a field's name (Roger, 2026-12-23, on the colours alone: "you can't see numbers and know what's the purpose
    in few seconds")."""
    band = bands[-1]  # the smallest hexagons: the ones a person looks at up close
    start = max(band["minzoom"], round(_zoom_where(band["h3_resolution"], 0, FIGURE_PIXELS_ACROSS), 1))
    return [{**_in_band(layer_id, {**band, "minzoom": start}, ["has", "reading"]), "id": f"{name}-reading-{layer_id}", "type": "symbol",
             "layout": {"text-field": ["get", "reading"], "text-font": LABEL_FONT, "text-padding": 0,
                        "text-size": ["interpolate", ["linear"], ["zoom"], start, 9.5, start + 1, 11.5, start + 2.5, 14]},
             "paint": {"text-color": "#ffffff", "text-halo-color": FIGURE_EDGE, "text-halo-width": 1.1, "text-opacity": 0.92}}]


def _filled(layer_id: str, band: dict[str, Any], name: str, colour: Any, legend: dict[str, Any],
            also: Optional[list[Any]] = None) -> list[dict[str, Any]]:
    """One size of hexagons, as strong as in the picture Roger liked (2026-12-23) while a whole farm is on the screen, so a colour
    on the map is the colour in the key; inside one field the photo's own ground shows through. Around each a hairline that is
    barely there: brighter, it drew the eye before the colours did."""
    size = band["h3_resolution"]
    return [
        {**_in_band(layer_id, band, also), "id": f"{name}-{layer_id}-r{size}", "type": "fill", "metadata": {"mundi:legend": legend},
         "paint": {"fill-color": colour, "fill-opacity": ["interpolate", ["linear"], ["zoom"], 18.5, 0.76, 20.5, 0.5]}},
        {**_in_band(layer_id, band, also), "id": f"{name}-edge-{layer_id}-r{size}", "type": "line",
         "paint": {"line-color": "#ffffff", "line-width": 0.5, "line-opacity": 0.1}},
    ]


# --- The other maps of the land (land_maps says what each is) ----------------------------------------------------


@dataclass(frozen=True)
class Shades:
    """One measure's colours, lightest first: colours[i] from cuts[i - 1] up. The words stand at the strip's two ends."""

    cuts: tuple[float, ...]
    colours: tuple[str, ...]
    low_word: str
    high_word: str
    unit: str = ""


PLANTS_SHADES = Shades(tuple(low for low, _ in ndvi_classes.NDVI_SHADES[1:]), tuple(shade for _, shade in ndvi_classes.NDVI_SHADES), "bare", "dense")
SOIL_SHADES = Shades(tuple(low for low, _ in satellite_view.SOIL_BANDS[1:]), tuple(shade for _, shade in satellite_view.SOIL_BANDS), "dry", "wet", "%")
# Growth is worded by ndvi_classes.step, so its limits lie between two figures: a cut belongs to what begins at it, and a step of -0.10
# is less green as one of +0.10 is greener.
_LESS, _ALIKE = -(ndvi_classes.CHANGED - 0.005), ndvi_classes.STEADY + 0.005
GROWTH_SHADES = Shades((_LESS, 0.1, 0.2, 0.3, 0.4), ("#b98a5e", "#e8dfc8", "#c5c78c", "#8ca86a", "#5a8952", "#2c6540"), "less", "more")
WATER_SHADES = Shades((0.1, 0.2, 0.3, 0.4), ("#e0d8c2", "#b7c9cf", "#86aebf", "#4f8aa6", "#265f80"), "less", "more")
SLOPE_SHADES = Shades((8, 16, 24, 32), ("#e4dccb", "#cdb99a", "#b18f68", "#8a6443", "#5f3f29"), "flat", "steep", "%")

# The levels of a measure: (the value one begins at, what a reading in it is called, its name on the strip). A person picks up the
# level before a figure (Roger, 2026-12-24: "emphasize the stage or level ... to user eyes to pick up on it very quickly"). They
# change where a colour does, so the words never say another thing than the map. The plants' are ndvi_classes'.
Levels = tuple[tuple[float, str, str], ...]


@dataclass(frozen=True)
class Measure:
    """What one map of the land shows. `scene`: which drawing the page makes of it (land_maps.LandMap.key; LandScene.tsx). `about`: what
    it measures, the line under its figure and in the list of maps. `digits`: how many its figure is written with. `called`: what a
    reading is called, where that is said finer than by the level it lies in: (from, word)."""

    scene: str
    about: str
    shades: Shades
    levels: Levels
    digits: int = 0
    called: tuple[tuple[float, str], ...] = ()

    @property
    def words(self) -> tuple[tuple[float, str], ...]:
        return self.called or tuple((low, word) for low, word, _ in self.levels)

    def as_written(self, value: float) -> float:
        """The reading as its figure says it. Word, level and colour go by this: with the exact value a growth of 0.096 was written +0.10
        beside "About the same", while the key's own "Greener" begins at 0.1."""
        return round(float(value), self.digits)


MEASURES = {
    PLANTS_KIND: Measure("plants", "How green and thick the plants are", PLANTS_SHADES, tuple(  # not a share of the ground: 0.70 is no 70%
        (cls.min_ndvi, label, label.split()[0]) for cls in ndvi_classes.NDVI_CLASSES for label in [ndvi_classes.ground_label(cls)]), 2),
    GROWTH_KIND: Measure("growth", "How much greener the plants became", GROWTH_SHADES, (
        (-math.inf, "Less green", "Less"), (_LESS, "About the same", "Same"), (0.1, "Greener", "Greener"), (0.3, "Much greener", "Much greener")), 2,
        called=((-math.inf, "Less green"), (_LESS, "Perhaps less green"), (-_ALIKE, "About the same"), (_ALIKE, "Perhaps greener"),
                (0.1, "Greener"), (0.3, "Much greener"))),
    WATER_KIND: Measure("leaf_water", "How much water the leaves hold", WATER_SHADES, (
        (-math.inf, "Little water", "Little"), (0.1, "Some water", "Some"), (0.3, "Much water", "Much")), 2),
    SOIL_KIND: Measure("soil_moisture", "How wet the soil is around the roots", SOIL_SHADES, (
        (-math.inf, "Very dry soil", "Very dry"), (20, "Dry soil", "Dry"), (40, "Moist soil", "Moist"), (80, "Wet soil", "Wet"))),
    SLOPE_KIND: Measure("slope", "How steep the ground is", SLOPE_SHADES, (
        (-math.inf, "Gentle slope", "Gentle"), (8, "Sloping land", "Sloping"), (16, "Steep slope", "Steep"), (32, "Very steep slope", "Very steep"))),
}


def share_along(kind: str, value: float) -> float:
    """How far along its map's strip a reading lies, 0 to 1: where the page's small drawing of it stands."""
    return _share_at(MEASURES[kind].shades, MEASURES[kind].as_written(value))


def _share_at(shades: Shades, value: float) -> float:
    return round(min(1.0, max(0.0, _along(shades, value) / len(shades.colours))), 3)


def _last_from(begins: Sequence[float], written: float) -> int:
    """Which of these, each from its own value up, a reading lies in."""
    return next((i for i in reversed(range(len(begins))) if written >= begins[i]), 0)


def _level(kind: str, value: float) -> int:
    return _last_from([low for low, *_ in MEASURES[kind].levels], MEASURES[kind].as_written(value))


def word_for(kind: str, value: float) -> str:
    """What this reading is called: "Thick plants"."""
    words = MEASURES[kind].words
    return words[_last_from([low for low, _ in words], MEASURES[kind].as_written(value))][1]


def _read(kind: str, value: Optional[float], figure: str) -> dict[str, Any]:
    """How a key says its land's own reading: the drawing it stands in, the levels along it ("to": where each ends, as a share of the
    strip; "word": what a reading in it is called, for one field whose card is open; "words" where that is said finer) and which is this
    land's, the word, the figure, and what is measured. Without a reading, what is measured alone."""
    one = MEASURES[kind]

    def ends(begins: Sequence[float]) -> list[float]:
        return [*(_share_at(one.shades, low) for low in begins[1:]), 1.0]

    levels = [{"name": name, "word": word, "to": end} for (_, word, name), end in zip(one.levels, ends([low for low, *_ in one.levels]))]
    words = [{"word": word, "to": end} for (_, word), end in zip(one.called, ends([low for low, _ in one.called]))]
    return {"scene": one.scene, "levels": levels, **({"words": words} if words else {}), "use": f"{one.about}.",
            **({"level": _level(kind, value), "word": word_for(kind, value), "value": figure} if value is not None else {})}


def _along(shades: Shades, value: float) -> float:
    """How far along the strip a value lies, in colours: the strip gives every colour the same room, and a measure's steps need
    not be equal (growth's "about the same" is twice as wide as its others)."""
    cuts = shades.cuts
    if value < cuts[0]:
        return max(0.0, 1 - (cuts[0] - value) / (cuts[1] - cuts[0]))
    for i, (low, high) in enumerate(zip(cuts, cuts[1:])):
        if value < high:
            return i + 1 + (value - low) / (high - low)
    return min(float(len(shades.colours)), len(cuts) + (value - cuts[-1]) / (cuts[-1] - cuts[-2]))


def shades_legend(kind: str, name: str, when: Optional[str], notes: Sequence[str] = (), middle: Optional[float] = None, figure: str = "",
                  index: str = "") -> dict[str, Any]:
    """The key of one measure: its figure for this land (`middle`, written as `figure`) with the word for it, and the colours with the
    numbers where they change. `index`: the measure's own name, for who knows it (NDVI)."""
    one = MEASURES[kind]
    shades = one.shades
    cuts, unit = shades.cuts, shades.unit
    at = [f"{round(cut, 2):g}" for cut in cuts]
    said = [f"Below {at[0]}{unit}", *(f"{low} to {high}{unit}" for low, high in zip(at, at[1:])), f"{at[-1]}{unit} and above"]
    return {"title": f"{name}, {when}" if when else name, "name": f"{name} · {index}" if index else name, **({"when": when} if when else {}),
            "items": [{"label": label, "color": colour} for label, colour in zip(said, shades.colours)],
            "scale": {"colors": list(shades.colours), "low": 0, "high": len(shades.colours), "low_word": shades.low_word,
                      "high_word": shades.high_word, # the outer two would touch the words at the ends
                      "ticks": [{"at": i + 1, "label": f"{cut:g}{unit}"} for i, cut in enumerate(cuts) if 0 < i < len(cuts) - 1],
                      **({"mark": {"at": round(_along(shades, one.as_written(middle)), 2), "says": f"A typical place here reads {figure}."}}
                         if middle is not None else {})},
            **_read(kind, middle, figure),
            **({"notes": [{"label": note} for note in notes]} if notes else {})}


def shades_style(layer_id: str, legend: dict[str, Any], bands: Sequence[dict[str, Any]], shades: Shades) -> list[dict[str, Any]]:
    colour: list[Any] = ["step", ["coalesce", ["get", "land_value"], shades.cuts[0] - 1], shades.colours[0]]
    for low, shade in zip(shades.cuts, shades.colours[1:]):
        colour += [low, shade]
    return [layer for band in bands for layer in _filled(layer_id, band, "satellite-land", colour, legend, NOT_A_FIGURE)] + _figures(
        layer_id, "satellite-land", bands)


# --- On the map ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    """One layer to have on a map: what it is, what its data is known by, and how it is drawn when that is not there yet."""

    kind: str
    name: str
    stamp: str
    draw: Callable[[], dict[str, Any]]  # its hexagons: {"geojson", "sizes", "latitude", "square_m"}
    legend: Callable[[Sequence[dict[str, Any]]], dict[str, Any]]  # its key, given the hexagons drawn
    style: Callable[[str, dict[str, Any], Sequence[dict[str, Any]]], list[dict[str, Any]]]
    maxzoom: int = PLANTS_MAXZOOM
    pixels_across: int = PLANTS_PIXELS_ACROSS
    more: dict[str, Any] = field(default_factory=dict)  # kept with the layer


def plants_plan(plants: satellite_view.Plants, bbox: Sequence[float], photo_name: str, ground: Any = None) -> Plan:
    return Plan(PLANTS_KIND, f"Plants (NDVI) - {photo_name}", plants_stamp(plants),
                lambda: satellite_view.plants_hexagons(plants, bbox, ground), lambda drawn: plants_legend(plants, drawn), plants_style)


def soil_plan(soil: satellite_view.Soil, bbox: Sequence[float], photo_name: str, ground: Any = None) -> Plan:
    return Plan(SOIL_KIND, f"Soil moisture - {photo_name}", soil_stamp(soil),
                lambda: {**satellite_view.soil_hexagons(soil, bbox, ground), "square_m": satellite_view.SOIL_SQUARE_M},
                lambda _: soil_legend(soil), soil_style, SOIL_MAXZOOM, SOIL_PIXELS_ACROSS, {"period": soil.period})


def _pictured(plan: Plan) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """(its hexagons, which size is drawn at which zoom, its key)."""
    drawn = plan.draw()
    return drawn, zoom_bands(drawn["sizes"], drawn["latitude"], plan.pixels_across), plan.legend(drawn["geojson"]["features"])


def loose(plan: Plan, source: str) -> dict[str, Any]:
    """The same layer for one person's screen, saved nowhere: {"geojson", "layers", "legend"}, its data under the name `source`."""
    drawn, bands, legend = _pictured(plan)
    layers = [{part: value for part, value in layer.items() if part != "source-layer"} for layer in plan.style(source, legend, bands)]
    return {"geojson": drawn["geojson"], "layers": layers, "legend": legend}


async def _already_on_map(map_id: str, photo_layer_id: str) -> dict[str, tuple[str, str, str, Optional[list[float]]]]:
    """kind -> (layer id, name, data stamp, bounds) for this photo's satellite layers on the map now."""
    async with get_async_read_connection() as conn:  # no user: the map the turn was let in to
        rows = await conn.fetch(
            """
            SELECT l.layer_id, l.name, l.bounds, l.metadata->>'analysis_kind' AS kind, l.metadata->>'data_stamp' AS stamp
            FROM map_layers l
            JOIN user_mundiai_maps m ON l.layer_id = ANY(m.layers)
            WHERE m.id = $1
              AND l.metadata->>'analysis_kind' = ANY($2::text[])
              AND l.metadata->>'source_layer_id' = $3
            ORDER BY l.created_on
            """,
            map_id, list(KINDS), photo_layer_id,
        )
    return {row["kind"]: (row["layer_id"], row["name"], row["stamp"] or "", list(row["bounds"]) if row["bounds"] else None)
            for row in rows}


# One at a time for one kind of map of one land: of two who pressed at once (its card and the chat both have the button) each found
# none there, and the map had it twice (2027-01-02).
_turns: weakref.WeakValueDictionary[tuple[str, str, str], asyncio.Lock] = weakref.WeakValueDictionary()


async def put_on_map(plans: Sequence[Plan], *, photo_layer_id: str, user_uuid: str, map_id: str, project_id: str,
                     only_there: bool = False) -> list[OnMap]:
    """These layers on the map: one that is there with the same data stays, one with older data gives its place. A layer that
    cannot be saved is logged and left out: the facts are still told. only_there: draw again what the map has, and add
    nothing it does not have (the night's run: a layer a person took off stays off)."""
    made: list[OnMap] = []
    for plan in plans:
        async with _turns.setdefault((map_id, photo_layer_id, plan.kind), asyncio.Lock()):
            old = (await _already_on_map(map_id, photo_layer_id)).get(plan.kind)
            if old is None and only_there:
                continue
            if old and old[2] == plan.stamp:
                made.append(OnMap(old[0], old[1], plan.kind, True, old[3]))
                continue
            try:
                drawn, bands, legend = await asyncio.to_thread(_pictured, plan)
                saved = await save_analysis_layer(
                    feature_collection=drawn["geojson"], user_uuid=user_uuid, map_id=map_id, project_id=project_id,
                    layer_name=plan.name, maxzoom=plan.maxzoom, drawn_at=bands, replaces=(old[0],) if old else (),
                    style_for=lambda layer_id, plan=plan, legend=legend, bands=bands: plan.style(layer_id, legend, bands),  # type: ignore[misc]
                    metadata={"source": "satellite_view", "analysis_kind": plan.kind, "source_layer_id": photo_layer_id,
                              "data_stamp": plan.stamp, "h3_resolutions": drawn["sizes"], "zoom_resolution_map": bands,
                              "square_m": drawn["square_m"], **plan.more},
                )
            except Exception:  # noqa: BLE001 - the facts are still told; the reader is told the layer is missing
                if only_there:
                    raise  # nobody is waiting for facts: the night says which map it was
                logger.exception("satellite layers: %s for photo %s could not be saved", plan.kind, photo_layer_id)
                continue
            made.append(OnMap(saved.layer_id, plan.name, plan.kind, False, saved.bounds))
    return made

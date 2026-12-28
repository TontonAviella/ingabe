"""The maps the satellites give of the land on a drone photo: what each shows, in words and on the map.

Plants (NDVI), growth, the water in the leaves, soil moisture and slope. One shows at a time (Roger, 2026-12-23: "how those four
are going to appear on map at the same time when we ask NDVI or something else?"): a question puts the one it asks for on the
map, and the others are one tap away. A field's own year is a line on its card (satellite_season.of_fields), not a map.

The measuring is satellite_view's, satellite_season's and land_slope's, the drawing satellite_layers'. The list a person taps,
the route behind it, Sage's tool and the night's run all read this one table.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Callable, Mapping, Optional, Sequence

import numpy as np
from cachetools import TTLCache
from pyproj import Transformer
from shapely.geometry import box
from shapely.ops import transform as shapely_transform

from src.services import field_health, land_slope, ndvi_classes, photo_shape, place_land, satellite_season, satellite_view, wapor_service
from src.services import satellite_layers as layers

logger = logging.getLogger(__name__)

# What a map is made from: two maps of one reading are made by one piece of work.
WORK_OF = {"plants": "view", "soil_moisture": "view", "growth": "season", "leaf_water": "season", "slope": "heights"}


@dataclass(frozen=True)
class Land:
    """What is known of one photo's land now; a part is None until it is made."""

    bbox: tuple[float, ...]
    today: date
    view: Optional[satellite_view.View]
    season: Optional[satellite_season.Season]
    slope: Optional[land_slope.Slope]
    ground: Any = None  # the photo's own shape: everything is drawn inside it, and counted on it (seen_on)
    # the land of a village, cell, sector or district: its plants, their water and its soil's are read from this
    place: Optional[place_land.Seen] = None

    def seen_on(self, ground: Any) -> "Land":
        """This land once the photo's shape is known. The one way to give it: what is said of the view is counted on it too."""
        return replace(self, ground=ground, view=satellite_view.on_land(self.view, ground) if self.view else None)


@dataclass(frozen=True)
class Told:
    """One map in words: the sentence under its name and, for Sage, what it shows here."""

    says: str
    when: Optional[str] = None
    facts: tuple[str, ...] = ()


@dataclass(frozen=True)
class LandMap:
    key: str  # what the app and Sage call it by
    kind: str  # what its layer on a map is known by
    name: str
    told: Callable[[Land], Optional[Told]]  # None: not made yet, or nothing to show
    plan: Callable[[Land, str], layers.Plan]  # only asked for when `told` says something
    missing: str = "The satellite has not seen this land clearly enough yet."

    @property
    def about(self) -> str:
        """Its sentence before it is made, or when it cannot be: what a person would get."""
        return layers.MEASURES[self.kind].about


def _on(day: date, today: date) -> str:
    return f"{day.day} {day:%B}" if day.year == today.year else f"{day.day} {day:%B %Y}"


def _box(bbox: Sequence[float]) -> Any:
    west, south, east, north = bbox
    return box(west, south, east, north)


@dataclass(frozen=True)
class Shown:
    """One measure on the ground the photo shows (its box until its shape is known): each value with the land it is for."""

    values: np.ndarray
    land: np.ndarray

    @property
    def middle(self) -> float:
        return satellite_view.middle_of(self.values, self.land)

    def share(self, test: Callable[[np.ndarray], np.ndarray]) -> str:
        return f"{round(100 * float(self.land[test(self.values)].sum() / self.land.sum()))}%"

    def below(self, share: float) -> float:
        """The value this share of the land reads less than."""
        order = np.argsort(self.values)
        reached = np.cumsum(self.land[order], dtype=np.float64)
        return float(self.values[order][min(int(np.searchsorted(reached, share * reached[-1])), order.size - 1)])


def _shown(values: np.ndarray, grid: satellite_view.Grid, land: Land) -> Shown:
    to_grid = Transformer.from_crs("EPSG:4326", grid.crs, always_xy=True).transform
    ground = shapely_transform(to_grid, land.ground if land.ground is not None else _box(land.bbox))
    shares, known = satellite_view.field_shares(ground, grid), np.isfinite(values)
    there = known & (shares > 0)
    return Shown(values[there], shares[there]) if there.any() else Shown(values[known], np.ones(int(known.sum())))


def month_words(day: date) -> str:
    return f"{day:%B %Y}"


def _period_of(now: place_land.Picture) -> str:
    return wapor_service.dekad_of(now.when)


def _told_of_place(seen: place_land.Seen, key: str, today: date) -> Optional[Told]:
    now = seen.pictures.get(key)
    if now is None:
        return None
    name, during = seen.place.full_name, "in" if now.month else "on"
    if key == "soil_moisture":
        when = satellite_view.period_words(_period_of(now), today)
        return Told(f"How wet the soil of {name} was, {when}", when, (
            f"The soil of {name} reads {now.middle:.0f}% at a typical place for {when}: {layers.word_for(layers.SOIL_KIND, now.middle).lower()}. "
            "At 0% plants wilt, at 100% the soil holds all the water it can.",
            f"It is an estimate of the FAO from satellites, in squares of {satellite_view.SOIL_SQUARE_M} m" + (
                "; the newest ten days are a first estimate that the FAO puts right later." if now.first_estimate else "."),
            "Such a square is wider than most parcels, so the figure tells of the ground around this one too." if seen.place.whole else counted(seen.place)))
    when = month_words(now.when) if now.month else _on(now.when, today)
    seen_of_it = f"The satellite saw {_part(now.share)} of it" + (f", over {len(now.days)} clear days." if now.month and len(now.days) > 1 else ".")
    if key == "leaf_water":
        return Told(f"Water in the leaves of {name} {during} {when}", when, (
            f"The leaf water index (NDMI) of {name} reads {_two(now.middle)} at a typical place {during} {when}: "
            f"{layers.word_for(layers.WATER_KIND, now.middle).lower()} in the leaves.",
            "A low value means dry leaves or few leaves: compare it with the plants map. It has not been checked against leaves on the ground.",
            seen_of_it, counted(seen.place)))
    cls = ndvi_classes.ndvi_class(now.middle)
    assert cls is not None
    return Told(f"How green {name} was {during} {when}", when, (
        f"{name} reads {now.middle:.2f} in greenness (NDVI) at a typical place {during} {when}: {ndvi_classes.ground_label(cls).lower()}.",
        seen_of_it, counted(seen.place)))


def _two(value: float) -> str:
    return f"{value:.2f}".replace("-", "−")


def _whole_squares(place: place_land.Place) -> str:
    return f"{int(place.land.sum())} squares of {place.side} m that lie wholly inside it"


def counted(place: place_land.Place) -> str:
    if place.whole:
        return f"The figure is of the {_whole_squares(place)}: those on its edge hold its neighbours' plants too."
    return "All its land is counted, forest and towns too" + (
        f"; open water, {_part(place.water)} of the ground inside its border, is not." if _has_water(place) else ".")


def _has_water(place: place_land.Place) -> bool:
    return place.water >= 0.005


def _part(share: float) -> str:
    """99.6% is not all of it."""
    return "all" if share >= 0.9995 else f"{min(99, round(100 * share))}%"


def _plants(land: Land) -> Optional[Told]:
    if land.place:
        return _told_of_place(land.place, "plants", land.today)
    plants = land.view.plants if land.view else None
    if plants is None:
        return None
    day = _on(plants.main_day, land.today)
    said = satellite_view.words(land.view)["plants"] if land.view else None
    return Told(f"How green the plants were on {day}", day, tuple(said["sentences"]) if said else ())


def _soil(land: Land) -> Optional[Told]:
    if land.place:
        return _told_of_place(land.place, "soil_moisture", land.today)
    soil = land.view.soil if land.view else None
    if soil is None or land.view is None:
        return None
    said = satellite_view.words(land.view)["soil"]
    when = satellite_view.period_words(soil.period, land.today)
    return Told(f"How wet the soil was, {when}, in squares of {satellite_view.SOIL_SQUARE_M} m", when,
                tuple(said["sentences"]) if said else ())


def _growth(land: Land) -> Optional[Told]:
    grown = satellite_season.growth(land.season) if land.season else None
    if grown is None:
        return None
    before, now = _on(grown.before, land.today), _on(grown.now, land.today)
    change = _shown(grown.change, land.season.grid, land)  # type: ignore[union-attr]
    middle = change.middle
    way = f"NDVI went up by {middle:.2f}" if middle >= 0.005 else f"NDVI went down by {-middle:.2f}" if middle <= -0.005 else "NDVI stayed the same"
    return Told(f"How much greener it became, {before} to {now}", now, (
        f"At a typical place {way} from {before} to {now}.",
        f"It went up by 0.10 or more on {change.share(lambda v: v >= 0.1)} of the land and down by 0.10 or more on "
        f"{change.share(lambda v: v <= -0.1)}.",
        "Plants that were harvested or cut go down here as well as plants that dried."))


def _water(land: Land) -> Optional[Told]:
    if land.place:
        return _told_of_place(land.place, "leaf_water", land.today)
    water = land.season.water if land.season else None
    if water is None:
        return None
    day = _on(water.day, land.today)
    ndmi = _shown(water.ndmi, land.season.grid, land)  # type: ignore[union-attr]
    return Told(f"Water in the leaves on {day}, for the whole farm", day, (
        f"The leaf water index (NDMI) reads {ndmi.middle:.2f} at a typical place on {day}, from "
        f"{ndmi.below(0.1):.2f} at the driest tenth to {ndmi.below(0.9):.2f} at the wettest.",
        "A low value means dry leaves or few leaves: compare it with the plants map. It has not been checked against leaves on the ground."))


def _slope(land: Land) -> Optional[Told]:
    if land.slope is None:
        return None
    percent = _shown(land.slope.percent, land.slope.grid, land)
    return Told("How steep the hillside is", None, (
        f"The land rises {percent.middle:.0f} m in every 100 m at a typical place; {percent.share(lambda v: v >= 16)} of it is steeper than 16%.",
        "It is the hillside's slope, not one terrace's: the heights are 30 m apart, and trees and roofs are in them."))


def _value_plan(kind: str, name: str, stamp: str, values: np.ndarray, grid: satellite_view.Grid, land: Land, square_m: float,
                when: Optional[str], said: Callable[[float], dict[str, Any]], notes: Sequence[str] = (), index: str = "") -> Callable[[str], layers.Plan]:
    middle = _shown(values, grid, land).middle
    return lambda photo: layers.Plan(
        kind, f"{name} - {photo}", f"{layers.DRAWING}:{stamp}",
        lambda: satellite_view.value_hexagons(values, grid, land.bbox, land.ground, square_m, said),
        lambda _: layers.shades_legend(kind, name, when, notes, middle, said(middle)["figure"], index),
        lambda layer_id, legend, bands: layers.shades_style(layer_id, legend, bands, layers.MEASURES[kind].shades))


def _reading(value: float, digits: int, said: str, label: str, when: Optional[str], figure: Optional[str] = None) -> dict[str, Any]:
    """What a tapped hexagon says (featureReading in the app): the figure, what it is, and the days it is for; and the figure
    as the map writes it on the hexagon."""
    return {"land_value": round(value, digits), "land_said": said, "land_label": label, **({"land_when": when} if when else {}),
            "figure": figure or said}


def signed(change: float) -> str:
    """A change as it is written on the map: +0.25, −0.08, and 0.00 without a sign."""
    size = f"{abs(change):.2f}"
    return size if size == "0.00" else f"{'+' if change > 0 else '−'}{size}"


def _between(grown: satellite_season.Growth, today: date) -> str:
    return f"{satellite_view.day_words(grown.before, today)} to {satellite_view.day_words(grown.now, today)}"


def _growth_plan(land: Land, photo: str) -> layers.Plan:
    assert land.season is not None
    grown = satellite_season.growth(land.season)
    assert grown is not None
    when = _between(grown, land.today)
    return _value_plan(layers.GROWTH_KIND, "Growth", f"{grown.before}:{grown.now}", grown.change, land.season.grid, land, satellite_view.SQUARE_M,
                       when, lambda v: _reading(v, 2, f"{'up' if v >= 0 else 'down'} {abs(v):.2f}", "NDVI", when, signed(v)), index="NDVI")(photo)


def _water_reading(when: Optional[str]) -> Callable[[float], dict[str, Any]]:
    return lambda v: _reading(v, 2, _two(v), "Leaf water (NDMI)", when)


def _water_plan(land: Land, photo: str) -> layers.Plan:
    if land.place:
        return _place_plan(land, "leaf_water", photo)
    assert land.season is not None and land.season.water is not None
    water = land.season.water
    when = satellite_view.day_words(water.day, land.today)
    return _value_plan(layers.WATER_KIND, "Leaf water", str(water.day), water.ndmi, land.season.grid, land, satellite_view.SQUARE_M,
                       when, _water_reading(when), ["Seen in squares of 20 m"], "NDMI")(photo)


def _slope_plan(land: Land, photo: str) -> layers.Plan:
    assert land.slope is not None
    return _value_plan(layers.SLOPE_KIND, "Slope", "slope", land.slope.percent, land.slope.grid, land, land_slope.SQUARE_M,
                       None, lambda v: _reading(v, 0, f"{v:.0f}%", "Slope", None), [f"From heights every {land_slope.SQUARE_M} m"])(photo)


_PLACE_SQUARES = 160_000  # squares a place's hexagons are worked out from; more are first joined into wider ones
_PLACE_MAXZOOM = {10: layers.PLANTS_MAXZOOM, 20: 14, 40: 12}  # by the side of its squares: a tile's step stays far under a hexagon's side


def _soil_reading(when: str) -> Callable[[float], dict[str, Any]]:
    return lambda v: _reading(v, 0, f"{v:.0f}%", "Soil moisture", when)


def _place_plan(land: Land, key: str, name: str) -> layers.Plan:
    assert land.place is not None
    place, now = land.place.place, land.place.pictures[key]
    stamp, finest = f"{','.join(day.isoformat() for day in now.days)}:{now.share:.3f}", place.hexagon_side
    if key == "soil_moisture":
        when, stamp = satellite_view.period_words(_period_of(now), land.today), f"{stamp}:{'first' if now.first_estimate else 'final'}"
        finest = max(finest, float(satellite_view.SOIL_SQUARE_M))
        seen = f"{layers.FAO_SAYS[now.first_estimate]}, {satellite_view.SOIL_SQUARE_M} m squares"
    else:
        when = satellite_view.day_words(now.when, land.today) if not now.month else f"{now.when:%b %Y}"
        seen = f"Seen: {_part(now.share)} of it" + (f", the middle of {len(now.days)} clear days" if now.month and len(now.days) > 1 else "")
    called, index, said = {
        "plants": ("Plants (NDVI)", "NDVI", lambda v: _reading(v, 2, f"{v:.2f}", "NDVI", when)),
        "leaf_water": ("Leaf water", "NDMI", _water_reading(when)),
        "soil_moisture": ("Soil moisture", "", _soil_reading(when)),
    }[key]
    one = BY_KEY[key]
    notes = [*([place.within] if place.within else []), *([layers.SOIL_ENDS] if key == "soil_moisture" else []), seen,
             f"The {_whole_squares(place)}" if place.whole else
             "All its land, forest and towns too" + ("; water left out" if _has_water(place) else "")]
    return layers.Plan(
        one.kind, f"{called} - {name}", f"{layers.DRAWING}:{stamp}",
        lambda: satellite_view.value_hexagons(now.values, place.grid, land.bbox, place.outline, place.side, said, finest, _PLACE_SQUARES),
        # the key leads with the place: nothing else on the map says whose figure it is
        lambda _: {**layers.shades_legend(one.kind, f"{one.name} in {place.name}", when, notes, now.middle, said(now.middle)["figure"], index),
                   "name": place.name},
        lambda layer_id, legend, bands: layers.shades_style(layer_id, legend, bands, layers.MEASURES[one.kind].shades), _PLACE_MAXZOOM[place.side],
        more={"place_days": [day.isoformat() for day in now.days]})  # what its date button goes by (land_map_routes)


def _plants_plan(land: Land, photo: str) -> layers.Plan:
    if land.place:
        return _place_plan(land, "plants", photo)
    assert land.view is not None and land.view.plants is not None
    return layers.plants_plan(land.view.plants, land.bbox, photo, land.ground)


def _soil_plan(land: Land, photo: str) -> layers.Plan:
    if land.place:
        return _place_plan(land, "soil_moisture", photo)
    assert land.view is not None and land.view.soil is not None
    return layers.soil_plan(land.view.soil, land.bbox, photo, land.ground)


MAPS: tuple[LandMap, ...] = (
    LandMap("plants", layers.PLANTS_KIND, "Plants", _plants, _plants_plan),
    LandMap("growth", layers.GROWTH_KIND, "Growth", _growth, _growth_plan,
            "The satellite needs two clear days, two weeks to two months apart, to show growth."),
    LandMap("leaf_water", layers.WATER_KIND, "Leaf water", _water, _water_plan),
    LandMap("soil_moisture", layers.SOIL_KIND, "Soil moisture", _soil, _soil_plan),
    LandMap("slope", layers.SLOPE_KIND, "Slope", _slope, _slope_plan,
            "The heights of this land could not be read just now."),
)
BY_KEY = {one.key: one for one in MAPS}
BY_KIND = {one.kind: one for one in MAPS}


PLACE_KEYS = (place_land.PLANTS, place_land.LEAF_WATER, place_land.SOIL)  # what is drawn of a village, a cell, a sector or a district


def maps_of(land: Land) -> tuple[LandMap, ...]:
    return tuple(one for one in MAPS if one.key in PLACE_KEYS) if land.place else MAPS


_COLOURS = {one.key: layers.MEASURES[one.kind].shades.colours for one in MAPS}


def ready(bounds: Sequence[float], today: date, photo_key: Optional[str] = None) -> Land:
    """What is kept of this land. Nothing is read from outside, so a list may ask it every time it opens."""
    bbox = tuple(float(v) for v in bounds)
    ground = photo_shape.kept(photo_key) if photo_key else None
    return Land(bbox, today, view_of(bbox, ground), satellite_season.ready(bbox), land_slope.ready(bbox), ground)


def of_place(seen: place_land.Seen, today: date) -> Land:
    """The land of a village, a cell, a sector or a district, from what was read of it."""
    west, south, east, north = seen.place.outline.bounds
    return Land((west, south, east, north), today, None, None, None, seen.place.outline, seen)


def view_of(bounds: Sequence[float], ground: Any) -> Optional[satellite_view.View]:
    """The kept view of plants and soil, said of the photo's own ground: what every card, key and answer of a photo reads."""
    view = satellite_view.ready(bounds)
    return satellite_view.on_land(view, ground) if view else None


def make(bounds: Sequence[float], today: date, key: str, photo_key: Optional[str] = None, photo_url: Optional[str] = None) -> Land:
    """Have what this map needs, reading the satellites where it is not kept yet: minutes, the first time of a photo. The photo's
    shape comes first, for no figure of the farm may change once it was said. Raises satellite_view.NoPicture with the reason
    when it cannot be had."""
    if photo_key and photo_url:
        photo_shape.of_photo(photo_key, photo_url)
    land = ready(bounds, today, photo_key)
    if key in ("plants", "soil_moisture") and land.view is None:
        return replace(land, view=satellite_view.on_land(satellite_view.view(land.bbox, today), land.ground))
    if key in ("growth", "leaf_water") and land.season is None:
        return replace(land, season=satellite_season.refresh(land.bbox, today))
    if key == "slope" and land.slope is None:
        return replace(land, slope=land_slope.view(land.bbox))
    return land


def is_read(land: Land, key: str) -> bool:
    """Whether what this map is made from is there, whatever it shows."""
    return {"view": land.view, "season": land.season, "heights": land.slope}[WORK_OF[key]] is not None


def listed(land: Land) -> list[dict[str, Any]]:
    """The list a person taps: every map with its sentence, its reading as its own key says it, and whether it can be shown now."""
    out = []
    for one in maps_of(land):
        told = one.told(land)
        out.append({"key": one.key, "kind": one.kind, "name": one.name, "says": told.says if told else one.about, "ready": told is not None,
                    "colours": list(_COLOURS[one.key]), **(_reads(one, land) if told else {}),
                    # read, and there is nothing to show: asking again would not change that
                    **({"cannot": one.missing} if told is None and is_read(land, one.key) else {})})
    return out


def _reads(one: LandMap, land: Land) -> dict[str, Any]:
    """The land's own reading on this map, taken from the key the map itself would have: {"word", "figure", "when", "at"}; `at`: how far
    along the colours it lies, 0 to 1."""
    key = one.plan(land, "").legend([])
    scale, mark = key["scale"], key["scale"].get("mark")
    if mark is None:
        return {}
    along = (mark["at"] - scale["low"]) / (scale["high"] - scale["low"])  # as the page places it on the strip
    return {"word": key["word"], "figure": key["value"], "at": round(min(1.0, max(0.0, along)), 3), **({"when": key["when"]} if key.get("when") else {})}


SLOPE_FROM = f"The hillside's, from heights {land_slope.SQUARE_M} m apart"


def _through(year: Sequence[tuple[str, float]], today: date) -> list[str]:
    """What a field's year says, in sentences: how it changed since the last weeks, and against its own best of the year."""
    days = [(date.fromisoformat(day), value) for day, value in year]
    now, value = days[-1]
    near, far = satellite_season.GROWTH_DAYS
    told = []
    before = next(((day, was) for day, was in reversed(days) if near <= (now - day).days <= far), None)
    if before:
        change = value - before[1]
        way = "stayed the same" if abs(change) < 0.03 else f"went {'up' if change > 0 else 'down'} by {abs(change):.2f}"
        told.append(f"Its greenness (NDVI) {way} from {_on(before[0], today)} ({before[1]:.2f}) to {_on(now, today)} ({value:.2f}).")
    earlier = [one for one in days if (now - one[0]).days > far]
    if earlier:
        best = max(earlier, key=lambda one: one[1])
        told.append(f"At its greenest before that it read {best[1]:.2f}, on {_on(best[0], today)}."
                    + (" It is greener now." if value > best[1] + 0.03 else ""))
    return told


def field_told(bounds: Sequence[float], outline: dict[str, Any], today: date) -> dict[str, Any]:
    """One field in words, from what is kept: {"now", "soil", "why_not", "sentences", "slope"}, each None or empty when it is
    not known. Leaf water is not among them: its 20 m squares are for a whole farm."""
    bbox = tuple(float(v) for v in bounds)
    key = field_health.key_of(outline)
    words = words_of_fields(bbox, {key: outline}).get(key)
    known = of_field(bbox, outline)
    return {"now": words.ndvi if words else None, "soil": words.soil if words else None,
            "why_not": words.note if words and not words.ndvi else None,
            "sentences": _through(known["year"], today) if known["year"] else [], "slope": known["slope_said"]}


def of_field(bounds: Sequence[float], outline: dict[str, Any]) -> dict[str, Any]:
    """One field from what is kept: {"year": [[day, NDVI], ...] or None, "growth_said", "growth_note", "slope_said", "slope_note"}."""
    bbox = tuple(float(v) for v in bounds)
    year = satellite_season.of_fields(bbox, {"field": outline}).get("field")
    slope = land_slope.ready(bbox)
    percent = land_slope.of_outline(slope, outline) if slope else None
    season = satellite_season.ready(bbox)
    grown = satellite_season.growth(season) if season else None
    grew = satellite_season.growth_of(year or [], grown)
    return {"year": year if year and len(year) >= 2 else None,
            "growth_said": signed(grew) if grew is not None else None,
            "growth_note": f"In greenness (NDVI), {_between(grown, grown.now)}" if grown and grew is not None else None,
            "slope_said": f"{percent:.0f}%" if percent is not None else None, "slope_note": SLOPE_FROM if percent is not None else None}


_said_on_fields: TTLCache = TTLCache(maxsize=16, ttl=3600)  # (box, newest day, slope known) -> key -> (its newest day, its figures)
_said_lock = threading.Lock()


def words_of_fields(bounds: Sequence[float], outlines: dict[str, dict[str, Any]]) -> dict[str, satellite_view.FieldWords]:
    """key -> what the satellite says of each field, with its own figure on every map of the land (`on_map`: kind of map -> the
    figure as the map writes it; a map without one is left out), from what is kept. The one way to a field's words: its NDVI
    is the newest of its year, so the card, the map and the year's line say the same. Leaf water has no figure for a field:
    its squares are for a whole farm. {} until a view is kept."""
    bbox = tuple(float(v) for v in bounds)
    season, slope = satellite_season.ready(bbox), land_slope.ready(bbox)
    # a photo's cards ask on every open; hundreds of plots take a second to place, and the night brings new days
    with _said_lock:
        known = _said_on_fields.setdefault((bbox, season.days[-1] if season else None, slope is not None), {})
    new = {key: outline for key, outline in outlines.items() if key not in known}
    if new:
        lines, grown = satellite_season.of_fields(bbox, new), satellite_season.growth(season) if season else None
        for key, outline in new.items():
            line = lines.get(key) or []
            grew, steep = satellite_season.growth_of(line, grown), None
            try:
                steep = land_slope.of_outline(slope, outline) if slope else None
            except Exception:  # noqa: BLE001 - one outline that cannot be read loses its own slope, not every field's figures
                logger.warning("land maps: a field's slope could not be worked out", exc_info=True)
            known[key] = ((date.fromisoformat(line[-1][0]), line[-1][1]) if line else None,
                          {**({layers.GROWTH_KIND: signed(grew)} if grew is not None else {}),
                           **({layers.SLOPE_KIND: f"{steep:.0f}%"} if steep is not None else {})},
                          {**({layers.GROWTH_KIND: grew} if grew is not None else {}),
                           **({layers.SLOPE_KIND: steep} if steep is not None else {})})
    newest = {key: known[key][0] for key in outlines if known[key][0]}
    out = {}
    for key, said in satellite_view.of_fields(bbox, outlines, newest).items():
        values = {**({layers.PLANTS_KIND: float(said.figure)} if said.figure else {}),
                  **({layers.SOIL_KIND: float(said.soil_figure.rstrip("%"))} if said.soil_figure else {}), **known[key][2]}
        out[key] = said._replace(on_map={**({layers.PLANTS_KIND: said.labelled} if said.labelled else {}),
                                         **({layers.SOIL_KIND: said.soil_figure} if said.soil_figure else {}), **known[key][1]},
                                 drawn={kind: layers.share_along(kind, value) for kind, value in values.items()})
    return out


def make_ahead(bounds: Sequence[float], today: date) -> str:
    """The night's work for one photo beyond its satellite view (satellite_view.refresh): its year with the passes that came
    since, and its slope, which never changes. What it did, in a word; raises when the year could not be read."""
    bbox = tuple(float(v) for v in bounds)
    land_slope.view(bbox)
    before = satellite_season.ready(bbox)
    try:
        now = satellite_season.refresh(bbox, today)
    except satellite_view.NoPicture as why:
        if before is not None or str(why) != satellite_season.NOT_SEEN:
            raise  # a search or a download that failed, not ground no satellite has seen
        logger.info("land maps: no year for a photo yet: %s", why)
        return "no clear day"
    return "new" if before is None else "nothing new" if now.days == before.days else "added"


async def put(keys: Sequence[str], land: Land, *, photo_layer_id: str, photo_name: str, photo_key: Optional[str], photo_url: Optional[str],
              user_uuid: str, map_id: str, project_id: str, only_there: bool = False) -> list[layers.OnMap]:
    """These maps on the map, those of them the land has something for."""
    if photo_key and photo_url and land.ground is None:
        land = land.seen_on(await asyncio.to_thread(photo_shape.of_photo, photo_key, photo_url))
    plans = [BY_KEY[key].plan(land, photo_name) for key in keys if BY_KEY[key].told(land) is not None]
    if land.ground is None:  # drawn over the box around the photo: drawn again as soon as the photo's own shape can be read
        plans = [replace(plan, stamp=f"{plan.stamp}:box") for plan in plans]
    return await layers.put_on_map(plans, photo_layer_id=photo_layer_id, user_uuid=user_uuid, map_id=map_id, project_id=project_id,
                                   only_there=only_there)

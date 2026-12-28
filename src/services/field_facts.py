"""One field, one set of facts: what the question cards, Sage and the field panel all say about a field.

Roger, 2026-11-15: the cards, Sage, Outline a field and the uploaded documents must work as one body. Before this,
green cover lived only on the field panel, a plant count only in Sage's answer, a person's check of the count in a
third place, and the same field was "Field 7" on one screen and "Plot 7" on another. Each fact is still made where
it was (field_taps, plant_finder, count_check); this module is the one place that gathers them per field and the
one place that words a field's name, its size and a plant count. Every surface reads it; none words these itself.

Reads only: nothing is counted or measured here, so asking is cheap and never starts work.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Optional, Sequence

from shapely.geometry import shape
from shapely.validation import make_valid

from src.services import (
    count_check,
    drone_plots,
    field_flights,
    field_health,
    field_taps,
    plant_finder,
    satellite_view,
    sharp_plants,
)

logger = logging.getLogger(__name__)

SAME_FIELD = 0.999  # shared area over joined area: a plot and a kept field this alike are one field. A plot set
# stores each outline after a trip to the photo's coordinates and back, so the two are never equal to the last bit.


def same_field(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Whether two outlines (GeoJSON geometries) are the same field. An outline that cannot be compared is not."""
    try:
        one, other = make_valid(shape(a)), make_valid(shape(b))
        joined = one.union(other).area
        return joined > 0 and one.intersection(other).area / joined >= SAME_FIELD
    except Exception:  # a broken outline is no match; the field is then shown with its size alone
        logger.warning("field facts: two outlines could not be compared", exc_info=True)
        return False


def outlined(plots: Any) -> bool:
    """Whether these plots are the fields a person outlined, alone (else the plots Ingabe found, with theirs among them)."""
    return plots is not None and plots.source == drone_plots.OUTLINED_FIELDS_NAME


def name(number: int, of_outlined: bool, own: Optional[str] = None) -> str:
    """What a field is called everywhere: the name a person gave it with its number ("Maize A · plot 3", "Block A · field 7"
    for one they outlined: the number is what they ask Sage by), else "Field 7" for a field a person outlined and "Plot 7"
    for one Ingabe found."""
    if own:
        return f"{own} · {'field' if of_outlined else 'plot'} {number}"
    return f"{'Field' if of_outlined else 'Plot'} {number}"


def own_name(props: dict[str, Any]) -> Optional[str]:
    """The name a person gave a field or a plot ("field_name", laid over it when read: photo_plots, plot_corrections,
    record_links)."""
    return props.get("field_name")


def name_of(props: dict[str, Any], of_outlined: bool = False) -> str:
    """What a plot of a set is called (`name`). A field a person outlined is "Field 7" among the plots Ingabe found too,
    where it has joined them under a number of its own (plot_corrections). A registered parcel is "Parcel 1554"."""
    if parcel := props.get("parcel_name"):
        return f"{own} · parcel {parcel}" if (own := own_name(props)) else f"Parcel {parcel}"
    field = props.get("field")
    return name(field or props["number"], of_outlined or field is not None, own_name(props))


def land_ha(props: dict[str, Any]) -> float:
    """How large a plot is: a registered parcel that lies partly beyond the photo is said with all of its land."""
    return props.get("land_ha") or props["area_ha"]


def size_of(props: dict[str, Any]) -> str:
    """A plot's size as it is said; a registered parcel's in the land register's own figure, as it stands on the map."""
    return props["registered"].split(" (")[0] if props.get("registered") else area_said(land_ha(props))


def part_said(props: dict[str, Any]) -> Optional[str]:
    """What of a registered parcel its answers on this photo are not about; None where they are about all of it."""
    said = [f"about {round(props['on_photo'] * 20) * 5}% of it is on the photo"] if props.get("on_photo") else []
    if n := props.get("smaller_on_it"):
        said.append(f"without the land of {'a smaller parcel' if n == 1 else f'{n} smaller parcels'} on it")
    return ", ".join(said) or None


def share_counted(props: dict[str, Any], counted_share: Optional[float]) -> Optional[float]:
    """The share of a plot whose plants were counted: of a registered parcel at the photo's edge, of all of it."""
    on_photo = props.get("on_photo")
    return counted_share if on_photo is None else round(on_photo * (1.0 if counted_share is None else counted_share), 3)


def from_above(land: dict[str, Any]) -> dict[str, Any]:
    """The outline a satellite figure of this land is made of: a plot of a set, or a kept field's row, which has no properties. A
    registered parcel at a photo's edge is seen whole from there, so it has the figure that it has everywhere; all else is its own
    outline."""
    return (land.get("properties") or {}).get("all_of_it") or land["geometry"]


def kept_field(rows: Sequence[dict[str, Any]], feature: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The field a person outlined that this plot is (same number, same line), among `rows`; None for any other plot."""
    props = feature["properties"]
    number = props.get("field") or props["number"]
    row = next((r for r in rows if r["number"] == number), None)
    return row if row is not None and same_field(row["geometry"], feature["geometry"]) else None


def area_said(area_ha: float) -> str:
    """A field's size as it is said everywhere: whole hectares from 10 ha, a decimal from 1 ha, two from 0.05 ha,
    and square metres below that (frontendts/src/lib/hectares.ts words an outline being drawn the same way)."""
    if area_ha >= 10:
        return f"{area_ha:.0f} ha"
    if area_ha >= 1:
        return f"{area_ha:.1f} ha"
    if area_ha >= 0.05:
        return f"{area_ha:.2f} ha"
    return _square_metres(area_ha)


def _square_metres(area_ha: float) -> str:
    m2 = area_ha * 10_000
    if m2 < 10:
        return "under 10 m²"
    return f"{round(m2, -1) if m2 >= 100 else round(m2):,.0f} m²"


def sizes_said(areas_ha: Sequence[float]) -> list[str]:
    """Sizes read next to each other, in one unit so they can be compared: on Murambi "0.08 ha" stood above "450 m²"
    (2026-12-21). Square metres, where some of them are said so and none reaches a hectare."""
    said = [area_said(area_ha) for area_ha in areas_ha]
    small = [size.endswith("m²") for size in said]
    if not any(small) or all(small) or max(areas_ha) >= 1:
        return said
    return [_square_metres(area_ha) for area_ha in areas_ha]


def _in_one_unit(facts: list[FieldFacts]) -> list[FieldFacts]:
    return [replace(f, area_said=size) for f, size in zip(facts, sizes_said([f.area_ha for f in facts]))]


def about(count: int) -> int:
    """A plant count as it is said: two figures (702 -> 700, 163 -> 160, 95 -> 95, 4,987 -> 5,000). The test put the
    total within 18%, so the third figure means nothing."""
    if count < 100:
        return count
    step = 10 ** (len(str(count)) - 2)
    return int(round(count / step) * step)


def plants_said(count: int, counted_share: Optional[float] = None) -> str:
    """A plant count as it is said everywhere. When plants could be counted in a part of the field only, the count
    never goes without that part: "about 280 plants in the 40% of it that can be counted"."""
    part = (f" in the {counted_share:.0%} of it that can be counted"
            if counted_share is not None and counted_share < 0.995 else "")
    return f"about {about(count):,} plant{'' if about(count) == 1 else 's'}{part}"


# What is said in place of a count where most of the green is not known as crop plants (sharp_plants.no_number). What the
# other green is (grass, weeds, bushes, a crop the counter does not know) is not known, and not said.
NO_NUMBER_SAID = {sharp_plants.TOO_SMALL: "plants too small to count yet",
                  sharp_plants.OTHER_GREEN: "too much other green to count"}


def no_number(count: dict[str, Any], bare_share: Optional[float] = None) -> Optional[str]:
    """Why a count (a plot's answer, or its entry in the photo's record) is not given as a number, else None. The rule is
    the sharp counter's own, so another count always gives its number. `bare_share`: the plot's own, for a count made
    before the counter measured it."""
    if count.get("seen") is None:
        return None
    return sharp_plants.no_number(count["seen"], count["other_green"],
                                  bare_share if count.get("bare_share") is None else count["bare_share"])


def rate_said(plants_per_m2: float) -> str:
    """Plants a square metre as they are said: whole plants, and tenths under 3 (a count is not surer than that)."""
    return f"{plants_per_m2:.0f}" if plants_per_m2 >= 3 else f"{plants_per_m2:.1f}"


@dataclass(frozen=True)
class FieldFacts:
    number: int
    name: str
    area_ha: float
    area_said: str
    kept_id: Optional[str] = None  # the field's id on the field panel, when the reader outlined it
    green_cover: Optional[float] = None  # share of the field under green plants, where it was measured and checked
    cover_said: Optional[str] = None
    plants_about: Optional[int] = None  # the plant finder's count, when it gives one
    plants_said: Optional[str] = None  # that count, or why the plot has none (NO_NUMBER_SAID); None: not counted yet
    no_number: Optional[str] = None  # which of those reasons
    plants_per_m2: Optional[float] = None  # of the part counted, on a photo whose plots are counted by themselves
    counted_share: Optional[float] = None  # the share of the field where plants could be counted
    crops_said: Optional[str] = None  # what a person said grows in it (field_checks): "beans and Irish potato"
    checked_said: Optional[str] = None  # a person's own check of that count, in parts the app chose
    # rows of the farm's documents linked to this field by place (record_links), each as it is said everywhere
    records_said: tuple[str, ...] = ()
    # from a photo with a near-infrared band (field_health): the index and the field's place among the photo's fields
    health_said: Optional[str] = None
    ndvi: Optional[float] = None
    ndre: Optional[float] = None
    temperature_said: Optional[str] = None  # from a thermal band, beside the middle of the fields shown with it
    temperature_from: Optional[str] = None  # the thermal photo it was measured on, when not this photo itself
    health_from: Optional[str] = None  # the band files the index was measured on, when not this photo itself
    # the field's same outline on the project's other flights of this place, oldest first, this photo's line among
    # them (field_flights); () when this photo is the only one of the place
    flights: tuple[dict[str, Any], ...] = ()
    # from the satellite view kept for the photo (satellite_view.of_fields): the field's NDVI, its own where it holds enough
    # whole 10 m squares ("green plants on 19 Nov (satellite NDVI 0.52)") and else mixed with its neighbours, and the soil
    # moisture of the 100 m square it sits in
    satellite_said: Optional[str] = None
    satellite_value: Optional[str] = None  # the same in a card's two parts: "NDVI 0.52, green plants",
    satellite_note: Optional[str] = None  # and its day, or why the field has no such figure
    satellite_mixed: bool = False  # the figure holds some of the neighbours' land too
    soil_said: Optional[str] = None
    on_map: dict[str, str] = field(default_factory=dict)  # its own figure on each map of the land, by the map's kind
    drawn: dict[str, float] = field(default_factory=dict)  # and how far along that map's strip it lies, 0 to 1
    land_said: Optional[str] = None  # the registered parcels it lies on (registered_parcels.lands_said)
    part_said: Optional[str] = None  # of a registered parcel: what of it this photo's figures are not about
    measured_ha: Optional[float] = None  # and the size of the part they are about, where that is not all of it
    parcel: Optional[str] = None  # its whole number, where it is a registered parcel itself (photo_parcels)
    outline: Optional[str] = None  # what its outline is known by (field_health.key_of): its figure on an earlier day (land_days)

    @property
    def called(self) -> str:
        """What it is known by whatever its own name: "Plot 5", "Field 1", "Parcel 1554"."""
        known = self.name.split(" · ")[-1]
        return f"{known[0].upper()}{known[1:]}"

    def shown(self) -> dict[str, Any]:
        return asdict(self)


def for_card(facts: FieldFacts, crops: Sequence[str] = ()) -> dict[str, Any]:
    """What a plot's or a field's card shows, in the words every surface uses. `crops`: the ids of the crops a person
    named in it."""
    per_m2 = facts.plants_per_m2 if facts.plants_said and not facts.no_number else None
    return {"name": facts.name, "more": in_a_row(facts), "area_said": facts.area_said, "plants_said": facts.plants_said,
            "plants_note": f"About {per_m2:.{0 if per_m2 >= 3 else 1}f} in each square metre" if per_m2 else None,
            "no_number": facts.no_number,
            "crops_said": facts.crops_said, "crops": list(crops), "checked_said": facts.checked_said,
            "health_said": facts.health_said,
            "health_note": field_health.health_note(facts.health_from) if facts.health_said else None,
            "temperature_said": facts.temperature_said,
            "temperature_note": field_health.temperature_note(facts.temperature_from) if facts.temperature_said else None,
            "satellite_said": facts.satellite_value, "satellite_note": facts.satellite_note,
            "soil_said": facts.soil_said, "soil_note": satellite_view.SOIL_AROUND if facts.soil_said else None,
            "on_map": facts.on_map, "drawn": facts.drawn, "outline": facts.outline, "flights": list(facts.flights), "records_said": list(facts.records_said)}


def said(facts: FieldFacts) -> str:
    """One line for a field, the same on every surface: "Field 7 · 0.18 ha · beans and Irish potato · green cover 62% · about 700 plants · green plants on 19 Nov (satellite NDVI 0.52)"."""
    return " · ".join(part for part in (facts.name, facts.area_said, facts.part_said, known(facts)) if part)


def known(facts: FieldFacts) -> str:
    """That line after the field's name and size."""
    return _joined(facts, facts.satellite_said)


def in_a_row(facts: FieldFacts) -> str:
    """The same for a row of the list beside the map: "about 2,000 plants · NDVI 0.61, thick plants". The day of the figure and
    whether neighbours are mixed into it are on the field's card, one tap away: on every row of a farm they hid the figures."""
    return _joined(facts, facts.satellite_value)


def _joined(facts: FieldFacts, satellite: Optional[str]) -> str:
    parts = [facts.crops_said, facts.cover_said, facts.plants_said, facts.health_said, facts.temperature_said, satellite]
    return " · ".join(part for part in parts if part)


def _counted(entry: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """A count from the photo's record when plants could be counted in the plot at all."""
    return entry if entry and entry.get("squares_counted", 0) > 0 and isinstance(entry.get("plants"), int) else None


def _facts(number: int, label: str, area_ha: float, row: Optional[dict[str, Any]], cover: Optional[float],
           count: Optional[dict[str, Any]], check: Optional[dict[str, Any]],
           records: Optional[dict[int, list[str]]] = None,
           health: Optional[field_health.FieldHealth] = None,
           flights: Optional[list[dict[str, Any]]] = None, this_photo: Optional[dict[str, Any]] = None,
           satellite: Optional[satellite_view.FieldWords] = None,
           crops: Optional[dict[int, str]] = None, bare_share: Optional[float] = None, outline: Optional[str] = None) -> FieldFacts:
    cover_said = f"green cover {round(cover * 100)}%" if cover is not None else None
    why_none = no_number(count, bare_share) if count else None
    given = None if why_none else count
    counted = (NO_NUMBER_SAID[why_none] if why_none
               else plants_said(given["plants"], given.get("counted_share")) if given else None)
    per_ha = given.get("per_ha") if given and given.get("seen") is not None else None
    own = (field_flights.line(this_photo.get("name"), this_photo.get("metadata") or {}, this_photo.get("uploaded"),
                              [cover_said, counted,
                               *field_flights.facts_of(health, health.index_from if health else None,
                                                       health.temperature_from if health else None)],
                              this=True, nothing="nothing measured on this photo yet")
           if flights and this_photo else None)
    return FieldFacts(
        satellite_said=satellite.ndvi if satellite else None, soil_said=satellite.soil if satellite else None,
        satellite_value=satellite.value if satellite else None, satellite_note=satellite.note if satellite else None,
        satellite_mixed=bool(satellite and satellite.mixed), on_map=dict(satellite.on_map) if satellite else {},
        drawn=dict(satellite.drawn) if satellite else {}, outline=outline,
        flights=field_flights.with_this(own, flights or []),
        health_said=health.said if health else None, ndvi=health.ndvi if health else None,
        ndre=health.ndre if health else None, temperature_said=health.temperature_said if health else None,
        temperature_from=health.temperature_from if health else None,
        health_from=health.index_from if health else None,
        number=number, name=label, area_ha=area_ha, area_said=area_said(area_ha),
        kept_id=row["id"] if row is not None else None,
        green_cover=cover, cover_said=cover_said,
        plants_about=about(given["plants"]) if given else None, plants_said=counted, no_number=why_none,
        plants_per_m2=per_ha / 10_000 if per_ha is not None else None,
        counted_share=given.get("counted_share") if given else None,
        crops_said=(crops or {}).get(number),
        checked_said=check["said"] if check else None, records_said=tuple((records or {}).get(number, ())))


async def _check(s3: Any, bucket: str, photo_key: str, layer_id: str, row: Optional[dict[str, Any]],
                 count: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """A person's check of this field's count; one unreadable check loses that check, not the field."""
    if row is None or count is None:
        return None
    try:
        return await count_check.summary(s3, bucket, photo_key, layer_id, row)
    except Exception:
        logger.exception("field facts: the count check of field %s could not be read", row.get("number"))
        return None


async def _kept_and_counts(s3: Any, bucket: str, photo_key: str,
                           layer_id: str) -> tuple[list[dict[str, Any]], bool, dict[str, dict[str, Any]]]:
    """(the reader's kept fields, whether green cover may be said on this photo, the photo's record of counts):
    three small reads, whatever the number of plots."""
    rows = await field_taps.kept(s3, bucket, photo_key, layer_id) if field_taps.enabled() else []
    covered = bool(rows) and await field_taps.cover_checked(s3, bucket, photo_key)
    try:
        counts = await plant_finder.counted(s3, bucket, photo_key)
    except Exception:  # the fields are still said, without their counts
        logger.exception("field facts: the photo's record of counts could not be read")
        counts = {}
    return rows, covered, counts


def _count_of(counts: dict[str, dict[str, Any]], numbers: Sequence[int], geometry: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The photo's count of one plot: made on its own outline (a number it goes by, the same line), on whichever
    surface. A field a person outlined goes by its own number, and by another among the plots Ingabe found."""
    return next((_counted(entry) for entry in counts.values()
                 if entry.get("number") in numbers and isinstance(entry.get("geometry"), dict)
                 and same_field(entry["geometry"], geometry)), None)


def _numbers_of(props: dict[str, Any]) -> tuple[int, ...]:
    return (props["number"], props["field"]) if props.get("field") else (props["number"],)


async def of_plots(s3: Any, bucket: str, photo_key: str, layer_id: str, plots: Any,
                   records: Optional[dict[int, list[str]]] = None,
                   health: Optional[dict[str, field_health.FieldHealth]] = None,
                   flights: Optional[dict[str, list[dict[str, Any]]]] = None,
                   this_photo: Optional[dict[str, Any]] = None,
                   satellite: Optional[dict[str, satellite_view.FieldWords]] = None,
                   crops: Optional[dict[int, str]] = None) -> list[FieldFacts]:
    """The facts of every plot in a plot set, in the set's order. The reader's kept fields bring green cover and
    checks; a plot bears them only when it is that field (same number, same outline). `records`: what the farm's
    documents say per plot number, already linked by place (record_links.by_field). `satellite`: what the photo's
    kept satellite view says of each outline (satellite_view.of_fields), by field_health.key_of. `crops`: what a person
    said grows in each plot of this set (field_checks.said_by_plot)."""
    rows, covered, counts = await _kept_and_counts(s3, bucket, photo_key, layer_id)
    of_outlined = outlined(plots)
    out: list[FieldFacts] = []
    for feature in plots.geojson["features"]:
        props = feature["properties"]
        row = kept_field(rows, feature)
        count = _count_of(counts, _numbers_of(props), feature["geometry"])
        if count is not None and props.get("on_photo"):
            count = {**count, "counted_share": share_counted(props, count.get("counted_share"))}
        facts = _facts(props["number"], name_of(props, of_outlined), land_ha(props), row,
                       field_taps.cover_share(row) if row is not None and covered else None, count,
                       await _check(s3, bucket, photo_key, layer_id, row, count), records,
                       (health or {}).get(field_health.key_of(feature["geometry"])),
                       (flights or {}).get(field_health.key_of(feature["geometry"])), this_photo,
                       (satellite or {}).get(field_health.key_of(feature["geometry"])), crops,
                       props.get("bare_share"), field_health.key_of(feature["geometry"]))
        if upi := props.get("parcel"):
            size = f"{props['registered']} in the land register" if props.get("registered") else "no size in the land register"
            facts = replace(facts, parcel=upi, land_said=f"{upi}, {size}", area_said=size_of(props), part_said=(part := part_said(props)),
                            measured_ha=props["area_ha"] if part else None)
            if props.get("on_photo") and not props.get("all_of_it") and facts.satellite_said:
                facts = replace(facts, satellite_note=", ".join(n for n in (facts.satellite_note, "the part on the photo") if n))
        out.append(facts)
    return out if getattr(plots, "by_parcel", False) else _in_one_unit(out)


async def of_kept(s3: Any, bucket: str, photo_key: str, layer_id: str,
                  records: Optional[dict[int, list[str]]] = None,
                  health: Optional[dict[str, field_health.FieldHealth]] = None,
                  flights: Optional[dict[str, list[dict[str, Any]]]] = None,
                  this_photo: Optional[dict[str, Any]] = None,
                  satellite: Optional[dict[str, satellite_view.FieldWords]] = None,
                  crops: Optional[dict[int, str]] = None) -> dict[str, FieldFacts]:
    """The facts of the reader's kept fields, by field id, for the field panel: read from the fields themselves and
    the photo's record of counts, so nothing is measured and no plot set is built. A count is the field's when it
    was made on the field's own outline (same number, same outline)."""
    rows, covered, counts = await _kept_and_counts(s3, bucket, photo_key, layer_id)
    out: dict[str, FieldFacts] = {}
    for row in rows:
        count = _count_of(counts, (row["number"], drone_plots.FIELDS_FROM + row["number"]), row["geometry"])
        out[row["id"]] = _facts(row["number"], name(row["number"], True, row.get("name")), row.get("area_ha") or 0.0, row,
                                field_taps.cover_share(row) if covered else None, count,
                                await _check(s3, bucket, photo_key, layer_id, row, count), records,
                                (health or {}).get(field_health.key_of(row["geometry"])),
                                (flights or {}).get(field_health.key_of(row["geometry"])), this_photo,
                                (satellite or {}).get(field_health.key_of(row["geometry"])), crops,
                                outline=field_health.key_of(row["geometry"]))
    return dict(zip(out, _in_one_unit(list(out.values()))))

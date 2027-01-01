"""What changed between two flights over the same land: each place of the ground against itself, and the days as they were flown.

Until 2027-01-01 each map was squeezed whole into one square and the two squares were compared by their rows and columns. Over
9 hectares that had not changed at all, a second map whose frame began 20 m further east told 2.6 ha as fallen. And the earlier
flight was the one added first: a map of January added in April came after one of March.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Mapping, Optional

from src.services import field_flights
from src.services.rain_verdict import Between

SQUARE_M = 2.0  # two maps of one land lie a metre or two apart: smaller squares would compare a plant with its neighbour
MOST_SQUARES = 1000  # along the longer side
FELL = -0.10  # a square fell when its index is lower by more than this
LITTLE_RAIN_MM = 20.0
FIELD_SEEN = 0.5  # a field of which both maps show less says nothing of the field
FEWEST_SQUARES = 25  # a hundred square metres: a strip where two maps touch is no ground to compare
LIMITS = ("Flights differ in light, hour and camera as well as in the crop, and no cut-off for a real change has been tested: "
          "say what was measured, and that the field itself has to be looked at before anything is decided.")


class NotComparable(ValueError):
    """Why these two maps cannot be compared, in words for the person who asked."""


@dataclass(frozen=True)
class Change:
    """Index after less index before, over the ground both maps show."""

    mean: float
    p10: float
    p50: float
    p90: float
    compared_ha: float
    fell_ha: float
    fell_share: float  # of the ground compared, 0 to 1
    after_mean: float
    field_share: Optional[float] = None  # of the field, 0 to 1, that both maps show; None without an outline


def in_order(a: Mapping[str, Any], b: Mapping[str, Any], metadata: Any) -> tuple[tuple[Mapping[str, Any], date], tuple[Mapping[str, Any], date]]:
    """((the earlier layer, its flight day), (the later one, its)). The day a map was added says nothing of when it was flown."""
    days = [(row, field_flights.flown_on(metadata(row))) for row in (a, b)]
    unknown = [str(row["name"]) for row, day in days if day is None]
    if unknown:
        raise NotComparable(f"The day {' and '.join(unknown)} {'was' if len(unknown) == 1 else 'were'} flown is not known, so nobody can "
                            "say what changed after what. Ask the person to say it in Layers, under the map's name; then compare.")
    known = [(row, day) for row, day in days if day is not None]
    if known[0][1] == known[1][1]:
        raise NotComparable("Both maps were flown on the same day: there is no before and after.")
    first, second = sorted(known, key=lambda one: one[1])
    return first, second


def measure(before: str, after: str, band: int, inside: Optional[dict[str, Any]] = None) -> Change:
    """Both maps read on one frame of the ground, over what both show and inside the outline when one is given."""
    import numpy as np
    import rasterio
    from rasterio.crs import CRS
    from rasterio.enums import Resampling
    from rasterio.features import geometry_mask
    from rasterio.transform import from_origin
    from rasterio.vrt import WarpedVRT
    from rasterio.warp import transform_bounds, transform_geom
    from shapely.geometry import shape as shape_of

    with rasterio.open(before) as one, rasterio.open(after) as two:
        lon_west, lat_south, lon_east, lat_north = transform_bounds(one.crs, "EPSG:4326", *one.bounds)
        zone = int(((lon_west + lon_east) / 2 + 180) // 6) + 1
        ground = CRS.from_epsg((32600 if lat_south + lat_north >= 0 else 32700) + zone)  # the metre grid (UTM) of this place
        outlines = [transform_bounds(source.crs, ground, *source.bounds) for source in (one, two)]
        field = transform_geom("EPSG:4326", ground, inside) if inside else None
        if field:
            xs, ys = zip(*[point[:2] for ring in _rings(field) for point in ring])
            outlines.append((min(xs), min(ys), max(xs), max(ys)))
        west, south = (max(edge[i] for edge in outlines) for i in (0, 1))
        east, north = (min(edge[i] for edge in outlines) for i in (2, 3))
        if west >= east or south >= north:
            raise NotComparable("The two maps do not show the same ground." if not field else "Not both maps show this field.")
        square = max(SQUARE_M, max(east - west, north - south) / MOST_SQUARES)
        shape = (max(1, round((north - south) / square)), max(1, round((east - west) / square)))
        frame = {"crs": ground, "transform": from_origin(west, north, square, square), "height": shape[0], "width": shape[1],
                 "resampling": Resampling.average}
        layers = []
        for source in (one, two):
            with WarpedVRT(source, **frame) as seen:
                values = seen.read(band, masked=True).astype("float32").filled(np.nan)
            known = values[np.isfinite(values)]
            if known.size and known.min() >= 0 and 5 < known.max() <= 255:  # an index kept in whole numbers from 0 to 255
                values, known = values / 127.5 - 1.0, known / 127.5 - 1.0
            if known.size and not (-1.5 <= known.min() and known.max() <= 1.5):
                raise NotComparable(f"Band {band} holds values from {known.min():.0f} to {known.max():.0f}: that is no index like NDVI.")
            layers.append(values)
    both = np.isfinite(layers[0]) & np.isfinite(layers[1])
    if field:
        both &= ~geometry_mask([field], out_shape=shape, transform=frame["transform"])
    if not both.any():
        raise NotComparable("There is no ground that both maps show.")
    hectares = square * square / 10_000
    field_share = min(1.0, int(both.sum()) * hectares / (shape_of(field).area / 10_000)) if field else None
    if field_share is not None and field_share < FIELD_SEEN:
        raise NotComparable(f"Both maps show only {field_share:.0%} of this field: too little to say anything of the field.")
    if both.sum() < FEWEST_SQUARES:
        raise NotComparable(f"Both maps show only {both.sum() * square * square:.0f} square metres of the same ground: too little to compare.")
    change = (layers[1] - layers[0])[both]
    p10, p50, p90 = (round(float(np.percentile(change, q)), 4) for q in (10, 50, 90))
    return Change(round(float(change.mean()), 4), p10, p50, p90, round(change.size * hectares, 2),
                  round(int((change < FELL).sum()) * hectares, 2), round(float((change < FELL).mean()), 4),
                  round(float(layers[1][both].mean()), 4), None if field_share is None else round(field_share, 3))


def _rings(geometry: dict[str, Any]) -> list[Any]:
    if geometry["type"] == "Polygon":
        return list(geometry["coordinates"])
    return [ring for polygon in geometry["coordinates"] for ring in polygon]


def told(change: float, usual: Optional[float], rain: Optional[Between]) -> tuple[str, str]:
    """(a name for it, a sentence) of a change of the index; `usual`: what the crop's own growth brings in these weeks."""
    moved = f"The index {'rose' if change > 0 else 'fell'} by {abs(change):.2f}" if abs(change) >= 0.005 else "The index stayed the same"
    beside = None if usual is None else change - usual
    if abs(change) < 0.05 and (beside is None or abs(beside) < 0.10):
        return "no_significant_change", f"{moved}: no change that counts."
    if usual is None or beside is None:
        if change < -0.30:
            return "harvest_or_tillage", f"{moved}, sharply: a harvest or ploughing does that, so does a lost crop. Only a look at the field tells."
        name = "vigorous_growth" if change > 0.10 else "mild_rise" if change > 0 else "mild_decline"
        return name, f"{moved}. What the crop's own growth would bring is not known here."
    against = f"{moved}; the crop's own growth would bring {usual:+.2f} in these weeks"
    if beside < -0.15:
        dry = None if rain is None else rain.against(LITTLE_RAIN_MM, "below")
        if dry is not None and dry < LITTLE_RAIN_MM:
            return "drought_signature", f"{against}. Only {dry:.0f} mm of rain fell between the flights, so a lack of water is likely."
        if dry is not None:
            return "stress_signature", f"{against}. At least {dry:.0f} mm of rain fell between the flights: look for disease, pests or another cause."
        return "stress_signature", f"{against}. The rain between the flights is not known for certain, so the cause is open."
    if beside < -0.05:
        return "below_expected", f"{against}: a little less than usual. Worth watching."
    if beside <= 0.05:
        return "expected_growth", f"{against}: as expected."
    return "above_expected", f"{against}: better than usual."

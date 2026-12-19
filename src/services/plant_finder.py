"""Crop plants in one plot of a drone photo, with the other green around them flagged: the one home of plant counts.

A very sharp photo (about 0.3 cm a pixel) goes to `sharp_plants`, which is fast and free, so its plots are counted by
themselves in the background (ensure_counted). What follows is the counter for photos of about 3 cm a pixel.

Colour finds green things but cannot say which are crop plants: weeds, grass and bushes are green too (Test 80:
the colour counter gave 1,503 where two markers counted 545 crop plants). Shape can. So three steps, each as it
was tested, on the photo's fixed grid of 12.5 m squares (SQUARE_PX pixels):

1. The picture check (DINOv2-small features, a small rule on top; cut PICTURE_CUT, Test 54) refuses a square where
   single plants cannot be told apart: closed canopy, pasture, bush, buildings. Refused squares are not counted and
   the answer says how much of the plot they are.
2. The plant finder ("the student": a small detector taught on 76 squares whose markers were told to mark
   crop plants and no weeds; Test 51, cut STUDENT_CUT, overlap STUDENT_OVERLAP) boxes each plant in
   the squares that are left. A box belongs to the plot when its centre lies inside the plot.
3. Other green: the peaks of green that colour finds (plant_counts.crowns) and that lie in a counted square outside
   every plant box. They are drawn apart from the plants. What each one is (weed, grass tuft, bush, litter) is
   not known and is not said.

Measured on Cyampirita (3.25 cm pixels), on 16 squares two blind markers fully counted, 545 plants: the total
came within 18% (Test 52); 81% of plant boxes sat on a marked crop plant and 90% of marked plants had a box;
95% of flagged other-green peaks were on no marked plant and they were 71% of all such peaks (Test 80). So a
count here is an estimate: about one dot in five is not a crop plant. Not measured: any other photo, crop mix
or pixel size, which is why a photo with other pixels is refused.

The models run on ONNX Runtime. Fetched from object storage once and checked by sha256; `scripts/
upload_plant_finder.py` puts them there. The plain ONNX path gives the tested student's counts on 56 of the 57
reference squares and 156 for 155 on the other; the picture scores agree to 0.0001.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections import OrderedDict
import logging
import math
import sys
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from functools import partial
from typing import Any, AsyncIterator, Iterator, Optional, Sequence

import cv2
import numpy as np
import rasterio
from affine import Affine
from PIL import Image
from pyproj import Transformer
from rasterio.enums import ColorInterp
from rasterio.features import geometry_mask
from rasterio.warp import transform_bounds
from rasterio.windows import Window
from shapely.geometry import Point, box, shape
from shapely.ops import transform as reproject
from shapely.prepared import prep

from src.services import background_jobs, photo_bands, plant_counts, sharp_plants, stored_files
from src.services.gdal_http import GDAL_HTTP_TIMEOUTS

SQUARE_PX = 384  # one square of the photo's grid: 12.5 m at the pixels the finder was taught on
PIXEL_M = (0.029, 0.036)  # the finder was taught and tested at 3.25 cm; other pixels are not measured
STUDENT_CUT = 0.15  # a box counts as a plant above this confidence (frozen in Test 51)
STUDENT_OVERLAP = 0.3  # of two boxes overlapping more than this, the surer one stays (frozen in Test 51)
PICTURE_CUT = 0.74  # a square scoring under this is refused (Test 54)
MIN_READABLE = 0.9  # a square with less of the photo than this is not read
MIN_PLOT_SHARE = 0.10  # a square the plot covers less of than this is left out: a sliver cannot be judged
MAX_PLOT_HA = 0.5  # about a second a square on the server: larger plots take too long to answer live
METHOD = "plant finder s1 + picture check 0.74 + other green v1"
METHODS = (METHOD, sharp_plants.METHOD)  # a count kept by any other is made again
_STORE_PREFIX = "plant_finder/v1"

STUDENT_KEY = "models/plant-student-s1-c6a0477530451b92.onnx"
STUDENT_SHA256 = "c6a0477530451b920d9fc1a5e3763721d03e7c17f1801435246eaea6b26a2791"
PICTURE_KEY = "models/picture-check-dinov2-small-18b57932b5e620a5.onnx"
PICTURE_SHA256 = "18b57932b5e620a504a915a49fda33c202da8131f88454304975372bd3419c73"
RULE_KEY = "models/picture-check-rule-0c1e114e53f37c2f.npz"
RULE_SHA256 = "0c1e114e53f37c2fbee8d19605d9bd0db12a93a6998c37f17209a0c54ed6b167"
_CACHE = "/tmp/ingabe_cache/models"
logger = logging.getLogger(__name__)
_MEAN = np.array([0.485, 0.456, 0.406], np.float32)
_STD = np.array([0.229, 0.224, 0.225], np.float32)


def counts_pixels(metres_per_px: float) -> bool:
    """Whether plants are counted on photos with these pixels at all: both counters were tested at one size each."""
    return PIXEL_M[0] <= metres_per_px <= PIXEL_M[1] or is_sharp(metres_per_px)


is_sharp = sharp_plants.is_sharp  # pixels so small that every plot is counted by itself


def cannot_count_pixels(metres_per_px: float) -> str:
    """Why a photo with these pixels gets no count: what Ingabe's counters were taught, never a fault of the photo."""
    return (f"it is {metres_per_px * 100:.1f} cm a pixel, and Ingabe's plant counters were tested on photos of "
            "about 0.3 cm and about 3 cm a pixel only. The photo is not at fault.")


class CannotCount(ValueError):
    """The photo or plot cannot give a plant count; the message says why, in plain words."""


@dataclass(frozen=True)
class PlantsFound:
    plot: int
    plants: int  # plant boxes whose centre lies in the plot, in the counted squares
    other_green: int  # green peaks in the counted squares outside every plant box
    plot_area_m2: float
    counted_area_m2: float  # the part of the plot in squares the picture check let through
    counted_share: float
    per_ha: Optional[int]  # plants per hectare of the counted part; None when nothing was counted
    squares: int  # squares of the grid the plot covers at least MIN_PLOT_SHARE of
    squares_counted: int
    squares_refused: int  # the picture check: single plants cannot be told apart there
    squares_unreadable: int  # mostly outside the photo
    cm_per_px: float
    method: str
    done_at: str
    points: dict[str, Any]  # GeoJSON points, WGS84; properties.kind "plant" (kind_code 0) or "other_green" (1)
    # On a sharp photo `plants` is worked out from the plants seen (sharp_plants.SEEN_TO_STANDING): fewer points than plants.
    seen: Optional[int] = None


class Models:
    """The plant finder, the picture check and its rule, loaded once."""

    def __init__(self, student_path: str, picture_path: str, rule_path: str, threads: int = 4) -> None:
        import onnxruntime  # lazy: loaded only when a count is asked for

        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = threads
        self.student = onnxruntime.InferenceSession(student_path, options, providers=["CPUExecutionProvider"])
        self.picture = onnxruntime.InferenceSession(picture_path, options, providers=["CPUExecutionProvider"])
        with np.load(rule_path) as rule:
            self.rule = {name: rule[name] for name in rule.files}


_models: Optional[Models] = None
_models_lock = threading.Lock()


def load_models(s3: Any, bucket: str) -> Models:
    """The models, fetched from object storage once and refused when a file does not match its sha256. `s3` is a
    synchronous boto3 client: call this from a thread in async code."""
    global _models
    with _models_lock:
        if _models is None:
            paths = [stored_files.ensure_local_copy(s3, bucket, key, sha, f"{_CACHE}/{key.rsplit('/', 1)[1]}", what)
                     for key, sha, what in ((STUDENT_KEY, STUDENT_SHA256, "plant finder"),
                                            (PICTURE_KEY, PICTURE_SHA256, "picture check"),
                                            (RULE_KEY, RULE_SHA256, "picture check rule"))]
            _models = Models(*paths)
        return _models


def kept(confidence: Sequence[float], boxes: Sequence[Sequence[float]], cut: float = STUDENT_CUT,
         overlap: float = STUDENT_OVERLAP) -> list[int]:
    """Which boxes are plants: above the cut, and of two that overlap by more than `overlap` (shared area over
    total area) only the surer one. The order and rule of Test 51."""
    out: list[int] = []
    for i in sorted((i for i, c in enumerate(confidence) if c > cut), key=lambda i: -confidence[i]):
        a = boxes[i]
        clear = True
        for j in out:
            b = boxes[j]
            w = min(a[2], b[2]) - max(a[0], b[0])
            h = min(a[3], b[3]) - max(a[1], b[1])
            if w > 0 and h > 0 and w * h / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - w * h) > overlap:
                clear = False
                break
        if clear:
            out.append(i)
    return out


def plant_boxes(models: Models, rgb: np.ndarray) -> list[tuple[float, float, float, float]]:
    """The plants in one square (SQUARE_PX x SQUARE_PX x 3, 0..255) as (x1, y1, x2, y2) in the square's pixels."""
    size = models.student.get_inputs()[0].shape[2]
    scaled = cv2.resize(rgb, (size, size), interpolation=cv2.INTER_LINEAR).astype(np.float32).transpose(2, 0, 1)[None] / 255.0
    found = models.student.run(None, {"images": np.ascontiguousarray(scaled)})[0][0]
    back = rgb.shape[0] / size
    boxes = [[float(v) * back for v in row[:4]] for row in found]
    return [(boxes[i][0], boxes[i][1], boxes[i][2], boxes[i][3]) for i in kept([float(c) for c in found[:, 4]], boxes)]


def picture_score(models: Models, rgb: np.ndarray) -> float:
    """How much one square looks like ground where single plants can be counted (0..1)."""
    small = np.asarray(Image.fromarray(rgb).resize((392, 392), Image.BICUBIC), np.float32)
    vector = models.picture.run(None, {"x": ((small / 255 - _MEAN) / _STD).transpose(2, 0, 1)[None]})[0]
    rule = models.rule
    z = ((vector - rule["mean"]) / rule["scale"] - rule["pca_mean"]) @ rule["pca"].T @ rule["coef"] + rule["intercept"][0]
    return float(1 / (1 + np.exp(-z)))


def _ground_metres_per_px(ds: Any, lat: float) -> float:
    """A pixel's ground size: Web Mercator metres shrink by cos(latitude) on the ground."""
    size = abs(ds.transform.a)
    return size * math.cos(math.radians(lat)) if ds.crs and ds.crs.to_epsg() == 3857 else size


HOW_SURE = {
    METHOD: ("An estimate. Plants are found by their shape. Measured on one photo (Cyampirita), on ground two "
             "careful markers could fully count: the total came within 18%; about 4 plant dots in 5 sat on a "
             "crop plant; 9 plants in 10 were found. Of the spots flagged as other green, 19 in 20 were not "
             "crop plants, and about 7 in 10 of such spots were flagged. Only the counted share of the plot is "
             "in the number: the rest is ground where single plants cannot be told apart, or thin edges. Other "
             "green is not named: weed, grass and bush cannot be told apart by this. Not measured on other "
             "photos or crops. A count of a few rows on the ground is the way to an exact figure."),
    sharp_plants.METHOD: (f"An estimate, counted from the photo. Measured on one farm (nine plots): each plot's total came "
                          f"within {sharp_plants.MEASURED_WITHIN:.0%} of careful marking by eye. Where leaves touch, two "
                          "plants can be seen as one, and the number allows for it, so there are fewer rings than plants. "
                          "Which crop the plants are is not known from the count. A count of a few rows on the ground is "
                          "the way to an exact figure."),
}


def _in_photo(ds: Any, outline_wgs84: Any) -> Any:
    """An outline (WGS84) in the photo's pixels."""
    to_photo = Transformer.from_crs("EPSG:4326", ds.crs, always_xy=True).transform
    to_pixel = ~ds.transform
    return reproject(lambda x, y, z=None: to_pixel * (x, y), reproject(to_photo, outline_wgs84)).buffer(0)


def _as_points(ds: Any, number: int, plants: Sequence[tuple[float, float]],
               other_green: Sequence[tuple[float, float]]) -> dict[str, Any]:
    """Places in the photo's pixels as the points every surface draws (WGS84)."""
    to_wgs84 = Transformer.from_crs(ds.crs, "EPSG:4326", always_xy=True).transform

    def lonlat(x: float, y: float) -> list[float]:
        lon, lat = to_wgs84(*(ds.transform * (x, y)))
        return [round(float(lon), 8), round(float(lat), 8)]

    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": lonlat(x, y)},
         "properties": {"plot": number, "kind": kind, "kind_code": code}}
        for code, (kind, places) in enumerate((("plant", plants), ("other_green", other_green))) for x, y in places]}


@dataclass(frozen=True)
class Layout:
    """One plot laid on the photo's grid of squares."""

    outline: Any  # the plot in the photo's pixels (x right, y down)
    squares: list[tuple[int, int]]  # (column, row) of each square the plot covers at least MIN_PLOT_SHARE of
    covered: dict[tuple[int, int], float]  # the share of each square that lies in the plot
    metres_per_px: float


def layout(ds: Any, feature: dict[str, Any]) -> Layout:
    """Where a plot feature (WGS84, with `area_ha`) lies on the grid of an open photo. CannotCount when the photo
    or plot is outside what was measured."""
    props = feature["properties"]
    if props.get("area_ha", 0) > MAX_PLOT_HA:
        raise CannotCount(f"This plot is {props['area_ha']:.1f} ha; plants are counted live in plots up to "
                          f"{MAX_PLOT_HA} ha. Pick a smaller plot.")
    outline_wgs84 = shape(feature["geometry"])
    metres_per_px = _ground_metres_per_px(ds, outline_wgs84.centroid.y)
    if sharp_plants.is_sharp(metres_per_px):
        raise CannotCount("Checking the count, and counting one crop only, work on photos of about 3 cm a pixel so far. "
                          "This photo is sharper; its plots are counted by themselves.")
    if not PIXEL_M[0] <= metres_per_px <= PIXEL_M[1]:
        raise CannotCount(f"Plants cannot be counted on this photo yet: {cannot_count_pixels(metres_per_px)}")
    outline = _in_photo(ds, outline_wgs84)
    west, north, east, south = outline.bounds  # pixel units: x right, y down
    grid = [(j, i) for i in range(int(north // SQUARE_PX), int(south // SQUARE_PX) + 1)
            for j in range(int(west // SQUARE_PX), int(east // SQUARE_PX) + 1)]
    covered = {(j, i): outline.intersection(box(j * SQUARE_PX, i * SQUARE_PX, (j + 1) * SQUARE_PX,
                                                (i + 1) * SQUARE_PX)).area / SQUARE_PX ** 2 for j, i in grid}
    return Layout(outline=outline, squares=[key for key in grid if covered[key] >= MIN_PLOT_SHARE], covered=covered,
                  metres_per_px=metres_per_px)


def read_square(ds: Any, j: int, i: int) -> Optional[np.ndarray]:
    """One square of the grid as RGB (SQUARE_PX x SQUARE_PX x 3), or None when it is mostly outside the photo."""
    window = Window(j * SQUARE_PX, i * SQUARE_PX, SQUARE_PX, SQUARE_PX)
    if ds.count < 3 or (ds.read_masks(1, window=window, boundless=True) > 0).mean() < MIN_READABLE:
        return None
    return np.ascontiguousarray(ds.read(photo_bands.of(ds).rgb, window=window, boundless=True, fill_value=0).transpose(1, 2, 0))


def find_plants(cog_url: str, feature: dict[str, Any], models: Models) -> PlantsFound:
    """The plants and the other green in one plot feature (WGS84, with `number` and `area_ha`); blocking, run it
    in a thread. CannotCount when the photo or plot is outside what was measured."""
    props = feature["properties"]
    with rasterio.open(cog_url) as ds:
        placed = layout(ds, feature)
        outline, squares, covered, metres_per_px = placed.outline, placed.squares, placed.covered, placed.metres_per_px
        inside = prep(outline)
        plants: list[tuple[float, float]] = []
        boxes: list[tuple[float, float, float, float]] = []
        other: list[tuple[float, float]] = []
        counted = refused = unreadable = 0
        counted_area_px = 0.0
        for j, i in squares:
            rgb = read_square(ds, j, i)
            if rgb is None:
                unreadable += 1
                continue
            if picture_score(models, rgb) < PICTURE_CUT:
                refused += 1
                continue
            counted += 1
            counted_area_px += covered[(j, i)] * SQUARE_PX ** 2
            here = [(x1 + j * SQUARE_PX, y1 + i * SQUARE_PX, x2 + j * SQUARE_PX, y2 + i * SQUARE_PX)
                    for x1, y1, x2, y2 in plant_boxes(models, rgb)]
            boxes += here
            plants += [((x1 + x2) / 2, (y1 + y2) / 2) for x1, y1, x2, y2 in here
                       if inside.contains(Point((x1 + x2) / 2, (y1 + y2) / 2))]
            # green peaks of this square that lie in the plot and outside every plant box of this square
            in_plot = ~geometry_mask([outline], out_shape=(SQUARE_PX, SQUARE_PX),
                                     transform=Affine.translation(j * SQUARE_PX, i * SQUARE_PX))
            peaks, _ = plant_counts.crowns(rgb, in_plot, metres_per_px)
            other += [(j * SQUARE_PX + float(col), i * SQUARE_PX + float(row)) for row, col in peaks
                      if not any(x1 <= j * SQUARE_PX + col <= x2 and y1 <= i * SQUARE_PX + row <= y2
                                 for x1, y1, x2, y2 in here)]
        points = _as_points(ds, props["number"], plants, other)

    plot_area = outline.area * metres_per_px ** 2
    counted_area = counted_area_px * metres_per_px ** 2
    return PlantsFound(
        plot=props["number"], plants=len(plants), other_green=len(other), plot_area_m2=round(plot_area, 1),
        counted_area_m2=round(counted_area, 1), counted_share=round(counted_area / plot_area, 3) if plot_area else 0.0,
        per_ha=int(round(len(plants) / counted_area * 10_000, -1)) if counted_area else None,
        squares=len(squares), squares_counted=counted, squares_refused=refused, squares_unreadable=unreadable,
        cm_per_px=round(metres_per_px * 100, 1), method=METHOD,
        done_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        points=points)


def find_sharp_plants(ds: Any, feature: dict[str, Any], finder: Any) -> PlantsFound:
    """The same for an open photo of about 0.3 cm a pixel (sharp_plants). Blocking."""
    props = feature["properties"]
    if props.get("area_ha", 0) > MAX_PLOT_HA:
        raise CannotCount(f"This plot is {props['area_ha']:.1f} ha; plants are counted in plots up to "
                          f"{MAX_PLOT_HA} ha. Pick a smaller plot.")
    outline_wgs84 = shape(feature["geometry"])
    metres_per_px = _ground_metres_per_px(ds, outline_wgs84.centroid.y)
    outline = _in_photo(ds, outline_wgs84)
    found = sharp_plants.find(ds, outline, metres_per_px, finder)
    plants = sharp_plants.standing(len(found.plants))
    plot_area = outline.area * metres_per_px ** 2
    counted_area = plot_area * found.read_share
    return PlantsFound(
        plot=props["number"], plants=plants, other_green=len(found.other_green), plot_area_m2=round(plot_area, 1),
        counted_area_m2=round(counted_area, 1), counted_share=round(found.read_share, 3),
        per_ha=int(round(plants / counted_area * 10_000, -1)) if counted_area else None,
        squares=found.pieces, squares_counted=found.pieces - found.pieces_unreadable, squares_refused=0,
        squares_unreadable=found.pieces_unreadable, cm_per_px=round(metres_per_px * 100, 1), method=sharp_plants.METHOD,
        done_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        points=_as_points(ds, props["number"], found.plants, found.other_green),
        seen=len(found.plants))



_PLACE_DECIMALS = 7  # about 1 cm: the same outline read by two surfaces differs only in its last digits


def _to_place(value: Any) -> Any:
    """Coordinates rounded to the place they name, so one outline has one key whichever surface wrote it."""
    if isinstance(value, float):
        return round(value, _PLACE_DECIMALS)
    if isinstance(value, (list, tuple)):
        return [_to_place(v) for v in value]
    return value


def _key_of(photo_key: str, geometry: Any) -> str:
    raw = json.dumps([photo_key, geometry, METHOD], sort_keys=True)
    return f"{_STORE_PREFIX}/{hashlib.sha256(raw.encode()).hexdigest()[:32]}.json"


def _store_key(photo_key: str, feature: dict[str, Any]) -> str:
    """One answer per photo, plot outline (to about 1 cm) and method."""
    geometry = feature["geometry"]
    return _key_of(photo_key, {**geometry, "coordinates": _to_place(geometry["coordinates"])})


async def load_found(s3: Any, bucket: str, photo_key: str, feature: dict[str, Any]) -> Optional[PlantsFound]:
    here = _store_key(photo_key, feature)
    record = await stored_files.load_json(s3, bucket, here)
    if record is None:  # kept before 18 Dec 2026 under its outline's every digit: found in the record by place
        name = next((name for name, entry in (await counted(s3, bucket, photo_key)).items()
                     if isinstance(entry.get("geometry"), dict) and answer_key(photo_key, entry) == here), None)
        record = await stored_files.load_json(s3, bucket, name) if name else None
    return PlantsFound(**record) if record is not None and record.get("method") in METHODS else None


async def save_found(s3: Any, bucket: str, photo_key: str, feature: dict[str, Any], found: PlantsFound) -> None:
    await s3.put_object(Bucket=bucket, Key=_store_key(photo_key, feature), Body=json.dumps(asdict(found)).encode(),
                        ContentType="application/json")
    await note_counted(s3, bucket, photo_key, feature, found)


# The counts made on one photo, in one small record: every surface that says a field's count (the question cards,
# Sage's findings, the field panel) reads this once instead of asking for each plot's own answer.

def _index_key(photo_key: str) -> str:
    return f"{_STORE_PREFIX}/index/{hashlib.sha256(json.dumps([photo_key, METHOD]).encode()).hexdigest()[:32]}.json"


_index_locks: dict[str, asyncio.Lock] = {}


async def counted(s3: Any, bucket: str, photo_key: str) -> dict[str, dict[str, Any]]:
    """The plots counted on this photo by today's method: answer key -> {number, plants, counted_share,
    squares_counted, geometry}. Empty when none, or when the record is not one."""
    record = await stored_files.load_json(s3, bucket, _index_key(photo_key))
    # an entry without a method was made by the first one, before there were two
    return ({key: entry for key, entry in record.items() if entry.get("method", METHOD) in METHODS}
            if isinstance(record, dict) else {})


def answer_key(photo_key: str, feature: dict[str, Any]) -> str:
    """The name under which this plot's count is kept (one per photo, outline and method)."""
    return _store_key(photo_key, feature)


async def note_counted(s3: Any, bucket: str, photo_key: str, feature: dict[str, Any], found: PlantsFound) -> None:
    """Write this plot's count into the photo's record of counts (also for a count kept before the record existed)."""
    key, name = _index_key(photo_key), _store_key(photo_key, feature)
    entry = {"number": feature["properties"].get("number"), "plants": found.plants,
             "counted_share": found.counted_share, "squares_counted": found.squares_counted,
             "geometry": feature["geometry"], "method": found.method}
    async with _index_locks.setdefault(key, asyncio.Lock()):
        record = await counted(s3, bucket, photo_key)
        if record.get(name) == entry:
            return
        record[name] = entry
        await s3.put_object(Bucket=bucket, Key=key, Body=json.dumps(record).encode(), ContentType="application/json")


_RINGS_CACHE_POINTS = 400_000  # plants kept in memory between asks (about 40 MB); the oldest go first
_rings_cache: "OrderedDict[str, list[Any]]" = OrderedDict()
_READS_AT_ONCE = 8


async def _plants_of(s3: Any, bucket: str, name: str, entry: dict[str, Any], gate: asyncio.Semaphore) -> Optional[list[Any]]:
    """The plants (no other green) of one kept count, read once and kept in memory while the count is the same."""
    seen = json.dumps([name, entry.get("plants"), entry.get("counted_share"), entry.get("method")])
    if seen in _rings_cache:
        _rings_cache.move_to_end(seen)
        return _rings_cache[seen]
    async with gate:
        record = await stored_files.load_json(s3, bucket, name)
    if not isinstance(record, dict) or record.get("method") not in METHODS:
        return None
    plants = [_to_place(f["geometry"]["coordinates"]) for f in (record.get("points") or {}).get("features", [])
              if f.get("properties", {}).get("kind_code") == 0]
    _rings_cache[seen] = plants
    while sum(len(v) for v in _rings_cache.values()) > _RINGS_CACHE_POINTS and len(_rings_cache) > 1:
        _rings_cache.popitem(last=False)
    return plants


async def plants_kept(s3: Any, bucket: str, photo_key: str, places: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """One point for each plant counted in each of `places` (the outlines that exist now: plots and kept fields),
    for the map to draw by itself (src/routes/field_tap_routes.py): rings Sage drew lived only in an open page, so a
    reload or a restart lost them. A count of an outline since moved or removed is not drawn. A place counted from
    two surfaces is drawn once, from the first of its counts that can be read. Other green is left out."""
    wanted = {answer_key(photo_key, {"geometry": g}) for g in places}
    by_place: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for name, entry in (await counted(s3, bucket, photo_key)).items():
        if isinstance(entry.get("geometry"), dict):
            place = answer_key(photo_key, entry)
            if place in wanted:
                by_place.setdefault(place, []).append((name, entry))
    gate = asyncio.Semaphore(_READS_AT_ONCE)

    async def first_readable(counts: list[tuple[str, dict[str, Any]]]) -> list[Any]:
        for name, entry in counts:
            plants = await _plants_of(s3, bucket, name, entry, gate)
            if plants is not None:
                return plants
        return []

    plants = [p for found in await asyncio.gather(*(first_readable(c) for c in by_place.values())) for p in found]
    # one set of points, not one feature each: a farm's 40,000 plants come to about 1 MB instead of 5
    features = [{"type": "Feature", "properties": {}, "geometry": {"type": "MultiPoint", "coordinates": plants}}] if plants else []
    job = background_jobs.status(counting_key(photo_key))
    return {"type": "FeatureCollection", "features": features,
            "counting": job is not None and job.state == "running"}  # more rings to come: the map asks again


# A sharp photo's plots are counted by themselves, in a process of their own at the lowest priority: the count is free,
# the photo never leaves this server, and the app keeps answering meanwhile (a plot takes a minute or so).

_one_photo = asyncio.Semaphore(1)  # one photo's plots at a time, so the app keeps answering
_STALL_S = 3600  # no plot up to MAX_PLOT_HA takes this long: the process is stopped
_ANSWER_BYTES = 64 * 1024 * 1024  # one plot's answer, with every plant's place
_RETRY_S = 600  # a run that failed is started again when the photo is opened this long after it began
_sharp: dict[str, bool] = {}  # by photo: whether its plots are counted by themselves


def _is_sharp_colour(cog_url: str) -> bool:
    with rasterio.Env(**GDAL_HTTP_TIMEOUTS), rasterio.open(cog_url) as ds:
        if ds.count != 3 and not (ds.count == 4 and ds.colorinterp[3] == ColorInterp.alpha):
            return False
        lat = transform_bounds(ds.crs, "EPSG:4326", *ds.bounds)[1]
        return sharp_plants.is_sharp(_ground_metres_per_px(ds, lat))


async def counts_by_itself(cog_url: str, photo_key: str) -> bool:
    """Whether this photo's plots are counted without anyone asking: a colour photo sharp enough for sharp_plants."""
    if photo_key not in _sharp:
        _sharp[photo_key] = await asyncio.to_thread(_is_sharp_colour, cog_url)
    return _sharp[photo_key]


def counting_key(photo_key: str) -> str:
    return f"plant-count|{photo_key}"


async def ensure_counted(s3: Any, bucket: str, photo_key: str, cog_key: str,
                         features: Sequence[dict[str, Any]]) -> Optional[background_jobs.Job]:
    """Count, in the background, every one of these plots of a sharp photo (counts_by_itself) that has no count yet.
    The job while it runs or when it failed, else None: nothing left to count."""
    key = counting_key(photo_key)
    job = background_jobs.status(key)
    if job is not None and (job.state == "running" or time.time() - job.started < _RETRY_S):
        return job
    known = {answer_key(photo_key, {"geometry": entry["geometry"]}) for entry in (await counted(s3, bucket, photo_key)).values()
             if isinstance(entry.get("geometry"), dict)}  # by place: a count kept under an older key is still known
    missing = [f for f in features if answer_key(photo_key, f) not in known
               and f["properties"].get("area_ha", 0) <= MAX_PLOT_HA]
    missing.sort(key=lambda f: f["properties"].get("area_ha", 0))  # the small plots first: answers come sooner
    return background_jobs.start(key, partial(_count_all, s3, bucket, photo_key, cog_key, missing)) if missing else None


async def wait_counted(s3: Any, bucket: str, photo_key: str, cog_key: str, feature: dict[str, Any],
                       seconds: float) -> tuple[Optional[PlantsFound], Optional[background_jobs.Job]]:
    """This plot's count, waiting up to `seconds` while it is made (a small field takes about half a minute), so the
    one who asked gets the number in the same answer: (the count or None, the job when there is none yet)."""
    end = time.monotonic() + seconds
    while True:
        found = await load_found(s3, bucket, photo_key, feature)
        if found is not None:
            return found, None
        job = await ensure_counted(s3, bucket, photo_key, cog_key, [feature])
        if job is None:  # counted between the two reads, or too large to count
            return await load_found(s3, bucket, photo_key, feature), None
        if job.state == "failed" or time.monotonic() >= end:
            return None, job
        await asyncio.sleep(_WAIT_STEP_S)


_WAIT_STEP_S = 2.0


async def _count_all(s3: Any, bucket: str, photo_key: str, cog_key: str, features: list[dict[str, Any]],
                     progress: background_jobs.Progress) -> None:
    done = 0
    async with _one_photo:
        progress(0, len(features))
        async for feature, answer in _answers(cog_key, features):
            if "found" in answer:
                await save_found(s3, bucket, photo_key, feature, PlantsFound(**answer["found"]))
                done += 1
            progress(done, len(features))
    if done < len(features):
        raise RuntimeError(f"{len(features) - done} of {len(features)} plots could not be counted")


async def _answers(cog_key: str, features: list[dict[str, Any]]) -> AsyncIterator[tuple[dict[str, Any], dict[str, Any]]]:
    """Each plot with what `sharp_answers` says of it, from a process of its own."""
    process = await asyncio.create_subprocess_exec(
        "nice", "-n", "15", sys.executable, "-m", "src.services.plant_finder", cog_key,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=_ANSWER_BYTES)
    assert process.stdin is not None and process.stdout is not None
    try:
        process.stdin.write(json.dumps(features).encode())
        await process.stdin.drain()
        process.stdin.close()
        for feature in features:
            line = await asyncio.wait_for(process.stdout.readline(), _STALL_S)
            if not line:
                raise RuntimeError(f"counting the plants ended with code {await process.wait()}")
            yield feature, json.loads(line)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def sharp_answers(s3: Any, bucket: str, cog_key: str, features: Sequence[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    """Per plot of a sharp photo, in order, {"found": its PlantsFound} or {"problem": why not}. Blocking (minutes);
    `s3` is a synchronous client."""
    finder = sharp_plants.load_finder(s3, bucket)
    for feature in features:
        try:  # a link for each plot: many plots may take longer than one link lasts
            url = s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": cog_key}, ExpiresIn=7200)
            with rasterio.Env(**GDAL_HTTP_TIMEOUTS), rasterio.open(url) as ds:
                yield {"found": asdict(find_sharp_plants(ds, feature, finder))}
        except Exception as why:  # the other plots are still counted
            logger.exception("plant count: plot %s could not be counted", feature["properties"].get("number"))
            yield {"problem": type(why).__name__}


if __name__ == "__main__":
    from src.utils import get_bucket_name, get_s3_client

    logging.basicConfig(level=logging.INFO)
    background_jobs.stop_me_first()
    for said in sharp_answers(get_s3_client(), get_bucket_name(), sys.argv[1], json.load(sys.stdin)):
        print(json.dumps(said), flush=True)

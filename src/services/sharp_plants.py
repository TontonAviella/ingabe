"""Crop plants in one plot of a very sharp drone photo (about 0.3 cm a pixel): free, on this server alone.

`plant_finder` is the one home of plant counts; it hands a sharp photo to this module. A crop plant is where two
readers that work differently agree:

1. Colour finds every green thing about a seedling wide (plant_counts.crowns, set for small plants): the plants, and
   also grass, weeds, bushes and a path's green edge.
2. The centre finder, a network taught from people's and careful markers' circles, marks the middle of each crop plant
   by its shape: it knows grass, and alone it also marks things that are not green.

A green thing within SAME_PLANT_CM of a centre is a crop plant; any other is put aside as other green. A count is the
crop plants seen times SEEN_TO_STANDING: where leaves touch, two plants are often seen as one, and the factor is how
many plants the markers found for each one seen, over the nine plots they marked.

    photo -> 2 m pieces at 1 cm a pixel -> crowns  ---+
          -> 3 m tiles at 0.5 cm a pixel -> centres --+-> within 15 cm? -> crop plant, else other green

What was measured, and on what: data/murambi_count/fast/PLAN.md and new3/PLAN.md (2026-12-17). Not measured: other
farms, crops, light or pixel sizes. Plants under about 10 cm wide are mostly missed, and grass can be taken for a crop,
so a plot whose green is mostly not known as crop plants gets no number (no_number; t90/PLAN.md, 2026-12-21).
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from typing import Any, Optional

import cv2
import numpy as np
from rasterio.windows import Window
from scipy.spatial import cKDTree
from shapely.geometry import Point, box
from shapely.prepared import prep

from src.services import photo_bands, plant_counts, stored_files

PIXEL_M = (0.0025, 0.0036)  # taught and measured at 0.30 cm; other pixels are not measured
PIECE_CM, EDGE_CM = 200, 30  # leaf colour is judged piece by piece, each read with an edge around it
LINE_CM, SAME_THING_CM = 1, 3  # two pieces place a thing on their common line up to this apart; nearer than this it is one thing
CROWN_SCALE = 0.04  # plant_counts.crowns was made for crowns four times this wide
TILE_CM, TILE_PX, MARGIN_PX = 300, 640, 96  # the centre finder's tile, read with a margin around it
HEAT_PX = 4  # one place of its answer is this many tile pixels
CENTRE_CUT = 0.20
SAME_CENTRE = 0.8  # of two centres nearer than this share of their mean radius only the surer one counts
SAME_PLANT_CM = 15
SEEN_TO_STANDING = 1.2  # the mean over the nine marked plots (1.0 to 1.5 plot by plot)
MEASURED_WITHIN = 0.25  # each plot's total lay this near the total corrected by careful markers
METHOD = "sharp plants: crowns 1 cm + centre finder v1, one reading"
UNKNOWN_GREEN_MAX = 0.5  # with a larger share of the green things not known as crop plants, a plot gets no number
BARE_MIN = 0.9  # ground this bare under that unknown green: plants too small to know, rather than grass or weeds
TOO_SMALL, OTHER_GREEN = "too_small", "other_green"

FINDER_KEY = "models/sharp-plant-centres-v1.onnx"
FINDER_SHA256 = "d33099d5d74b5097007c3bc0c185301a92c96f4daac00bcd97863235d557dee6"
_CACHE = "/tmp/ingabe_cache/models"
_THREADS = 4


@dataclass(frozen=True)
class Seen:
    plants: list[tuple[float, float]]  # crop plants seen in the plot, in the photo's pixels (x right, y down)
    other_green: list[tuple[float, float]]
    pieces: int  # pieces that touch the plot
    pieces_unreadable: int  # past the photo's edge
    read_share: float  # the share of the plot's ground that was read


_finder: Any = None
_finder_lock = threading.Lock()


def load_finder(s3: Any, bucket: str) -> Any:
    """The centre finder, fetched from object storage once and refused when its file does not match its sha256. `s3` is
    a synchronous client. Blocking."""
    global _finder
    with _finder_lock:
        if _finder is None:
            import onnxruntime  # lazy: loaded only when a sharp photo is counted

            path = stored_files.ensure_local_copy(s3, bucket, FINDER_KEY, FINDER_SHA256,
                                                  f"{_CACHE}/{FINDER_KEY.rsplit('/', 1)[1]}", "plant centre finder")
            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = _THREADS
            _finder = onnxruntime.InferenceSession(path, options, providers=["CPUExecutionProvider"])
        return _finder


def is_sharp(metres_per_px: float) -> bool:
    return PIXEL_M[0] <= metres_per_px <= PIXEL_M[1]


def standing(seen: int) -> int:
    """The plants standing in a plot, from the crop plants seen in it."""
    return int(round(seen * SEEN_TO_STANDING))


def no_number(seen: int, other_green: int, bare_share: Optional[float]) -> Optional[str]:
    """Why a plot gets no number (TOO_SMALL or OTHER_GREEN), or None when it gets one.

    A count says how many plants the counter knew. Where it did not know most of the green, that is not how many stand
    there: of plants under 10 cm wide it finds 7 in 100, and on ground with much grass it read 55% too many. The rule
    only takes numbers away: it was chosen on the 17 plots of one farm and is not measured on another."""
    if other_green <= UNKNOWN_GREEN_MAX * (seen + other_green):
        return None
    return TOO_SMALL if bare_share is not None and bare_share >= BARE_MIN else OTHER_GREEN


def _read(ds: Any, x0: int, y0: int, width: int, height: int) -> tuple[np.ndarray, np.ndarray]:
    """(colours, 1 where the photo has a picture) of a window that may reach past the photo's edge. (rasterio's own
    boundless read opens the photo again for every window, which was most of the time a count took.)"""
    colours, there = np.zeros((height, width, 3), np.uint8), np.zeros((height, width), np.uint8)
    left, top, right, bottom = max(0, x0), max(0, y0), min(ds.width, x0 + width), min(ds.height, y0 + height)
    if left < right and top < bottom:
        window = Window(left, top, right - left, bottom - top)
        at = slice(top - y0, bottom - y0), slice(left - x0, right - x0)
        colours[at] = ds.read(photo_bands.of(ds).rgb, window=window).transpose(1, 2, 0)
        there[at] = ds.read_masks(1, window=window) > 0
    return colours, there


def _squares(outline: Any, step: float) -> dict[int, list[int]]:
    """The squares of the photo's own grid, `step` pixels wide, that touch an outline: row -> columns. On one grid,
    neighbouring plots see the same plants."""
    west, north, east, south = outline.bounds
    inside = prep(outline)
    rows = {row: [col for col in range(int(west // step), int(east // step) + 1)
                  if inside.intersects(box(col * step, row * step, (col + 1) * step, (row + 1) * step))]
            for row in range(int(north // step), int(south // step) + 1)}
    return {row: cols for row, cols in rows.items() if cols}


def centres(ds: Any, outline: Any, px_per_cm: float, finder: Any) -> np.ndarray:
    """The middles of the crop plants the centre finder sees in and just around an outline, in the photo's pixels."""
    step = TILE_CM * px_per_cm
    per_px = step / TILE_PX  # the photo's pixels in one of the tile's
    width, wide = TILE_PX + 2 * MARGIN_PX, round((TILE_PX + 2 * MARGIN_PX) * per_px)
    first, last = MARGIN_PX // HEAT_PX, (MARGIN_PX + TILE_PX) // HEAT_PX
    found: list[np.ndarray] = []  # x, y, radius, how sure
    for row, cols in _squares(outline.buffer(SAME_PLANT_CM * px_per_cm), step).items():
        for col in cols:
            picture, _ = _read(ds, round(col * step - MARGIN_PX * per_px), round(row * step - MARGIN_PX * per_px), wide, wide)
            picture = cv2.resize(picture, (width, width), interpolation=cv2.INTER_AREA)
            heat, size = finder.run(None, {"rgb": (picture.astype(np.float32) / 255).transpose(2, 0, 1)[None]})[0][0]
            heat = 1 / (1 + np.exp(-heat))
            tops = (heat >= CENTRE_CUT) & (heat == cv2.dilate(heat, np.ones((3, 3), np.uint8)))
            y, x = np.nonzero(tops[first:last, first:last])
            at = y + first, x + first
            found.append(np.c_[col * step + (x + 0.5) * HEAT_PX * per_px, row * step + (y + 0.5) * HEAT_PX * per_px,
                               np.exp(size[at]) * HEAT_PX * per_px, heat[at]])
    every = np.concatenate(found) if found else np.zeros((0, 4))
    every = every[np.argsort(-every[:, 3], kind="stable")]
    kept = np.zeros((len(every), 3))
    n = 0
    for x, y, radius, _ in every:
        if not n or (np.hypot(kept[:n, 0] - x, kept[:n, 1] - y) > SAME_CENTRE * (kept[:n, 2] + radius) / 2).all():
            kept[n] = x, y, radius
            n += 1
    return kept[:n, :2]


def greens(ds: Any, outline: Any, px_per_cm: float) -> tuple[list[tuple[float, float]], int, int, float]:
    """Every green thing of a plant's size inside an outline, in the photo's pixels, with the pieces that touch the
    outline, those past the photo's edge, and the area read (in pixels)."""
    step, size, inside = PIECE_CM * px_per_cm, PIECE_CM + 2 * EDGE_CM, prep(outline)
    found: list[tuple[float, float]] = []
    seen_in: list[int] = []  # the piece each was seen in
    pieces = unreadable = 0
    area = 0.0
    own = slice(EDGE_CM, EDGE_CM + PIECE_CM)
    near = slice(own.start - LINE_CM, own.stop + LINE_CM)
    for row, wanted in _squares(outline, step).items():
        cols = wanted[-1] - wanted[0] + 1
        strip, there = _read(ds, round(wanted[0] * step - EDGE_CM * px_per_cm), round(row * step - EDGE_CM * px_per_cm),
                             math.ceil((cols * PIECE_CM + 2 * EDGE_CM) * px_per_cm), math.ceil(size * px_per_cm))
        shape_cm = (cols * PIECE_CM + 2 * EDGE_CM, size)
        strip = cv2.resize(strip, shape_cm, interpolation=cv2.INTER_AREA)
        there = cv2.resize(there, shape_cm, interpolation=cv2.INTER_NEAREST)
        for col in wanted:
            pieces += 1
            left = (col - wanted[0]) * PIECE_CM
            piece, shown = strip[:, left:left + size], there[:, left:left + size] > 0
            share = shown[own, own].mean()
            if not share:
                unreadable += 1
                continue
            area += share * outline.intersection(box(col * step, row * step, (col + 1) * step, (row + 1) * step)).area
            for v, u in plant_counts.crowns(piece, shown, CROWN_SCALE)[0]:
                place = ((col * PIECE_CM + u - EDGE_CM + 0.5) * px_per_cm, (row * PIECE_CM + v - EDGE_CM + 0.5) * px_per_cm)
                if near.start <= v < near.stop and near.start <= u < near.stop and inside.contains(Point(place)):
                    found.append(place)
                    seen_in.append(pieces)
    # A thing on the line between two pieces was counted in both, or in neither, until 2027-01-01 (4 of 3,876).
    again = {b for a, b in cKDTree(found).query_pairs(SAME_THING_CM * px_per_cm) if seen_in[a] != seen_in[b]} if found else set()
    return [place for n, place in enumerate(found) if n not in again], pieces, unreadable, area


def find(ds: Any, outline: Any, metres_per_px: float, finder: Any) -> Seen:
    """The crop plants and the other green in one plot of an open photo; `outline` in the photo's pixels. Blocking."""
    px_per_cm = 0.01 / metres_per_px
    green, pieces, unreadable, area = greens(ds, outline, px_per_cm)
    middles = centres(ds, outline, px_per_cm, finder) if green else np.zeros((0, 2))
    far = cKDTree(middles).query(green)[0] if len(middles) else np.full(len(green), np.inf)
    crop = far <= SAME_PLANT_CM * px_per_cm
    return Seen(plants=[p for p, yes in zip(green, crop) if yes], other_green=[p for p, yes in zip(green, crop) if not yes],
                pieces=pieces, pieces_unreadable=unreadable, read_share=area / outline.area if outline.area else 0.0)

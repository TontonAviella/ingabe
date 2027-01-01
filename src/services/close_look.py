"""A close look: a vision model (CLOSE_LOOK_MODEL) asked narrow questions about an inspection photo or a drone
orthomosaic, for what Ingabe's own models cannot say yet. It flags things for a person to check and says what it
cannot see; it never counts and never confirms, and nothing it says changes a count.

On a tower photo: the owner's eight worries from the whole photo (each "can see: yes / partly / no", what it shows,
what would answer it), then up to MAX_REGIONS close-ups it asks for at the photo's full resolution (rust, bolts,
cables, connectors, nests, the light), then the boxes the trained models suggested, MAX_CHECKS at most, shown zoomed
and numbered: what each one really is, and any damage seen. On an orthomosaic: the whole field once, then SQUARES
squares of SQUARE_M metres spread over it at full detail (crops, stage, bare soil, weeds, stress, anything odd). On
a photo taken on the ground (a phone photo of a farm; switch GROUND_LOOK, off by default): the whole photo once
(crops and their stage, each sign of trouble with its likely cause, weeds, damage); people are shown the crops, the
signs, and the one cause Claude is surest of (likely_cause says how often that was right).

Tried 2026-10-14 on 3 Louisville tower photos and 20 squares of Cyampirita and Kabarama (Opus 5.5, $1.82), judged by
eye, not measured: it said plainly what was out of frame, flagged slack cables, open pipe ends and possible nest
material, and caught boxes of ours that were wrong (an antenna top called a dish, a fibre closure called a radio
unit); its plant counts were too wide to use, so it is not asked to count.

Cost: each picture and question is asked once (llm_cache keeps the answer by content), and a day's spending on this
server stops at CLOSE_LOOK_DAILY_USD (default 5). Switch: CLOSE_LOOK (default on); the model's key is the chat key
(OPENAI_API_KEY at OPENAI_BASE_URL)."""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import io
import json
import logging
import math
import os
import random
import re
from dataclasses import dataclass
from typing import Any, Optional, Sequence

import numpy as np
from openai import AsyncOpenAI
from PIL import Image, ImageDraw, ImageFont

from src.llm_defaults import ChatEndpoint, resolve_chat_endpoint, thinking_kwargs
from src.services import background_jobs, llm_cache, part_outlines, photo_bands, stored_files
from src.time_limit import within

logger = logging.getLogger(__name__)

METHOD = "close-look/v1"  # changes when the questions do: answers of another method are not reused
MODEL = "claude-sonnet-5-6"  # Roger, 2026-12-23, after the test likely_cause tells of; override with CLOSE_LOOK_MODEL (an empty setting is this default)
EFFORT = "medium"
SEND_PX = 1568  # long side of every picture sent
MAX_REGIONS = 4
MAX_CHECKS = 18  # suggestions checked per photo, 6 to a sheet
PER_SHEET = 6
SQUARES = 10
THUMB_PX = 480  # the small photo kept beside a look, for the map
SQUARE_M = 40.0
STORE_PREFIX = "close_look/v1"
DAILY_USD = 5.0
LOCK_TTL_S = 120  # a run's lock, renewed while it goes on: one cut off by a restart is over after this long
ASKED_TTL_S = 86_400  # one that was asked for and gave no answer says so until it is asked for again, or for a day (unanswered)

WORRIES = ("structure", "theft_tampering", "alignment", "equipment", "damage", "hot_spots", "obstruction_light",
           "surroundings")
_WORRY_WORDS = """structure: rust, missing or loose bolts, bent or broken steel, cracked welds, foundation cracks, guy wires
theft_tampering: fence, gate, shelter, batteries, cables, generator: anything cut, open, missing or tampered with
alignment: which compass direction each antenna sector faces, and its downward tilt
equipment: the panel antennas, microwave dishes and radio units in view
damage: broken antenna covers, damaged or loose cables, connectors missing weatherproofing, bird nests
hot_spots: overheating equipment
obstruction_light: whether the aviation obstruction light at the top works
surroundings: vegetation, erosion, new buildings, the access road"""
HONEST = ("Answer only from what you can see. If something cannot be seen or judged in this picture, say so plainly "
          "(can_see 'no' or 'partly') and say what picture would show it; never guess to fill a field, and never count "
          "what you are not sure of.")


class OverBudget(RuntimeError):
    """Today's spending on close looks reached CLOSE_LOOK_DAILY_USD."""


class Unavailable(RuntimeError):
    """Close looks are off here (`enabled`)."""


def enabled() -> bool:
    """Switched on, with a key, money for the day, and a model whose cost can be told: a call nobody can price counts
    as $0, and the day's limit would never stop it."""
    return (os.environ.get("CLOSE_LOOK", "1").strip().lower() not in {"0", "false", "no", "off"} and daily_usd() > 0
            and bool(os.environ.get("OPENAI_API_KEY", "").strip()) and llm_cache.cost_known(_endpoint()))


def daily_usd() -> float:
    """The most that close looks may cost in a day; 0 where the setting is no number ("2,50"): a slip never costs more."""
    try:
        return max(0.0, float(os.environ.get("CLOSE_LOOK_DAILY_USD") or DAILY_USD))
    except ValueError:
        return 0.0


def _endpoint() -> ChatEndpoint:
    return resolve_chat_endpoint(os.environ.get("CLOSE_LOOK_MODEL") or MODEL, api_key=os.environ.get("OPENAI_API_KEY"),
                                 base_url=os.environ.get("OPENAI_BASE_URL"),
                                 ollama_base_url=os.environ.get("OLLAMA_BASE_URL"))


LOOKED_BY = "Sage"  # who a reader is told looked: Ingabe has one helper, whatever model is behind it (Roger, 2026-12-22)


def _client() -> tuple[AsyncOpenAI, str]:
    endpoint = _endpoint()
    return AsyncOpenAI(base_url=endpoint.base_url, api_key=endpoint.api_key), endpoint.model


def jpeg(img: Image.Image, max_side: int = SEND_PX, quality: int = 88) -> bytes:
    img = img.convert("RGB")
    scale = max_side / max(img.size)
    if scale < 1:
        img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def _budget_key(day: Optional[str] = None) -> str:
    return f"close_look:usd:{day or dt.date.today().isoformat()}"


async def spent_today(redis: Any) -> float:
    return float(await redis.get(_budget_key()) or 0.0)


async def _ask(redis: Any, name: str, prompt: str, pictures: Sequence[bytes], schema: dict[str, Any]) -> dict[str, Any]:
    """One question, answered once per pictures and words (llm_cache); refused when today's budget is spent."""
    if not enabled():
        raise Unavailable("Close looks are off here: the switch, the key, the day's money or the model's price")
    client, model = _client()
    content: list[dict[str, Any]] = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,"
                                                                          + base64.b64encode(p).decode()}}
                                     for p in pictures]
    content.append({"type": "text", "text": prompt})

    async def look() -> dict[str, Any]:
        if await spent_today(redis) >= daily_usd():
            raise OverBudget(f"Today's close looks reached ${daily_usd():.2f}; they continue tomorrow")
        response = await client.chat.completions.create(
            model=model, **thinking_kwargs(client.base_url, EFFORT), messages=[{"role": "user", "content": content}],
            response_format={"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}})
        cost = llm_cache.record(f"close_look_{name}", response.usage, model)
        await redis.incrbyfloat(_budget_key(), cost)
        await redis.expire(_budget_key(), 3 * 86400)
        return {"answer": llm_cache.finished_json(response), "cost": cost}

    key = llm_cache.key_of(model, METHOD, EFFORT, prompt, *pictures, schema)
    try:
        kept, _ = await llm_cache.answer("close_look", key, look)
    except llm_cache.Unfinished as e:  # asked once more, which can succeed; a look stopped here shows a person nothing
        logger.warning("close look: %s is asked again: %s", name, e)
        kept, _ = await llm_cache.answer("close_look", key, look)
    return kept["answer"]


def _obj(properties: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


_S = {"type": "string"}
_CAN = {"type": "string", "enum": ["yes", "partly", "no"]}
_CONF = {"type": "string", "enum": ["high", "medium", "low"]}
_BOX = {"type": "array", "items": {"type": "number"}}
WHOLE_SCHEMA = _obj({
    "worries": {"type": "array", "items": _obj({"id": {"type": "string", "enum": list(WORRIES)}, "can_see": _CAN,
                                                "answer": _S, "confidence": _CONF, "needs": _S})},
    "regions": {"type": "array", "items": _obj({"name": _S, "box": _BOX, "why": _S})},
})
REGION_SCHEMA = _obj({"what_is_shown": _S,
                      "findings": {"type": "array", "items": _obj({"kind": _S, "where": _S, "can_see": _CAN,
                                                                   "confidence": _CONF, "flag": {"type": "boolean"}})},
                      "cannot_judge": {"type": "array", "items": _S}})
CHECK_SCHEMA = _obj({"items": {"type": "array", "items": _obj({
    "n": {"type": "integer"}, "really": _S, "agrees": {"type": "string", "enum": ["yes", "no", "unsure"]},
    "damage": _S, "confidence": _CONF})}})
FIELD_SCHEMA = _obj({
    "land_uses": {"type": "array", "items": _obj({"what": _S, "where": _S})},
    "roads_buildings_water": _S, "worth_a_look": {"type": "array", "items": _S},
    "cannot_tell": {"type": "array", "items": _S}})
SQUARE_SCHEMA = _obj({
    "crops": {"type": "array", "items": _obj({"crop": _S, "where": _S, "stage": _S, "confidence": _CONF})},
    "bare_or_gaps": _S, "weeds": _S, "stress_or_disease": _S, "odd": _S, "cannot_tell": {"type": "array", "items": _S}})
GROUND_SCHEMA = _obj({
    "what_is_shown": _S,
    "crops": {"type": "array", "items": _obj({"crop": _S, "where": _S, "stage": _S, "confidence": _CONF})},
    "problems": {"type": "array", "items": _obj({"sign": _S, "where": _S, "likely_cause": _S, "confidence": _CONF})},
    "weeds": _S, "damage": _S,
    "cannot_tell": {"type": "array", "items": _S},
    "check": {"type": "array", "items": _S}})


# --------------------------------------------------------------------------- tower photos

@dataclass(frozen=True)
class Shown:
    """A box the trained models suggested on the photo and the person is shown."""

    id: str
    part: str
    box: tuple[float, float, float, float]


def _numbered_sheet(photo: Image.Image, boxes: Sequence[Shown], first: int) -> bytes:
    tiles = []
    for j, b in enumerate(boxes):
        x0, y0, x1, y1 = b.box
        pad = 0.35 * max(x1 - x0, y1 - y0)
        crop = photo.crop((int(max(0, x0 - pad)), int(max(0, y0 - pad)), int(min(photo.width, x1 + pad)),
                           int(min(photo.height, y1 + pad))))
        crop.thumbnail((520, 520))
        tile = Image.new("RGB", (540, 560), (20, 16, 14))
        tile.paste(crop, (10, 40))
        ImageDraw.Draw(tile).text((10, 8), f"#{first + j}", fill=(255, 220, 120), font=ImageFont.load_default(size=28))
        tiles.append(tile)
    sheet = Image.new("RGB", (540 * 3, 560 * ((len(tiles) + 2) // 3)), (20, 16, 14))
    for j, tile in enumerate(tiles):
        sheet.paste(tile, ((j % 3) * 540, (j // 3) * 560))
    return jpeg(sheet, max_side=1620)


async def look_at_photo(redis: Any, photo: Image.Image, facts: str, shown: Sequence[Shown],
                        nouns: dict[str, str]) -> dict[str, Any]:
    """The close look at one tower photo: the worries, the close-ups and the checked boxes, all in the photo's own
    pixels."""
    whole_bytes = await asyncio.to_thread(jpeg, photo)
    sent = await asyncio.to_thread(lambda: Image.open(io.BytesIO(whole_bytes)).size)
    k = photo.width / sent[0]
    whole = await _ask(redis, "tower_whole", f"""A drone photo of a telecom tower ({facts}; the photo is {photo.width}x{photo.height} px, sent at {sent[0]}x{sent[1]}).
A tower owner worries about these 8 things:
{_WORRY_WORDS}
For each worry say what THIS photo shows. Then name up to {MAX_REGIONS} regions worth a close look at full resolution (the
top of the tower where the light sits, the base and ground, a steel joint, a cable run, a mount), as boxes
[x0, y0, x1, y1] in the SENT picture's pixels. {HONEST}""", [whole_bytes], WHOLE_SCHEMA)
    regions = []
    for i, reg in enumerate(whole["regions"][:MAX_REGIONS]):
        if len(reg["box"]) != 4:
            continue
        x0, y0, x1, y1 = (max(0.0, v * k) for v in reg["box"])
        x1, y1 = min(float(photo.width), x1), min(float(photo.height), y1)
        if x1 - x0 < 16 or y1 - y0 < 16:
            continue
        pad = 0.1 * max(x1 - x0, y1 - y0)
        box = (max(0.0, x0 - pad), max(0.0, y0 - pad), min(float(photo.width), x1 + pad), min(float(photo.height), y1 + pad))
        answer = await _ask(redis, "tower_region", f"""A full-resolution close-up cut from a drone photo of a telecom tower ({facts}).
It was chosen as "{reg['name']}" because "{reg['why']}". Look closely for rust, missing or loose bolts, bent or broken
steel, cracked welds, broken antenna covers, damaged or loose cables, connectors without weatherproofing, bird nests,
the aviation light (is it there; can you tell if it works), the fence, gate and shelter, vegetation, erosion and the
access road. Set flag true only on a finding a person should go and check. {HONEST}""",
                            [await asyncio.to_thread(jpeg, photo.crop(tuple(int(v) for v in box)))], REGION_SCHEMA)
        regions.append({"n": i + 1, "name": reg["name"], "why": reg["why"], "box": [round(v) for v in box], **answer})
    checks = []
    chosen = list(shown)[:MAX_CHECKS]
    for g in range(0, len(chosen), PER_SHEET):
        group = chosen[g:g + PER_SHEET]
        said = {f"#{g + j + 1}": nouns.get(b.part, b.part) for j, b in enumerate(group)}
        answer = await _ask(redis, "tower_check", f"""Numbered close-ups cut from a drone photo of a telecom tower ({facts}). A trained detector
thinks each one is the part listed: {json.dumps(said)}. For each, say what it really is (panel antenna, radio unit,
microwave dish, several of them, or something else), whether that agrees with the detector, and any damage seen
(broken cover, loose or damaged cable, connector without weatherproofing, rust, nest). {HONEST}""",
                            [_numbered_sheet(photo, group, g + 1)], CHECK_SCHEMA)
        for item in answer["items"]:
            idx = item["n"] - 1
            if 0 <= idx - g < len(group):
                b = group[idx - g]
                checks.append({"suggestion_id": b.id, "part": b.part, **{k2: item[k2] for k2 in ("really", "agrees", "damage", "confidence")}})
    return {"method": METHOD, "worries": whole["worries"], "regions": regions, "checks": checks}


def photo_key(project_id: str, layer_id: str, sha256: str) -> str:
    return f"{STORE_PREFIX}/photo/{project_id}/{layer_id}/{sha256}.json"


def thumb_key(project_id: str, layer_id: str, sha256: str) -> str:
    return f"{STORE_PREFIX}/photo/{project_id}/{layer_id}/{sha256}.jpg"


async def load_photo(s3: Any, bucket: str, project_id: str, layer_id: str, sha256: str) -> Optional[dict[str, Any]]:
    data = await stored_files.load_json(s3, bucket, photo_key(project_id, layer_id, sha256))
    return data if data is not None and data.get("method") == METHOD else None


def flags(result: dict[str, Any]) -> list[str]:
    """What the close look asks a person to check on a photo: flagged close-up findings and boxes it disagrees with."""
    out = [f["kind"] for r in result.get("regions", []) for f in r.get("findings", []) if f.get("flag")]
    out += [f"#{i + 1}: {c['really']}" for i, c in enumerate(result.get("checks", [])) if c.get("agrees") == "no"]
    return out


# --------------------------------------------------------------------------- counting by masks

COUNT_METHOD = "close-look-count/v1"
COUNT_PER_SHEET = 4
COUNT_TILE = 740  # each crop at most this size, 2 x 2 to a sheet
COUNT_TYPES = ("panel_antenna", "radio_unit", "microwave_dish")
PART_OF_TYPE = {"panel_antenna": "tower_antenna", "radio_unit": "tower_radio_unit", "microwave_dish": "tower_dish"}
# The rules of a counted part's outline, chosen by eye on 3 Louisville photos (2026-10-14), not measured:
MAX_GROW = 1.3  # an outline at most this much larger (area) than the model's box it was marked in; larger is background
MIN_SOLID = 0.65  # outline area / its convex hull: below this it is ragged (lattice steel, grass)
ANTENNA_MIN_RATIO = 2.0  # a panel antenna is long and narrow (long side / short side at least this)
RADIO_MAX_RATIO = 2.6  # a radio unit is compact (at most this)
MERGE_PX = 25  # two points of one type this close are the same part

COUNT_SCHEMA = _obj({"parts": {"type": "array", "items": _obj({
    "closeup": {"type": "integer"}, "type": {"type": "string", "enum": list(COUNT_TYPES)},
    "point": {"type": "array", "items": {"type": "number"}}, "confidence": _CONF})}})


def _count_sheet(photo: Image.Image, boxes: Sequence[Shown]) -> tuple[Image.Image, list[tuple[int, int, int, int, int, int, float]]]:
    """The model's boxes cut out with a margin, 2 x 2 and numbered; each tile's (x, y, w, h, crop x0, crop y0, scale)."""
    tiles = []
    for b in boxes:
        x0, y0, x1, y1 = b.box
        pad = 0.35 * max(x1 - x0, y1 - y0)
        cx0, cy0 = int(max(0, x0 - pad)), int(max(0, y0 - pad))
        crop = photo.crop((cx0, cy0, int(min(photo.width, x1 + pad)), int(min(photo.height, y1 + pad))))
        scale = min(1.0, COUNT_TILE / max(crop.size))
        tiles.append((cx0, cy0, scale, crop.resize((max(1, round(crop.width * scale)), max(1, round(crop.height * scale))),
                                                   Image.Resampling.LANCZOS)))
    sheet = Image.new("RGB", (2 * (COUNT_TILE + 20), ((len(tiles) + 1) // 2) * (COUNT_TILE + 60)), (20, 16, 14))
    draw = ImageDraw.Draw(sheet)
    places = []
    for j, (cx0, cy0, scale, small) in enumerate(tiles):
        ox, oy = (j % 2) * (COUNT_TILE + 20) + 10, (j // 2) * (COUNT_TILE + 60) + 50
        sheet.paste(small, (ox, oy))
        draw.text((ox, oy - 40), f"#{j + 1}", fill=(255, 220, 120), font=ImageFont.load_default(size=32))
        places.append((ox, oy, small.width, small.height, cx0, cy0, scale))
    return sheet, places


def outline_shape(polygons: Sequence[Sequence[Sequence[float]]]) -> Optional[dict[str, float]]:
    """Area, solidity (area / convex hull) and long side / short side of an outline; None without one."""
    import cv2  # lazy: OpenCV, loaded only when parts are counted

    if not polygons:
        return None
    pts = np.array([q for poly in polygons for q in poly], np.float32)
    area = float(sum(cv2.contourArea(np.array(poly, np.float32)) for poly in polygons))
    hull = float(cv2.contourArea(cv2.convexHull(pts)))
    (_, _), (w, h), _ = cv2.minAreaRect(pts)
    return {"area": area, "solidity": area / hull if hull else 0.0, "ratio": max(w, h) / max(1.0, min(w, h))}


def why_to_check(kind: str, shape: Optional[dict[str, float]], box_area: float) -> Optional[str]:
    """Why a counted part is left for a person to check instead of shown outlined; None when its outline fits."""
    if shape is None:
        return "no outline could be traced"
    if shape["area"] > MAX_GROW * box_area:
        return "the outline is larger than the part (background)"
    if shape["solidity"] < MIN_SOLID:
        return "the outline is ragged (steel or ground)"
    if kind == "panel_antenna" and shape["ratio"] < ANTENNA_MIN_RATIO:
        return "not the shape of a panel antenna"
    if kind == "radio_unit" and shape["ratio"] > RADIO_MAX_RATIO:
        return "too long for a radio unit"
    return None


def _inside(point: Sequence[float], box: Sequence[float], margin: float = 0.1) -> bool:
    w, h = box[2] - box[0], box[3] - box[1]
    return box[0] - margin * w <= point[0] <= box[2] + margin * w and box[1] - margin * h <= point[1] <= box[3] + margin * h


def _iou(a: Sequence[float], b: Sequence[float]) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    i = ix * iy
    return i / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - i + 1e-9)


def merge_counted(parts: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The same part marked in two crops kept once: outlined parts first, then by confidence; a part of the same type
    overlapping one kept by half, or its point inside a kept outline's box or within MERGE_PX of a kept point."""
    order = {"high": 0, "medium": 1, "low": 2}
    kept: list[dict[str, Any]] = []
    for p in sorted(parts, key=lambda q: (q["check"] is not None, order.get(q["confidence"], 3))):
        if any(m["type"] == p["type"] and (_iou(m["box"], p["box"]) >= 0.5
                                           or (m["check"] is None and _inside(p["point"], m["box"]))
                                           or (abs(m["point"][0] - p["point"][0]) < MERGE_PX
                                               and abs(m["point"][1] - p["point"][1]) < MERGE_PX)) for m in kept):
            continue
        kept.append(p)
    return kept


async def count_by_masks(redis: Any, photo: Image.Image, shown: Sequence[Shown]) -> dict[str, Any]:
    """Count the parts in the model's boxes: the vision model, told to count, puts a point on each panel antenna,
    radio unit and dish; FastSAM traces each point; an outline that does not fit its part is left for a person to
    check. Every part is a suggestion for a person: nothing here is a count until they keep it."""
    rgb = np.asarray(photo)
    found: list[dict[str, Any]] = []
    chosen = list(shown)[:MAX_CHECKS]
    for g in range(0, len(chosen), COUNT_PER_SHEET):
        group = chosen[g:g + COUNT_PER_SHEET]
        sheet, places = _count_sheet(photo, group)
        answer = await _ask(redis, "tower_count", f"""Numbered close-ups (#1-#{len(group)}) cut from one drone photo of a telecom tower. COUNT every panel
antenna, radio unit (remote radio unit / RRU box) and microwave dish you can see in each close-up, and put one point on
each, at its middle, as [x, y] in this WHOLE picture's pixels (the picture is {sheet.width} x {sheet.height}). Count a part
cut off by a close-up's edge only if most of it is in that close-up, and a part behind others only if you can tell what
it is. Close-ups overlap, so the same part may appear in two of them: mark it in each. {HONEST}""",
                            [await asyncio.to_thread(jpeg, sheet, 1600)], COUNT_SCHEMA)
        sent_w = min(1600, sheet.width) / sheet.width
        for p in answer["parts"]:
            n = p["closeup"] - 1
            if not 0 <= n < len(places) or len(p["point"]) != 2:
                continue
            ox, oy, w, h, cx0, cy0, scale = places[n]
            x, y = p["point"][0] / sent_w, p["point"][1] / sent_w
            if not (ox <= x <= ox + w and oy <= y <= oy + h):
                continue
            px, py = cx0 + (x - ox) / scale, cy0 + (y - oy) / scale
            try:
                traced = await asyncio.to_thread(part_outlines.trace, rgb, px, py)
            except part_outlines.OutlinerUnavailable:
                traced = None
            source = group[n].box
            shape = outline_shape(traced.polygons) if traced else None
            check = why_to_check(p["type"], shape, (source[2] - source[0]) * (source[3] - source[1]))
            box = list(traced.box) if traced and check is None else [px - 15, py - 15, px + 15, py + 15]
            found.append({"type": p["type"], "part": PART_OF_TYPE[p["type"]], "point": [round(px), round(py)],
                          "confidence": p["confidence"], "outline": traced.polygons if traced and check is None else [],
                          "box": [round(v, 1) for v in box], "check": check})
    parts = merge_counted(found)
    return {"method": COUNT_METHOD, "parts": parts,
            "counts": {t: {"outlined": sum(1 for q in parts if q["type"] == t and q["check"] is None),
                           "to_check": sum(1 for q in parts if q["type"] == t and q["check"] is not None)}
                       for t in COUNT_TYPES}}


def count_key(project_id: str, layer_id: str, sha256: str) -> str:
    return f"{STORE_PREFIX}/count/{project_id}/{layer_id}/{sha256}.json"


async def load_count(s3: Any, bucket: str, project_id: str, layer_id: str, sha256: str) -> Optional[dict[str, Any]]:
    data = await stored_files.load_json(s3, bucket, count_key(project_id, layer_id, sha256))
    return data if data is not None and data.get("method") == COUNT_METHOD else None


# --------------------------------------------------------------------------- orthomosaics

def squares_in(width: int, height: int, size: int, valid: np.ndarray, seed: str, count: int = SQUARES) -> list[tuple[int, int]]:
    """Up to `count` squares of `size` px over the photo's valid pixels (`valid`: a small mask of the whole photo),
    apart from each other, the same for the same photo (seeded by it)."""
    if size <= 0 or size > width or size > height:
        return []
    rnd = random.Random(int(hashlib.sha256(seed.encode()).hexdigest()[:8], 16))
    sy, sx = valid.shape[0] / height, valid.shape[1] / width
    picked: list[tuple[int, int]] = []
    for _ in range(5000):
        if len(picked) >= count:
            break
        x, y = rnd.randrange(0, width - size + 1), rnd.randrange(0, height - size + 1)
        cell = valid[int(y * sy):int((y + size) * sy) + 1, int(x * sx):int((x + size) * sx) + 1]
        if cell.size == 0 or cell.mean() < 0.97:
            continue
        if any(abs(x - px) < size * 1.5 and abs(y - py) < size * 1.5 for px, py in picked):
            continue
        picked.append((x, y))
    return picked


def raster_key(cog_key: str, project_id: Optional[str] = None) -> str:
    """Where the look at a photo is kept. The same photo can sit in several partners' projects and shares one look;
    a look told what people named in one project (`project_id`) is that project's alone."""
    told = cog_key if project_id is None else f"{cog_key}|{project_id}"
    return f"{STORE_PREFIX}/raster/{hashlib.sha256(told.encode()).hexdigest()[:32]}"


UNNAMED = "another kind of plant, not named yet"  # what a square's question has the model write for a plant it cannot name


def named_words(crops: Sequence[str]) -> str:
    """What people named on this photo, for the questions; "" when nobody named anything."""
    return (f"People who were in the field say these grow on this land: {'; '.join(crops)}. Use a name only where you see "
            "that plant; the land may hold other plants too. " if crops else "")


async def load_raster(s3: Any, bucket: str, cog_key: str, project_id: Optional[str] = None) -> Optional[dict[str, Any]]:
    data = await stored_files.load_json(s3, bucket, f"{raster_key(cog_key, project_id)}/look.json")
    return data if data is not None and data.get("method") == METHOD else None


def _read_raster(cog_url: str, place: str) -> tuple[bytes, float, float, list[dict[str, Any]], list[bytes]]:
    """Blocking: (overview JPEG, width m, height m, the squares' places, their JPEGs) of an orthomosaic."""
    import rasterio  # lazy: heavy GDAL binding, loaded only when an orthomosaic is looked at
    from rasterio.enums import Resampling
    from rasterio.warp import transform as warp
    from rasterio.windows import Window

    with rasterio.open(cog_url) as ds:
        bands = photo_bands.of(ds)
        if ds.count < 3 or not bands.picture:
            raise Unavailable("A close look is for colour (RGB) photos")
        colours = [band - 1 for band in bands.rgb]
        metres_per_unit = 111_320.0 if ds.crs and ds.crs.is_geographic else 1.0
        res = abs(ds.transform.a) * metres_per_unit
        ov_w = SEND_PX
        ov_h = max(1, round(ds.height * ov_w / ds.width))
        ov = ds.read(out_shape=(ds.count, ov_h, ov_w), resampling=Resampling.average)
        rgb = np.moveaxis(ov[colours], 0, -1).astype(np.uint8)
        # the fourth band of an ordinary colour photo is its transparency; of a multispectral one it is light
        valid = (ov[3] > 0) if ds.count >= 4 and bands.kind == photo_bands.COLOUR else (rgb.sum(-1) > 0)
        size = int(round(SQUARE_M / res))
        places, pictures = [], []
        for x, y in squares_in(ds.width, ds.height, size, valid, cog_url.split("?")[0] + place):
            a = ds.read(window=Window(x, y, size, size))
            tile = Image.fromarray(np.moveaxis(a[colours], 0, -1).astype(np.uint8))
            bar = int(round(5 / res))
            draw = ImageDraw.Draw(tile)
            draw.rectangle([20, tile.height - 40, 20 + bar, tile.height - 30], fill=(255, 255, 255))
            draw.text((20, tile.height - 70), "5 m", fill=(255, 255, 255), font=ImageFont.load_default(size=26))
            cx, cy = ds.xy(y + size // 2, x + size // 2)
            lons, lats = warp(ds.crs, "EPSG:4326", [cx], [cy]) if ds.crs else ([cx], [cy])
            places.append({"lon": round(lons[0], 7), "lat": round(lats[0], 7), "cm_per_px": round(res * 100, 2)})
            pictures.append(jpeg(tile, quality=86))
        return jpeg(Image.fromarray(rgb)), ds.width * res, ds.height * res, places, pictures


async def look_at_raster(redis: Any, s3: Any, bucket: str, cog_key: str, cog_url: str, place: str,
                         project_id: Optional[str] = None, crops: Sequence[str] = ()) -> dict[str, Any]:
    """The close look at an orthomosaic: the whole field, then each square; the squares' pictures are kept beside it."""
    overview, w_m, h_m, places, pictures = await asyncio.to_thread(_read_raster, cog_url, place)
    field = await _ask(redis, "field_overview", f"""A drone orthomosaic (looking straight down) of farmland at {place}, Rwanda; the
whole area is about {w_m:.0f} m x {h_m:.0f} m, shrunk to fit. Describe the main land uses (crops, fallow, forest,
settlement) and where, the roads and paths, buildings and water, and anything a farm manager or insurer should look
at. {named_words(crops)}Where a crop cannot be identified at this scale, say so. {HONEST}""", [overview], FIELD_SCHEMA)
    squares = []
    for n, (where, picture) in enumerate(zip(places, pictures), 1):
        answer = await _ask(redis, "field_square", f"""A {SQUARE_M:.0f} m x {SQUARE_M:.0f} m square of a drone orthomosaic (straight down, about
{where['cm_per_px']} cm per pixel; the white bar is 5 m) of farmland at {place}, Rwanda. Say which crops you see and
where in the square, their growth stage, gaps or bare soil, weeds, signs of stress or disease, and anything odd.
{named_words(crops)}Crops in Rwanda often grow mixed. When a plant looks different from the main crop and you cannot name it with
high confidence, do not call it a weed and do not guess: write "{UNNAMED}" as the crop and
say what its leaves look like. Call weeds only what is clearly wild growth. Do not count plants. {HONEST}""", [picture], SQUARE_SCHEMA)
        await s3.put_object(Bucket=bucket, Key=f"{raster_key(cog_key, project_id)}/square{n}.jpg", Body=picture, ContentType="image/jpeg")
        squares.append({"n": n, **where, **answer})
    return {"method": METHOD, "place": place, "field": field, "squares": squares}


@dataclass(frozen=True)
class FieldLook:
    """The close look at a drone photo as the people of one project have it."""

    # "ready"; "working": one is being taken; "none": nobody asked for one yet; "failed": one was asked for and gave no answer;
    # "spent": no more are taken today; "off": this server takes none
    state: str
    result: Optional[dict[str, Any]] = None
    project_id: Optional[str] = None  # the project whose look it is, told what its people named; None: the photo's own


async def of_raster(redis: Any, s3: Any, bucket: str, cog_key: str, project_id: Optional[str]) -> FieldLook:
    """The project's own look when it has one, else the photo's; without either, how things stand."""
    whose = tuple(dict.fromkeys((project_id, None)))
    names = [f"raster:{raster_key(cog_key, owner)}" for owner in whose]
    being_taken = any([await running(redis, name) for name in names])  # before the look itself: one may end in between
    for owner in whose:
        if (result := await load_raster(s3, bucket, cog_key, owner)) is not None:
            return FieldLook("ready", result, owner)
    return FieldLook(await _without_a_look(redis, names, being_taken))


async def _without_a_look(redis: Any, names: Sequence[str], being_taken: bool) -> str:
    """How things stand while there is no look to read (FieldLook.state); `names`: the runs that would give one."""
    if being_taken:
        return "working"
    if not enabled():
        return "off"
    if await spent_today(redis) >= daily_usd():
        return "spent"
    return "failed" if any([await unanswered(redis, name) for name in names]) else "none"


def ground_of(square: dict[str, Any]) -> dict[str, Any]:
    """The ground a square shows, as a GeoJSON polygon."""
    up = SQUARE_M / 2 / 111_320.0
    across = up / math.cos(math.radians(square["lat"]))
    west, south, east, north = (round(v, 7) for v in (square["lon"] - across, square["lat"] - up, square["lon"] + across,
                                                      square["lat"] + up))
    return {"type": "Polygon", "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]]}


def _sentence(text: str) -> str:
    text = text.strip()
    return text and text[0].upper() + text[1:] + ("" if text[-1] in ".!?" else ".")


def to_check(result: dict[str, Any]) -> list[str]:
    """What the look at a drone photo would have someone check on the ground."""
    return [_sentence(thing) for thing in result["field"]["worth_a_look"] if thing.strip()]


def could_not_tell(result: dict[str, Any]) -> list[str]:
    """What the look says no picture of this kind shows, to follow "It could not tell: "."""
    said = [thing.strip() for thing in result["field"]["cannot_tell"] if thing.strip()]
    return [thing[0].lower() + thing[1:] if thing[1:2].islower() else thing for thing in said]


_NOT_NAMED = "not named yet"  # in what the model writes for a plant it cannot name, whatever it adds of its leaves
_HEDGE = re.compile(r"(?i)^(likely|probably|possibly) |,? \(?(most )?likely\)?$")


def _plants_said(plants: Sequence[dict[str, Any]]) -> list[dict[str, str]]:
    """The plants a look named, a line each. Only one named with high confidence is said to look like it; those it could not
    name are counted once, whatever it said of their leaves."""
    lines, unnamed = [], 0
    for plant in plants:
        if _NOT_NAMED in plant["crop"].lower():
            unnamed += 1
        else:
            named = _HEDGE.sub("", plant["crop"].strip())  # the label says so already
            lines.append({"label": "Looks like" if plant["confidence"] == "high" else "Maybe",
                          "text": f"{_sentence(named)} {_sentence(plant['stage'])}".strip()})
    if unnamed:
        other = "other " if lines else ""
        lines.append({"label": "Not known", "text": f"{unnamed} {other}kind{'' if unnamed == 1 else 's'} of plant it could not name."})
    return lines


def seen_in(square: dict[str, Any]) -> list[dict[str, str]]:
    """What the look saw in one square, a line for each part it said something of."""
    lines = _plants_said(square["crops"]) + [{"label": label, "text": _sentence(square[part])}
              for label, part in (("Bare soil", "bare_or_gaps"), ("Weeds", "weeds"), ("Health", "stress_or_disease"),
                                  ("Also seen", "odd"))]
    return [line for line in lines if line["text"]]


# --------------------------------------------------------------------------- photos taken on the ground

GROUND_METHOD = "close-look-ground/v1"  # changes when the question does: looks of another method are not reused
GROUND_HONEST = ("Answer only from what you can see. When something cannot be seen or judged in this photo, put it "
                 "in cannot_tell with what photo would show it; never guess to fill a field.")


def ground_facts(photo: Any) -> str:
    """A ground photo's own facts in words, for the question."""
    return f"taken {photo.taken_at[:16].replace('T', ' ')} local time" if photo.taken_at else "no date recorded"


def known_position(lat: float, lon: float) -> bool:
    """A position worth naming: a possible one, and not 0,0 (what a camera that had no fix can write)."""
    return -90 <= lat <= 90 and -180 <= lon <= 180 and (lat, lon) != (0, 0)


def ground_place(lat: Optional[float], lon: Optional[float], named: Optional[str]) -> str:
    """Where a ground photo was taken, in words for the question, which leaves our server: the Rwandan cell, sector
    and district when they are known, else the position to about 1 km (2 decimals), never closer. No position, an
    impossible one, or 0,0 is an unrecorded place."""
    if lat is None or lon is None or not known_position(lat, lon):
        return "an unrecorded place"
    return f"{named}, Rwanda" if named else f"the area at latitude {lat:.2f}, longitude {lon:.2f}"


async def look_at_ground_photo(redis: Any, photo: Image.Image, facts: str, place: str) -> dict[str, Any]:
    """The close look at a photo taken on the ground: one question about the whole photo, sent at SEND_PX (one paid
    call, kept by content). What it shows, the crops and their stage, each sign of a problem with its most likely
    cause, weeds, damage, what it cannot tell and what a person should check. It never counts, a crop it cannot name
    with confidence stays unnamed, and nothing it says changes a field's crop: a person does that."""
    answer = await _ask(redis, "ground_photo", f"""A photo taken on the ground at a farm in {place} ({facts}).
Say what the photo shows. Name the crops you see, where in the photo, and their growth stage. Crops here often grow
mixed; when a plant cannot be named with high confidence, write "a plant not named yet" as the crop and say what its
leaves look like. Describe each sign of a problem on the plants (spots, pustules, lesions, holes, yellowing, wilting,
insects, eggs, webs, mould): where it is, and its most likely cause by name (a disease, a pest, a nutrient shortage,
drought, too much water), or "cannot tell" when the signs do not point to one cause. Leave the problems empty when the
plants look healthy. Say whether you see weeds, and damage from flood, hail, drought, animals or people. In "check",
list what a person should look at on the ground. Do not count plants. {GROUND_HONEST}""",
                        [await asyncio.to_thread(jpeg, photo)], GROUND_SCHEMA)  # resizing a phone photo: off the loop
    return {"method": GROUND_METHOD, "place": place, **answer}


_NO_CAUSE = re.compile(r"(?i)^\W*(cannot|can't|could not|unclear|unknown|not sure|none|no cause)\b|^\W*$")
NOT_SURE = "It is not sure what causes the signs it saw."


def likely_cause(result: dict[str, Any]) -> Optional[str]:
    """What Claude thinks makes the plants look as they do, in its own sentence (it names what else it could be): the cause of
    the sign it is surest of, the first of them when several are alike. None when it was not at least fairly sure of any.
    Measured 2026-12-23 with Claude Sonnet 5.6 on 130 expert-labelled phone photos of bean leaves it was not made on (docs/
    evidence/ground_look_sonnet_2026_12_23/results.md): right on 70 of the 72 sick leaves where it named one, unsure on 15 of
    87, and a cause named on 1 of 43 healthy leaves. Other crops and diseases are not measured."""
    sure = [sign for sign in result["problems"] if sign["confidence"] != "low" and not _NO_CAUSE.search(sign["likely_cause"])]
    surest = next((sign for sign in sure if sign["confidence"] == "high"), sure[0] if sure else None)
    return _sentence(surest["likely_cause"]) if surest else None


def ground_note(result: dict[str, Any]) -> dict[str, Any]:
    """What a person is shown of a ground look: the plants Claude names, what it thinks is wrong with them (likely_cause), weeds
    and damage ("said"), and the signs it describes, each with where ("signs")."""
    said = _plants_said(result["crops"])
    signs = [f"{sign['sign'].strip().rstrip('.')} ({sign['where'].strip().rstrip('.')})" if sign["where"].strip()
             else _sentence(sign["sign"]) for sign in result["problems"] if sign["sign"].strip()]
    if signs:
        said.append({"label": f"{LOOKED_BY} thinks", "text": likely_cause(result) or NOT_SURE})
    said += [{"label": label, "text": _sentence(result[part])} for label, part in (("Weeds", "weeds"), ("Damage", "damage"))]
    return {"said": [line for line in said if line["text"]], "signs": signs}


def ground_enabled() -> bool:
    """A person may ask Claude to look at a photo taken on the ground: GROUND_LOOK=1/true/yes/on, and close looks on.
    Off by default."""
    return os.environ.get("GROUND_LOOK", "0").strip().lower() in {"1", "true", "yes", "on"} and enabled()


def ground_key(layer_id: str, sha256: str) -> str:
    return f"{STORE_PREFIX}/ground/{layer_id}/{sha256}.json"


def ground_lock(layer_id: str, sha256: str) -> str:
    return f"ground:{layer_id}:{sha256}"


async def load_ground(s3: Any, bucket: str, layer_id: str, sha256: str) -> Optional[dict[str, Any]]:
    data = await stored_files.load_json(s3, bucket, ground_key(layer_id, sha256))
    return data if data is not None and data.get("method") == GROUND_METHOD else None


async def of_ground_photo(redis: Any, s3: Any, bucket: str, layer_id: str, sha256: str) -> dict[str, Any]:
    """The close look at one photo taken on the ground, as its card shows it: {"state": as FieldLook, "note": ground_note or
    None}."""
    name = ground_lock(layer_id, sha256)
    being_taken = await running(redis, name)  # before the look itself: it may end in between
    if (result := await load_ground(s3, bucket, layer_id, sha256)) is not None:
        return {"state": "ready", "note": ground_note(result)}
    return {"state": await _without_a_look(redis, [name], being_taken), "note": None}


# Ground looks at once in one app process: each holds a whole decoded phone photo, and the day's cap is checked before
# each call, so at most this many calls pass it together.
GROUND_AT_ONCE = 2
_ground_work = asyncio.Semaphore(GROUND_AT_ONCE)
GROUND_WAIT_S = 300  # a look waits this long for its turn, and then says that it gave no answer
GROUND_LOOK_S = 240  # and takes this long at most


async def ensure_ground_photo(redis: Any, s3: Any, bucket: str, layer_id: str, sha256: str,
                              read_picture: Any, facts: str, read_place: Any) -> bool:
    """Look at one photo taken on the ground, in the background, unless its look is kept (or one runs). Only a
    person asking for this photo starts it: the photo goes to Claude. `read_picture` and `read_place` (where it was
    taken, in words: a database read) are async functions, called only when the look runs. True while one runs."""
    if not ground_enabled() or await load_ground(s3, bucket, layer_id, sha256) is not None:
        return False

    async def look() -> dict[str, Any]:
        return await look_at_ground_photo(redis, await read_picture(), facts, await read_place())

    async def work() -> None:
        await within(_ground_work.acquire(), GROUND_WAIT_S)
        try:
            if await load_ground(s3, bucket, layer_id, sha256) is not None:
                return  # kept while this one waited for its turn
            result = await within(look(), GROUND_LOOK_S)
        finally:
            _ground_work.release()
        await s3.put_object(Bucket=bucket, Key=ground_key(layer_id, sha256), Body=json.dumps(result).encode(),
                            ContentType="application/json")

    return await run_once(redis, ground_lock(layer_id, sha256), work)


# --------------------------------------------------------------------------- running once, in the background

_tasks: set[asyncio.Task] = set()


async def run_once(redis: Any, lock_name: str, work: Any) -> bool:
    """Run `work()` in the background unless a run with this name is going on (across workers). True while one runs."""
    lock = redis.lock(f"close_look:{lock_name}", timeout=LOCK_TTL_S, thread_local=False)
    if not await lock.acquire(blocking=False):
        return True

    async def run() -> None:
        async with background_jobs.holding(lock, LOCK_TTL_S, f"close look {lock_name}"):
            try:
                await redis.set(_asked_key(lock_name), "1", ex=ASKED_TTL_S)
                await work()
                await redis.delete(_asked_key(lock_name))
            except (OverBudget, Unavailable) as e:
                logger.info("close look %s left: %s", lock_name, e)
            except Exception:
                logger.exception("close look %s stopped", lock_name)

    task = asyncio.get_running_loop().create_task(run())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return True


async def running(redis: Any, lock_name: str) -> bool:
    return bool(await redis.exists(f"close_look:{lock_name}"))


def _asked_key(lock_name: str) -> str:
    return f"close_look:asked:{lock_name}"


async def unanswered(redis: Any, lock_name: str) -> bool:
    """Whether a run with this name was asked for and, once none runs any more, gave no answer: it failed, or the server was
    restarted under it."""
    return bool(await redis.exists(_asked_key(lock_name)))


# --------------------------------------------------------------------------- one tower photo, start to finish

AUTO_PHOTOS = 12  # an inspection with at most this many photos is looked at whole; a larger one photo by photo


def facts_of(photo: Any, compass: Any) -> str:
    """The photo's own facts in words (taken when, camera heading and tilt, height), for the questions."""
    words = []
    if photo.taken_at:
        words.append(f"taken {photo.taken_at[:16].replace('T', ' ')} local time")
    if photo.gimbal_yaw is not None:
        words.append(f"camera heading {photo.gimbal_yaw % 360:.0f}° ({compass(photo.gimbal_yaw)})")
    if photo.gimbal_pitch is not None:
        words.append(f"tilted {abs(photo.gimbal_pitch):.0f}° down")
    if photo.relative_altitude_m is not None:
        words.append(f"{photo.relative_altitude_m:.0f} m above take-off")
    return ", ".join(words) or "no camera facts recorded"


async def keep_photo(redis: Any, s3: Any, bucket: str, project_id: str, layer_id: str, sha256: str,
                     read_picture: Any, facts: str, shown: Sequence[Shown], nouns: dict[str, str]) -> None:
    """Look at one tower photo now and keep the look and the count by masks, unless they are kept."""
    has_look = await load_photo(s3, bucket, project_id, layer_id, sha256) is not None
    has_count = await load_count(s3, bucket, project_id, layer_id, sha256) is not None
    if has_look and has_count:
        return
    picture = Image.fromarray(await read_picture())
    if not has_look:
        result = await look_at_photo(redis, picture, facts, shown, nouns)
        await s3.put_object(Bucket=bucket, Key=thumb_key(project_id, layer_id, sha256), Body=await asyncio.to_thread(jpeg, picture, THUMB_PX, 80),
                            ContentType="image/jpeg")
        await s3.put_object(Bucket=bucket, Key=photo_key(project_id, layer_id, sha256),
                            Body=json.dumps(result).encode(), ContentType="application/json")
    if not has_count and shown:
        counted = await count_by_masks(redis, picture, shown)
        await s3.put_object(Bucket=bucket, Key=count_key(project_id, layer_id, sha256),
                            Body=json.dumps(counted).encode(), ContentType="application/json")


async def ensure_photo(redis: Any, s3: Any, bucket: str, project_id: str, layer_id: str, sha256: str,
                       read_picture: Any, facts: str, shown: Sequence[Shown], nouns: dict[str, str]) -> bool:
    """Look at one tower photo in the background unless its look is kept (or one runs). True while one runs."""
    if not enabled() or (await load_photo(s3, bucket, project_id, layer_id, sha256) is not None
                         and (not shown or await load_count(s3, bucket, project_id, layer_id, sha256) is not None)):
        return False
    return await run_once(redis, f"photo:{project_id}:{layer_id}:{sha256}",
                          lambda: keep_photo(redis, s3, bucket, project_id, layer_id, sha256, read_picture, facts,
                                             shown, nouns))


async def ensure_raster(redis: Any, s3: Any, bucket: str, cog_key: str, cog_url: str, place: str,
                        project_id: Optional[str] = None, crops: Sequence[str] = ()) -> bool:
    """Look at an orthomosaic in the background unless its look is kept (or one runs). True while one runs. With
    `crops`, what people named in `project_id`, the look is told them and kept for that project."""
    if not enabled():
        return False
    if await load_raster(s3, bucket, cog_key, project_id) is not None:
        return False

    async def work() -> None:
        if await load_raster(s3, bucket, cog_key, project_id) is not None:
            return
        result = await look_at_raster(redis, s3, bucket, cog_key, cog_url, place, project_id, crops)
        await s3.put_object(Bucket=bucket, Key=f"{raster_key(cog_key, project_id)}/look.json", Body=json.dumps(result).encode(),
                            ContentType="application/json")

    return await run_once(redis, f"raster:{raster_key(cog_key, project_id)}", work)

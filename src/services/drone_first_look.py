"""Drone first look: when an RGB orthophoto finishes processing, Sage posts a short summary in the chat.

Nobody has to ask. The message says where the photo is, how big it is, how
green the field looks, and which part looks weakest, in the words of the
reader (farmer, insurer, agronomist or scientist; see insurance_engine
resolve_audience). Everything here is measured, not generated: one read of
the processed image at about 1024 pixels on the long side, GRVI per pixel
(src.services.grvi), and a 3 x 3 grid of the image (north-west ... south-east)
to say where the low-green pixels are. No LLM call, so uploads do not spend
the free model's daily requests.

Honest limits, said in the message: RGB has no near-infrared band, so this is
greenness, not crop health; roads, paths and roofs are "not green" too.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from dataclasses import dataclass, field
from typing import Any, Optional

import h3
import numpy as np
import rasterio
from rasterio.enums import Resampling

from src.services.grvi import LOW_GREEN, grvi, grvi_verdict, warm_light
from src.services import industry, photo_bands
from src.services.h3_admin_index import admin_units_for_hexagon
from src.services.insurance_engine import resolve_audience
from src.structures import get_async_db_connection
from src.utils import get_async_s3_client, get_bucket_name

logger = logging.getLogger(__name__)

ZONES = (
    ("north-west", "north", "north-east"),
    ("west", "centre", "east"),
    ("south-west", "south", "south-east"),
)
SAMPLE_LONG_SIDE = 1024
MIN_ZONE_VALID = 0.05  # a zone with fewer valid pixels than this share is not judged
HOTSPOT_MARGIN = 0.15  # a zone stands out when its low-green share exceeds the field's by this much
HEALTH_MIN_ZONE_VALID = 0.5  # a zone that is mostly empty photo edge is not compared with the others
HEALTH_ZONE_GAP = 0.10  # zones are said to differ in NDVI only past this gap; a choice, not yet tested
HOTSPOT_MIN = 0.30  # ... and at least this share of it is low green


@dataclass(frozen=True)
class Zone:
    name: str
    low_share: float  # share of the zone's valid pixels below LOW_GREEN
    valid_share: float  # share of the zone that is image (not nodata)


@dataclass(frozen=True)
class Greenness:
    mean: float
    p10: float
    p90: float
    low_share: float
    valid_pct: float
    zones: list[Zone]
    sample_shape: tuple[int, int]

    @property
    def hotspots(self) -> list[Zone]:
        """Up to two zones clearly less green than the field as a whole, worst first."""
        cut = max(self.low_share + HOTSPOT_MARGIN, HOTSPOT_MIN)
        weak = [z for z in self.zones if z.valid_share >= MIN_ZONE_VALID and z.low_share >= cut]
        return sorted(weak, key=lambda z: z.low_share, reverse=True)[:2]

    @property
    def greenest(self) -> Optional[Zone]:
        """The zone clearly greener than the field as a whole, if one is."""
        good = [z for z in self.zones
                if z.valid_share >= MIN_ZONE_VALID and z.low_share <= self.low_share - HOTSPOT_MARGIN]
        return min(good, key=lambda z: z.low_share) if good else None

    @property
    def uniform(self) -> bool:
        return self.p90 - self.p10 <= 0.15


@dataclass(frozen=True)
class Health:
    """Indices a near-infrared band allows, as the file gives them (not checked for calibration)."""
    ndvi_mean: float
    ndvi_p10: float
    ndvi_p90: float
    ndre_mean: Optional[float]  # None when the photo has no red-edge band
    zones: tuple[tuple[str, float], ...]  # (zone name, mean NDVI) for zones at least half image
    reflectance: bool = True  # False: raw camera counts, so only the order of the zones means something

    @property
    def lowest(self) -> Optional[tuple[str, float]]:
        """The zone with the lowest NDVI, when at least three zones are judged and they differ by HEALTH_ZONE_GAP."""
        if len(self.zones) < 3:
            return None
        low, high = min(self.zones, key=lambda z: z[1]), max(self.zones, key=lambda z: z[1])
        return low if high[1] - low[1] >= HEALTH_ZONE_GAP else None


@dataclass(frozen=True)
class FirstLook:
    layer_name: str
    place: Optional[str]
    area_ha: Optional[float]
    resolution_cm: Optional[float]
    green: Greenness
    verdict: str = field(init=False)
    verdict_message: str = field(init=False)
    bands: photo_bands.Bands = photo_bands.Bands()  # which band is which, as the file says
    health: Optional[Health] = None  # only from a photo with a near-infrared band
    warm_light: bool = False  # taken in golden sun: its colours do not tell crop from soil (grvi.warm_light)

    def __post_init__(self) -> None:
        level, message = grvi_verdict(self.green.mean)
        object.__setattr__(self, "verdict", level)
        object.__setattr__(self, "verdict_message", message)


def measure_health(nir: Any, red: Any, red_edge: Any = None, trusted_scale: bool = True) -> Optional[Health]:
    """NDVI (and NDRE when the photo has a red-edge band) for the whole image and per 3 x 3 zone; None when no
    pixel is valid. The numbers are as the file gives them: no check that it was calibrated to reflectance."""
    v = photo_bands.ndvi(nir, red)
    valid = ~np.isnan(v)
    if not valid.any():
        return None
    rows, cols = v.shape
    zones = []
    for i, names in enumerate(ZONES):
        for j, name in enumerate(names):
            block = v[i * rows // 3:(i + 1) * rows // 3, j * cols // 3:(j + 1) * cols // 3]
            block_valid = ~np.isnan(block)
            if block.size and block_valid.sum() / block.size >= HEALTH_MIN_ZONE_VALID:
                zones.append((name, float(block[block_valid].mean())))
    ndre_mean = None
    if red_edge is not None:
        e = photo_bands.ndre(nir, red_edge)
        if (~np.isnan(e)).any():
            ndre_mean = float(np.nanmean(e))
    values = v[valid]
    return Health(ndvi_mean=float(values.mean()), ndvi_p10=float(np.percentile(values, 10)),
                  ndvi_p90=float(np.percentile(values, 90)), ndre_mean=ndre_mean, zones=tuple(zones),
                  reflectance=trusted_scale and photo_bands.looks_like_reflectance(
                      nir, red, *([] if red_edge is None else [red_edge])))


def measure_greenness(red: Any, green: Any) -> Optional[Greenness]:
    """GRVI statistics for the whole image and per 3 x 3 zone; None when no pixel is valid."""
    g = grvi(red, green)
    valid = ~np.isnan(g)
    if not valid.any():
        return None
    values = g[valid]
    rows, cols = g.shape
    zones = []
    for i, names in enumerate(ZONES):
        for j, name in enumerate(names):
            block = g[i * rows // 3:(i + 1) * rows // 3, j * cols // 3:(j + 1) * cols // 3]
            block_valid = ~np.isnan(block)
            n = int(block_valid.sum())
            zones.append(Zone(
                name=name,
                low_share=float((block[block_valid] < LOW_GREEN).sum() / n) if n else 0.0,
                valid_share=n / block.size if block.size else 0.0,
            ))
    return Greenness(
        mean=float(values.mean()),
        p10=float(np.percentile(values, 10)),
        p90=float(np.percentile(values, 90)),
        low_share=float((values < LOW_GREEN).sum() / values.size),
        valid_pct=100.0 * values.size / g.size,
        zones=zones,
        sample_shape=(rows, cols),
    )


def place_name(units: dict[str, list[dict[str, Any]]]) -> Optional[str]:
    """'Kabarama cell, Ruhango sector, Ruhango district' from h3_admin_index units (largest overlap first)."""
    parts = [f"{units[level][0]['name']} {level}" for level in ("cell", "sector", "district") if units.get(level)]
    return ", ".join(parts) or None


# ---------------------------------------------------------------------------
# The message, per reader
# ---------------------------------------------------------------------------

_PLAIN_VERDICT = {
    "lush_canopy": "very green and dense",
    "healthy_canopy": "green and healthy",
    "moderate_canopy": "only moderately green (a young crop, or some stress)",
    "sparse_or_stressed": "thin or stressed",
    "bare_or_dry": "mostly bare or dry",
}


def _zones_text(zones: list[Zone]) -> str:
    return " and ".join(z.name for z in zones)


FIELD_MAX_HA = 10.0  # above this the photo shows an area with several fields, not one field


def _subject(look: FirstLook) -> str:
    return "field" if look.area_ha is not None and look.area_ha <= FIELD_MAX_HA else "area"


def _where(look: FirstLook) -> str:
    bits = [look.place or "your area"]
    if look.area_ha is not None:
        bits.append(f"about {look.area_ha:.1f} ha")
    return ", ".join(bits)


AS_THE_FILE_GIVES_IT = ("The index is as the file gives it: compare parts of this photo with each other, not with "
                        "another day's photo.")


def health_said(health: Health, technical: bool = False) -> str:
    """One sentence on the near-infrared indices of a photo, with no verdict: no cut-off has been tested. A photo
    of raw camera counts gets no number, only which part is lowest (that order does not depend on calibration)."""
    low = health.lowest
    if not health.reflectance:
        where = (f"the {low[0]} has the lowest health index (NDVI) on this photo" if low
                 else "no part of this photo stands out on the health index (NDVI)")
        return (f"From the near-infrared band, {where}. The file holds raw camera values, not calibrated ones, so "
                "Ingabe gives no index number.")
    if technical:
        ndre = f"; NDRE mean {health.ndre_mean:.3f}" if health.ndre_mean is not None else ""
        where = f"; lowest zone: {low[0]} {low[1]:.3f}" if low else "; no zone stands out"
        return (f"NDVI: mean {health.ndvi_mean:.3f}, p10 to p90 {health.ndvi_p10:.3f} to {health.ndvi_p90:.3f}"
                f"{ndre}{where}. Read as reflectance because the values are decimals from 0 to 1; not checked "
                "against a calibration panel.")
    where = f" The {low[0]} is lowest, at {low[1]:.2f}." if low else " No part stands out."
    return (f"The near-infrared band gives a health index (NDVI) of {health.ndvi_mean:.2f} across the photo."
            f"{where} {AS_THE_FILE_GIVES_IT}")


WARM_LIGHT_SAID = ("The photo was taken in warm, low sun, which reddens leaves until they look like soil, so its colours do "
                   "not tell green from bare ground.")


def compose(look: FirstLook, audience: str) -> str:
    """The chat message for one reader. Pure: everything comes from `look`."""
    if look.warm_light:
        return "\n\n".join([
            f"**Your drone photo is ready**: {_where(look)}.", WARM_LIGHT_SAID,
            *([health_said(look.health, technical=audience in ("agronomist", "scientist"))] if look.health else []),
            'You can ask me: "How many plots are on this photo, and how big are they?" · "Has it rained enough here?"'])
    g = look.green
    hot = g.hotspots
    pct_low = round(100 * g.low_share)
    res = f"{look.resolution_cm:.0f} cm per pixel" if look.resolution_cm else None

    subject = _subject(look)
    best = g.greenest
    if audience == "farmer":
        lines = [f"**Your drone photo is ready**: {_where(look)}.",
                 f"Most of the {subject} looks {_PLAIN_VERDICT[look.verdict]}."]
        if hot:
            part = "part looks" if len(hot) == 1 else "parts look"
            lines.append(f"The **{_zones_text(hot)}** {part} less green than the rest. "
                         "Walk there first: check for pests, disease, missing plants or dry soil.")
        elif g.uniform:
            lines.append(f"The {subject} looks even; no part stands out.")
        else:
            lines.append(f"Green and less-green patches are mixed all over the {subject}; no single part is worse "
                         "than the others.")
        if best and best not in hot:
            lines.append(f"The **{best.name}** part is the greenest.")
        if look.health:
            lines.append(health_said(look.health))
        lines.append("_The greenness comes from the colours in the photo. Roads, paths and roofs also count as not green._"
                     if look.health else
                     "_This comes from the colours in the photo. Roads, paths and roofs also count as not green._")
        first = '"Show me the weak part on the map"' if hot else '"Show me the greenest and the weakest patches"'
        lines.append(f'You can ask me: {first} · "Has it rained enough here?" · '
                     '"How does it compare with my last photo?"')
        return "\n\n".join(lines)

    if audience == "insurance":
        head = " · ".join(b for b in [look.place, f"{look.area_ha:.1f} ha" if look.area_ha else None, res] if b)
        where = f", concentrated in the {_zones_text(hot)}" if hot else f", spread across the {subject}"
        return "\n\n".join([
            f"**Drone orthophoto received**: {head}.",
            f"Visible greenness: {_PLAIN_VERDICT[look.verdict]}. "
            f"**{pct_low}%** of the photographed area is low-green (possible damage, bare ground or non-crop){where}.",
            *([health_said(look.health), "_Not a loss assessment. Confirm on the ground before a claim decision._"]
              if look.health else
              ["_Not a loss assessment: colour only (RGB, no infrared). Confirm on the ground or with a "
               "multispectral flight before a claim decision._"]),
            'You can ask me: "Show the low-green area on the map" · "Compare with the previous flight" · '
            '"Rain in this area since planting"',
        ])

    zone_detail = ", ".join(f"{z.name} {round(100 * z.low_share)}%" for z in hot) if hot else "no zone stands out"
    if best:
        zone_detail += f"; greenest: {best.name} {round(100 * best.low_share)}%"
    lines = [
        f"**Drone orthophoto ready**: {_where(look)}" + (f" at {res}." if res else "."),
        f"- Canopy greenness (GRVI, RGB only): mean {g.mean:.3f}, p10 to p90 {g.p10:.3f} to {g.p90:.3f}. "
        f"{look.verdict_message}",
        f"- Low-green share (GRVI < {LOW_GREEN}): {pct_low}% overall; highest: {zone_detail}.",
        f"- Uniformity: {'fairly uniform' if g.uniform else 'patchy (some areas clearly greener than others)'}.",
        *([f"- {health_said(look.health, technical=True)}", "_Roads, paths and roofs read as low-green._"]
          if look.health else
          ["_GRVI is about 70% as informative as NDVI for canopy stress; a multispectral (NIR) flight gives a "
           "firmer answer. Roads, paths and roofs read as low-green._"]),
    ]
    if audience == "scientist":
        rows, cols = g.sample_shape
        lines.append(
            f"Method: GRVI = (G - R) / (G + R) on bands {look.bands.green} and {look.bands.red} of the processed COG, read at {cols} x {rows} px "
            f"(average resampling, nodata masked; {g.valid_pct:.0f}% valid). Zones: 3 x 3 grid of the image; a zone "
            f"is flagged when its low-green share is at least {round(100 * HOTSPOT_MIN)}% and "
            f"{round(100 * HOTSPOT_MARGIN)} points above the field's."
        )
    lines.append('You can ask me: "Map the stress zones" · "Compare with satellite NDVI for this field" · '
                 '"What growth stage should the crop be at?"')
    return "\n".join(lines[:1]) + "\n\n" + "\n".join(lines[1:])


# ---------------------------------------------------------------------------
# Reading the layer and posting the message
# ---------------------------------------------------------------------------

def _resolution_cm(ds: Any, lat: float) -> Optional[float]:
    size = abs(ds.res[0])
    crs = ds.crs
    if crs is None:
        return None
    if crs.is_geographic:
        return size * 111_320 * math.cos(math.radians(lat)) * 100
    if crs.to_epsg() == 3857:  # web mercator metres shrink by cos(latitude) on the ground
        return size * math.cos(math.radians(lat)) * 100
    return size * 100


def _bbox_area_ha(bounds: list[float]) -> float:
    west, south, east, north = bounds
    lat = (south + north) / 2
    return (north - south) * 111.32 * (east - west) * 111.32 * math.cos(math.radians(lat)) * 100


async def look_at_layer(conn: Any, layer: dict[str, Any], cog_url: str) -> Optional[FirstLook]:
    """FirstLook for an RGB raster layer row (layer_id, name, bounds, metadata); None if not RGB or empty."""
    metadata = layer["metadata"]
    if (metadata.get("band_count") or 0) < 3:
        return None
    bounds = layer["bounds"]
    lat = (bounds[1] + bounds[3]) / 2 if bounds else 0.0

    def read() -> tuple[Optional[Greenness], Optional[float], photo_bands.Bands, Optional[Health], bool]:
        with rasterio.open(cog_url) as ds:
            bands = photo_bands.of(ds)
            if bands.red is None or bands.green is None:
                return None, None, bands, None, False
            factor = max(1, max(ds.width, ds.height) // SAMPLE_LONG_SIDE)
            shape = (max(1, ds.height // factor), max(1, ds.width // factor))

            def band(number: int) -> Any:  # on the scale the file states for it, as field_health reads it
                return photo_bands.on_its_scale(
                    ds, number, ds.read(number, out_shape=shape, resampling=Resampling.average, masked=True))

            red = band(bands.red)
            health = None
            if bands.nir is not None:
                health = measure_health(band(bands.nir), red, band(bands.red_edge) if bands.red_edge else None,
                                        trusted_scale=photo_bands.scale_is_trusted(ds, bands.nir)
                                        and photo_bands.scale_is_trusted(ds, bands.red))
            green = band(bands.green)
            warm = bands.blue is not None and warm_light(red, green, band(bands.blue))
            return measure_greenness(red, green), _resolution_cm(ds, lat), bands, health, warm

    greenness, resolution_cm, bands, health, warm = await asyncio.wait_for(asyncio.to_thread(read), timeout=120)
    if greenness is None:
        if bands.kind == photo_bands.UNKNOWN:
            logger.info("first look: layer %s does not say which band is which; nothing measured", layer["layer_id"])
        return None
    place = None
    if bounds:
        try:
            cell = h3.latlng_to_cell(lat, (bounds[0] + bounds[2]) / 2, 9)
            place = place_name((await admin_units_for_hexagon(conn, cell))["units"])
        except Exception:  # noqa: BLE001 - outside Rwanda or index not built: the message just says "your area"
            logger.info("first look: no admin names for layer %s", layer["layer_id"], exc_info=True)
    area_ha = round(_bbox_area_ha(bounds) * greenness.valid_pct / 100, 1) if bounds else None
    return FirstLook(layer_name=layer["name"], place=place, area_ha=area_ha,
                     resolution_cm=resolution_cm, green=greenness, bands=bands, health=health, warm_light=warm)


async def conversation_for_upload(conn: Any, project_id: str, user_id: str, requested: Optional[int],
                                  title: str) -> int:
    """The chat the first look goes to: the one open at upload, else the latest, else a new one."""
    if requested is not None:
        ok = await conn.fetchval(
            "SELECT id FROM conversations WHERE id = $1 AND project_id = $2 AND owner_uuid = $3 "
            "AND soft_deleted_at IS NULL", requested, project_id, user_id)
        if ok is not None:
            return int(ok)
    latest = await conn.fetchval(
        "SELECT id FROM conversations WHERE project_id = $1 AND owner_uuid = $2 AND soft_deleted_at IS NULL "
        "ORDER BY updated_at DESC NULLS LAST, id DESC LIMIT 1", project_id, user_id)
    if latest is not None:
        return int(latest)
    return int(await conn.fetchval(
        "INSERT INTO conversations (project_id, owner_uuid, title) VALUES ($1, $2, $3) RETURNING id",
        project_id, user_id, title))


async def post_first_look(layer_id: str, map_id: str, user_id: str, partner_id: Optional[str],
                          conversation_id: int, wait_s: int = 600) -> Optional[str]:
    """Background task after the COG step: post the first look into the chat. Returns the text, or None.

    Never raises: a failed first look must not disturb the upload. Only agriculture projects get it (it talks
    about green cover and plots); other industries get their own when it is built.
    """
    try:
        async with get_async_db_connection() as conn:
            project_industry = await industry.industry_of_map(conn, map_id)
        if not industry.available("drone_first_look", project_industry):
            logger.info("first look skipped for %s: %s project", layer_id, project_industry)
            return None
        layer = None
        for _ in range(max(1, wait_s // 15)):
            async with get_async_db_connection() as conn:
                row = await conn.fetchrow(
                    "SELECT layer_id, name, type, bounds, metadata FROM map_layers WHERE layer_id = $1", layer_id)
            if row is None or row["type"] != "raster":
                return None
            metadata = row["metadata"] if isinstance(row["metadata"], dict) else json.loads(row["metadata"] or "{}")
            status = metadata.get("cog_status")
            if status == "ready" and metadata.get("cog_key"):
                layer = {**dict(row), "metadata": metadata}
                break
            if status == "failed":
                return None
            await asyncio.sleep(15)
        if layer is None:
            logger.info("first look: COG for %s not ready in time", layer_id)
            return None

        s3 = await get_async_s3_client()
        cog_url = await s3.generate_presigned_url(
            "get_object", Params={"Bucket": get_bucket_name(), "Key": layer["metadata"]["cog_key"]}, ExpiresIn=900)
        async with get_async_db_connection() as conn:
            look = await look_at_layer(conn, layer, cog_url)
            if look is None:
                return None
            audience = await resolve_audience(conn, None, user_id, partner_id)
            text = compose(look, audience)
            await conn.execute(
                "INSERT INTO chat_completion_messages (map_id, sender_id, message_json, conversation_id) "
                "VALUES ($1, $2, $3, $4)",
                map_id, user_id, json.dumps({"role": "assistant", "content": text}), conversation_id)
            await conn.execute("UPDATE conversations SET updated_at = CURRENT_TIMESTAMP WHERE id = $1",
                               conversation_id)
        logger.info("first look posted for %s (%s, %s)", layer_id, audience, look.verdict)
        return text
    except Exception:  # noqa: BLE001 - logged; the upload itself already succeeded
        logger.exception("first look failed for layer %s", layer_id)
        return None

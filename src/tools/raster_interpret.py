"""Tier 2 semantic tools — turn pixel numbers into farmer-language verdicts.

Composes:
  - describe_user_raster (raster_query.py): metadata + sanity check
  - compute_zonal_stats  (raster_query.py): mean/std/percentiles over polygon
  - dssat_service crop calendar: maps capture date → growth stage
  - NDVI threshold table (this file): expected NDVI per crop per stage

The threshold values are starting points from agricultural literature (FAO crop
calendars, regional studies). They will need Rwanda-specific calibration as we
collect ground truth from BK Insurance adjudications. NDVI ranges are quite
robust across regions for the same crop+stage, but absolute thresholds may
shift for high-altitude or peri-equatorial conditions.
"""

import asyncio
import json
import logging
from datetime import date, timedelta
from typing import Any, Dict, List, Mapping, Optional, Tuple

from pydantic import BaseModel, Field

from src.services import field_flights, flight_change, rain_verdict
from src.services.crop_calendar import CROP_CALENDARS as _CROP_CALENDARS, detect_current_season
from src.services.crop_stages import stage_from_dap
from src.time_limit import within
from src.tools import chat_layers
from src.tools.pyd import IngabeToolCallMetaArgs
from src.tools.raster_query import (
    describe_user_raster,
    DescribeUserRasterArgs,
    compute_zonal_stats,
    ComputeZonalStatsArgs,
)

logger = logging.getLogger(__name__)


# Healthy NDVI ranges per crop per stage. Ranges are (low, high) — within
# the band is "healthy", below low is stress, above high is exceptional growth.
NDVI_HEALTH_RANGES: Dict[str, Dict[str, Tuple[float, float]]] = {
    "maize": {
        "planting":   (0.10, 0.30),
        "vegetative": (0.45, 0.70),
        "flowering":  (0.65, 0.85),
        "grain_fill": (0.55, 0.78),
        "maturity":   (0.30, 0.55),
    },
    "beans": {
        "planting":   (0.10, 0.28),
        "vegetative": (0.40, 0.65),
        "flowering":  (0.55, 0.75),
        "pod_fill":   (0.45, 0.70),
        "maturity":   (0.25, 0.50),
    },
    "rice": {
        "planting":   (0.15, 0.35),
        "vegetative": (0.45, 0.70),
        "flowering":  (0.65, 0.85),
        "grain_fill": (0.55, 0.78),
        "maturity":   (0.30, 0.55),
    },
    "sorghum": {
        "planting":   (0.10, 0.28),
        "vegetative": (0.40, 0.65),
        "flowering":  (0.55, 0.78),
        "grain_fill": (0.45, 0.72),
        "maturity":   (0.25, 0.50),
    },
    "wheat": {
        "planting":   (0.10, 0.28),
        "vegetative": (0.40, 0.65),
        "flowering":  (0.55, 0.78),
        "grain_fill": (0.45, 0.70),
        "maturity":   (0.25, 0.50),
    },
    "_default": {
        "_any": (0.40, 0.70),
    },
}


def _verdict_from_ndvi(
    mean_ndvi: float, healthy_low: float, healthy_high: float
) -> Dict[str, Any]:
    """Map mean NDVI vs the expected healthy range into a verdict label."""
    if mean_ndvi >= healthy_high:
        return {
            "level": "exceptional",
            "message": (
                f"NDVI {mean_ndvi:.2f} is above the typical healthy range "
                f"({healthy_low:.2f}-{healthy_high:.2f}) for this crop at this stage. "
                f"Vigorous canopy."
            ),
        }
    if mean_ndvi >= healthy_low:
        return {
            "level": "healthy",
            "message": (
                f"NDVI {mean_ndvi:.2f} is within the healthy range "
                f"({healthy_low:.2f}-{healthy_high:.2f}) for this crop at this stage."
            ),
        }
    deficit = healthy_low - mean_ndvi
    if deficit < 0.10:
        return {
            "level": "moderate_stress",
            "message": (
                f"NDVI {mean_ndvi:.2f} is below the healthy range "
                f"({healthy_low:.2f}-{healthy_high:.2f}). Moderate stress — "
                f"approximately {deficit*100:.0f}% below the lower bound."
            ),
        }
    return {
        "level": "severe_stress",
        "message": (
            f"NDVI {mean_ndvi:.2f} is well below the healthy range "
            f"({healthy_low:.2f}-{healthy_high:.2f}). Severe stress."
        ),
    }


def _action_for(level: str, stats: Dict[str, Any]) -> str:
    spread = stats.get("p90", 0) - stats.get("p10", 0)
    heterogeneous = spread > 0.15
    spread_note = (
        " The field looks heterogeneous (some patches noticeably worse than others) — "
        "investigate spatial pattern with find_stress_zones."
        if heterogeneous
        else " The field looks fairly uniform."
    )
    base = {
        "exceptional": "Field is performing above expected for this stage. Continue current management.",
        "healthy": "Field is on track. No action needed beyond routine monitoring.",
        "moderate_stress": (
            "Inspect the field within 1-2 days. Check soil moisture, recent weather, and "
            "any visible damage."
        ),
        "severe_stress": (
            "Severe stress — site visit recommended within 24-48 hours. Consider "
            "supplemental irrigation, pest/disease inspection, or other interventions. "
            "If insured, this may approach or breach the trigger threshold."
        ),
    }
    return base.get(level, "Monitor.") + spread_note


class InterpretRasterHealthArgs(BaseModel):
    layer_id: str = Field(
        ...,
        description="The layer_id of the user-uploaded NDVI raster (drone export, computed NDVI from satellite, etc.).",
    )
    crop: str = Field(
        ...,
        description=(
            "The crop in the field. Supported: 'maize', 'beans', 'rice', 'sorghum', "
            "'wheat'. Pass 'unknown' if the user hasn't specified — defaults will be used."
        ),
    )
    band: int = Field(
        ...,
        description=(
            "Which band of the raster contains NDVI (1-indexed). For typical drone exports "
            "with 4 bands [R, NDVI, NDRE, alpha], use band=2. For dedicated single-band "
            "NDVI rasters, use band=1. Default to 1 if uncertain."
        ),
    )
    polygon_geojson: str = Field(
        ...,
        description=(
            "GeoJSON Polygon string defining the field boundary, OR empty string '' to "
            "evaluate the whole raster."
        ),
    )
    captured_date: str = Field(
        ...,
        description=(
            "Date the imagery was captured, YYYY-MM-DD format. Pass empty string '' if "
            "unknown — today's date will be used as an approximation (less accurate for "
            "growth-stage inference)."
        ),
    )


@chat_layers.tells_the_day
async def interpret_raster_health(
    args: InterpretRasterHealthArgs, meta: IngabeToolCallMetaArgs
) -> dict:
    """Interpret pixel data from a user-uploaded NDVI raster as a farmer-language verdict on field health, given a crop type, growth stage, and field polygon. Composes describe_user_raster (for metadata + CRS sanity) plus compute_zonal_stats (for pixel statistics) plus the agricultural crop calendar (to map capture date to growth stage) plus a curated NDVI threshold table (to convert numbers to verdicts). Returns a verdict (exceptional / healthy / moderate_stress / severe_stress) plus evidence and recommended action — NOT raw band statistics. ALWAYS use this when the user asks about the health of a field they have a drone NDVI or NDVI raster for. Do NOT use for satellite-only questions (use get_field_health for those)."""
    desc = await describe_user_raster(
        DescribeUserRasterArgs(layer_id=args.layer_id), meta
    )
    if "error" in desc:
        return desc

    # Type guard: refuse if the raster is not NDVI-shaped or multispectral.
    raster_type = desc.get("raster_type")
    if raster_type in ("rgb_visual", "dem"):
        return {
            "error": "wrong_raster_type",
            "message": (
                f"'{desc['name']}' is a {raster_type} raster — true NDVI cannot be derived "
                f"from it (no NIR band). Use analyze_rgb_field instead for visual greenness "
                f"and field-coverage analysis, or upload an NDVI raster (single-band float, "
                f"or 4-band drone export with NDVI in band 2) for true health analysis."
            ),
            "raster_type": raster_type,
            "recommended_tool": "analyze_rgb_field" if raster_type == "rgb_visual" else "compute_zonal_stats",
        }

    stats = await compute_zonal_stats(
        ComputeZonalStatsArgs(
            layer_id=args.layer_id,
            polygon_geojson=args.polygon_geojson,
            band=args.band,
        ),
        meta,
    )
    if "error" in stats:
        return {"error": f"Could not compute pixel stats: {stats['error']}"}

    mean_ndvi = stats["mean"]

    # Auto-rescale if the band is uint8-packed NDVI (common drone format).
    # Pattern: NDVI_byte = (NDVI_float + 1) * 127.5  →  decode to [-1, 1].
    looks_like_uint8_packed = (
        50 <= mean_ndvi <= 200
        and stats["max"] <= 255
        and stats["min"] >= 0
        and abs(mean_ndvi) > 1.5
    )
    if looks_like_uint8_packed:
        original_uint8_mean = mean_ndvi
        mean_ndvi = (mean_ndvi / 127.5) - 1.0
        stats = {
            **stats,
            "mean": round(mean_ndvi, 4),
            "min": round((stats["min"] / 127.5) - 1.0, 4),
            "max": round((stats["max"] / 127.5) - 1.0, 4),
            "p10": round((stats["p10"] / 127.5) - 1.0, 4),
            "p50": round((stats["p50"] / 127.5) - 1.0, 4),
            "p90": round((stats["p90"] / 127.5) - 1.0, 4),
            "_uint8_rescaled_from": round(original_uint8_mean, 1),
        }

    # Final NDVI plausibility check
    if not (-1.5 <= mean_ndvi <= 1.5):
        return {
            "error": "values_outside_ndvi_range",
            "message": (
                f"After rescaling attempts, the mean value {mean_ndvi:.2f} is still "
                f"outside the plausible NDVI range [-1, 1]. Band {args.band} of "
                f"'{desc['name']}' is probably not NDVI. Use describe_user_raster to "
                f"inspect band layout or compute_zonal_stats for raw numbers."
            ),
            "observed_mean": mean_ndvi,
            "raster_type": raster_type,
        }

    flown = _flight_day(args.captured_date, desc)
    stage, dap, season = _stage_on(args.crop, flown) if flown else ("_any", None, None)
    healthy_low, healthy_high = _healthy(args.crop, stage)

    verdict = _verdict_from_ndvi(mean_ndvi, healthy_low, healthy_high)
    recommended = _action_for(verdict["level"], stats)

    response = {
        "verdict": verdict["level"],
        "message": verdict["message"],
        "recommended_action": recommended,
        "evidence": {
            "layer_name": desc["name"],
            "area_analyzed_ha": desc.get("area_ha"),
            "flown_on": flown.isoformat() if flown else
            "not known: the values are held against a wide range for any crop and stage. Say so, and ask for the day.",
            "crop": args.crop,
            "season": season,
            "growth_stage": stage,
            "days_after_planting": dap,
            "expected_healthy_ndvi_range": [healthy_low, healthy_high],
            "observed_ndvi_mean": mean_ndvi,
            "observed_ndvi_min": stats["min"],
            "observed_ndvi_max": stats["max"],
            "observed_ndvi_p10": stats["p10"],
            "observed_ndvi_p90": stats["p90"],
            "spread_p10_to_p90": round(stats["p90"] - stats["p10"], 4),
            "valid_pixel_pct": stats["valid_pixel_pct"],
            "polygon_used": stats["polygon_used"],
        },
    }

    if args.crop not in _CROP_CALENDARS and args.crop != "unknown":
        response["evidence"]["note"] = (
            f"Crop '{args.crop}' is not in the supported crop calendar — used "
            f"generic NDVI thresholds. Verdict accuracy is reduced."
        )

    if desc.get("sanity_warning"):
        response["sanity_warning"] = desc["sanity_warning"]

    # Surface a paintable view of the analyzed NDVI band itself, in addition to
    # the verdict polygon. describe_user_raster already surfaces a safe local
    # COG reference, so Sage doesn't have to round-trip another tool.
    try:
        cog_url = desc.get("displayable_cog_url")
        if cog_url and desc.get("bounds_wgs84"):
            west, south, east, north = desc["bounds_wgs84"]
            response["displayable_layers"] = [{
                "asset_url": cog_url,
                "style_hint": "ndvi_band",
                "bbox": f"{west},{south},{east},{north}",
                "band_index": args.band,
                "layer_name": f"{desc['name']} — NDVI (band {args.band})",
            }]
    except Exception:
        logger.debug("displayable_layers build skipped for interpret_raster_health", exc_info=True)

    # Build displayable_geojson tagging the field polygon with ndvi_mean + verdict
    # so Sage can paint the field with the field_health style preset.
    try:
        if args.polygon_geojson and args.polygon_geojson.strip():
            from shapely.geometry import shape as _shape
            geom = json.loads(args.polygon_geojson)
            if isinstance(geom, dict) and geom.get("type") in ("Polygon", "MultiPolygon"):
                feature = {
                    "type": "Feature",
                    "geometry": geom,
                    "properties": {
                        "ndvi_mean": mean_ndvi,
                        "verdict": verdict["level"],
                        "crop": args.crop,
                        "growth_stage": stage,
                    },
                }
                fc = {"type": "FeatureCollection", "features": [feature]}
                b = _shape(geom).bounds
                response["displayable_geojson"] = {
                    "geojson": fc,
                    "style_hint": "field_health",
                    "title": f"Field Health — {desc['name']} ({verdict['level']})",
                    "bbox": f"{b[0]},{b[1]},{b[2]},{b[3]}",
                }
    except Exception:
        logger.debug("displayable_geojson build skipped for interpret_raster_health", exc_info=True)

    # Append to Brain timeline so the verdict survives the conversation.
    try:
        from src.services.raster_brain_link import record_raster_analysis
        await record_raster_analysis(
            layer_id=args.layer_id,
            summary=(
                f"Health verdict: {verdict['level']}. "
                f"{args.crop} at {stage}, NDVI {mean_ndvi:.2f} "
                f"vs healthy {healthy_low:.2f}-{healthy_high:.2f}."
            ),
            source="interpret_raster_health",
            detail=json.dumps(response.get("evidence", {}), default=str)[:4000],
            owner_uuid=str(meta.user_uuid),
        )
    except Exception:
        logger.debug("Brain timeline write skipped for interpret_raster_health", exc_info=True)

    return response


# ── find_stress_zones ───────────────────────────────────────────────────────


class FindStressZonesArgs(BaseModel):
    layer_id: str = Field(
        ...,
        description="The layer_id of a user-uploaded NDVI raster (single-band float, or band 2 of a 4-band drone NDVI export).",
    )
    band: int = Field(
        ...,
        description="Which band contains NDVI (1-indexed). For single-band NDVI use 1; for typical 4-band drone NDVI export use 2.",
    )
    ndvi_threshold: float = Field(
        ...,
        description="Pixels with NDVI BELOW this threshold are considered stressed. Reasonable defaults: 0.30 for severe stress, 0.40 for moderate. For a vegetative-stage maize field expecting NDVI ~0.55-0.70, use 0.40 to flag clear stress patches.",
    )
    min_area_ha: float = Field(
        ...,
        description="Skip stress clusters smaller than this many hectares. Use 0.5 to filter out noise patches; use 0.1 for fine-grained analysis. Connected stress patches below this size are not reported.",
    )


@chat_layers.tells_the_day
async def find_stress_zones(
    args: FindStressZonesArgs, meta: IngabeToolCallMetaArgs
) -> dict:
    """Find connected clusters of low-NDVI pixels in a user-uploaded NDVI raster — the spatial answer to "where is the stress in my field?". Returns a list of stress zones with each zone's center coordinate, area in hectares, mean NDVI inside the cluster, and severity label (severe/moderate/mild). Refuses non-NDVI rasters with a pointer to the right tool. Useful for: locating drought patches, finding diseased zones, prioritizing field walks. For a single overall verdict use interpret_raster_health; for a histogram use get_value_distribution."""
    from src.utils import get_async_s3_client, get_bucket_name
    from src.tools.raster_query import (
        describe_user_raster,
        DescribeUserRasterArgs,
    )

    desc = await describe_user_raster(
        DescribeUserRasterArgs(layer_id=args.layer_id), meta
    )
    if "error" in desc:
        return desc

    raster_type = desc.get("raster_type")
    if raster_type in ("rgb_visual", "dem"):
        return {
            "error": "wrong_raster_type",
            "message": (
                f"'{desc['name']}' is a {raster_type} raster — true NDVI cannot "
                f"be derived from it. For RGB orthos use analyze_rgb_field "
                f"(GRVI-based stress detection)."
            ),
            "raster_type": raster_type,
            "recommended_tool": "analyze_rgb_field" if raster_type == "rgb_visual" else None,
        }

    row = (await chat_layers.read(meta, args.layer_id)).get(args.layer_id)
    if not row:
        return {"error": chat_layers.refused(args.layer_id)}

    metadata = (
        json.loads(row["metadata"])
        if isinstance(row["metadata"], str)
        else (dict(row["metadata"]) if row["metadata"] else {})
    )
    cog_key = metadata.get("cog_key") or row["s3_key"]
    if not cog_key:
        return {"error": "Layer has no COG yet — try again in a minute."}

    s3_client = await get_async_s3_client()
    bucket = get_bucket_name()
    cog_url = await s3_client.generate_presigned_url(
        "get_object",
        Params={"Bucket": bucket, "Key": cog_key},
        ExpiresIn=900,
    )

    import os as _os
    _os.environ.setdefault("GDAL_HTTP_UNSAFESSL", "YES")
    band = args.band
    ndvi_threshold = float(args.ndvi_threshold)
    min_area_ha = float(args.min_area_ha)

    def _compute() -> Dict[str, Any]:
        import numpy as np
        import rasterio
        from rasterio.enums import Resampling
        from scipy import ndimage

        with rasterio.open(cog_url) as ds:
            target_long = 1024
            long_native = max(ds.width, ds.height)
            ovr = max(1, long_native // target_long)
            out_h = max(1, ds.height // ovr)
            out_w = max(1, ds.width // ovr)
            arr = ds.read(
                band, out_shape=(out_h, out_w),
                resampling=Resampling.average, masked=True,
            )

            data = arr.data.astype("float32") if hasattr(arr, "data") else arr.astype("float32")

            # Auto-rescale uint8-packed NDVI [0,255] → [-1,1] if needed
            valid_for_check = data[~arr.mask] if hasattr(arr, "mask") else data.flatten()
            valid_for_check = valid_for_check[~np.isnan(valid_for_check)]
            if valid_for_check.size > 0 and valid_for_check.max() > 5 and valid_for_check.max() <= 255 and valid_for_check.min() >= 0:
                data = (data / 127.5) - 1.0

            invalid_mask = arr.mask if hasattr(arr, "mask") else np.isnan(data)
            stress_mask = (data < ndvi_threshold) & (~invalid_mask)
            if not stress_mask.any():
                return {
                    "stress_zones": [],
                    "total_stress_area_ha": 0.0,
                    "message": (
                        f"No stress detected — all {int((~invalid_mask).sum())} valid pixels "
                        f"have NDVI ≥ {ndvi_threshold}."
                    ),
                }

            # Connected components
            labeled, ncomponents = ndimage.label(stress_mask)
            if ncomponents == 0:
                return {"stress_zones": [], "total_stress_area_ha": 0.0}

            # Pixel area in m² from native bounds
            left, bottom, right, top = ds.bounds
            crs = ds.crs
            if crs and crs.is_projected:
                px_w_m = (right - left) / float(out_w)
                px_h_m = (top - bottom) / float(out_h)
            else:
                # WGS84 fallback (~1.5km × 0.9km drone field, equator-ish)
                center_lat = (bottom + top) / 2
                px_w_m = (right - left) * 111320.0 * abs(np.cos(np.radians(center_lat))) / float(out_w)
                px_h_m = (top - bottom) * 111320.0 / float(out_h)
            pixel_area_m2 = max(0.0001, abs(px_w_m * px_h_m))
            min_pixels = max(1, int((min_area_ha * 10000.0) / pixel_area_m2))

            zones: List[Dict[str, Any]] = []
            for cid in range(1, ncomponents + 1):
                cluster_mask = labeled == cid
                pixel_count = int(cluster_mask.sum())
                if pixel_count < min_pixels:
                    continue
                cluster_area_ha = round(pixel_count * pixel_area_m2 / 10000.0, 2)
                cluster_values = data[cluster_mask]
                cluster_mean = round(float(cluster_values.mean()), 4)
                cluster_min = round(float(cluster_values.min()), 4)

                # Center of cluster in pixel space → projected/WGS84
                rows_idx, cols_idx = np.where(cluster_mask)
                center_row = float(rows_idx.mean())
                center_col = float(cols_idx.mean())
                center_x = left + (center_col + 0.5) * px_w_m
                center_y = top - (center_row + 0.5) * px_h_m
                if crs and crs.is_projected:
                    from rasterio.warp import transform
                    lons, lats = transform(crs, "EPSG:4326", [center_x], [center_y])
                    center_lon, center_lat = lons[0], lats[0]
                else:
                    center_lon, center_lat = center_x, center_y

                if cluster_mean < 0.20:
                    severity = "severe"
                elif cluster_mean < ndvi_threshold:
                    severity = "moderate"
                else:
                    severity = "mild"

                zones.append({
                    "zone_id": cid,
                    "center_lon": round(center_lon, 6),
                    "center_lat": round(center_lat, 6),
                    "area_ha": cluster_area_ha,
                    "mean_ndvi": cluster_mean,
                    "min_ndvi": cluster_min,
                    "pixel_count": pixel_count,
                    "severity": severity,
                })

            zones.sort(key=lambda z: z["area_ha"], reverse=True)
            total_ha = round(sum(z["area_ha"] for z in zones), 2)
            return {
                "stress_zones": zones[:50],  # cap output at 50 zones
                "total_stress_area_ha": total_ha,
                "zone_count": len(zones),
                "min_pixels_per_zone": min_pixels,
                "pixel_area_m2": round(pixel_area_m2, 4),
            }

    try:
        result = await within(
            asyncio.get_running_loop().run_in_executor(None, _compute),
            timeout=90,
        )
        if "error" in result:
            return result
        response = {
            "layer_id": args.layer_id,
            "name": desc["name"],
            "ndvi_threshold": ndvi_threshold,
            "min_area_ha": min_area_ha,
            **result,
        }
        # Build displayable_geojson so Sage can paint the stress zones on the
        # map. We don't have polygon geometry from the connected-components
        # compute (only centroids + area), so buffer each center by its area
        # to make a small circular polygon that's good enough for visualization.
        try:
            import math as _math
            from shapely.geometry import Point as _Point, mapping as _mapping
            zones = result.get("stress_zones", [])
            severity_to_int = {"mild": 1, "moderate": 2, "severe": 3}
            features = []
            min_lon = min_lat = float("inf")
            max_lon = max_lat = float("-inf")
            for z in zones:
                lon, lat = z.get("center_lon"), z.get("center_lat")
                if lon is None or lat is None:
                    continue
                area_ha = float(z.get("area_ha") or 0.0)
                radius_m = _math.sqrt(max(area_ha, 0.01) * 10000.0 / _math.pi)
                radius_deg = radius_m / 111000.0
                poly = _Point(lon, lat).buffer(radius_deg)
                if not poly.is_valid or poly.is_empty:
                    continue
                features.append({
                    "type": "Feature",
                    "geometry": _mapping(poly),
                    "properties": {
                        "zone_id": z.get("zone_id"),
                        "severity": severity_to_int.get(z.get("severity"), 2),
                        "severity_label": z.get("severity"),
                        "area_ha": area_ha,
                        "mean_ndvi": z.get("mean_ndvi"),
                    },
                })
                b = poly.bounds
                min_lon, min_lat = min(min_lon, b[0]), min(min_lat, b[1])
                max_lon, max_lat = max(max_lon, b[2]), max(max_lat, b[3])
            if features:
                response["displayable_geojson"] = {
                    "geojson": {"type": "FeatureCollection", "features": features},
                    "style_hint": "stress_zones",
                    "title": f"Stress Zones — {desc['name']} ({len(features)} cluster{'s' if len(features) != 1 else ''})",
                    "bbox": f"{min_lon},{min_lat},{max_lon},{max_lat}",
                }
        except Exception:
            logger.debug("displayable_geojson build skipped for find_stress_zones", exc_info=True)
        # Append to Brain timeline so future Sage queries can recall the
        # zone count without re-running the connected-components compute.
        try:
            from src.services.raster_brain_link import record_raster_analysis
            zones = result.get("stress_zones", [])
            total_ha = result.get("total_stress_area_ha", 0.0)
            await record_raster_analysis(
                layer_id=args.layer_id,
                summary=(
                    f"Found {len(zones)} stress zone(s), total {total_ha} ha "
                    f"at NDVI threshold {ndvi_threshold}, min area {min_area_ha} ha."
                ),
                source="find_stress_zones",
                detail=json.dumps({
                    "ndvi_threshold": ndvi_threshold,
                    "min_area_ha": min_area_ha,
                    "zones": [
                        {k: z.get(k) for k in ("zone_id", "area_ha", "mean_ndvi",
                                               "severity", "center_lon", "center_lat")}
                        for z in zones[:20]
                    ],
                    "total_stress_area_ha": total_ha,
                    "zone_count": result.get("zone_count"),
                }, default=str)[:4000],
                owner_uuid=str(meta.user_uuid),
            )
        except Exception:
            logger.debug("Brain timeline write skipped for find_stress_zones", exc_info=True)
        return response
    except asyncio.TimeoutError:
        return {"error": "find_stress_zones timed out after 90 seconds."}
    except Exception as e:
        logger.exception("find_stress_zones failed for layer %s", args.layer_id)
        return {"error": f"Failed: {chat_layers.why(e)}"}


# ── compare_rasters (Method 3 change detection — KEYSTONE) ──────────────────


def _flight_day(given: str, desc: Mapping[str, Any]) -> Optional[date]:
    """The day a map was flown: as the person says it now, else as somebody said it in Layers. Never today, never the day it was added."""
    try:
        return date.fromisoformat((given or "").strip()[:10])
    except ValueError:
        return date.fromisoformat(desc["flown_on"]) if desc.get("flown_on") else None


def _planted(crop: str, day: date) -> Optional[Tuple[date, int, str]]:
    """(planting day, days to harvest, season) of the crop that stands on this day by the calendar; None for a crop it lacks."""
    if crop not in _CROP_CALENDARS:
        return None
    season = detect_current_season(crop, day)
    months = _CROP_CALENDARS[crop].get(season)
    if not months:
        return None
    month, first = (int(part) for part in months["planting"].split("-"))
    planted = date(day.year, month, first)
    return planted if planted <= day else date(day.year - 1, month, first), int(months["harvest_dap"]), season


def _stage_on(crop: str, day: date) -> Tuple[str, Optional[int], Optional[str]]:
    """(growth stage, days after planting, season) of the crop on a day."""
    known = _planted(crop, day)
    if known is None:
        return "_any", None, None
    planted, harvest_dap, season = known
    dap = (day - planted).days
    return (stage_from_dap(dap, harvest_dap, crop), dap, season) if dap <= harvest_dap + 30 else ("_any", None, season)


def _healthy(crop: str, stage: str) -> Tuple[float, float]:
    """The healthy range of a crop at a stage; the wide one of any crop when the crop or its stage is not known. Until 2027-01-01 an
    unknown stage was taken as the growing one, the highest bar there is."""
    return NDVI_HEALTH_RANGES.get(crop, {}).get(stage) or NDVI_HEALTH_RANGES["_default"]["_any"]


def _stage_midpoint_ndvi(crop: str, stage: str) -> float:
    return sum(_healthy(crop, stage)) / 2.0


class CompareRastersArgs(BaseModel):
    layer_id_a: str = Field(
        ...,
        description="The first user-uploaded NDVI raster (typically the EARLIER flight or 'before' timepoint).",
    )
    layer_id_b: str = Field(
        ...,
        description="The second user-uploaded NDVI raster (typically the LATER flight or 'after' timepoint). Must overlap with layer_id_a.",
    )
    band: int = Field(
        ...,
        description="Which band contains NDVI (1-indexed). For single-band NDVI use 1; for typical 4-band drone NDVI export use 2.",
    )
    crop: str = Field(
        ...,
        description="The crop in the field — used to look up the expected NDVI delta between the two captures' growth stages. Supported: 'maize', 'beans', 'rice', 'sorghum', 'wheat'. Pass 'unknown' if no crop information.",
    )


async def compare_rasters(
    args: CompareRastersArgs, meta: IngabeToolCallMetaArgs
) -> dict:
    """Compare two user-uploaded NDVI rasters of the same field at different times to detect change: each place of the ground against itself, in the order of the days the maps were flown (never of the days they were added; when a flight day is not known the tool says so and compares nothing). Returns: the two flight days, the days between them, the observed mean NDVI change, the change the crop's own growth brings, rainfall between the flights, the area compared and the area that fell significantly, a verdict (no_significant_change / expected_growth / above_expected / below_expected / mild_rise / mild_decline / vigorous_growth / stress_signature / drought_signature / harvest_or_tillage) and the limits to say with it. Refuses if the maps show no common ground or either layer is RGB-only. The keystone tool for insurance change detection."""
    return await _compared(args, meta)


_MOST_RAIN_DAYS = 400


async def _compared(args: CompareRastersArgs, meta: IngabeToolCallMetaArgs, inside: Optional[Dict[str, Any]] = None) -> dict:
    """compare_rasters, inside one outline when it is given."""
    from src.utils import get_async_s3_client, get_bucket_name
    # 1. Validate both layers + check both are NDVI-shaped
    for lid in (args.layer_id_a, args.layer_id_b):
        d = await describe_user_raster(DescribeUserRasterArgs(layer_id=lid), meta)
        if "error" in d:
            return {"error": f"Layer {lid}: {d.get('message', d['error'])}"}
        rt = d.get("raster_type")
        if rt in ("rgb_visual", "dem"):
            return {
                "error": "wrong_raster_type",
                "message": (
                    f"Layer {lid} is type '{rt}' — true NDVI cannot be derived. "
                    f"compare_rasters needs NDVI-shaped data on both sides."
                ),
                "raster_type": rt,
                "layer_id": lid,
            }

    # 2. Fetch both DB rows + verify access + sort by flight day. One flight has no before and after: a verdict on a claim made
    # from it alone would rest on the greenness of a single day.
    if args.layer_id_a == args.layer_id_b:
        return {"error": f"Two flights are needed to see a change, and layer {args.layer_id_a} was given for both."}
    by_id = await chat_layers.read(meta, args.layer_id_a, args.layer_id_b)
    for layer_id in (args.layer_id_a, args.layer_id_b):
        if layer_id not in by_id:
            return {"error": chat_layers.refused(layer_id)}

    def facts(row: Mapping[str, Any]) -> Dict[str, Any]:
        return json.loads(row["metadata"]) if isinstance(row["metadata"], str) else dict(row["metadata"] or {})

    try:
        (t1_row, t1_day), (t2_row, t2_day) = flight_change.in_order(by_id[args.layer_id_a], by_id[args.layer_id_b], facts)
    except flight_change.NotComparable as e:
        return {"error": "not_comparable", "message": str(e)}
    interval_days = (t2_day - t1_day).days

    # 3. Both maps on one frame of the ground
    s3_client = await get_async_s3_client()
    before, after = [await s3_client.generate_presigned_url(
        "get_object", Params={"Bucket": get_bucket_name(), "Key": facts(row).get("cog_key") or row["s3_key"]}, ExpiresIn=900,
    ) for row in (t1_row, t2_row)]
    try:
        change = await within(asyncio.to_thread(flight_change.measure, before, after, args.band, inside), timeout=90)
    except flight_change.NotComparable as e:
        return {"error": "not_comparable", "message": str(e)}
    except asyncio.TimeoutError:
        return {"error": "compare_rasters timed out after 90 seconds."}
    except Exception as e:
        logger.exception("compare_rasters read failed")
        return {"error": f"Read failed: {chat_layers.why(e)}"}

    # 4. What the crop's own growth brings between the two days
    expected_delta = stage_t1 = None
    stage_t2, _, season = _stage_on(args.crop, t2_day)
    planted = _planted(args.crop, t2_day)
    if planted and t1_day >= planted[0]:  # a flight before the planting showed another crop: nothing says how this one grew since
        stage_t1, _, _ = _stage_on(args.crop, t1_day)
        if "_any" not in (stage_t1, stage_t2):
            expected_delta = round(_stage_midpoint_ndvi(args.crop, stage_t2) - _stage_midpoint_ndvi(args.crop, stage_t1), 3)
    anomaly = None if expected_delta is None else round(change.mean - expected_delta, 3)

    # 5. Rain between the flights, every day of it; a day the record does not have is missing, not dry
    rain = None
    daily: Dict[str, Optional[float]] = {}
    days = [(t1_day + timedelta(days=n)).isoformat() for n in range(interval_days)]
    if len(days) <= _MOST_RAIN_DAYS:
        try:
            from src.services.forecast_fusion import fetch_chirps_daily  # lazy: rasterio/GDAL stack
            west, south, east, north = t2_row["bounds"]
            daily, _ = await asyncio.to_thread(fetch_chirps_daily, (south + north) / 2, (west + east) / 2, days, 30.0)
            rain = rain_verdict.rain(daily, t1_day, t2_day - timedelta(days=1))
        except Exception:
            logger.warning("CHIRPS rainfall fetch failed in compare_rasters", exc_info=True)
    known_days = sum(mm is not None for mm in daily.values())

    verdict, verdict_msg = flight_change.told(change.mean, expected_delta, rain)

    response = {
        "verdict": verdict,
        "message": verdict_msg,
        "limits": flight_change.LIMITS,
        "evidence": {
            "layer_t1": {"layer_id": t1_row["layer_id"], "name": t1_row["name"], "flown_on": t1_day.isoformat()},
            "layer_t2": {"layer_id": t2_row["layer_id"], "name": t2_row["name"], "flown_on": t2_day.isoformat()},
            "interval_days": interval_days,
            "compared_ha": change.compared_ha,
            "share_of_the_field_compared": change.field_share,
            "delta_mean_ndvi": change.mean,
            "delta_p10": change.p10,
            "delta_p50": change.p50,
            "delta_p90": change.p90,
            "after_mean_ndvi": change.after_mean,
            "declining_area_ha": change.fell_ha,
            "declining_share": change.fell_share,
            "crop": args.crop,
            "season": season,
            "stage_t1": stage_t1,
            "stage_t2": stage_t2,
            "expected_delta_ndvi_for_stage_transition": expected_delta,
            "anomaly_observed_minus_expected": anomaly,
            # of the known days only; the whole when every day is known
            "rainfall_mm_between_captures": round(rain.least, 1) if rain and known_days else None,
            "rainfall_days_with_data": known_days,
        },
    }
    # Append timeline entries to BOTH layers' brain pages so the comparison
    # event shows up in either flight's history.
    try:
        from src.services.raster_brain_link import record_raster_analysis
        for which, layer in (("t1", t1_row), ("t2", t2_row)):
            other = t2_row if which == "t1" else t1_row
            await record_raster_analysis(
                layer_id=layer["layer_id"],
                summary=(
                    f"compare_rasters vs {other['name']}: {verdict}, "
                    f"delta NDVI {change.mean:+.2f}."
                ),
                source="compare_rasters",
                detail=json.dumps(response.get("evidence", {}), default=str)[:4000],
                owner_uuid=str(meta.user_uuid),
            )
    except Exception:
        logger.debug("Brain timeline write skipped for compare_rasters", exc_info=True)
    return response


# ── evaluate_insurance_trigger ──────────────────────────────────────────────


# Per-phase rainfall expectation for "drought context" check.
# Source: FAO crop water requirements + Rwanda Season A/B norms.
# Used as a soft signal — low rainfall + low NDVI = drought trigger.
_PHASE_RAINFALL_MIN_MM_PER_DAY: Dict[str, float] = {
    "planting":   3.0,
    "vegetative": 4.0,
    "flowering":  5.0,
    "grain_fill": 4.0,
    "pod_fill":   4.0,
    "maturity":   2.0,
    "_any":       3.5,
}


class EvaluateInsuranceTriggerArgs(BaseModel):
    layer_id_before: str = Field(
        ...,
        description="The layer_id of the EARLIER drone NDVI raster ('before' / baseline). It must be another layer than layer_id_after: without a prior flight nothing can be evaluated.",
    )
    layer_id_after: str = Field(
        ...,
        description="The layer_id of the LATER drone NDVI raster ('after' / current claim flight).",
    )
    band: int = Field(
        ...,
        description="Which band contains NDVI (1-indexed). For single-band NDVI use 1; for typical 4-band drone NDVI export use 2.",
    )
    crop: str = Field(
        ...,
        description="Crop in the field. Supported: 'maize', 'beans', 'rice', 'sorghum', 'wheat'. Pass 'unknown' if not specified — accuracy will be reduced.",
    )
    polygon_geojson: str = Field(
        ...,
        description="GeoJSON Polygon string defining the insured field boundary, OR empty string '' to use the whole 'after' raster. Used to compute the current absolute-NDVI signal.",
    )


def _outline(polygon_geojson: Optional[str]) -> Optional[Dict[str, Any]]:
    """The polygon in the text, given bare, as a feature or as a collection's first one; None for an empty text."""
    if not polygon_geojson or not polygon_geojson.strip():
        return None
    try:
        given = json.loads(polygon_geojson)
        given = (given["features"] or [{}])[0] if given.get("type") == "FeatureCollection" else given
        geometry: Dict[str, Any] = given["geometry"] if given.get("type") == "Feature" else given
        if geometry["type"] in ("Polygon", "MultiPolygon"):
            return geometry
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    raise ValueError("polygon_geojson is no GeoJSON polygon; pass the field's border, or '' for the whole map.")


async def evaluate_insurance_trigger(
    args: EvaluateInsuranceTriggerArgs, meta: IngabeToolCallMetaArgs
) -> dict:
    """Evaluate parametric insurance trigger conditions on a user's drone NDVI flights. Composes compare_rasters (change detection) + zonal stats on the 'after' raster (current absolute health) + a per-crop-stage threshold table. Computes a 0-100 composite_score across 4 weighted signals (absolute health, NDVI decline vs expected, area declining significantly, drought context from rainfall) and returns triggered=True if score >= 60. Returns triggered (bool), composite_score (0-100), per-signal status with thresholds, payout_recommendation, plus full underlying compare_rasters evidence. ALWAYS use this when the user asks 'should this claim pay out?', 'is the trigger fired?', 'evaluate the insurance', or any parametric-trigger question on drone NDVI data. Source='drone' — for satellite-based triggers use get_insurance_intelligence."""
    try:
        field = _outline(args.polygon_geojson)
    except ValueError as e:
        return {"error": "bad_polygon", "message": str(e), "tool": "evaluate_insurance_trigger"}
    # 1. The change between the flights, inside the insured field when its border is given
    cmp = await _compared(
        CompareRastersArgs(layer_id_a=args.layer_id_before, layer_id_b=args.layer_id_after, band=args.band, crop=args.crop), meta, field,
    )
    if "error" in cmp:
        # Pass error through so Sage can explain to user — wrong raster type, no overlap, etc.
        return {**cmp, "tool": "evaluate_insurance_trigger"}

    ev = cmp["evidence"]
    delta_mean = ev["delta_mean_ndvi"]
    anomaly = ev["anomaly_observed_minus_expected"]
    declining_area_ha = ev["declining_area_ha"]
    compared_ha = ev["compared_ha"]
    rainfall_mm = ev["rainfall_mm_between_captures"]
    rainfall_days = ev["rainfall_days_with_data"]
    interval_days = ev["interval_days"]
    stage_t2 = ev["stage_t2"] or "_any"
    season = ev["season"]
    layer_t1, layer_t2 = ev["layer_t1"], ev["layer_t2"]
    mean_after = ev["after_mean_ndvi"]  # 2. of the later flight, over the same ground

    # 3. Look up the healthy NDVI band for current crop+stage.
    stage_key = "any stage" if stage_t2 == "_any" else stage_t2
    healthy_low, healthy_high = _healthy(args.crop, stage_t2)
    healthy_mid = (healthy_low + healthy_high) / 2.0

    # 4. Score 4 signals (each 0-100 contribution, then weighted).

    # SIGNAL 1: Absolute NDVI shortfall vs stage expectation. Weight 0.35.
    # Below healthy_low → linear ramp 0-100 across a 0.20 NDVI band.
    if mean_after >= healthy_low:
        s1_score = 0.0
        s1_status = "PASS"
        s1_msg = f"Current NDVI {mean_after:.2f} is within healthy {healthy_low:.2f}-{healthy_high:.2f} for {args.crop} at {stage_key}."
    else:
        shortfall = healthy_low - mean_after
        s1_score = float(min(100.0, (shortfall / 0.20) * 100.0))
        s1_status = "TRIGGERED" if s1_score >= 50 else "AT_RISK"
        s1_msg = f"Current NDVI {mean_after:.2f} is {shortfall:.2f} below healthy floor {healthy_low:.2f}."

    # SIGNAL 2: NDVI decline anomaly (worse than expected for stage transition). Weight 0.30.
    # Available only when both layers differ AND crop calendar is known.
    if anomaly is None:
        s2_score = 0.0
        s2_status = "NOT_APPLICABLE"
        s2_msg = "What the crop's own growth brings between the two days is not known, so the decline cannot be held against it."
    elif anomaly >= -0.05:
        s2_score = 0.0
        s2_status = "PASS"
        s2_msg = f"NDVI change anomaly {anomaly:+.2f} is within normal range for stage transition."
    else:
        # ramp 0-100 across anomaly -0.05 to -0.25
        s2_score = float(min(100.0, ((-anomaly) - 0.05) / 0.20 * 100.0))
        s2_status = "TRIGGERED" if s2_score >= 50 else "AT_RISK"
        s2_msg = f"NDVI declined {anomaly:+.2f} more than expected for {ev.get('stage_t1')} → {stage_t2}."

    # SIGNAL 3: Significantly-declining-area share. Weight 0.20.
    decline_pct = ev["declining_share"] * 100.0
    if decline_pct < 10:
        s3_score = 0.0
        s3_status = "PASS"
        s3_msg = f"Only {decline_pct:.1f}% of the {compared_ha} ha compared declined significantly."
    else:
        # ramp 10% → 0, 50% → 100
        s3_score = float(min(100.0, max(0.0, (decline_pct - 10.0) / 40.0 * 100.0)))
        s3_status = "TRIGGERED" if s3_score >= 50 else "AT_RISK"
        s3_msg = f"{decline_pct:.1f}% of the {compared_ha} ha compared ({declining_area_ha} ha) declined NDVI > 0.10 between flights."

    # SIGNAL 4: Drought context from CHIRPS rainfall. Weight 0.15.
    # Adds confidence when low NDVI is paired with low rainfall.
    if rainfall_mm is None or rainfall_days < 0.9 * interval_days:
        s4_score = 0.0
        s4_status = "NOT_APPLICABLE"
        s4_msg = f"The rain is known for {rainfall_days} of the {interval_days} days between the flights: too few to judge it."
    else:
        rain_per_day = rainfall_mm / rainfall_days
        expected_per_day = _PHASE_RAINFALL_MIN_MM_PER_DAY.get(stage_key, 3.5)
        if rain_per_day >= expected_per_day:
            s4_score = 0.0
            s4_status = "PASS"
            s4_msg = f"Rainfall {rain_per_day:.1f}mm/day meets {expected_per_day:.1f}mm/day expectation for {stage_key}."
        else:
            shortfall_pct = (expected_per_day - rain_per_day) / expected_per_day
            s4_score = float(min(100.0, shortfall_pct * 100.0))
            s4_status = "DROUGHT_CONTEXT" if s4_score >= 50 else "DRY_BUT_NOT_DROUGHT"
            s4_msg = f"Rainfall {rain_per_day:.1f}mm/day fell short of {expected_per_day:.1f}mm/day expected for {stage_key}."

    # Weighted composite. Re-normalize over applicable signals only — so a
    # one-flight onboarding query is judged on signal 1 alone, fairly.
    weights = {
        "absolute_health": 0.35,
        "ndvi_decline_anomaly": 0.30,
        "declining_area_share": 0.20,
        "drought_context": 0.15,
    }
    applicable = []
    if s1_status != "NOT_APPLICABLE":
        applicable.append(("absolute_health", s1_score))
    if s2_status != "NOT_APPLICABLE":
        applicable.append(("ndvi_decline_anomaly", s2_score))
    if s3_status != "NOT_APPLICABLE":
        applicable.append(("declining_area_share", s3_score))
    if s4_status != "NOT_APPLICABLE":
        applicable.append(("drought_context", s4_score))

    if applicable:
        total_w = sum(weights[k] for k, _ in applicable)
        composite_score = round(
            sum(weights[k] * s for k, s in applicable) / total_w, 1
        )
    else:
        composite_score = 0.0

    triggered = composite_score >= 60.0

    if triggered:
        if composite_score >= 80:
            payout_rec = "FULL_PAYOUT — multiple strong stress signals confirmed."
        else:
            payout_rec = "PARTIAL_PAYOUT — trigger threshold met but signals are mixed; investigate before full payout."
    else:
        if composite_score >= 40:
            payout_rec = "MONITOR — below trigger but elevated; check on the ground before claim closure."
        else:
            payout_rec = "NO_PAYOUT — signals do not indicate insurable damage."

    response = {
        "triggered": triggered,
        "composite_score": composite_score,
        "payout_recommendation": payout_rec,
        "source": "drone",
        "signals": {
            "absolute_health": {
                "score": round(s1_score, 1),
                "status": s1_status,
                "message": s1_msg,
                "weight": weights["absolute_health"],
                "observed_ndvi_mean": mean_after,
                "healthy_range": [healthy_low, healthy_high],
            },
            "ndvi_decline_anomaly": {
                "score": round(s2_score, 1),
                "status": s2_status,
                "message": s2_msg,
                "weight": weights["ndvi_decline_anomaly"],
                "anomaly": anomaly,
                "delta_mean": delta_mean,
            },
            "declining_area_share": {
                "score": round(s3_score, 1),
                "status": s3_status,
                "message": s3_msg,
                "weight": weights["declining_area_share"],
                "declining_area_ha": declining_area_ha,
                "compared_area_ha": compared_ha,
                "declining_pct": round(decline_pct, 1),
            },
            "drought_context": {
                "score": round(s4_score, 1),
                "status": s4_status,
                "message": s4_msg,
                "weight": weights["drought_context"],
                "rainfall_mm_between_captures": rainfall_mm,
                "rainfall_days_with_data": rainfall_days,
                "interval_days": interval_days,
            },
        },
        "context": {
            "crop": args.crop,
            "season": season,
            "growth_stage": stage_t2,
            "layer_before": layer_t1,
            "layer_after": layer_t2,
        },
        "compare_rasters_verdict": cmp.get("verdict"),
        "compare_rasters_message": cmp.get("message"),
        "limits": cmp["limits"],
    }
    # Append timeline entries to BOTH layers' brain pages so the trigger
    # evaluation is recorded in either flight's history.
    try:
        from src.services.raster_brain_link import record_raster_analysis
        for lid in (args.layer_id_after, args.layer_id_before):
            if not lid:
                continue
            await record_raster_analysis(
                layer_id=lid,
                summary=(
                    f"Insurance trigger: {payout_rec.split(' — ')[0]}, "
                    f"composite_score={composite_score}, triggered={triggered}, "
                    f"crop={args.crop}, stage={stage_t2}."
                ),
                source="evaluate_insurance_trigger",
                detail=json.dumps({
                    "triggered": triggered,
                    "composite_score": composite_score,
                    "payout_recommendation": payout_rec,
                    "signals": {k: {"score": v["score"], "status": v["status"]}
                                for k, v in response["signals"].items()},
                }, default=str)[:4000],
                owner_uuid=str(meta.user_uuid),
            )
    except Exception:
        logger.debug("Brain timeline write skipped for evaluate_insurance_trigger", exc_info=True)

    # Build a displayable polygon: the insured field boundary, tagged with the
    # composite_score + verdict. The LLM passes this to display_geojson_layer
    # with style_hint="insurance_composite_score" to paint the parcel in
    # green/yellow/orange/red based on score. This is the visual answer to
    # "should this claim pay out?" — underwriter sees the colored parcel, not
    # just a paragraph.
    try:
        if args.polygon_geojson and args.polygon_geojson.strip():
            _geom = field
            if _geom is not None:
                feature = {
                    "type": "Feature",
                    "geometry": _geom,
                    "properties": {
                        "composite_score": composite_score,
                        "triggered": triggered,
                        "payout_recommendation": payout_rec.split(" — ")[0] if " — " in payout_rec else payout_rec,
                        "crop": args.crop,
                        "growth_stage": stage_t2,
                        "ndvi_mean": mean_after,
                    },
                }
                fc = {"type": "FeatureCollection", "features": [feature]}
                # Compute bbox from the polygon's coordinates
                try:
                    from shapely.geometry import shape as _shape
                    _b = _shape(_geom).bounds
                    _bbox_str = f"{_b[0]},{_b[1]},{_b[2]},{_b[3]}"
                except Exception:
                    _bbox_str = ""

                response["displayable_geojson"] = {
                    "geojson": fc,
                    "style_hint": "insurance_composite_score",
                    "title": (
                        f"Insurance Trigger — {args.crop} "
                        f"({payout_rec.split(' — ')[0] if ' — ' in payout_rec else 'Verdict'})"
                    ),
                    "bbox": _bbox_str,
                }
    except Exception:
        logger.debug("displayable_geojson build skipped for evaluate_insurance_trigger", exc_info=True)

    return response

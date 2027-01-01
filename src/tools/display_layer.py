import asyncio
import logging
import uuid
from typing import Any, Dict

from pydantic import BaseModel, Field

from src.routes.websocket import kue_ephemeral_action
from src.services.stac_service import STACService
from src.services.remote_cog_layer import persist_remote_cog_layer
from src.tools.geojson_transport import geojson_layer_update
from src.tools.pyd import IngabeToolCallMetaArgs

logger = logging.getLogger(__name__)


# Style presets — maps a domain-meaningful style_hint to a (colormap, rescale, expression)
# triple that cog_tile_router knows how to render. The convention is: callers pass a
# style_hint that names what they're displaying ("soil_nitrogen", "ndvi", "drought_severity"),
# and the tool resolves it here. Adding a new domain layer = one row in this dict.
STYLE_PRESETS: Dict[str, Dict[str, Any]] = {
    # Spectral indices (already supported by cog_tile_router as expression modes)
    "ndvi":               {"expression": "ndvi", "colormap": "rdylgn",   "rescale": "-0.2,0.9"},
    "ndwi":               {"expression": "ndwi", "colormap": "rdbu",     "rescale": "-0.5,0.8"},
    "nbr":                {"expression": "nbr",  "colormap": "rdylgn",   "rescale": "-0.5,0.8"},
    "visual":             {"expression": "visual", "colormap": "",       "rescale": ""},
    # Single-band drone-export indices already packed into a band (NDVI/NDRE in
    # 4-band drone orthos, or single-band NDVI/NDRE rasters). NDRE saturates
    # earlier than NDVI so its useful range is tighter (0..0.7 typical, 0.6+
    # already healthy). Painted by reading the named band with band_index.
    "ndvi_band":          {"expression": "single_band", "colormap": "rdylgn",   "rescale": "-0.2,0.9"},
    "ndre_band":          {"expression": "single_band", "colormap": "rdylgn",   "rescale": "0,0.7"},
    # Soil chemistry in real units (g/kg, ppm, pH): the tile route unpacks the stored numbers (stored_units)
    "soil_nitrogen":      {"expression": "single_band", "colormap": "ylgn",     "rescale": "0,5"},     # g/kg
    "soil_phosphorus":    {"expression": "single_band", "colormap": "ylorrd",   "rescale": "0,30"},    # ppm
    "soil_potassium":     {"expression": "single_band", "colormap": "ylgnbu",   "rescale": "0,300"},   # ppm
    "soil_ph":            {"expression": "single_band", "colormap": "rdbu",     "rescale": "4,8"},
    "soil_organic_carbon":{"expression": "single_band", "colormap": "ylorbr",   "rescale": "0,40"},    # g/kg
    "soil_clay":          {"expression": "single_band", "colormap": "ylorbr",   "rescale": "0,80"},    # %
    "soil_sand":          {"expression": "single_band", "colormap": "ylorbr_r", "rescale": "0,80"},    # %
    # Vegetation/anomaly z-scores (-3 stress → +3 healthy)
    "anomaly_zscore":     {"expression": "single_band", "colormap": "rdbu",     "rescale": "-3,3"},
    # Drought severity (VCI 0=worst → 1=normal, or DroughtCondCat 0..4)
    "drought_severity":   {"expression": "single_band", "colormap": "reds",     "rescale": "0,4"},
    # Soil moisture (FAO WaPOR: the share of the water the soil can hold, 0..1)
    "soil_moisture":      {"expression": "single_band", "colormap": "blues",    "rescale": "0,1"},
    # Evapotranspiration (mm/day, 0..10)
    "evapotranspiration": {"expression": "single_band", "colormap": "viridis",  "rescale": "0,10"},
    # Temperature (degrees C, -10..40 covers Rwanda comfortably)
    "temperature":        {"expression": "single_band", "colormap": "rdylbu_r", "rescale": "-10,40"},
    # Rainfall accumulation (mm, 0..500 covers a Rwandan growing season)
    "rainfall":           {"expression": "single_band", "colormap": "blues",    "rescale": "0,500"},
    # SAR backscatter in dB (e.g. ALOS PALSAR HH gamma0). Forest = bright
    # (high backscatter), water = dark (specular reflection). Range -25..+5 dB
    # covers the typical Rwanda biome span; viridis is the convention for SAR.
    "sar_backscatter_db": {"expression": "single_band", "colormap": "viridis",  "rescale": "-25,5"},
}


class DisplayLayerArgs(BaseModel):
    asset_url: str = Field(
        ...,
        description=(
            "Public HTTPS URL of a Cloud-Optimized GeoTIFF (COG), or an Ingabe "
            "local layer reference like 'mundi-layer:Labc123'. Examples: "
            "'https://isdasoil.s3.amazonaws.com/soil_data/nitrogen_total/nitrogen_total.tif', "
            "'https://earth-search.aws.element84.com/...../B04.tif'. "
            "GeoJSON URLs and raw S3/MinIO URLs are not supported in this version."
        ),
    )
    layer_name: str = Field(
        ...,
        description="Human-readable layer name shown in the layers panel, e.g. 'Soil Nitrogen — Cyampirita'",
    )
    style_hint: str = Field(
        ...,
        description=(
            "Style preset that picks the colormap and value range. One of: "
            "ndvi, ndwi, nbr, visual, ndvi_band, ndre_band, soil_nitrogen, "
            "soil_phosphorus, soil_potassium, soil_ph, soil_organic_carbon, soil_clay, "
            "soil_sand, anomaly_zscore, drought_severity, soil_moisture, "
            "evapotranspiration, temperature, rainfall, sar_backscatter_db."
        ),
    )
    bbox: str = Field(
        ...,
        description="Bounding box of the area to display, as 'west,south,east,north' in WGS84. Used for auto-zoom.",
    )
    band_index: int = Field(
        ...,
        description="1-based band index for single-band rasters (use 1 for most soil COGs and z-score rasters).",
    )
    source_catalog: str | None = Field(
        ...,
        description="Source catalog from the preceding search result, such as earth_search; pass null when unavailable.",
    )
    source_collection: str | None = Field(
        ...,
        description="Collection from the preceding search result, such as sentinel-2-l2a; pass null when unavailable.",
    )
    scene_id: str | None = Field(
        ...,
        description="Exact satellite scene ID from the preceding search result; pass null when not applicable.",
    )
    scene_date: str | None = Field(
        ...,
        description="Exact acquisition datetime from the preceding search result; pass null when not applicable.",
    )
    cloud_cover: float | None = Field(
        ...,
        ge=0,
        le=100,
        description="Cloud-cover percentage from the preceding search result; pass null when not applicable.",
    )
    platform: str | None = Field(
        ...,
        description="Satellite platform from the preceding search result, such as sentinel-2b; pass null when unavailable.",
    )


async def display_layer(
    args: DisplayLayerArgs, meta: IngabeToolCallMetaArgs
) -> Dict[str, Any]:
    """Display any public or Ingabe-local Cloud-Optimized GeoTIFF on the map with a styled colormap.

    This is the GENERIC display tool. Use it after computing or identifying a spatial
    raster you want the user to SEE. Pair it with analytical tools that return a URL:
    1. Call the analytical tool (e.g. get_soil_properties returns iSDAsoil COG URL).
    2. Call display_layer with that URL + a style_hint that names the domain.

    The frontend renders the layer immediately and adds it to the user's layer panel
    so they can toggle it on/off.

    Style hints map to colormaps and value ranges defined in STYLE_PRESETS. Pick the
    one that matches the data's domain — soil_nitrogen for N maps, ndvi for NDVI,
    drought_severity for VCI, etc.
    """
    try:
        bbox = [float(x.strip()) for x in args.bbox.split(",")]
        if len(bbox) != 4:
            return {"status": "error", "error": "bbox must have 4 values: west,south,east,north"}
    except ValueError:
        return {"status": "error", "error": "bbox values must be numbers"}

    preset = STYLE_PRESETS.get(args.style_hint)
    if preset is None:
        return {
            "status": "error",
            "error": f"Unknown style_hint '{args.style_hint}'. Valid: {sorted(STYLE_PRESETS.keys())}",
        }

    try:
        persisted = await persist_remote_cog_layer(
            map_id=meta.map_id,
            user_uuid=meta.session.get_user_id(),
            partner_id=meta.session.get_org_id(),
            layer_name=args.layer_name,
            remote_url=args.asset_url,
            bounds=bbox,
            expression=preset["expression"],
            style_hint=args.style_hint,
            colormap=preset["colormap"],
            rescale=preset["rescale"],
            band_index=args.band_index if preset["expression"] == "single_band" else None,
            extra_metadata={
                "source_catalog": args.source_catalog,
                "collection": args.source_collection,
                "scene_id": args.scene_id,
                "scene_date": args.scene_date,
                "cloud_cover": args.cloud_cover,
                "platform": args.platform,
            },
        )
    except Exception as exc:
        logger.exception("Failed to persist displayed COG layer")
        return {"status": "error", "error": f"Could not save map layer: {exc}"}

    async with kue_ephemeral_action(
        meta.conversation_id,
        f"Adding layer: {args.layer_name}",
        layer_id=persisted.layer_id,
        update_style_json=True,
        bounds=bbox,
    ) as payload:
        payload.updates["add_tile_layer"] = {
            "source_id": persisted.source_id,
            "tiles": [persisted.tile_url],
            "tileSize": 256,
            "maxzoom": 14,
            "name": args.layer_name,
            "bounds": bbox,
            "style_hint": args.style_hint,
        }
        await asyncio.sleep(0.3)

    return {
        "status": "displayed",
        "layer_id": persisted.layer_id,
        "source_id": persisted.source_id,
        "title": args.layer_name,
        "style_hint": args.style_hint,
        "asset_url": args.asset_url,
        "bbox": bbox,
        "tile_template": persisted.tile_url,
    }


# Vector polygon styling presets — when display_geojson_layer is called with
# a style_hint, the frontend uses these to pick fill-color expressions.
# Each preset names the property key on the GeoJSON features whose value drives
# the color, plus a list of (threshold, color) stops.
GEOJSON_STYLE_PRESETS: Dict[str, Dict[str, Any]] = {
    # Insurance composite score (0-100): red < 40 (no payout zone) → orange 40-60
    # (monitor) → yellow 60-80 (partial) → dark red 80+ (full payout / triggered)
    "insurance_composite_score": {
        "color_property": "composite_score",
        "stops": [
            {"max": 40,  "color": "#2ecc71"},  # green — no payout
            {"max": 60,  "color": "#f1c40f"},  # yellow — monitor
            {"max": 80,  "color": "#e67e22"},  # orange — partial payout
            {"max": 100, "color": "#c0392b"},  # red — full payout / triggered
        ],
        "fill_opacity": 0.55,
        "stroke_color": "#1a1a1a",
        "stroke_width": 2,
    },
    # NDVI-based field health: red < 0.3 → yellow 0.3-0.55 → green 0.55+
    "field_health": {
        "color_property": "ndvi_mean",
        "stops": [
            {"max": 0.30, "color": "#c0392b"},
            {"max": 0.55, "color": "#f1c40f"},
            {"max": 1.00, "color": "#2ecc71"},
        ],
        "fill_opacity": 0.55,
        "stroke_color": "#1a1a1a",
        "stroke_width": 2,
    },
    # GRVI-based field health for RGB-only drone orthos. GRVI saturates earlier
    # and ranges roughly -0.05..+0.30 for typical canopy. Thresholds match the
    # src.services.grvi.GRVI_VERDICT_BANDS so colors match the verdict text.
    "rgb_field_health": {
        "color_property": "grvi_mean",
        "stops": [
            {"max": 0.03, "color": "#c0392b"},  # bare_or_dry / sparse_or_stressed
            {"max": 0.10, "color": "#f1c40f"},  # moderate_canopy
            {"max": 0.20, "color": "#82c91e"},  # healthy_canopy
            {"max": 1.00, "color": "#2ecc71"},  # lush_canopy
        ],
        "fill_opacity": 0.5,
        "stroke_color": "#1a1a1a",
        "stroke_width": 2,
    },
    # Stress zones: severity 0-3 from find_stress_zones
    "stress_zones": {
        "color_property": "severity",
        "stops": [
            {"max": 1.0, "color": "#f1c40f"},
            {"max": 2.0, "color": "#e67e22"},
            {"max": 3.0, "color": "#c0392b"},
        ],
        "fill_opacity": 0.6,
        "stroke_color": "#1a1a1a",
        "stroke_width": 2,
    },
    # Forecast-driven rain impact: 0 low risk → 100 severe expected impact.
    # Tools may also set extrude_3d=true and extrusion_property=risk_score for
    # a 3D overview where height communicates expected severity.
    "rain_impact_risk": {
        "color_property": "risk_score",
        "stops": [
            {"max": 35, "color": "#2ecc71"},
            {"max": 55, "color": "#f1c40f"},
            {"max": 75, "color": "#e67e22"},
            {"max": 101, "color": "#c0392b"},
        ],
        "fill_opacity": 0.62,
        "stroke_color": "#1f2937",
        "stroke_width": 1.5,
    },
    # Sphere/HAZUS building flood damage percent. Usually rendered with
    # 3D extrusion keyed to risk_score/building_damage_percent.
    "sphere_flood_damage": {
        "color_property": "risk_score",
        "stops": [
            {"max": 20, "color": "#2ecc71"},
            {"max": 45, "color": "#f1c40f"},
            {"max": 70, "color": "#e67e22"},
            {"max": 101, "color": "#c0392b"},
        ],
        "fill_opacity": 0.64,
        "stroke_color": "#111827",
        "stroke_width": 1.5,
    },
    # Plain neutral outline — for AOI polygons or non-data overlays
    "outline": {
        "color_property": None,
        "fill_opacity": 0.0,
        "stroke_color": "#0ea5e9",
        "stroke_width": 3,
    },
    # Water bodies (SAR-detected): solid blue fill, no per-feature property needed
    "water": {
        "color_property": None,
        "stops": [{"max": 1.0, "color": "#1d4ed8"}],
        "fill_opacity": 0.55,
        "stroke_color": "#1e40af",
        "stroke_width": 1,
    },
    # Flood extent (new water after a flood event): solid red-orange, alarm color
    "flood_extent": {
        "color_property": None,
        "stops": [{"max": 1.0, "color": "#dc2626"}],
        "fill_opacity": 0.6,
        "stroke_color": "#7f1d1d",
        "stroke_width": 2,
    },
    # FEWS NET IPC food security phases. Standard IPC color scheme: 1=Minimal
    # (green), 2=Stressed (yellow), 3=Crisis (orange), 4=Emergency (red),
    # 5=Famine (dark red). Painted on Rwanda district polygons.
    "food_security_ipc": {
        "color_property": "ipc_phase",
        "stops": [
            {"max": 1.5, "color": "#c5e0b3"},  # 1 Minimal — light green
            {"max": 2.5, "color": "#fae61e"},  # 2 Stressed — yellow
            {"max": 3.5, "color": "#e67c00"},  # 3 Crisis — orange
            {"max": 4.5, "color": "#c80000"},  # 4 Emergency — red
            {"max": 5.5, "color": "#5e0000"},  # 5 Famine — dark red
        ],
        "fill_opacity": 0.55,
        "stroke_color": "#1a1a1a",
        "stroke_width": 1.5,
    },
    # Similarity-style overlays: score 0..1, sequential
    # color from pale yellow (weak) → red (top match). Same-flight neighbors
    # typically 0.65-0.85; cross-flight matches above 0.7 are meaningful.
    "similarity_score": {
        "color_property": "similarity",
        "stops": [
            {"max": 0.70, "color": "#fef3c7"},  # pale yellow — weak
            {"max": 0.85, "color": "#fcd34d"},  # yellow
            {"max": 0.95, "color": "#f97316"},  # orange
            {"max": 1.01, "color": "#dc2626"},  # red — top match / self
        ],
        "fill_opacity": 0.55,
        "stroke_color": "#1a1a1a",
        "stroke_width": 1,
    },
}


class DisplayGeojsonLayerArgs(BaseModel):
    geojson: str = Field(
        ...,
        description=(
            "Inline GeoJSON FeatureCollection or Feature as a JSON string. "
            "Each feature should carry the property used by the style_hint's "
            "color_property (e.g. 'composite_score' for insurance_composite_score, "
            "'ndvi_mean' for field_health, 'severity' for stress_zones)."
        ),
    )
    layer_name: str = Field(
        ...,
        description="Human-readable name for this vector layer in the layers panel.",
    )
    style_hint: str = Field(
        ...,
        description=(
            "Vector style preset. One of: insurance_composite_score, field_health, "
            "rgb_field_health, stress_zones, rain_impact_risk, sphere_flood_damage, "
            "outline, water, flood_extent, similarity_score, food_security_ipc."
        ),
    )
    bbox: str = Field(
        ...,
        description="Bounding box of the GeoJSON, as 'west,south,east,north' WGS84. Used for auto-zoom.",
    )


async def display_geojson_layer(
    args: DisplayGeojsonLayerArgs, meta: IngabeToolCallMetaArgs
) -> Dict[str, Any]:
    """Display inline GeoJSON polygons on the map with categorical fill colors.

    Use this when an analytical tool returns vector polygons (e.g. an insured
    parcel boundary with a composite_score, stress-zone clusters with severity,
    or AOI outlines). Pair with evaluate_insurance_trigger, find_stress_zones,
    or any tool that produces polygon evidence the user should SEE.

    The style_hint picks a categorical color ramp keyed off a property on each
    feature (composite_score, ndvi_mean, severity). The frontend renders the
    layer immediately and adds it to the user's layer panel.

    Pattern: compute (returns polygons + scored properties) → display_geojson_layer
    (paints them).
    """
    import json as _json

    try:
        bbox = [float(x.strip()) for x in args.bbox.split(",")]
        if len(bbox) != 4:
            return {"status": "error", "error": "bbox must have 4 values: west,south,east,north"}
    except ValueError:
        return {"status": "error", "error": "bbox values must be numbers"}

    preset = GEOJSON_STYLE_PRESETS.get(args.style_hint)
    if preset is None:
        return {
            "status": "error",
            "error": f"Unknown style_hint '{args.style_hint}'. Valid: {sorted(GEOJSON_STYLE_PRESETS.keys())}",
        }

    try:
        geojson = _json.loads(args.geojson)
    except _json.JSONDecodeError as e:
        return {"status": "error", "error": f"geojson is not valid JSON: {e}"}

    if not isinstance(geojson, dict) or geojson.get("type") not in ("FeatureCollection", "Feature"):
        return {"status": "error", "error": "geojson must be a Feature or FeatureCollection"}

    source_id = f"sage-geojson-{uuid.uuid4().hex[:8]}"

    async with kue_ephemeral_action(
        meta.conversation_id,
        f"Adding layer: {args.layer_name}",
        bounds=bbox,
    ) as payload:
        payload.updates["add_geojson_layer"] = geojson_layer_update(
            source_id=source_id,
            geojson=geojson,
            name=args.layer_name,
            bounds=bbox,
            style_hint=args.style_hint,
            style=preset,
        )
        await asyncio.sleep(0.2)

    feature_count = (
        len(geojson.get("features", []))
        if geojson.get("type") == "FeatureCollection"
        else 1
    )

    return {
        "status": "displayed",
        "source_id": source_id,
        "title": args.layer_name,
        "style_hint": args.style_hint,
        "feature_count": feature_count,
        "bbox": bbox,
    }


class DisplaySatelliteLayerArgs(BaseModel):
    bbox: str = Field(
        ...,
        description="Bounding box as 'west,south,east,north' in WGS84 coordinates, e.g. '29.44,-1.72,29.68,-1.50'",
    )
    date_from: str = Field(
        ...,
        description="Start date in ISO 8601 format, e.g. '2025-01-01'",
    )
    date_to: str = Field(
        ...,
        description="End date in ISO 8601 format, e.g. '2025-01-31'",
    )
    layer_name: str = Field(
        ...,
        description="Display name for the map layer, e.g. 'Musanze TCI Jan 2025'",
    )


def _build_cog_tile_url(
    visual_href: str,
    expression: str = "visual",
    nir_href: str = "",
    green_href: str = "",
    swir_href: str = "",
) -> str:
    base = "/api/cog-tiles/{z}/{x}/{y}.png"
    params = [f"url={visual_href}", f"expression={expression}"]
    if nir_href:
        params.append(f"nir_url={nir_href}")
    if green_href:
        params.append(f"green_url={green_href}")
    if swir_href:
        params.append(f"swir_url={swir_href}")
    return f"{base}?{'&'.join(params)}"


async def display_satellite_layer(
    args: DisplaySatelliteLayerArgs, meta: IngabeToolCallMetaArgs
) -> Dict[str, Any]:
    """Display satellite imagery (true color) on the map for a specific area and date range. Searches Earth Search for the best Sentinel-2 scene and adds it as a visible tile layer. Use this when the user wants to see satellite imagery on the map."""
    try:
        bbox = [float(x.strip()) for x in args.bbox.split(",")]
        if len(bbox) != 4:
            return {"status": "error", "error": "bbox must have 4 values: west,south,east,north"}
    except ValueError:
        return {"status": "error", "error": "bbox values must be numbers"}

    datetime_range = f"{args.date_from}/{args.date_to}"

    stac = STACService("earth_search")
    loop = asyncio.get_running_loop()
    try:
        result = await loop.run_in_executor(
            None,
            lambda: stac.search_imagery(
                bbox=bbox,
                datetime_range=datetime_range,
                max_cloud_cover=30.0,
                limit=5,
            ),
        )
    except Exception as e:
        logger.exception("STAC search failed for display_satellite_layer")
        return {"status": "error", "error": f"Satellite imagery search failed: {e}"}
    if "error" in result:
        # A failed search is not "no scenes found" (2026-10-07).
        logger.warning("STAC search failed for display_satellite_layer: %s", result["error"])
        return {"status": "error", "error": f"Satellite imagery search failed: {result['error']}"}

    items = result.get("items", [])
    if not items:
        return {
            "status": "error",
            "error": f"No Sentinel-2 scenes found for {datetime_range} with <30% cloud cover",
        }

    best = min(items, key=lambda x: x.get("cloud_cover", 100) or 100)

    assets = best.get("assets", {})
    visual_href = ""
    for key in ("visual", "thumbnail"):
        if key in assets:
            visual_href = assets[key]["href"]
            break

    if not visual_href:
        red_href = assets.get("red", assets.get("B04", {})).get("href", "")
        if not red_href:
            return {"status": "error", "error": "Scene has no visual or red band asset"}
        visual_href = red_href

    try:
        persisted = await persist_remote_cog_layer(
            map_id=meta.map_id,
            user_uuid=meta.session.get_user_id(),
            partner_id=meta.session.get_org_id(),
            layer_name=args.layer_name,
            remote_url=visual_href,
            bounds=bbox,
            expression="visual",
            style_hint="visual",
            extra_metadata={
                "source_catalog": "earth_search",
                "collection": "sentinel-2-l2a",
                "scene_id": best.get("id"),
                "scene_date": best.get("datetime"),
                "cloud_cover": best.get("cloud_cover"),
                "platform": best.get("platform"),
            },
        )
    except Exception as exc:
        logger.exception("Failed to persist satellite COG layer")
        return {"status": "error", "error": f"Could not save satellite layer: {exc}"}

    async with kue_ephemeral_action(
        meta.conversation_id,
        f"Adding satellite layer: {args.layer_name}",
        layer_id=persisted.layer_id,
        update_style_json=True,
        bounds=bbox,
    ) as payload:
        payload.updates["add_tile_layer"] = {
            "source_id": persisted.source_id,
            "tiles": [persisted.tile_url],
            "tileSize": 256,
            "maxzoom": 14,
            "name": args.layer_name,
            "bounds": bbox,
        }
        await asyncio.sleep(0.3)

    return {
        "status": "displayed",
        "layer_id": persisted.layer_id,
        "layer_name": args.layer_name,
        "source_id": persisted.source_id,
        "scene_id": best.get("id"),
        "scene_date": best.get("datetime"),
        "cloud_cover": best.get("cloud_cover"),
        "bbox": bbox,
    }

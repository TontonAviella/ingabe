from __future__ import annotations

import json
import logging
import math
import os
import tempfile
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Iterator, Sequence

from src.services.h3_risk_classes import legend, maplibre_color_expression
from src.database.models import LAYER_TYPE_VECTOR
from src.postgis_tiles import MVT_LAYER_NAME
from src.structures import get_async_db_connection
from src.upload.pmtiles import process_vector_layer_common
from src.utils import generate_id

logger = logging.getLogger(__name__)

DEFAULT_H3_PMTILES_MAXZOOM = 20
MAX_H3_PMTILES_MAXZOOM = 22


@dataclass(frozen=True)
class PersistedH3Layer:
    layer_id: str
    style_id: str
    pmtiles_key: str
    geoparquet_key: str | None
    pmtiles_maxzoom: int
    bounds: list[float] | None
    feature_count: int
    geometry_type: str


@dataclass(frozen=True)
class SavedLayer:
    layer_id: str
    style_id: str
    pmtiles_key: str
    geoparquet_key: str | None
    bounds: list[float] | None
    feature_count: int
    geometry_type: str


async def save_analysis_layer(
    *,
    feature_collection: dict[str, Any],
    user_uuid: str,
    map_id: str,
    project_id: str,
    layer_name: str,
    maxzoom: int,
    metadata: dict[str, Any],
    style_for: Callable[[str], list[dict[str, Any]]],
    replaces: Sequence[str] = (),
    drawn_at: Sequence[dict[str, Any]] = (),
) -> SavedLayer:
    """Save a result drawn as polygons as a real layer of the map, with its own style.

    GeoJSON is used only as an internal construction format here. The browser sees PMTiles for rendering,
    while GeoParquet is cached for downstream analytics and reuse. ``metadata`` is added to what the vector
    pipeline records; ``style_for(layer_id)`` gives the MapLibre layers. ``replaces`` are layers this one
    takes the place of on the map (an older picture of the same thing): they leave the map's list in the
    same step, and their rows stay. ``drawn_at``: which size of hexagon the style draws at which zoom
    ([{"h3_resolution", "minzoom", "maxzoom"}]); each then goes into the tiles of its own zooms only.
    """
    features = feature_collection.get("features")
    if not isinstance(features, list) or not features:
        raise ValueError("The result contains no features to save")

    layer_id = generate_id(prefix="L")
    style_id = generate_id(prefix="S")

    with tempfile.TemporaryDirectory() as temp_dir:
        geojson_path = os.path.join(temp_dir, f"{layer_id}.geojson")
        with open(geojson_path, "w", encoding="utf-8") as f:
            json.dump(feature_collection, f, separators=(",", ":"))
        lines_path = None
        if drawn_at:
            lines_path = os.path.join(temp_dir, f"{layer_id}.geojsonl")
            with open(lines_path, "w", encoding="utf-8") as f:
                f.writelines(json.dumps(one, separators=(",", ":")) + "\n" for one in _for_own_zooms(features, drawn_at, maxzoom))

        processed = await process_vector_layer_common(
            layer_id,
            geojson_path,
            layer_name,
            user_uuid,
            project_id,
            tippecanoe_maxzoom=maxzoom,
            lines_path=lines_path,
        )

    if not processed.pmtiles_key:
        raise RuntimeError("PMTiles generation failed")

    geoparquet_key = processed.metadata.geoparquet_key
    layer_metadata = processed.metadata.model_dump(exclude_none=True)
    layer_metadata.update(
        {
            "browser_transport": "pmtiles",
            "analytics_format": "geoparquet" if geoparquet_key else "pending",
            "geoparquet_key": geoparquet_key,
            "source_storage_format": "geoparquet" if geoparquet_key else None,
            "geojson_role": "temporary_backend_conversion_only",
            "pmtiles_key": processed.pmtiles_key,
            "pmtiles_maxzoom": maxzoom,
            **metadata,
        }
    )
    style_json = style_for(layer_id)

    async with get_async_db_connection() as conn:
        async with conn.transaction():
            await conn.execute(
                """
                INSERT INTO map_layers
                (layer_id, owner_uuid, name, type, metadata, bounds, geometry_type,
                 feature_count, source_map_id, s3_key, created_on, last_edited)
                VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7, $8, $9, $10,
                        CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                """,
                layer_id,
                user_uuid,
                layer_name,
                LAYER_TYPE_VECTOR,
                json.dumps(layer_metadata),
                processed.bounds,
                processed.geometry_type,
                processed.feature_count,
                map_id,
                geoparquet_key,
            )
            await conn.execute(
                """
                INSERT INTO layer_styles (style_id, layer_id, style_json, created_by)
                VALUES ($1, $2, $3::jsonb, $4)
                """,
                style_id,
                layer_id,
                json.dumps(style_json),
                user_uuid,
            )
            await conn.execute(
                """
                INSERT INTO map_layer_styles (map_id, layer_id, style_id)
                VALUES ($1, $2, $3)
                """,
                map_id,
                layer_id,
                style_id,
            )
            map_row = await conn.fetchrow(
                "SELECT layers FROM user_mundiai_maps WHERE id = $1 FOR UPDATE",
                map_id,
            )
            current_layers = [kept for kept in (map_row["layers"] or []) if kept not in replaces] if map_row else []
            if layer_id not in current_layers:
                await conn.execute(
                    """
                    UPDATE user_mundiai_maps
                    SET layers = $1, last_edited = CURRENT_TIMESTAMP
                    WHERE id = $2
                    """,
                    current_layers + [layer_id],
                    map_id,
                )

    return SavedLayer(
        layer_id=layer_id,
        style_id=style_id,
        pmtiles_key=processed.pmtiles_key,
        geoparquet_key=geoparquet_key,
        bounds=processed.bounds,
        feature_count=len(features),
        geometry_type=processed.geometry_type,
    )


def _for_own_zooms(features: Iterable[dict[str, Any]], drawn_at: Sequence[dict[str, Any]], maxzoom: int) -> Iterator[dict[str, Any]]:
    """The hexagons, each with the tiles it goes into: those of the zooms its size is drawn at, and one zoom on either side,
    because the map shows the tile above or below until the right one has come. Without this every size lies in every tile."""
    zooms = {
        band["h3_resolution"]: {
            "minzoom": min(max(math.floor(band["minzoom"]) - 1, 0), maxzoom),
            "maxzoom": min(math.ceil(band["maxzoom"]), maxzoom),
        }
        for band in drawn_at
    }
    for one in features:
        yield {**one, "tippecanoe": zooms[one["properties"]["h3_resolution"]]}


async def persist_h3_layer(
    *,
    result: dict[str, Any],
    user_uuid: str,
    map_id: str,
    project_id: str,
    layer_name: str,
    render_3d: bool,
    analysis_kind: str,
) -> PersistedH3Layer:
    """Persist an H3 analysis as a real map layer (save_analysis_layer), styled by its risk score."""

    feature_collection = result.get("geojson")
    if not isinstance(feature_collection, dict):
        raise ValueError("H3 result is missing GeoJSON feature collection")
    features = feature_collection.get("features")
    if not isinstance(features, list) or not features:
        raise ValueError("H3 result contains no features to persist")

    summary = (
        result.get("summary", {}) if isinstance(result.get("summary"), dict) else {}
    )
    zoom_resolution_map = summary.get("zoom_resolution_map")
    zoom_map = zoom_resolution_map if isinstance(zoom_resolution_map, list) else None
    pmtiles_maxzoom = h3_pmtiles_maxzoom_for_zoom_map(zoom_map)
    saved = await save_analysis_layer(
        feature_collection=feature_collection,
        user_uuid=user_uuid,
        map_id=map_id,
        project_id=project_id,
        layer_name=layer_name,
        maxzoom=pmtiles_maxzoom,
        metadata={
            "source": f"sage_{analysis_kind}",
            "analysis_kind": analysis_kind,
            "screening_model": result.get("screening_model", "h3_spatial_insight_v1"),
            "source_layer_id": summary.get("source_layer_id"),
            "h3_resolution": summary.get("h3_resolution"),
            "h3_resolutions": summary.get("h3_resolutions"),
            "adaptive_resolution": summary.get("adaptive_resolution"),
            "resolution_count": summary.get("resolution_count"),
            "resolution_cell_counts": summary.get("resolution_cell_counts"),
            "zoom_resolution_map": zoom_resolution_map,
            "risk_score_property": "risk_score",
        },
        style_for=lambda layer_id: build_h3_risk_maplibre_layers(
            layer_id, render_3d=render_3d, zoom_resolution_map=zoom_map
        ),
    )
    return PersistedH3Layer(
        layer_id=saved.layer_id,
        style_id=saved.style_id,
        pmtiles_key=saved.pmtiles_key,
        geoparquet_key=saved.geoparquet_key,
        pmtiles_maxzoom=pmtiles_maxzoom,
        bounds=saved.bounds,
        feature_count=saved.feature_count,
        geometry_type=saved.geometry_type,
    )


def h3_pmtiles_maxzoom_for_zoom_map(
    zoom_resolution_map: list[dict[str, Any]] | None,
) -> int:
    """Choose the PMTiles maxzoom needed for zoom-adaptive H3 overlays."""

    raw_config = os.environ.get("MUNDI_H3_PMTILES_MAXZOOM") or os.environ.get(
        "H3_PMTILES_MAXZOOM"
    )
    try:
        target = (
            int(raw_config)
            if raw_config is not None
            else DEFAULT_H3_PMTILES_MAXZOOM
        )
    except (TypeError, ValueError):
        target = DEFAULT_H3_PMTILES_MAXZOOM

    if zoom_resolution_map:
        for entry in zoom_resolution_map:
            if not isinstance(entry, dict):
                continue
            for key in ("minzoom", "maxzoom"):
                value = entry.get(key)
                if isinstance(value, (int, float)) and value < 24:
                    target = max(target, int(value))

    return max(13, min(MAX_H3_PMTILES_MAXZOOM, target))


def h3_resolution_filter(h3_resolution: int) -> list[Any]:
    """Match H3 resolution whether MVT encodes it as a number or a string."""
    return [
        "any",
        ["==", ["get", "h3_resolution"], h3_resolution],
        ["==", ["get", "h3_resolution"], str(h3_resolution)],
    ]


def build_h3_risk_maplibre_layers(
    layer_id: str,
    *,
    render_3d: bool,
    zoom_resolution_map: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    risk_color = maplibre_color_expression()
    risk_opacity = [
        "interpolate",
        ["linear"],
        ["coalesce", ["get", "risk_score"], 0],
        0,
        0.18,
        40,
        0.38,
        60,
        0.58,
        80,
        0.76,
        100,
        0.84,
    ]
    base = {
        "source": layer_id,
        "source-layer": MVT_LAYER_NAME,
    }
    zoom_bands = _normalized_zoom_bands(zoom_resolution_map)
    if zoom_bands:
        layers: list[dict[str, Any]] = []
        for band in zoom_bands:
            band_base = {
                **base,
                "filter": h3_resolution_filter(band["h3_resolution"]),
            }
            if band["minzoom"] > 0:
                band_base["minzoom"] = band["minzoom"]
            if band["maxzoom"] < 24:
                band_base["maxzoom"] = band["maxzoom"]
            resolution_suffix = f"r{band['h3_resolution']}"
            layers.append(
                _h3_risk_fill_layer(
                    band_base,
                    layer_id=layer_id,
                    risk_color=risk_color,
                    risk_opacity=risk_opacity,
                    render_3d=render_3d,
                    suffix=resolution_suffix,
                )
            )
            layers.append(
                {
                    **band_base,
                    "id": f"h3-risk-outline-{layer_id}-{resolution_suffix}",
                    "type": "line",
                    "paint": {
                        "line-color": [
                            "case",
                            [">=", ["coalesce", ["get", "risk_score"], 0], 60],
                            "#ffffff",
                            "#111827",
                        ],
                        "line-width": [
                            "interpolate",
                            ["linear"],
                            ["coalesce", ["get", "risk_score"], 0],
                            0,
                            0.75,
                            60,
                            1.4,
                            90,
                            2.2,
                        ],
                        "line-opacity": 0.92,
                    },
                }
            )
        return layers

    main_layer = _h3_risk_fill_layer(
        base,
        layer_id=layer_id,
        risk_color=risk_color,
        risk_opacity=risk_opacity,
        render_3d=render_3d,
    )

    return [
        main_layer,
        {
            **base,
            "id": f"h3-risk-outline-{layer_id}",
            "type": "line",
            "paint": {
                "line-color": [
                    "case",
                    [">=", ["coalesce", ["get", "risk_score"], 0], 60],
                    "#ffffff",
                    "#111827",
                ],
                "line-width": [
                    "interpolate",
                    ["linear"],
                    ["coalesce", ["get", "risk_score"], 0],
                    0,
                    0.75,
                    60,
                    1.4,
                    90,
                    2.2,
                ],
                "line-opacity": 0.92,
            },
        },
    ]


def _h3_risk_fill_layer(
    base: dict[str, Any],
    *,
    layer_id: str,
    risk_color: list[Any],
    risk_opacity: list[Any],
    render_3d: bool,
    suffix: str | None = None,
) -> dict[str, Any]:
    layer_suffix = f"-{suffix}" if suffix else ""
    base = {**base, "metadata": {"mundi:legend": legend()}}
    if render_3d:
        return {
            **base,
            "id": f"h3-risk-extrusion-{layer_id}{layer_suffix}",
            "type": "fill-extrusion",
            "paint": {
                "fill-extrusion-color": risk_color,
                "fill-extrusion-opacity": risk_opacity,
                "fill-extrusion-height": ["*", ["coalesce", ["get", "risk_score"], 0], 45],
                "fill-extrusion-base": 0,
            },
        }

    return {
        **base,
        "id": f"h3-risk-fill-{layer_id}{layer_suffix}",
        "type": "fill",
        "paint": {
            "fill-color": risk_color,
            "fill-opacity": risk_opacity,
        },
    }


def _normalized_zoom_bands(
    zoom_resolution_map: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    if not zoom_resolution_map:
        return []

    bands: list[dict[str, Any]] = []
    for entry in zoom_resolution_map:
        try:
            resolution = int(entry["h3_resolution"])
            minzoom = float(entry.get("minzoom", 0))
            maxzoom = float(entry.get("maxzoom", 24))
        except (TypeError, ValueError, KeyError):
            continue
        minzoom = max(0.0, min(24.0, minzoom))
        maxzoom = max(0.0, min(24.0, maxzoom))
        if maxzoom <= minzoom:
            continue
        bands.append(
            {
                "h3_resolution": resolution,
                "minzoom": minzoom,
                "maxzoom": maxzoom,
            }
        )
    return bands

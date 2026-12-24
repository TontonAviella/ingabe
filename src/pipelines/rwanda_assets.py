# Copyright (C) 2025 Ingabe Ltd.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.

"""Dagster assets for Rwanda agriculture data pipelines.

Asset groups:
  - rwanda_bootstrap:    Load admin boundaries (district, sector, cell) into PostGIS
  - rwanda_precompute:   Scheduled pre-computation (NDVI cache, anomalies, drought, weather)
  - rwanda_admin_index:  H3 <-> admin unit index

Cache tables (agri_indices, ndvi_field, anomaly_alerts, worldcover_admin_stats, etc.) are stored in
PostgreSQL for shared multi-session access.
"""

import asyncio
import itertools
import json
import logging
import os
from datetime import date, datetime, timedelta
from typing import Any, Dict, List

import numpy as np
import requests
from dagster import AssetExecutionContext, asset

from src.pipelines.resources import PostgresResource
from src.pipelines.posthog_observability import observed_dagster_asset
from src.services import forecast_fusion
from src.services.admin_boundaries import RWANDA_DISTRICTS

logger = logging.getLogger(__name__)

# geoBoundaries API — public, maintained by William & Mary geoLab
_GEOBOUNDARIES_ADM2_API = "https://www.geoboundaries.org/api/current/gbOpen/RWA/ADM2/"
_GEOBOUNDARIES_ADM3_API = "https://www.geoboundaries.org/api/current/gbOpen/RWA/ADM3/"
_GEOBOUNDARIES_ADM4_API = "https://www.geoboundaries.org/api/current/gbOpen/RWA/ADM4/"


@asset(
    group_name="rwanda_bootstrap",
    description="ETL: Fetch Rwanda district boundaries from geoBoundaries API → PostGIS",
)
def rwanda_admin_boundaries(
    context: AssetExecutionContext,
    postgres: PostgresResource,
) -> dict[str, Any]:
    """Extract Rwanda ADM2 district boundaries from geoBoundaries public API.

    Creates ``rwanda_district_boundaries`` PostGIS table with real geometries
    for all 30 districts.  Idempotent — skips if already populated.
    Source: geoBoundaries (CC-BY-4.0), William & Mary geoLab.
    """
    # Check if already populated
    try:
        existing = postgres.execute_query(
            "SELECT COUNT(*) FROM rwanda_district_boundaries"
        )
        if existing and existing[0][0] >= 30:
            context.log.info("rwanda_district_boundaries already has %d rows", existing[0][0])
            return {"status": "exists", "districts": existing[0][0]}
    except Exception:
        pass  # Table doesn't exist yet

    # ── Extract ───────────────────────────────────────────────────────────
    context.log.info("Fetching Rwanda ADM2 from geoBoundaries API...")
    try:
        api_resp = requests.get(_GEOBOUNDARIES_ADM2_API, timeout=30)
        api_resp.raise_for_status()
        geojson_url = api_resp.json().get("gjDownloadURL")
        if not geojson_url:
            return {"status": "error", "error": "No gjDownloadURL in API response"}

        geojson_resp = requests.get(geojson_url, timeout=120)
        geojson_resp.raise_for_status()
        features = geojson_resp.json().get("features", [])
    except Exception as e:
        context.log.error("Failed to fetch boundaries: %s", e)
        return {"status": "error", "error": str(e)}

    context.log.info("Downloaded %d district features", len(features))

    # ── Transform + Load ──────────────────────────────────────────────────
    with postgres.get_sync_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS postgis")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS rwanda_district_boundaries (
                    district VARCHAR PRIMARY KEY,
                    geom GEOMETRY(MultiPolygon, 4326),
                    bbox_west DOUBLE PRECISION,
                    bbox_south DOUBLE PRECISION,
                    bbox_east DOUBLE PRECISION,
                    bbox_north DOUBLE PRECISION
                )
            """)
            cur.execute("DELETE FROM rwanda_district_boundaries")

            loaded = 0
            for feat in features:
                name = feat["properties"].get("shapeName")
                if not name:
                    continue
                geom_json = json.dumps(feat["geometry"])
                cur.execute(
                    """
                    INSERT INTO rwanda_district_boundaries
                        (district, geom, bbox_west, bbox_south, bbox_east, bbox_north)
                    VALUES (
                        %s,
                        ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)),
                        ST_XMin(ST_Envelope(ST_GeomFromGeoJSON(%s))),
                        ST_YMin(ST_Envelope(ST_GeomFromGeoJSON(%s))),
                        ST_XMax(ST_Envelope(ST_GeomFromGeoJSON(%s))),
                        ST_YMax(ST_Envelope(ST_GeomFromGeoJSON(%s)))
                    )
                    """,
                    (name, geom_json, geom_json, geom_json, geom_json, geom_json),
                )
                loaded += 1

            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_rwanda_districts_geom
                ON rwanda_district_boundaries USING GIST (geom)
            """)
            conn.commit()

    context.log.info("Loaded %d district boundaries into PostGIS", loaded)
    return {"status": "ok", "districts_loaded": loaded}


@asset(
    group_name="rwanda_bootstrap",
    description="ETL: Fetch Rwanda ADM3 sector boundaries from geoBoundaries API → PostGIS",
)
def rwanda_sector_boundaries(
    context: AssetExecutionContext,
    postgres: PostgresResource,
) -> dict[str, Any]:
    """Extract Rwanda ADM3 sector boundaries from geoBoundaries public API.

    Creates ``rwanda_sector_boundaries`` PostGIS table with real geometries
    for all ~416 sectors.  Idempotent — skips if already populated.
    Source: geoBoundaries (CC-BY-4.0), William & Mary geoLab.
    """
    # Check if already populated
    try:
        existing = postgres.execute_query(
            "SELECT COUNT(*) FROM rwanda_sector_boundaries"
        )
        if existing and existing[0][0] >= 400:
            context.log.info("rwanda_sector_boundaries already has %d rows", existing[0][0])
            return {"status": "exists", "sectors": existing[0][0]}
    except Exception:
        pass  # Table doesn't exist yet

    # ── Extract ───────────────────────────────────────────────────────────
    context.log.info("Fetching Rwanda ADM3 from geoBoundaries API...")
    try:
        api_resp = requests.get(_GEOBOUNDARIES_ADM3_API, timeout=30)
        api_resp.raise_for_status()
        geojson_url = api_resp.json().get("gjDownloadURL")
        if not geojson_url:
            return {"status": "error", "error": "No gjDownloadURL in API response"}

        geojson_resp = requests.get(geojson_url, timeout=180)
        geojson_resp.raise_for_status()
        features = geojson_resp.json().get("features", [])
    except Exception as e:
        context.log.error("Failed to fetch ADM3 boundaries: %s", e)
        return {"status": "error", "error": str(e)}

    context.log.info("Downloaded %d sector features", len(features))

    # ── Transform + Load ──────────────────────────────────────────────────
    with postgres.get_sync_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS postgis")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS rwanda_sector_boundaries (
                    sector_id SERIAL PRIMARY KEY,
                    sector_name VARCHAR,
                    district_name VARCHAR,
                    geom GEOMETRY(MultiPolygon, 4326),
                    area_km2 DOUBLE PRECISION,
                    bbox_west DOUBLE PRECISION,
                    bbox_south DOUBLE PRECISION,
                    bbox_east DOUBLE PRECISION,
                    bbox_north DOUBLE PRECISION
                )
            """)
            cur.execute("DELETE FROM rwanda_sector_boundaries")

            loaded = 0
            for feat in features:
                props = feat.get("properties", {})
                sector_name = props.get("shapeName", "")
                # geoBoundaries ADM3 nests the parent district in shapeGroup
                district_name = props.get("shapeGroup", "")

                if not sector_name:
                    continue

                geom_json = json.dumps(feat["geometry"])
                cur.execute(
                    """
                    INSERT INTO rwanda_sector_boundaries
                        (sector_name, district_name, geom, area_km2,
                         bbox_west, bbox_south, bbox_east, bbox_north)
                    VALUES (
                        %s, %s,
                        ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)),
                        ST_Area(ST_Transform(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326), 32736)) / 1e6,
                        ST_XMin(ST_Envelope(ST_GeomFromGeoJSON(%s))),
                        ST_YMin(ST_Envelope(ST_GeomFromGeoJSON(%s))),
                        ST_XMax(ST_Envelope(ST_GeomFromGeoJSON(%s))),
                        ST_YMax(ST_Envelope(ST_GeomFromGeoJSON(%s)))
                    )
                    """,
                    (sector_name, district_name,
                     geom_json, geom_json, geom_json, geom_json, geom_json, geom_json),
                )
                loaded += 1

            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_rwanda_sectors_geom
                ON rwanda_sector_boundaries USING GIST (geom)
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_rwanda_sectors_district
                ON rwanda_sector_boundaries (LOWER(district_name))
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_rwanda_sectors_name
                ON rwanda_sector_boundaries (LOWER(sector_name))
            """)

            # Back-fill district_name from spatial join if geoBoundaries
            # didn't provide it (or provided the wrong parent level)
            try:
                cur.execute("""
                    UPDATE rwanda_sector_boundaries s
                    SET district_name = d.district
                    FROM rwanda_district_boundaries d
                    WHERE ST_Within(ST_Centroid(s.geom), d.geom)
                      AND (s.district_name IS NULL OR s.district_name = '')
                """)
                context.log.info("Back-filled district_name from spatial join")
            except Exception as e:
                context.log.warning("Could not back-fill district_name: %s", e)

            conn.commit()

    context.log.info("Loaded %d sector boundaries into PostGIS", loaded)
    return {"status": "ok", "sectors_loaded": loaded}


@asset(
    group_name="rwanda_bootstrap",
    description="ETL: Fetch Rwanda ADM4 cell boundaries from geoBoundaries API → PostGIS",
)
def rwanda_cell_boundaries(
    context: AssetExecutionContext,
    postgres: PostgresResource,
) -> dict[str, Any]:
    """Extract Rwanda ADM4 cell boundaries from geoBoundaries public API.

    Creates ``rwanda_cell_boundaries`` PostGIS table with real geometries
    for all ~2,148 cells.  Idempotent — skips if already populated.
    Source: geoBoundaries (CC-BY-4.0), William & Mary geoLab.
    """
    # Check if already populated
    try:
        existing = postgres.execute_query(
            "SELECT COUNT(*) FROM rwanda_cell_boundaries"
        )
        if existing and existing[0][0] >= 2000:
            context.log.info("rwanda_cell_boundaries already has %d rows", existing[0][0])
            return {"status": "exists", "cells": existing[0][0]}
    except Exception:
        pass  # Table doesn't exist yet

    # ── Extract ───────────────────────────────────────────────────────────
    context.log.info("Fetching Rwanda ADM4 from geoBoundaries API...")
    try:
        api_resp = requests.get(_GEOBOUNDARIES_ADM4_API, timeout=30)
        api_resp.raise_for_status()
        geojson_url = api_resp.json().get("gjDownloadURL")
        if not geojson_url:
            return {"status": "error", "error": "No gjDownloadURL in API response"}

        geojson_resp = requests.get(geojson_url, timeout=300)
        geojson_resp.raise_for_status()
        features = geojson_resp.json().get("features", [])
    except Exception as e:
        context.log.error("Failed to fetch ADM4 boundaries: %s", e)
        return {"status": "error", "error": str(e)}

    context.log.info("Downloaded %d cell features", len(features))

    # ── Transform + Load ──────────────────────────────────────────────────
    with postgres.get_sync_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS postgis")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS rwanda_cell_boundaries (
                    cell_id SERIAL PRIMARY KEY,
                    cell_name VARCHAR,
                    sector_name VARCHAR,
                    district_name VARCHAR,
                    geom GEOMETRY(MultiPolygon, 4326),
                    area_km2 DOUBLE PRECISION,
                    bbox_west DOUBLE PRECISION,
                    bbox_south DOUBLE PRECISION,
                    bbox_east DOUBLE PRECISION,
                    bbox_north DOUBLE PRECISION
                )
            """)
            cur.execute("DELETE FROM rwanda_cell_boundaries")

            loaded = 0
            for feat in features:
                props = feat.get("properties", {})
                # geoBoundaries ADM4 features have shapeName for cell name
                cell_name = props.get("shapeName", "")
                # Parent admin names — geoBoundaries nests these in properties
                sector_name = props.get("shapeGroup", "")
                district_name = props.get("shapeGroup", "")

                if not cell_name:
                    continue

                geom_json = json.dumps(feat["geometry"])
                cur.execute(
                    """
                    INSERT INTO rwanda_cell_boundaries
                        (cell_name, sector_name, district_name, geom, area_km2,
                         bbox_west, bbox_south, bbox_east, bbox_north)
                    VALUES (
                        %s, %s, %s,
                        ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326)),
                        ST_Area(ST_Transform(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326), 32736)) / 1e6,
                        ST_XMin(ST_Envelope(ST_GeomFromGeoJSON(%s))),
                        ST_YMin(ST_Envelope(ST_GeomFromGeoJSON(%s))),
                        ST_XMax(ST_Envelope(ST_GeomFromGeoJSON(%s))),
                        ST_YMax(ST_Envelope(ST_GeomFromGeoJSON(%s)))
                    )
                    """,
                    (cell_name, sector_name, district_name,
                     geom_json, geom_json, geom_json, geom_json, geom_json, geom_json),
                )
                loaded += 1

            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_rwanda_cells_geom
                ON rwanda_cell_boundaries USING GIST (geom)
            """)

            # Back-fill district_name from spatial join with districts table
            try:
                cur.execute("""
                    UPDATE rwanda_cell_boundaries c
                    SET district_name = d.district
                    FROM rwanda_district_boundaries d
                    WHERE ST_Within(ST_Centroid(c.geom), d.geom)
                """)
                context.log.info("Back-filled district_name from spatial join")
            except Exception as e:
                context.log.warning("Could not back-fill district_name: %s", e)

            conn.commit()

    context.log.info("Loaded %d cell boundaries into PostGIS", loaded)
    return {"status": "ok", "cells_loaded": loaded}


# ─── Pre-compute assets (scheduled, results cached in PostgreSQL) ────────────

# Rwanda admin districts for systematic field NDVI scanning (owned by
# src/services/admin_boundaries.py).




AGRI_INDEX_NAMES = ["ndvi", "evi", "ndwi", "savi", "ndre", "ndbi"]


def _district_index_stats(stats: dict[str, Any]) -> dict[str, float | None]:
    """Mean and std of each index over a district's scenes of the week, from get_agri_stats.

    All None when less than NDVI_MIN_CLEAR of the district was seen clearly: a few gaps in the cloud do not
    describe a district.
    """
    from src.services.deafrica_stac import NDVI_MIN_CLEAR

    known = stats["clear_share"] >= NDVI_MIN_CLEAR
    result: dict[str, float | None] = {}
    for name in AGRI_INDEX_NAMES:
        means = [
            iv[name]["mean"]
            for iv in stats["intervals"]
            if name in iv and iv[name].get("valid_pixels", 0) > 0
        ] if known else []
        result[f"{name}_mean"] = round(float(np.mean(means)), 4) if means else None
        result[f"{name}_std"] = round(float(np.std(means)), 4) if means else None
    return result


@asset(
    group_name="rwanda_precompute",
    description="Nightly: pre-warm district agri indices cache (30 districts = 30 PU)",
)
@observed_dagster_asset(
    asset_name="nightly_field_ndvi",
    pipeline_family="satellite_agri_indices",
    source_category="satellite",
    analysis_domain="agriculture",
    evidence_kind="district_ndvi_cache",
)
def nightly_field_ndvi(
    context: AssetExecutionContext,
    postgres: PostgresResource,
) -> dict[str, Any]:
    """Pre-warm district-level agri indices cache via Digital Earth Africa.

    Runs nightly at 2 AM UTC.  Reads Sentinel-2 L2A COGs from DE Africa's
    public S3 bucket (free, no credentials, no rate limits) and computes
    ALL 6 agricultural indices (NDVI, EVI, NDWI, SAVI, NDRE, NDBI) per
    district.  30 districts × ~7 band reads each.

    Results written to:
      - agri_indices_cache: for the cache-first get_agri_indices tool
      - ndvi_field_cache: backward compat for weekly analytics jobs
        (anomaly scan, yield risk, drought, phenology)

    A district seen clearly on less than NDVI_MIN_CLEAR of its area that week
    has no value: agri_indices_cache gets a row with empty indices (the job ran
    and could not see it; readers use the last clear week) and ndvi_field_cache
    gets none.

    Sectors and cells are NOT pre-warmed here — they use cache-on-first-
    request in the get_agri_indices handler to stay within API limits.
    """
    from src.services.deafrica_stac import get_deafrica_service

    dea = get_deafrica_service()

    # Get all districts from rwanda_district_boundaries
    try:
        district_rows = postgres.execute_query("""
            SELECT district, ST_AsGeoJSON(geom)
            FROM rwanda_district_boundaries
            ORDER BY district
        """)
    except Exception:
        district_rows = []

    if not district_rows:
        context.log.warning("No district boundaries available — run rwanda_admin_boundaries first")
        return {"status": "skipped", "reason": "no_district_boundaries"}

    context.log.info("Pre-warming %d districts with multi-index evalscript", len(district_rows))

    now = datetime.utcnow()
    date_from = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    date_to = now.strftime("%Y-%m-%d")
    week_start = date_from

    rows_written = 0
    too_cloudy = []
    errors = []

    for district, geom_geojson in district_rows:
        try:
            if not geom_geojson:
                continue

            geometry = json.loads(geom_geojson)

            stats = dea.get_agri_stats(
                geometry=geometry,
                date_from=date_from,
                date_to=date_to,
            )

            if "error" in stats:
                context.log.warning("DE Africa error for %s: %s", district, stats["error"])
                errors.append({"district": district, "error": stats["error"]})
                continue

            intervals = stats.get("intervals", [])
            if not intervals:
                continue

            index_stats = _district_index_stats(stats)
            total_pixels = 0
            for iv in intervals:
                if "ndvi" in iv:
                    total_pixels += iv["ndvi"].get("valid_pixels", 0)

            with postgres.get_sync_connection() as pg_conn:
                with pg_conn.cursor() as cur:
                    # Write to agri_indices_cache (primary cache for get_agri_indices tool)
                    cur.execute(
                        """
                        INSERT INTO agri_indices_cache
                            (admin_level, admin_name, parent_name, week_start,
                             ndvi_mean, ndvi_std, evi_mean, evi_std,
                             ndwi_mean, ndwi_std, savi_mean, savi_std,
                             ndre_mean, ndre_std, ndbi_mean, ndbi_std,
                             valid_pixels)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            "district", district, None, week_start,
                            index_stats.get("ndvi_mean"), index_stats.get("ndvi_std"),
                            index_stats.get("evi_mean"), index_stats.get("evi_std"),
                            index_stats.get("ndwi_mean"), index_stats.get("ndwi_std"),
                            index_stats.get("savi_mean"), index_stats.get("savi_std"),
                            index_stats.get("ndre_mean"), index_stats.get("ndre_std"),
                            index_stats.get("ndbi_mean"), index_stats.get("ndbi_std"),
                            total_pixels,
                        ),
                    )

                    # Write to ndvi_field_cache (backward compat for weekly analytics)
                    ndvi_mean = index_stats.get("ndvi_mean")
                    ndvi_std = index_stats.get("ndvi_std")
                    if ndvi_mean is not None:
                        cur.execute(
                            """
                            INSERT INTO ndvi_field_cache
                                (district, week_start, mean_ndvi, std_ndvi, min_ndvi, max_ndvi, valid_pixels)
                            VALUES (%s, %s, %s, %s, %s, %s, %s)
                            """,
                            (district, week_start, ndvi_mean, ndvi_std, ndvi_mean, ndvi_mean, total_pixels),
                        )
                pg_conn.commit()

            rows_written += 1
            if ndvi_mean is None:
                too_cloudy.append(district)
            context.log.info(
                "Pre-warm: %s NDVI=%s, %.0f%% of the district seen clearly",
                district, "unknown" if ndvi_mean is None else ndvi_mean, 100 * stats["clear_share"],
            )

        except Exception as e:
            context.log.error("Failed for district %s: %s", district, e)
            errors.append({"district": district, "error": str(e)})

    return {
        "status": "ok",
        "backend": "deafrica",
        "districts_processed": rows_written,
        "too_cloudy": too_cloudy,
        "indices": list(AGRI_INDEX_NAMES),
        "errors": errors,
        "date_range": f"{date_from}/{date_to}",
    }


@asset(
    group_name="rwanda_precompute",
    description="Nightly: purge analysis results older than 30 days; rain, NDVI and index records are kept",
)
def nightly_cache_cleanup(
    context: AssetExecutionContext,
    postgres: PostgresResource,
) -> dict[str, Any]:
    """Purge stale cache entries to keep PostgreSQL lean.

    Runs nightly at 2:30 AM UTC.  Deletes rows older than 30 days.
    ndvi_field_cache and agri_indices_cache are never purged: the seasonal
    drought index compares each week with the same weeks of earlier years
    (~30 districts × 52 weeks = 1,560 rows a year). Until 2026-10-07 they were
    purged after 365 days, so no earlier year could ever exist.
    weather_daily_cache is never purged either: the insurance rating needs a
    whole season of rain (30 districts x 365 days = 10,950 rows a year). Until
    2026-12-22 it was, which left about 31 days.
    """
    tables_purged: dict = {}

    with postgres.get_sync_connection() as pg_conn:
        with pg_conn.cursor() as cur:
            for table, ts_col in [
                ("anomaly_alerts_cache", "computed_at"),
                ("yield_risk_cache", "computed_at"),
                ("drought_cache", "computed_at"),
                ("phenology_cache", "computed_at"),
            ]:
                try:
                    purge_days = 30
                    cur.execute(f"SELECT COUNT(*) FROM {table}")
                    before = cur.fetchone()[0]
                    cur.execute(
                        f"DELETE FROM {table} WHERE {ts_col} < CURRENT_DATE - INTERVAL '{purge_days} days'"
                    )
                    cur.execute(f"SELECT COUNT(*) FROM {table}")
                    after = cur.fetchone()[0]
                    deleted = before - after
                    if deleted > 0:
                        tables_purged[table] = deleted
                        context.log.info("Purged %d rows from %s", deleted, table)
                except Exception as e:
                    # Table may not exist yet — that's fine
                    context.log.debug("Skipping %s: %s", table, e)
        pg_conn.commit()

    context.log.info("Cache cleanup done: %s", tables_purged)
    return {
        "status": "ok",
        "purge_threshold_days": {"default": 30},
        "kept_forever": ["ndvi_field_cache", "agri_indices_cache", "weather_daily_cache"],
        "tables_purged": tables_purged,
    }


@asset(
    group_name="rwanda_precompute",
    description="Nightly: compute parcel-level NDVI for user-uploaded fields → PostgreSQL cache",
)
@observed_dagster_asset(
    asset_name="nightly_parcel_ndvi",
    pipeline_family="satellite_parcel_ndvi",
    source_category="satellite",
    analysis_domain="agriculture",
    evidence_kind="parcel_ndvi_cache",
)
def nightly_parcel_ndvi(
    context: AssetExecutionContext,
    postgres: PostgresResource,
) -> dict[str, Any]:
    """Compute NDVI statistics for user-uploaded parcel boundaries.

    Runs nightly at 3 AM UTC.  Finds vector layers tagged with
    metadata->>'rwanda_parcels' = true, extracts individual feature
    geometries, and computes NDVI via Digital Earth Africa at 10m
    native resolution.

    Results go into ndvi_parcel_cache for Sage to read instantly.
    """
    import math
    import uuid

    from src.services.deafrica_stac import get_deafrica_service

    dea = get_deafrica_service()

    # Find parcel layers: user-uploaded vectors tagged as rwanda_parcels
    try:
        parcel_layers = postgres.execute_query("""
            SELECT layer_id, name
            FROM map_layers
            WHERE type = 'vector'
              AND (metadata->>'rwanda_parcels')::boolean = true
        """)
    except Exception:
        parcel_layers = []

    if not parcel_layers:
        context.log.info("No user-uploaded parcel layers found")
        return {"status": "no_parcels", "parcels_processed": 0}

    context.log.info("Found %d parcel layers to process", len(parcel_layers))

    now = datetime.utcnow()
    date_from = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    date_to = now.strftime("%Y-%m-%d")
    week_start = (now - timedelta(days=7)).strftime("%Y-%m-%d")

    total_parcels = 0
    errors = []

    for layer_id, layer_name in parcel_layers:
        try:
            # Try to get individual feature geometries from PostGIS
            # User-uploaded layers store features in a layer-specific table
            # or in the postgis_features table
            feature_rows = []

            # Check for features in the layer's PostGIS table
            try:
                feature_rows = postgres.execute_query(
                    """
                    SELECT
                        COALESCE(properties->>'name', properties->>'id',
                                 properties->>'parcel_id', 'parcel_' || ROW_NUMBER() OVER()),
                        ST_AsGeoJSON(geom)
                    FROM postgis_layer_%s
                    WHERE geom IS NOT NULL
                    LIMIT 500
                    """,
                    (layer_id.replace("-", "_"),),
                )
            except Exception:
                pass

            # Fallback: check if features stored via s3_key FlatGeoBuf
            if not feature_rows:
                context.log.info(
                    "No PostGIS features for layer %s — will process as single geometry",
                    layer_id,
                )
                # Get the layer's bounds as a single geometry
                try:
                    bounds_rows = postgres.execute_query(
                        """
                        SELECT name, ST_AsGeoJSON(
                            ST_MakeEnvelope(
                                (bounds->>'west')::float,
                                (bounds->>'south')::float,
                                (bounds->>'east')::float,
                                (bounds->>'north')::float,
                                4326
                            )
                        )
                        FROM map_layers
                        WHERE layer_id = %s
                        """,
                        (layer_id,),
                    )
                    if bounds_rows:
                        feature_rows = [(bounds_rows[0][0], bounds_rows[0][1])]
                except Exception:
                    pass

            if not feature_rows:
                context.log.warning("No features found for layer %s", layer_id)
                continue

            context.log.info(
                "Processing %d parcels from layer %s (%s)",
                len(feature_rows), layer_id, layer_name,
            )

            for parcel_name, geom_geojson in feature_rows:
                try:
                    if not geom_geojson:
                        continue

                    geometry = json.loads(geom_geojson)

                    stats = dea.get_field_stats(
                        geometry=geometry,
                        date_from=date_from,
                        date_to=date_to,
                        index="ndvi",
                    )

                    if "error" in stats:
                        errors.append({"parcel": parcel_name, "error": stats["error"]})
                        continue

                    intervals = stats.get("intervals", [])
                    if not intervals:
                        continue

                    ndvi_means = [
                        iv["ndvi"]["mean"]
                        for iv in intervals
                        if "ndvi" in iv
                        and iv["ndvi"].get("valid_pixels", 0) > 0
                        and not math.isnan(iv["ndvi"]["mean"])
                    ]
                    if not ndvi_means:
                        continue

                    mean_ndvi = float(np.mean(ndvi_means))
                    std_ndvi = float(np.std(ndvi_means))
                    min_ndvi = float(np.min(ndvi_means))
                    max_ndvi = float(np.max(ndvi_means))
                    total_pixels = sum(
                        iv["ndvi"].get("valid_pixels", 0)
                        for iv in intervals
                        if "ndvi" in iv
                    )

                    # Estimate area from pixel count (10m resolution = 0.01 ha/pixel)
                    area_ha = round(total_pixels * 0.01, 2)

                    parcel_id = str(uuid.uuid5(
                        uuid.NAMESPACE_URL,
                        f"{layer_id}/{parcel_name}",
                    ))

                    with postgres.get_sync_connection() as pg_conn:
                        with pg_conn.cursor() as cur:
                            cur.execute(
                                """
                                INSERT INTO ndvi_parcel_cache
                                    (parcel_id, parcel_name, layer_id, week_start,
                                     mean_ndvi, std_ndvi, min_ndvi, max_ndvi,
                                     valid_pixels, area_ha)
                                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                                """,
                                (parcel_id, parcel_name, str(layer_id), week_start,
                                 mean_ndvi, std_ndvi, min_ndvi, max_ndvi,
                                 total_pixels, area_ha),
                            )
                        pg_conn.commit()

                    total_parcels += 1

                except Exception as e:
                    errors.append({"parcel": parcel_name, "error": str(e)})

        except Exception as e:
            context.log.error("Failed processing layer %s: %s", layer_id, e)
            errors.append({"layer_id": str(layer_id), "error": str(e)})

    context.log.info(
        "Parcel NDVI complete: %d parcels processed, %d errors",
        total_parcels, len(errors),
    )
    return {
        "status": "ok",
        "parcels_processed": total_parcels,
        "layers_checked": len(parcel_layers),
        "errors_count": len(errors),
        "errors": errors[:10],
        "date_range": f"{date_from}/{date_to}",
    }


@asset(
    group_name="rwanda_precompute",
    description="Weekly: scan NDVI cache for anomalies → PostgreSQL alerts cache",
)
@observed_dagster_asset(
    asset_name="weekly_anomaly_scan",
    pipeline_family="satellite_ndvi_anomaly",
    source_category="satellite",
    analysis_domain="agriculture",
    evidence_kind="ndvi_anomaly_cache",
)
def weekly_anomaly_scan(
    context: AssetExecutionContext,
    postgres: PostgresResource,
) -> dict[str, Any]:
    """Detect NDVI anomalies across Rwanda using z-score analysis.

    Runs Monday 1 AM UTC.  Reads recent NDVI observations from the
    ndvi_field_cache (populated by nightly_field_ndvi), runs z-score
    anomaly detection per district, and writes alerts to the
    anomaly_alerts_cache table.

    Sage reads this table via the get_anomaly_alerts tool — users see
    results instantly.
    """
    from src.services.ml_inference import get_ml_service

    ml = get_ml_service()

    try:
        # Read recent NDVI cache data from PostgreSQL
        with postgres.get_sync_connection() as pg_conn:
            with pg_conn.cursor() as cur:
                # Get NDVI time series per district (last 8 weeks)
                cur.execute("""
                    SELECT district, week_start, mean_ndvi
                    FROM ndvi_field_cache
                    WHERE week_start >= CURRENT_DATE - INTERVAL '56 days'
                    ORDER BY district, week_start
                """)
                rows = cur.fetchall()

        if not rows:
            context.log.info("No NDVI cache data available — skipping anomaly scan")
            return {"status": "no_data", "alerts_created": 0}

        # Group by district
        district_series: Dict[str, List[Dict[str, Any]]] = {}
        for district, week_start, mean_ndvi in rows:
            if district not in district_series:
                district_series[district] = []
            district_series[district].append({
                "date": str(week_start),
                "mean_ndvi": float(mean_ndvi),
            })

        total_alerts = 0
        district_results = []

        for district, timeseries in district_series.items():
            if len(timeseries) < 3:
                context.log.debug(
                    "Skipping %s — only %d data points", district, len(timeseries)
                )
                continue

            # Run z-score anomaly detection
            anomaly_result = ml.detect_anomalies(timeseries)

            if "error" in anomaly_result:
                context.log.warning(
                    "Anomaly detection failed for %s: %s",
                    district, anomaly_result["error"],
                )
                continue

            anomalies = anomaly_result.get("anomalies", [])
            if not anomalies:
                continue

            # Write alerts to PostgreSQL cache
            with postgres.get_sync_connection() as pg_conn:
                with pg_conn.cursor() as cur:
                    for anomaly in anomalies:
                        severity = "high" if anomaly.get("z_score", 0) < -3.0 else "moderate"
                        cur.execute(
                            """
                            INSERT INTO anomaly_alerts_cache
                                (district, anomaly_date, observed_ndvi, expected_ndvi,
                                 z_score, severity)
                            VALUES (%s, %s, %s, %s, %s, %s)
                            """,
                            (
                                district,
                                anomaly.get("date"),
                                anomaly.get("value"),
                                anomaly.get("running_mean"),
                                anomaly.get("z_score"),
                                severity,
                            ),
                        )
                pg_conn.commit()

            alert_count = len(anomalies)
            total_alerts += alert_count
            district_results.append({
                "district": district,
                "alerts": alert_count,
                "severity_high": sum(
                    1 for a in anomalies if a.get("z_score", 0) < -3.0
                ),
            })
            context.log.info(
                "District %s: %d anomalies detected", district, alert_count
            )

        return {
            "status": "ok",
            "districts_scanned": len(district_series),
            "total_alerts": total_alerts,
            "district_results": district_results,
        }

    except Exception as e:
        context.log.exception("Weekly anomaly scan failed: %s", e)
        return {"status": "error", "error": str(e)}


@asset(
    group_name="rwanda_precompute",
    description="Weekly: run yield risk prediction per district → PostgreSQL cache",
)
@observed_dagster_asset(
    asset_name="weekly_yield_risk",
    pipeline_family="satellite_yield_risk",
    source_category="satellite",
    analysis_domain="agriculture",
    evidence_kind="yield_risk_cache",
)
def weekly_yield_risk(
    context: AssetExecutionContext,
    postgres: PostgresResource,
) -> dict[str, Any]:
    """Predict yield risk per district using Mann-Kendall trend analysis.

    Runs Monday 2 AM UTC.  Reads NDVI time series from ndvi_field_cache
    (populated by nightly_field_ndvi), runs Mann-Kendall trend + Theil-Sen
    slope per district, and writes risk assessments to yield_risk_cache.

    Sage reads this table via the get_yield_risk tool.
    """
    from src.services.ml_inference import get_ml_service

    ml = get_ml_service()

    try:
        with postgres.get_sync_connection() as pg_conn:
            with pg_conn.cursor() as cur:
                cur.execute("""
                    SELECT district, week_start, mean_ndvi
                    FROM ndvi_field_cache
                    WHERE week_start >= CURRENT_DATE - INTERVAL '90 days'
                    ORDER BY district, week_start
                """)
                rows = cur.fetchall()

        if not rows:
            context.log.info("No NDVI cache data — skipping yield risk")
            return {"status": "no_data", "districts_assessed": 0}

        # Group by district
        district_series: Dict[str, List[Dict[str, Any]]] = {}
        for district, week_start, mean_ndvi in rows:
            if district not in district_series:
                district_series[district] = []
            district_series[district].append({
                "date": str(week_start),
                "mean_ndvi": float(mean_ndvi),
            })

        assessed = 0
        results = []

        for district, timeseries in district_series.items():
            if len(timeseries) < 3:
                continue

            risk = ml.predict_yield_risk(timeseries)
            if "error" in risk:
                context.log.warning("Yield risk failed for %s: %s", district, risk["error"])
                continue

            with postgres.get_sync_connection() as pg_conn:
                with pg_conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO yield_risk_cache
                            (district, risk_level, risk_description, trend_slope,
                             kendall_tau, latest_ndvi, mean_ndvi, seasonal_deviation, observations)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            district,
                            risk.get("risk_level"),
                            risk.get("risk_description"),
                            risk.get("trend_slope"),
                            risk.get("kendall_tau"),
                            risk.get("latest_ndvi"),
                            risk.get("mean_ndvi"),
                            risk.get("seasonal_deviation"),
                            risk.get("observations"),
                        ),
                    )
                pg_conn.commit()

            assessed += 1
            results.append({"district": district, "risk_level": risk.get("risk_level")})
            context.log.info("Yield risk: %s → %s", district, risk.get("risk_level"))

        return {"status": "ok", "districts_assessed": assessed, "results": results}

    except Exception as e:
        context.log.exception("Weekly yield risk failed: %s", e)
        return {"status": "error", "error": str(e)}


@asset(
    group_name="rwanda_precompute",
    description="Weekly: drought detection per district → PostgreSQL cache",
)
@observed_dagster_asset(
    asset_name="weekly_drought_scan",
    pipeline_family="satellite_drought_scan",
    source_category="satellite",
    analysis_domain="agriculture",
    evidence_kind="drought_cache",
)
def weekly_drought_scan(
    context: AssetExecutionContext,
    postgres: PostgresResource,
) -> dict[str, Any]:
    """Detect drought conditions per district using VCI + NDWI analysis.

    Runs Monday 3 AM UTC.  Reads NDVI (and NDWI when available) from
    ndvi_field_cache, computes Vegetation Condition Index per district,
    and writes drought status to drought_cache table.
    """
    from src.services.ml_inference import get_ml_service

    ml = get_ml_service()

    try:
        with postgres.get_sync_connection() as pg_conn:
            with pg_conn.cursor() as cur:
                cur.execute("""
                    SELECT n.district, n.week_start, n.mean_ndvi,
                           a.ndwi_mean AS mean_ndwi
                    FROM ndvi_field_cache n
                    LEFT JOIN agri_indices_cache a
                      ON a.admin_level = 'district'
                      AND n.district = a.admin_name
                      AND n.week_start = a.week_start
                    ORDER BY n.district, n.week_start
                """)
                rows = cur.fetchall()

        if not rows:
            context.log.info("No NDVI cache data — skipping drought scan")
            return {"status": "no_data", "districts_scanned": 0}

        district_series: Dict[str, List[Dict[str, Any]]] = {}
        for district, week_start, mean_ndvi, mean_ndwi in rows:
            if district not in district_series:
                district_series[district] = []
            district_series[district].append({
                "date": str(week_start),
                "mean_ndvi": float(mean_ndvi),
                "mean_ndwi": float(mean_ndwi) if mean_ndwi is not None else None,
            })

        scanned = 0
        results = []

        for district, timeseries in district_series.items():
            if len(timeseries) < 3:
                continue

            drought = ml.detect_drought(timeseries)
            if "error" in drought:
                continue

            with postgres.get_sync_connection() as pg_conn:
                with pg_conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO drought_cache
                            (district, drought_status, current_vci, latest_ndvi,
                             latest_ndwi, drought_period_count, description)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            district,
                            drought.get("drought_status"),
                            drought.get("current_vci"),
                            drought.get("latest_ndvi"),
                            drought.get("latest_ndwi"),
                            drought.get("drought_period_count"),
                            drought.get("description"),
                        ),
                    )
                pg_conn.commit()

            scanned += 1
            results.append({"district": district, "status": drought.get("drought_status")})
            context.log.info("Drought: %s → %s (VCI=%s)",
                             district, drought.get("drought_status"), drought.get("current_vci"))

        return {"status": "ok", "districts_scanned": scanned, "results": results}

    except Exception as e:
        context.log.exception("Weekly drought scan failed: %s", e)
        return {"status": "error", "error": str(e)}


# A cell gets a week's value only if the week's scenes together saw at least
# this share of its pixels clear (inside, cloud-free, not water): a few clear
# pixels in one corner do not describe the cell. Pooled across scenes because a
# cell on a tile edge is seen in halves (Kirehe/Muhamba, 2026-10-22).
# Measured 2026-10-22 on 20 random cells: 7 met it that week (rainy season).
CELL_MIN_CLEAR_SHARE = 0.2
CELL_NDVI_WORKERS = 4  # one cell takes 4-46 s (2026-10-22); 2,148 cells one at a time ~10 h
# More failed cells than this share means the source was down, not that cells were cloudy:
# the run fails and the week's rows already stored stay.
CELL_MAX_ERROR_SHARE = 0.25


def _cell_ndvi_row(
    dea: Any, geometry: dict[str, Any], date_from: str, date_to: str,
) -> tuple[float, float, float, float, int] | None:
    """(mean, std, min, max, pixels) for a cell's week, or None if too little was clear.

    Each scene is clipped to the cell outline with water left out. The mean is
    over all clear pixels of the week (each scene weighted by its clear pixels);
    std, min and max are over the scene means. Remote reads run under the GDAL
    HTTP limits, so a stalled read fails this cell instead of holding the run.
    """
    import rasterio

    from src.services.gdal_http import GDAL_HTTP_TIMEOUTS

    with rasterio.Env(**GDAL_HTTP_TIMEOUTS):
        stats = dea.get_field_stats(
            geometry=geometry, date_from=date_from, date_to=date_to, index="ndvi",
            clip_to_geometry=True, drop_water=True,
        )
    if "error" in stats:
        raise RuntimeError(stats["error"])
    scenes = [iv["ndvi"] for iv in stats.get("intervals", []) if "ndvi" in iv]
    seen = [s for s in scenes if s.get("valid_pixels", 0) > 0]
    cell_pixels = max((int(s.get("inside_pixels", 0)) for s in scenes), default=0)
    pixels = sum(int(s["valid_pixels"]) for s in seen)
    if not seen or pixels < CELL_MIN_CLEAR_SHARE * cell_pixels:
        return None
    means = [float(s["mean"]) for s in seen]
    mean = sum(float(s["mean"]) * int(s["valid_pixels"]) for s in seen) / pixels
    return mean, float(np.std(means)), float(np.min(means)), float(np.max(means)), pixels


@asset(
    group_name="rwanda_precompute",
    description="Weekly: NDVI per cell (2,148 cells) -> PostgreSQL ndvi_cell_cache",
)
@observed_dagster_asset(
    asset_name="weekly_cell_ndvi",
    pipeline_family="satellite_cell_ndvi",
    source_category="satellite",
    analysis_domain="agriculture",
    evidence_kind="ndvi_cell_cache",
)
def weekly_cell_ndvi(
    context: AssetExecutionContext,
    postgres: PostgresResource,
) -> dict[str, Any]:
    """Fill ndvi_cell_cache, which the area comparison and the legacy NDVI tool read.

    Runs Sunday 20:00 UTC. Reads the last 7 days of Sentinel-2 from Digital
    Earth Africa (free) for every cell in rwanda_cell_boundaries, clipped to the
    cell and without cloud or water. A cell seen too little that week gets no
    row; readers average the last 30 days, so it shows the weeks that were seen.
    Until 2026-10-22 only run_cell_ndvi.py wrote this table, into a DuckDB file
    the app never reads, so the Postgres table stayed empty.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    from src.services.deafrica_stac import get_deafrica_service

    cells = postgres.execute_query("""
        SELECT cell_id, cell_name, district_name, ST_AsGeoJSON(geom)
        FROM rwanda_cell_boundaries
        WHERE geom IS NOT NULL
        ORDER BY cell_id
    """)
    if not cells:
        context.log.warning("No cell boundaries: run rwanda_cell_boundaries first")
        return {"status": "skipped", "reason": "no_cell_boundaries"}

    now = datetime.utcnow()
    date_from = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    date_to = now.strftime("%Y-%m-%d")
    week_start = date_from
    dea = get_deafrica_service()

    rows: list[tuple[Any, ...]] = []
    no_scene = 0
    errors: list[dict[str, str]] = []
    with ThreadPoolExecutor(max_workers=CELL_NDVI_WORKERS) as pool:
        futures = {
            pool.submit(_cell_ndvi_row, dea, json.loads(geom), date_from, date_to):
                (cell_id, cell, district)
            for cell_id, cell, district, geom in cells
        }
        for done, future in enumerate(as_completed(futures), start=1):
            cell_id, cell, district = futures[future]
            try:
                result = future.result()
            except Exception as e:
                errors.append({"cell": cell, "district": district, "error": str(e)[:200]})
                continue
            if result is None:
                no_scene += 1
            else:
                rows.append((cell_id, cell, district, week_start, *result))
            if done % 100 == 0:
                context.log.info(
                    "Cell NDVI %d/%d: %d rows, %d seen too little, %d errors",
                    done, len(cells), len(rows), no_scene, len(errors),
                )

    for err in errors[:10]:
        context.log.warning("Cell NDVI failed for %s/%s: %s", err["district"], err["cell"], err["error"])
    if len(errors) > CELL_MAX_ERROR_SHARE * len(cells):
        return {
            "status": "error",
            "error": f"{len(errors)} of {len(cells)} cells failed; first: {errors[0]['error']}",
            "cells_written": 0,
        }
    if not rows:  # nothing seen this week: keep whatever an earlier run stored for it
        context.log.warning("Cell NDVI: no cell was seen enough this week; nothing written")
        return {"status": "no_data", "cells": len(cells), "cells_written": 0, "errors": len(errors)}

    with postgres.get_sync_connection() as pg_conn:
        with pg_conn.cursor() as cur:
            cur.execute("DELETE FROM ndvi_cell_cache WHERE week_start = %s", (week_start,))
            cur.executemany(
                """
                INSERT INTO ndvi_cell_cache
                    (cell_id, cell_name, district_name, week_start,
                     mean_ndvi, std_ndvi, min_ndvi, max_ndvi, valid_pixels)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                rows,
            )
        pg_conn.commit()

    context.log.info(
        "Cell NDVI done: %d of %d cells written, %d seen too little, %d errors",
        len(rows), len(cells), no_scene, len(errors),
    )
    return {
        "status": "ok",
        "cells": len(cells),
        "cells_written": len(rows),
        "cells_seen_too_little": no_scene,
        "errors": len(errors),
        "date_range": f"{date_from}/{date_to}",
    }


# Composites already stored are read again this many days back: MODIS publishes a composite some days after
# its 8 days end, and a re-read replaces a composite read before all its tiles were out.
LST_REREAD_DAYS = 16  # composites this close to the newest stored one are read again (late reprocessing)
LST_RETRY_DAYS = 120  # a composite missing from this far back is tried again every run until it is read
LST_FIRST_COMPOSITE = date(2003, 1, 1)  # the normals start in 2003 (Aqua's first full year); an empty table fills from it
LST_STALE_DAYS = 47  # newest composite older than this: MODIS has likely stopped (its science ends in 2027)
LST_MAX_COMPOSITES_PER_RUN = 60  # oldest first: a long gap catches up over a few weeks (load history from a file)


@asset(
    group_name="rwanda_precompute",
    description="Weekly: MODIS 8-day ground temperature per district -> PostgreSQL lst_district_8day",
)
@observed_dagster_asset(
    asset_name="weekly_land_surface_temperature",
    pipeline_family="satellite_land_surface_temperature",
    source_category="satellite",
    analysis_domain="agriculture",
    evidence_kind="lst_district_8day",
)
def weekly_land_surface_temperature(
    context: AssetExecutionContext,
    postgres: PostgresResource,
) -> dict[str, Any]:
    """Add the MODIS 8-day land surface temperature composites published since the last run, per district.

    Runs Wednesday 03:00 UTC. Reads, for both satellites, every composite from LST_REREAD_DAYS before the newest
    stored one to today, plus any composite of the last LST_RETRY_DAYS that is still missing (one that failed is
    tried again next week), at most LST_MAX_COMPOSITES_PER_RUN oldest first; an empty table fills from
    LST_FIRST_COMPOSITE. Upserts one row per composite, satellite and district. The heat condition (src/services/land_surface_temperature.py) reads the table; its
    normals are every stored year, so they extend themselves. Fails (red in Dagster) when more than a quarter of
    the composites cannot be read; warns when the newest composite is older than LST_STALE_DAYS.
    """
    from src.services import land_surface_temperature as lst

    districts = [(name, json.loads(geom)) for name, geom in postgres.execute_query(
        "SELECT district, ST_AsGeoJSON(ST_Transform(geom, 4326)) FROM rwanda_district_boundaries WHERE geom IS NOT NULL")]
    if not districts:
        return {"status": "skipped", "reason": "no_district_boundaries"}
    newest = postgres.execute_query("SELECT max(composite_start) FROM lst_district_8day")[0][0]
    reread_from = newest - timedelta(days=LST_REREAD_DAYS) if newest else LST_FIRST_COMPOSITE
    start = max(LST_FIRST_COMPOSITE, newest - timedelta(days=LST_RETRY_DAYS)) if newest else LST_FIRST_COMPOSITE
    stored = {(d.isoformat(), p) for d, p in postgres.execute_query(
        "SELECT DISTINCT composite_start, product FROM lst_district_8day WHERE composite_start >= %s", (start,))}
    today = datetime.utcnow().date()
    wanted = {k: v for k, v in lst.composites(start, today).items() if k not in stored or k[0] >= reread_from.isoformat()}
    found = dict(sorted(wanted.items())[:LST_MAX_COMPOSITES_PER_RUN])  # oldest first
    written, failed = 0, []
    for (day, product), items in found.items():
        try:
            rows = lst.district_means(items, districts)
        except Exception as e:  # noqa: BLE001 - counted; too many failures fail the run below
            failed.append(f"{day} {product}: {str(e)[:160]}")
            continue
        with postgres.get_sync_connection() as pg_conn:
            with pg_conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO lst_district_8day
                        (district, composite_start, product, lst_day_k, day_clear_share, lst_night_k, night_clear_share)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (district, composite_start, product) DO UPDATE SET
                        lst_day_k = EXCLUDED.lst_day_k, day_clear_share = EXCLUDED.day_clear_share,
                        lst_night_k = EXCLUDED.lst_night_k, night_clear_share = EXCLUDED.night_clear_share,
                        computed_at = NOW()
                    """,
                    [(r["district"], day, product, r["lst_day_k"], r["day_clear_share"], r["lst_night_k"], r["night_clear_share"])
                     for r in rows],
                )
            pg_conn.commit()
        written += 1
    for f in failed[:10]:
        context.log.warning("LST composite not read: %s", f)
    if found and len(failed) > 0.25 * len(found):
        return {"status": "error", "error": f"{len(failed)} of {len(found)} composites not read; first: {failed[0]}"}
    latest = postgres.execute_query("SELECT max(composite_start) FROM lst_district_8day")[0][0]
    if latest is None or (today - latest).days > LST_STALE_DAYS:
        context.log.warning("Newest MODIS composite is %s: MODIS may have stopped (science ends 2027); switch to "
                            "Sentinel-3 SLSTR or VIIRS", latest)
    context.log.info("LST: %d composites written (%s..%s), %d failed, newest %s", written, start, today, len(failed), latest)
    return {"status": "ok", "composites_written": written, "composites_failed": len(failed),
            "from": start.isoformat(), "newest_composite": latest.isoformat() if latest else None}


@asset(
    group_name="rwanda_precompute",
    description="Weekly: crop phenology analysis per district → PostgreSQL cache",
)
@observed_dagster_asset(
    asset_name="weekly_phenology",
    pipeline_family="satellite_phenology",
    source_category="satellite",
    analysis_domain="agriculture",
    evidence_kind="phenology_cache",
)
def weekly_phenology(
    context: AssetExecutionContext,
    postgres: PostgresResource,
) -> dict[str, Any]:
    """Identify crop growth stages per district from NDVI phenology curves.

    Runs Monday 4 AM UTC.  Reads NDVI time series from ndvi_field_cache,
    identifies phenological stages (dormant, green_up, peak, senescence,
    harvest) per district, and writes current stage to phenology_cache.
    """
    from src.services.ml_inference import get_ml_service

    ml = get_ml_service()

    try:
        with postgres.get_sync_connection() as pg_conn:
            with pg_conn.cursor() as cur:
                cur.execute("""
                    SELECT district, week_start, mean_ndvi
                    FROM ndvi_field_cache
                    WHERE week_start >= CURRENT_DATE - INTERVAL '180 days'
                    ORDER BY district, week_start
                """)
                rows = cur.fetchall()

        if not rows:
            context.log.info("No NDVI cache data — skipping phenology")
            return {"status": "no_data", "districts_analyzed": 0}

        district_series: Dict[str, List[Dict[str, Any]]] = {}
        for district, week_start, mean_ndvi in rows:
            if district not in district_series:
                district_series[district] = []
            district_series[district].append({
                "date": str(week_start),
                "mean_ndvi": float(mean_ndvi),
            })

        analyzed = 0
        results = []

        for district, timeseries in district_series.items():
            if len(timeseries) < 4:
                continue

            pheno = ml.analyze_crop_phenology(timeseries)
            if "error" in pheno:
                continue

            with postgres.get_sync_connection() as pg_conn:
                with pg_conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO phenology_cache
                            (district, current_stage, peak_ndvi, peak_date,
                             green_up_start, senescence_start, harvest_date, observations)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            district,
                            pheno.get("current_stage"),
                            pheno.get("peak_ndvi"),
                            pheno.get("peak_date"),
                            pheno.get("green_up_start"),
                            pheno.get("senescence_start"),
                            pheno.get("harvest_date"),
                            pheno.get("observations"),
                        ),
                    )
                pg_conn.commit()

            analyzed += 1
            results.append({"district": district, "stage": pheno.get("current_stage")})
            context.log.info("Phenology: %s → %s", district, pheno.get("current_stage"))

        return {"status": "ok", "districts_analyzed": analyzed, "results": results}

    except Exception as e:
        context.log.exception("Weekly phenology failed: %s", e)
        return {"status": "error", "error": str(e)}


# The weather record starts here: ten days (the lag of plants behind rain) before Season A 2025/26,
# the oldest season the insurance rating asks for.
WEATHER_RECORD_START = date(2025, 8, 22)
WEATHER_LATENCY_DAYS = 9  # AgERA5 2_0 is about 8 days behind (checked 2026-10-04)
KIGALI = (-1.95, 30.06)  # lat, lon
CHIRPS_DAYS_KEPT_READY = 365  # both seasons the rating can be asked for
CHIRPS_TIMEOUT_S = 300.0
WEATHER_LATE_DAYS = 5  # a failed download fails the job only when its days are this much overdue
WEATHER_MONTHS_PER_RUN = 3  # about 5 minutes a month, and one job runs at a time


def missing_weather_days(
    on_record: set[tuple[str, date]], districts: list[str], start: date, end: date,
) -> list[list[date]]:
    """The days from start to end that some district has no row for, a list a month, newest month first."""
    days = (start + timedelta(days=i) for i in range((end - start).days + 1))
    missing = [day for day in days if any((name, day) not in on_record for name in districts)]
    months = [list(group) for _, group in itertools.groupby(missing, key=lambda day: (day.year, day.month))]
    return months[::-1]


@asset(
    group_name="rwanda_precompute",
    description="Daily: ingest AgERA5 weather data per district -> PostgreSQL cache",
)
@observed_dagster_asset(
    asset_name="daily_weather_ingest",
    pipeline_family="weather_ingest",
    source_category="weather",
    analysis_domain="agriculture",
    evidence_kind="agera5_weather_cache",
)
def daily_weather_ingest(
    context: AssetExecutionContext,
    postgres: PostgresResource,
) -> dict[str, Any]:
    """Fill the days missing from weather_daily_cache, up to 9 days ago, from AgERA5.

    Runs daily at 6 AM UTC, newest month first, at most WEATHER_MONTHS_PER_RUN
    months a run: a day lost to an outage, and the past back to
    WEATHER_RECORD_START, fill themselves. Per district (average over its
    bounding box): temperature mean, max and min (C), rain (mm/day), solar
    radiation (MJ/m2/day). A day is written only when every variable arrived,
    so a failed one is asked for again on the next run.

    Sage reads this table via the get_weather_stats tool.
    """
    from src.services.weather_service import AGERA5_VARIABLES, get_weather_service

    ws = get_weather_service()
    if ws is None or not ws.is_configured():
        context.log.error(
            "CDS API not configured — set CDSAPI_KEY env var. Weather cache not updated."
        )
        return {"status": "failed", "reason": "cds_api_not_configured: set CDSAPI_KEY"}

    district_rows = postgres.execute_query("""
        SELECT district, bbox_west, bbox_south, bbox_east, bbox_north
        FROM rwanda_district_boundaries
        ORDER BY district
    """)
    if not district_rows:
        context.log.warning("No district boundaries — run rwanda_admin_boundaries first")
        return {"status": "skipped", "reason": "no_district_boundaries"}
    district_geometries = [{"district": row[0], "bbox": tuple(row[1:5])} for row in district_rows]

    end_date = datetime.utcnow().date() - timedelta(days=WEATHER_LATENCY_DAYS)
    # The rating compares this record with CHIRPS, which is kept on disk by day for the whole country:
    # reading one place here means nobody waits for downloads later. Unread days are tried again tomorrow.
    chirps_days = [(WEATHER_RECORD_START + timedelta(days=i)).isoformat() for i in range((end_date - WEATHER_RECORD_START).days + 1)]
    forecast_fusion.fetch_chirps_daily(*KIGALI, chirps_days[-CHIRPS_DAYS_KEPT_READY:], CHIRPS_TIMEOUT_S)

    with postgres.get_sync_connection() as pg_conn:
        with pg_conn.cursor() as cur:
            cur.execute(
                "SELECT district, observation_date FROM weather_daily_cache "
                "WHERE precipitation IS NOT NULL AND observation_date BETWEEN %s AND %s",
                (WEATHER_RECORD_START, end_date),
            )
            on_record = {(row[0], row[1]) for row in cur.fetchall()}

    months = missing_weather_days(on_record, [d["district"] for d in district_geometries], WEATHER_RECORD_START, end_date)
    if not months:
        context.log.info("Weather record complete from %s to %s", WEATHER_RECORD_START, end_date)
        return {"status": "up_to_date", "range": f"{WEATHER_RECORD_START} to {end_date}"}

    days_written = rows_written = 0
    errors: list[str] = []
    overdue = False
    for days in months[:WEATHER_MONTHS_PER_RUN]:
        context.log.info("Downloading AgERA5 weather for %d days, %s to %s", len(days), days[0], days[-1])
        month = ws.download_agera5_month(days)
        for error in month["errors"]:
            context.log.warning("AgERA5 download failed: %s", error)
            errors.append(error)
            overdue = overdue or days[0] <= end_date - timedelta(days=WEATHER_LATE_DAYS)
        rows = [
            {"observation_date": day, **{key: stats.get(key) for key in ("district", *AGERA5_VARIABLES)}}
            for day, variables in sorted(month["days"].items()) if len(variables) == len(AGERA5_VARIABLES)
            for stats in ws.aggregate_to_districts({"variables": variables}, district_geometries)
            if (stats["district"], day) not in on_record and stats.get("precipitation") is not None
        ]
        with postgres.get_sync_connection() as pg_conn:
            with pg_conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO weather_daily_cache
                        (district, observation_date, temperature_mean, temperature_max,
                         temperature_min, precipitation, solar_radiation)
                    VALUES (%(district)s, %(observation_date)s, %(temperature_mean)s, %(temperature_max)s,
                            %(temperature_min)s, %(precipitation)s, %(solar_radiation)s)
                    """,
                    rows,
                )
            pg_conn.commit()
        written = {row["observation_date"] for row in rows}
        days_written += len(written)
        rows_written += len(rows)
        context.log.info("Weather record: wrote %d days, %d rows", len(written), len(rows))

    return {
        "status": "failed" if overdue else "ok",
        "reason": "; ".join(errors),
        "dates_processed": days_written,
        "total_rows": rows_written,
        "months_left": max(0, len(months) - WEATHER_MONTHS_PER_RUN),
    }


# ═══════════════════════════════════════════════════════════════════════════
# WorldCover Land-Cover Zonal Statistics
# ═══════════════════════════════════════════════════════════════════════════


@asset(
    group_name="rwanda_precompute",
    description=(
        "Monthly: ESRI 10m annual land use/land cover per Rwanda district, sector and cell "
        "-> PostgreSQL worldcover_admin_stats (read by Sage's query_worldcover_stats). "
        "Largest-cropland analysis is done on the fly per question."
    ),
)
@observed_dagster_asset(
    asset_name="worldcover_zonal_stats",
    pipeline_family="satellite_land_cover",
    source_category="satellite",
    analysis_domain="agriculture",
    evidence_kind="worldcover_admin_stats",
)
def worldcover_zonal_stats(
    context: AssetExecutionContext,
    postgres: PostgresResource,
) -> dict[str, Any]:
    """Memory-efficient LULC zonal stats using per-boundary windowed
    COG reads via WarpedVRT (ESRI tiles are UTM, we need EPSG:4326).

    Instead of loading the full Rwanda mosaic into memory, this approach:
      1.  Opens COG datasets lazily via WarpedVRT (UTM -> EPSG:4326)
      2.  For each boundary, reads only the bbox window via rasterio.merge
      3.  Frees memory after each admin level with gc.collect()
    """
    import gc

    from rasterio.features import geometry_mask
    from rasterio.merge import merge

    from src.worldcover import WORLDCOVER_CLASSES, newest_year, open_rwanda_datasets_warped

    PIXEL_AREA_HA = 0.01  # 10m x 10m = 100 m^2 = 0.01 hectares

    # ── Step 1: Open COG datasets via WarpedVRT (UTM -> EPSG:4326) ────────
    year = newest_year()  # one for the whole run: the table never holds two
    context.log.info("Opening the ESRI LULC COG datasets of %d via WarpedVRT...", year)
    try:
        wc_pairs = open_rwanda_datasets_warped(year)
    except Exception as e:
        context.log.error("Failed to open LULC tiles: %s", e)
        return {"status": "error", "error": f"No LULC tiles could be opened: {e}"}

    datasets = [vrt for vrt, _raw in wc_pairs]
    context.log.info("Opened %d COG datasets via WarpedVRT (EPSG:4326)", len(datasets))

    def _read_window(bbox: tuple[float, float, float, float]):
        """Read WorldCover data for a bounding box window from COGs."""
        west, south, east, north = bbox
        buf = 0.001  # small buffer to avoid edge clipping
        bounds = (west - buf, south - buf, east + buf, north + buf)
        arr, tfm = merge(datasets, bounds=bounds)
        return arr[0], tfm  # single band

    # ── Step 2: Zonal stats per boundary (windowed reads) ─────────────────
    context.log.info("Computing zonal stats with per-boundary windowed reads...")

    admin_queries = {
        "district": (
            "SELECT district AS name, NULL AS sector_name, NULL AS district_name, "
            "ST_AsGeoJSON(geom)::text, bbox_west, bbox_south, bbox_east, bbox_north "
            "FROM rwanda_district_boundaries"
        ),
        "sector": (
            "SELECT sector_name AS name, sector_name, district_name, "
            "ST_AsGeoJSON(geom)::text, bbox_west, bbox_south, bbox_east, bbox_north "
            "FROM rwanda_sector_boundaries"
        ),
        "cell": (
            "SELECT cell_name AS name, sector_name, district_name, "
            "ST_AsGeoJSON(geom)::text, bbox_west, bbox_south, bbox_east, bbox_north "
            "FROM rwanda_cell_boundaries"
        ),
    }

    all_stats_rows: list[list] = []

    for level, sql in admin_queries.items():
        rows = postgres.execute_query(sql)
        if not rows:
            context.log.warning("No rows for level %s", level)
            continue

        context.log.info("Processing %d %s boundaries...", len(rows), level)

        for i, row in enumerate(rows):
            name = row[0]
            if level == "district":
                sector_name, district_name = None, name
            elif level == "sector":
                sector_name, district_name = row[1], row[2]
            else:  # cell
                sector_name, district_name = row[1], row[2]

            geojson_str = row[3]
            bbox = (row[4], row[5], row[6], row[7])

            try:
                geom = json.loads(geojson_str)
                data, tfm = _read_window(bbox)
                h, w = data.shape
                mask = geometry_mask(
                    [geom], out_shape=(h, w), transform=tfm, invert=True
                )
                inside = data[mask]
                if inside.size == 0:
                    continue

                vals, counts = np.unique(inside, return_counts=True)
                for val, cnt in zip(vals, counts):
                    if val == 0:
                        continue
                    class_name = WORLDCOVER_CLASSES.get(int(val), f"unknown_{val}")
                    hectares = round(float(cnt) * PIXEL_AREA_HA, 2)
                    all_stats_rows.append([
                        level, name, district_name, sector_name,
                        int(val), class_name, int(cnt), hectares,
                    ])
            except Exception as e:
                if i < 3:
                    context.log.warning("%s/%s failed: %s", level, name, e)
                continue

            if (i + 1) % 100 == 0:
                context.log.info("  %s: %d/%d done", level, i + 1, len(rows))

        context.log.info("  %s level complete", level)
        gc.collect()

    context.log.info("Computed %d stat rows across all admin levels", len(all_stats_rows))

    # Close COG datasets (both VRT and raw)
    for vrt, raw_ds in wc_pairs:
        vrt.close()
        raw_ds.close()

    # ── Step 3: Write results to PostgreSQL ───────────────────────────────
    # Sage's query_worldcover_stats reads this table. Replaced in one transaction, so a reader sees the old rows
    # or the new ones, never none. A run that computed nothing (the tiles unreadable) keeps the old rows and fails.
    if not all_stats_rows:
        return {"status": "error", "error": "no land-cover statistics computed; the previous ones are kept"}
    with postgres.get_sync_connection() as pg_conn:
        with pg_conn.cursor() as cur:
            cur.execute("DELETE FROM worldcover_admin_stats")
            cur.executemany(
                "INSERT INTO worldcover_admin_stats (admin_level, admin_name, district_name, sector_name, lulc_year, "
                "class_value, class_name, pixel_count, area_hectares) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [(lvl, name, dist, sect, year, val, cls, cnt, ha)
                 for lvl, name, dist, sect, val, cls, cnt, ha in all_stats_rows],
            )
        pg_conn.commit()
    context.log.info("Wrote %d rows to worldcover_admin_stats", len(all_stats_rows))

    return {
        "status": "ok",
        "lulc_year": year,
        "admin_stat_rows": len(all_stats_rows),
        "total_districts": sum(1 for r in all_stats_rows if r[0] == "district"),
        "total_sectors": sum(1 for r in all_stats_rows if r[0] == "sector"),
        "total_cells": sum(1 for r in all_stats_rows if r[0] == "cell"),
    }


@asset(
    group_name="rwanda_admin_index",
    description=(
        "H3 admin index: every resolution-9 hexagon matched to province, district, "
        "sector, cell and village by shared area (h3_admin_overlap, h3_admin_cells). "
        "Run after boundaries change."
    ),
)
def rwanda_h3_admin_index(context: AssetExecutionContext) -> dict[str, Any]:
    from src.services.h3_admin_index import build_from_env

    summary = asyncio.run(build_from_env())
    context.log.info("H3 admin index: %s", summary)
    return summary


CLEAR_DAYS_S = 18 * 60  # a night's new passes take some two minutes; the rest goes to what is still missing of the 13 months


@asset(
    group_name="rwanda_precompute",
    description="Nightly: what each new satellite pass saw without clouds, for the whole country, and the newest land map → cache volume",
)
@observed_dagster_asset(
    asset_name="nightly_clear_days",
    pipeline_family="satellite_clear_days",
    source_category="satellite",
    analysis_domain="agriculture",
    evidence_kind="satellite_clear_days",
)
def nightly_clear_days(context: AssetExecutionContext) -> dict[str, Any]:
    """Keep up with the satellites: a question about any village, cell, sector or district then reads which days were clear from our
    own disk (src/services/clear_days.py) and leaves out its lakes with our own copy of the land map (src/worldcover.py). Runs at
    23:40 UTC (01:40 in Kigali), before the maps of the places are drawn again. When the kept days fall behind, or the land map
    cannot be fetched, the run fails, so that the alarm says so; questions then ask the archives, slower and just as right.
    """
    from src import worldcover
    from src.services import clear_days, place_land

    os.nice(15)
    today = date.today()
    night = clear_days.add(place_land.first_day(today), today, CLEAR_DAYS_S)
    context.log.info("Clear days: %s", night)
    fetched = worldcover.keep(year := worldcover.newest_year())
    context.log.info("Land map of %d: fetched %s", year, fetched or "nothing, it is here")
    if wrong := clear_days.behind(night, today):
        raise RuntimeError(f"The kept clear days fall behind: {wrong}")
    return {"status": "ok", **night, "land_map": year}


@asset(
    group_name="rwanda_precompute",
    description="Nightly: the satellite view (plants and soil moisture) of each drone photo in farm projects, made ahead",
)
@observed_dagster_asset(
    asset_name="nightly_satellite_views",
    pipeline_family="satellite_photo_views",
    source_category="satellite",
    analysis_domain="agriculture",
    evidence_kind="satellite_view_cache",
)
def nightly_satellite_views(
    context: AssetExecutionContext,
    postgres: PostgresResource,
) -> dict[str, Any]:
    """Keep a fresh satellite view of every drone photo in a farm project, so nobody waits for the first one.

    Runs nightly at midnight UTC (02:00 in Kigali), before the 02:00 UTC jobs. What is read again, and why it is
    one search a photo on most nights, is in src/services/satellite_ahead.py and satellite_view.refresh. The views
    are files on the cache volume the app reads. A map that already has a satellite layer, of a farm or of a place, gets it
    drawn again when the satellite has seen the land since. When no farm has had a pass for longer than the satellites
    ever leave one, the run fails, so that the alarm says so.
    """
    from src.services import land_maps, satellite_ahead

    rows = postgres.execute_query(satellite_ahead.PHOTOS_SQL, (satellite_ahead.FARM_INDUSTRIES,))
    photos = satellite_ahead.photo_boxes(rows)
    context.log.info("Satellite views ahead: %d photos with a place on the map (%d layers found)", len(photos), len(rows))
    night = satellite_ahead.make_ahead(photos, date.today())
    context.log.info("Satellite views ahead: %s", night)
    if photos and night["fresh"] == 0:
        # not one photo was left with a fresh view: the cache volume, the search or the code, not one photo's files.
        # Fail the run so the alarm says so.
        raise RuntimeError(f"No photo's satellite view could be refreshed: {night['done']}, {len(night['failed'])} failed")
    years = satellite_ahead.make_ahead(photos, date.today(), refresh=land_maps.make_ahead)
    context.log.info("Satellite views ahead, each photo's year and slope: %s", years)
    of_farms = postgres.execute_query(satellite_ahead.DRAWN_SQL, (satellite_ahead.DRAWN_KINDS,))
    of_places = postgres.execute_query(satellite_ahead.PLACES_SQL, ([land_maps.BY_KEY[key].kind for key in land_maps.PLACE_KEYS],))

    async def draw() -> tuple[dict[str, Any], dict[str, Any]]:  # in one loop: both save through the same connections
        return await satellite_ahead.draw_again(of_farms, date.today()), await satellite_ahead.draw_places_again(of_places, date.today())

    again, places = asyncio.run(draw())
    context.log.info("Satellite views ahead, layers drawn again: %s; places: %s", again, places)
    if quiet := satellite_ahead.quiet_since(photos, date.today()):
        raise RuntimeError(f"No satellite pass over any farm since {quiet}: the archive has stopped, or the search for passes has")
    if places["failed"]:
        raise RuntimeError(f"{len(places['failed'])} places could not be looked at again: {', '.join(places['failed'])}")
    if again["failed"]:
        raise RuntimeError(f"The satellite layers of {len(again['failed'])} maps could not be drawn again: {', '.join(again['failed'])}")
    if photos and len(years["failed"]) == len(photos):
        raise RuntimeError(f"No photo's year could be read from the satellite ({len(photos)} photos)")
    return {"status": "ok", **night, "drawn_again": again["drawn"] + places["drawn"]}


@asset(
    group_name="rwanda_precompute",
    description="Nightly: the drone maps that came since are packed smaller, with the same picture",
)
@observed_dagster_asset(
    asset_name="nightly_map_packing",
    pipeline_family="stored_maps",
    source_category="drone",
    analysis_domain="agriculture",
    evidence_kind="stored_map",
)
def nightly_map_packing(context: AssetExecutionContext) -> dict[str, Any]:
    """Pack new drone maps to about 40% of their size (src/services/map_repacking.py). Runs at 21:00 UTC (23:00 in Kigali).

    A map that could not be packed stays as it was and is tried again the next night; the run then fails, so the alarm
    says so. It gives way to everything else on the machine: someone may still be working.
    """
    from src.services import map_repacking

    os.nice(15)
    done = asyncio.run(map_repacking.tonight(context.log.info))
    if done.failed:
        raise RuntimeError(f"{len(done.failed)} maps could not be packed and stay as they were: {', '.join(done.failed)}")
    return {"status": "ok", "packed": len(done.switched), "waiting": len(done.waiting),
            "gb_before": round(done.before / 1e9, 2), "gb_after": round(done.after / 1e9, 2)}


"""PMTiles generation and S3 upload for vector layers."""

import asyncio
import json
import logging
import os
import tempfile
from typing import List, Optional

from boto3.s3.transfer import TransferConfig

from src.postgis_tiles import MVT_LAYER_NAME
from src.structures import get_async_db_connection
from src.symbology.llm import generate_maplibre_layers_for_layer_id
from src.upload.geoparquet import generate_geoparquet_from_ogr_source
from src.upload.models import VectorProcessingResult
from src.upload.preprocessing import get_layer_bounds_and_metadata
from src.utils import get_async_s3_client, get_bucket_name

logger = logging.getLogger(__name__)

one_shot_config = TransferConfig(multipart_threshold=5 * 1024**3)  # 5 GiB
MAX_TIPPECANOE_MAXZOOM = 22
EXPORT_SECONDS = 540.0  # somebody's own database may never answer; whoever waits for its copy holds a lock for ten minutes


def _normalize_tippecanoe_maxzoom(maxzoom: int | None) -> int | None:
    if maxzoom is None:
        return None
    return max(0, min(MAX_TIPPECANOE_MAXZOOM, int(maxzoom)))


def _build_flatgeobuf_reproject_command(
    *,
    output_path: str,
    ogr_source: str,
    dataset_layer: str | None = None,
) -> list[str]:
    command = [
        "ogr2ogr",
        "-f",
        "FlatGeobuf",
        "-t_srs",
        "EPSG:4326",
        "-nlt",
        "PROMOTE_TO_MULTI",
        "-nln",
        MVT_LAYER_NAME,
        "-skipfailures",
        "-lco",
        "SPATIAL_INDEX=YES",
    ]

    if ogr_source.startswith("CSV:"):
        command.extend(
            [
                "-oo",
                "X_POSSIBLE_NAMES=long,longitude,lng,x",
                "-oo",
                "Y_POSSIBLE_NAMES=lat,latitude,y",
                "-oo",
                "KEEP_GEOM_COLUMNS=NO",
            ]
        )

    command.extend([output_path, ogr_source])
    if dataset_layer is not None:
        command.append(dataset_layer)
    return command


def _build_tippecanoe_pmtiles_command(
    *,
    output_path: str,
    input_path: str,
    maxzoom: int | None = None,
) -> list[str]:
    command = [
        "tippecanoe",
        "-o",
        output_path,
        "-q",
    ]
    normalized_maxzoom = _normalize_tippecanoe_maxzoom(maxzoom)
    if normalized_maxzoom is None:
        command.append("-zg")
    else:
        command.extend(["-z", str(normalized_maxzoom)])
    command.extend(
        [
            "--drop-densest-as-needed",
            "-l",
            MVT_LAYER_NAME,
            input_path,
        ]
    )
    return command


def _build_ogr_pmtiles_fallback_command(
    *,
    output_path: str,
    input_path: str,
) -> list[str]:
    return [
        "ogr2ogr",
        "-f",
        "PMTiles",
        "-nln",
        MVT_LAYER_NAME,
        output_path,
        input_path,
    ]


async def generate_pmtiles_from_ogr_source(
    layer_id: str,
    ogr_source: str,
    feature_count: int,
    user_id: str | None = None,
    project_id: str | None = None,
    dataset_layer: str | None = None,
    tippecanoe_maxzoom: int | None = None,
) -> str:
    """Generate PMTiles from any OGR-compatible source and store in S3.

    Returns the S3 key of the uploaded PMTiles file.
    """
    bucket_name = get_bucket_name()

    with tempfile.TemporaryDirectory() as temp_dir:
        # Create local output PMTiles file
        local_output_file = os.path.join(temp_dir, f"layer_{layer_id}.pmtiles")
        # Reproject to EPSG:4326 and convert to FlatGeobuf
        reprojected_file = os.path.join(temp_dir, "reprojected.fgb")

        ogr_cmd = _build_flatgeobuf_reproject_command(
            output_path=reprojected_file,
            ogr_source=ogr_source,
            dataset_layer=dataset_layer,
        )

        process = await asyncio.create_subprocess_exec(
            *ogr_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()

        if process.returncode != 0:
            raise Exception(
                "Failed to reproject geospatial data. Please check that the source contains valid geometry."
            )

        # Run tippecanoe to generate pmtiles
        tippecanoe_cmd = _build_tippecanoe_pmtiles_command(
            output_path=local_output_file,
            input_path=reprojected_file,
            maxzoom=tippecanoe_maxzoom,
        )

        process = await asyncio.create_subprocess_exec(
            *tippecanoe_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()

        if process.returncode != 0:
            err_text = (stderr or b"").decode("utf-8", errors="ignore")
            # If tippecanoe can't guess maxzoom for single-point datasets, fall back to ogr2ogr PMTiles
            if (
                "Can't guess maxzoom (-zg) without at least two distinct feature locations"
                in err_text
            ):
                pmtiles_ogr_cmd = _build_ogr_pmtiles_fallback_command(
                    output_path=local_output_file,
                    input_path=reprojected_file,
                )
                process2 = await asyncio.create_subprocess_exec(
                    *pmtiles_ogr_cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout2, stderr2 = await process2.communicate()
                if process2.returncode != 0:
                    raise Exception(
                        f"ogr2ogr PMTiles fallback failed: {(stderr2 or b'').decode('utf-8', errors='ignore')}"
                    )
            else:
                raise Exception(
                    f"tippecanoe command failed with exit code {process.returncode}: {err_text}"
                )

        # Upload the PMTiles file to S3 with user_id and project_id in path if available
        if user_id and project_id:
            pmtiles_key = f"pmtiles/{user_id}/{project_id}/{layer_id}.pmtiles"
        else:
            # Fallback to old path if user_id/project_id not available
            pmtiles_key = f"pmtiles/layer/{layer_id}.pmtiles"
        s3 = await get_async_s3_client()
        await s3.upload_file(
            local_output_file, bucket_name, pmtiles_key, Config=one_shot_config
        )

        # Update the database with the PMTiles key (atomic JSONB merge — no race)
        metadata_update: dict[str, object] = {"pmtiles_key": pmtiles_key}
        normalized_maxzoom = _normalize_tippecanoe_maxzoom(tippecanoe_maxzoom)
        if normalized_maxzoom is not None:
            metadata_update["pmtiles_maxzoom"] = normalized_maxzoom
        async with get_async_db_connection() as conn:
            await conn.execute(
                """
                UPDATE map_layers
                SET metadata = COALESCE(metadata, '{}'::jsonb) || $1::jsonb
                WHERE layer_id = $2
                """,
                json.dumps(metadata_update),
                layer_id,
            )

        return pmtiles_key


async def postgis_layer_pmtiles_key(layer_id: str) -> str:
    """The S3 key of a PostGIS layer's PMTiles, generating and recording the file first if it has none."""
    async with get_async_db_connection() as conn:
        row = await conn.fetchrow(
            """
            SELECT metadata, postgis_connection_id, postgis_query, feature_count, owner_uuid, source_map_id
            FROM map_layers
            WHERE layer_id = $1
            """,
            layer_id,
        )
        if not row:
            raise ValueError(f"Layer {layer_id} not found")
        metadata = row["metadata"] or {}
        if isinstance(metadata, str):
            metadata = json.loads(metadata)
        if metadata.get("pmtiles_key"):
            return metadata["pmtiles_key"]

        project_id = "unknown"
        if row["source_map_id"]:
            project_row = await conn.fetchrow(
                "SELECT project_id FROM user_mundiai_maps WHERE id = $1",
                row["source_map_id"],
            )
            if project_row:
                project_id = project_row["project_id"]

    return await generate_pmtiles_for_postgis_layer(
        layer_id,
        row["postgis_connection_id"],
        row["postgis_query"],
        row["feature_count"] or 1,
        str(row["owner_uuid"]),
        project_id,
    )


async def generate_pmtiles_for_postgis_layer(
    layer_id: str,
    postgis_connection_id: str,
    query: str,
    feature_count: int,
    user_id: str,
    project_id: str,
) -> str:
    """Generate PMTiles from a PostGIS query result and store in S3.

    Pipeline: PostGIS → ogr2ogr (FlatGeoBuf) → Tippecanoe → PMTiles → S3.
    Returns the S3 key of the uploaded PMTiles file.
    """
    if feature_count <= 0:
        raise ValueError("Cannot generate PMTiles for layer with no features")

    # Look up the connection URI
    async with get_async_db_connection() as conn:
        row = await conn.fetchrow(
            "SELECT connection_uri FROM project_postgres_connections WHERE id = $1",
            postgis_connection_id,
        )
    if not row:
        raise ValueError(f"PostGIS connection {postgis_connection_id} not found")
    connection_uri = row["connection_uri"]

    bucket_name = get_bucket_name()

    with tempfile.TemporaryDirectory() as temp_dir:
        reprojected_file = os.path.join(temp_dir, "reprojected.fgb")
        local_output_file = os.path.join(temp_dir, f"layer_{layer_id}.pmtiles")

        # Export PostGIS query result to FlatGeoBuf via ogr2ogr
        ogr_cmd = [
            "ogr2ogr",
            "-f", "FlatGeobuf",
            "-t_srs", "EPSG:4326",
            "-nlt", "PROMOTE_TO_MULTI",
            "-skipfailures",
            "-nln", "reprojectedfgb",
            reprojected_file,
            f"PG:{connection_uri}",
            "-sql", query,
        ]

        process = await asyncio.create_subprocess_exec(
            *ogr_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), EXPORT_SECONDS)
        except TimeoutError:
            raise RuntimeError(f"the database did not give layer {layer_id} within {EXPORT_SECONDS:.0f} s") from None
        finally:
            if process.returncode is None:  # it did not end in time, or nobody waits for it any more
                process.kill()
                await process.wait()

        if process.returncode != 0:
            raise Exception(
                f"ogr2ogr PostGIS export failed: {(stderr or b'').decode('utf-8', errors='ignore')}"
            )

        # Run tippecanoe to generate PMTiles
        tippecanoe_cmd = [
            "tippecanoe",
            "-o", local_output_file,
            "-q",
            "-zg",
            "--drop-densest-as-needed",
            "-l", "reprojectedfgb",
            reprojected_file,
        ]

        process = await asyncio.create_subprocess_exec(
            *tippecanoe_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()

        if process.returncode != 0:
            err_text = (stderr or b"").decode("utf-8", errors="ignore")
            if (
                "Can't guess maxzoom (-zg) without at least two distinct feature locations"
                in err_text
            ):
                pmtiles_ogr_cmd = [
                    "ogr2ogr", "-f", "PMTiles",
                    local_output_file, reprojected_file,
                ]
                process2 = await asyncio.create_subprocess_exec(
                    *pmtiles_ogr_cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout2, stderr2 = await process2.communicate()
                if process2.returncode != 0:
                    raise Exception(
                        f"ogr2ogr PMTiles fallback failed: {(stderr2 or b'').decode('utf-8', errors='ignore')}"
                    )
            else:
                raise Exception(
                    f"tippecanoe command failed with exit code {process.returncode}: {err_text}"
                )

        # Upload to S3
        pmtiles_key = f"pmtiles/{user_id}/{project_id}/{layer_id}.pmtiles"
        s3 = await get_async_s3_client()
        await s3.upload_file(
            local_output_file, bucket_name, pmtiles_key, Config=one_shot_config
        )

        # Update layer metadata with pmtiles_key (atomic JSONB merge)
        async with get_async_db_connection() as conn:
            await conn.execute(
                """
                UPDATE map_layers
                SET metadata = COALESCE(metadata, '{}'::jsonb) || $1::jsonb
                WHERE layer_id = $2
                """,
                json.dumps({"pmtiles_key": pmtiles_key}),
                layer_id,
            )

        return pmtiles_key


async def process_vector_layer_common(
    layer_id: str,
    ogr_source: str,
    layer_name: str,
    user_id: str,
    project_id: str,
    dataset_layer: str | None = None,
    tippecanoe_maxzoom: int | None = None,
) -> VectorProcessingResult:
    """Unified processing pipeline for vector layers from any source.

    Extracts metadata, generates PMTiles, and creates MapLibre styles.

    Args:
        layer_id: Generated layer ID.
        ogr_source: OGR-compatible source path or URI.
        layer_name: Display name for the layer.
        user_id: User ID for ownership.
        project_id: Project ID for organization.
        dataset_layer: Optional sublayer name.

    Returns:
        :class:`VectorProcessingResult` ready for database insertion.
    """
    # Extract bounds and metadata from the source
    layer_info = await get_layer_bounds_and_metadata(
        ogr_source, "vector", dataset_layer=dataset_layer
    )

    bounds = layer_info.bounds
    geometry_type = layer_info.geometry_type
    feature_count = layer_info.feature_count
    metadata_updates = layer_info.metadata_updates

    # Add base metadata
    metadata_updates.source = "remote" if not ogr_source.startswith("/") else "upload"
    metadata_updates.layer_name = layer_name

    if feature_count and feature_count > 0:
        try:
            geoparquet = await generate_geoparquet_from_ogr_source(
                layer_id=layer_id,
                ogr_source=ogr_source,
                user_id=user_id,
                project_id=project_id,
                dataset_layer=dataset_layer,
            )
            metadata_updates.geoparquet_key = geoparquet.key
            metadata_updates.geoparquet_size_bytes = geoparquet.size_bytes
            metadata_updates.geoparquet_compression = geoparquet.compression
            metadata_updates.geoparquet_crs = geoparquet.crs
            metadata_updates.analytics_format = "geoparquet"
            metadata_updates.source_storage_format = "geoparquet"
            metadata_updates.geoanalytics_primary = True
        except Exception as e:
            logger.warning("GeoParquet analytics generation failed for %s: %s", ogr_source, e)
            metadata_updates.analytics_format = "pending"
            metadata_updates.geoanalytics_primary = False

    # Generate PMTiles for vector layers with features
    pmtiles_key: Optional[str] = None
    if feature_count and feature_count > 0:
        try:
            pmtiles_key = await generate_pmtiles_from_ogr_source(
                layer_id,
                ogr_source,
                feature_count,
                user_id,
                project_id,
                dataset_layer=dataset_layer,
                tippecanoe_maxzoom=tippecanoe_maxzoom,
            )
            metadata_updates.pmtiles_key = pmtiles_key
            metadata_updates.pmtiles_maxzoom = _normalize_tippecanoe_maxzoom(
                tippecanoe_maxzoom
            )
        except Exception as e:
            logger.warning("PMTiles generation failed for %s: %s", ogr_source, e)
            # Continue without PMTiles - not critical

    # Generate MapLibre style for vector layers
    maplibre_style: Optional[List[dict]] = None
    if geometry_type != "unknown":
        maplibre_style = generate_maplibre_layers_for_layer_id(layer_id, geometry_type)

    return VectorProcessingResult(
        layer_id=layer_id,
        bounds=bounds,
        geometry_type=geometry_type,
        feature_count=feature_count,
        metadata=metadata_updates,
        pmtiles_key=pmtiles_key,
        maplibre_style=maplibre_style,
        layer_type="vector",
    )

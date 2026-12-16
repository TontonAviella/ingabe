"""Picture-map upload handler: a KMZ of map picture tiles becomes one drone map, like an uploaded GeoTIFF.

Which KMZ files are picture maps, and how their tiles become a GeoTIFF, belongs to src/upload/kmz_map.py. The layer
itself is the raster path's. The GeoTIFF holds the same pixels as the KMZ's most detailed level, so the KMZ is not
kept once the layer exists.
"""

import asyncio
import dataclasses
import os
import shutil
import tempfile

from fastapi import HTTPException, status

from src.upload import kmz_map
from src.upload.base import BaseUploadHandler, HandlerResult, UploadContext
from src.upload.handlers.raster_handler import RasterUploadHandler
from src.upload.keys import upload_key


class KmzMapUploadHandler(BaseUploadHandler):
    """Handles a KMZ that is a map saved as picture tiles (Agisoft Metashape and others)."""

    async def preprocess(self, ctx: UploadContext) -> HandlerResult:
        temp_dir = tempfile.mkdtemp(prefix="kmz-map-", dir=os.path.dirname(ctx.temp_file_path))
        geotiff = os.path.join(temp_dir, f"{ctx.layer_id}.tif")
        try:
            tiles = await asyncio.to_thread(kmz_map.map_tiles, ctx.temp_file_path)
            await asyncio.to_thread(kmz_map.write_geotiff, ctx.temp_file_path, tiles, geotiff)
        except kmz_map.UnreadableMap as e:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
        except BaseException:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise
        ctx.metadata_dict["original_format"] = "kmz_map_tiles"
        return HandlerResult(
            layer_type="raster",
            updated_temp_file_path=geotiff,
            updated_s3_key=upload_key(ctx.user_id, ctx.project_id, ctx.layer_id, ".tif"),
            updated_file_ext=".tif",
            temp_dir_to_cleanup=temp_dir,
            keep_uploaded_file=False,
        )

    async def create_layers(self, ctx: UploadContext, result: HandlerResult) -> HandlerResult:
        """The GeoTIFF becomes a raster layer like any other."""
        assert result.updated_temp_file_path is not None
        geotiff = dataclasses.replace(
            ctx, temp_file_path=result.updated_temp_file_path, file_ext=".tif",
            file_size_bytes=os.path.getsize(result.updated_temp_file_path),
        )
        return await RasterUploadHandler().create_layers(geotiff, result)

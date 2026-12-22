"""Upload handler registry — dispatches file extensions to handlers."""

import asyncio
import zipfile

from src.services import heic_photos, photo_inspections
from src.upload import kmz_map
from src.upload.archive import member_names
from src.upload.base import BaseUploadHandler
from src.upload.handlers.csv_handler import CSVUploadHandler
from src.upload.handlers.kmz_map_handler import KmzMapUploadHandler
from src.upload.handlers.photo_set_handler import PhotoSetUploadHandler
from src.upload.handlers.pointcloud_handler import PointCloudUploadHandler
from src.upload.handlers.raster_handler import RasterUploadHandler, gdalinfo_json, has_map_position
from src.upload.handlers.vector_handler import VectorUploadHandler

# Extension → handler mapping.
# Add new formats here (e.g. ".zarr": ZarrUploadHandler()).
_HANDLER_MAP: dict[str, BaseUploadHandler] = {
    # CSV
    ".csv": CSVUploadHandler(),
    # Raster
    ".tif": RasterUploadHandler(),
    ".tiff": RasterUploadHandler(),
    ".jpg": RasterUploadHandler(),
    ".jpeg": RasterUploadHandler(),
    ".png": RasterUploadHandler(),
    ".dem": RasterUploadHandler(),
    # Point cloud
    ".las": PointCloudUploadHandler(),
    ".laz": PointCloudUploadHandler(),
    # Vector (default for everything else handled by fallback)
    ".geojson": VectorUploadHandler(),
    ".fgb": VectorUploadHandler(),
    ".gpkg": VectorUploadHandler(),
    ".shp": VectorUploadHandler(),
    ".kml": VectorUploadHandler(),
    ".kmz": VectorUploadHandler(),
    ".zip": VectorUploadHandler(),
    ".pmtiles": VectorUploadHandler(),
}

# Default handler for unrecognized extensions
_DEFAULT_HANDLER = VectorUploadHandler()

# Photo inspections are recognised by what the file holds, not its extension (see handler_for).
_PHOTO_SET_HANDLER = PhotoSetUploadHandler()
# So are maps saved as picture tiles in a KMZ: the same extension also carries points and outlines.
_KMZ_MAP_HANDLER = KmzMapUploadHandler()

RASTER_EXTS = frozenset({".tif", ".tiff", ".jpg", ".jpeg", ".png", ".dem"})
POINT_CLOUD_EXTS = frozenset({".las", ".laz"})


def get_handler(file_ext: str) -> BaseUploadHandler:
    """Return the appropriate handler for a file extension."""
    return _HANDLER_MAP.get(file_ext.lower(), _DEFAULT_HANDLER)


async def handler_for(file_ext: str, file_path: str) -> BaseUploadHandler:
    """The handler for the uploaded file at `file_path`: get_handler(file_ext), except that with photo inspections
    switched on a ZIP of photos (no shapefile in it) and a JPG/PNG that GDAL cannot place on the map become a photo
    inspection, and a ZIP holding a 3D model goes the same way, to be refused there as a 3D model. A KMZ that is a
    map saved as picture tiles becomes a drone map, not a vector layer."""
    ext = file_ext.lower()
    if ext == ".kmz" and await asyncio.to_thread(_is_picture_map, file_path):
        return _KMZ_MAP_HANDLER
    if photo_inspections.enabled():
        if ext == ".zip" and await asyncio.to_thread(_for_photo_inspection, file_path):
            return _PHOTO_SET_HANDLER
        if ext in heic_photos.EXTENSIONS:
            return _PHOTO_SET_HANDLER  # never a map; no other program opens it (heic_photos says why)
        if ext in photo_inspections.PHOTO_EXTENSIONS:
            info = await gdalinfo_json(file_path)
            if info is None or not has_map_position(info):
                return _PHOTO_SET_HANDLER
    return get_handler(ext)


def _for_photo_inspection(zip_path: str) -> bool:
    try:
        names = member_names(zip_path)
    except zipfile.BadZipFile:
        return False  # not a ZIP: the vector path reports it as today
    # A 3D model with no photo in it is refused either way; the photo path says it is a 3D model.
    return photo_inspections.is_photo_set(names) or photo_inspections.is_model_archive(names)


def _is_picture_map(kmz_path: str) -> bool:
    try:
        return bool(kmz_map.map_tiles(kmz_path))
    except kmz_map.UnreadableMap:
        return True  # a picture map past the limits: refused there, with the reason
    except zipfile.BadZipFile:
        return False  # not a ZIP: the vector path reports it as before


def get_layer_type(file_ext: str) -> str:
    """Determine layer type from file extension."""
    ext = file_ext.lower()
    if ext in RASTER_EXTS:
        return "raster"
    if ext in POINT_CLOUD_EXTS:
        return "point_cloud"
    return "vector"

"""A map saved as picture tiles in a KMZ (src/upload/kmz_map.py) becomes one GeoTIFF with the same pixels."""

import io
import json
import os
import struct
import tempfile
import zipfile
import zlib
from types import SimpleNamespace

import numpy as np
import pytest
import rasterio
from fastapi import HTTPException
from PIL import Image
from rasterio.enums import ColorInterp

from src.upload import kmz_map
from src.upload.base import UploadContext
from src.upload.handlers.kmz_map_handler import KmzMapUploadHandler
from src.upload.handlers.vector_handler import VectorUploadHandler
from src.upload.registry import handler_for

SIDE = 32
WEST, NORTH, STEP = 29.5237, -2.2128, 0.001  # the most detailed tiles are STEP degrees wide

pytestmark = pytest.mark.asyncio


def _pixels(seed, alpha=255):
    pixels = np.random.default_rng(seed).integers(1, 255, (SIDE, SIDE, 4), dtype=np.uint8)
    pixels[..., 3] = alpha
    return pixels


def _picture(pixels, kind="PNG"):
    buffer = io.BytesIO()
    Image.fromarray(pixels if kind == "PNG" else pixels[..., :3]).save(buffer, kind)
    return buffer.getvalue()


def _grey16():
    buffer = io.BytesIO()
    Image.fromarray(np.full((SIDE, SIDE), 40_000, dtype=np.uint16)).save(buffer, "PNG")
    return buffer.getvalue()


def _claims_to_be_huge():
    """A few bytes whose header says 20,000 x 20,000 pixels."""
    chunks = (b"IHDR" + struct.pack(">IIBBBBB", 20_000, 20_000, 8, 2, 0, 0, 0), b"IDAT" + zlib.compress(b"0"))
    return b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(chunk) - 4) + chunk + struct.pack(">I", zlib.crc32(chunk)) for chunk in chunks)


def _overlay(href, column, row, size=1.0, extra="", shift=0.0):
    west, north = WEST + column * STEP + shift, NORTH - row * STEP
    return (f"<GroundOverlay><Icon><href>{href}</href></Icon><LatLonBox><west>{west!r}</west>"
            f"<east>{west + size * STEP!r}</east><south>{north - size * STEP!r}</south><north>{north!r}</north>"
            f"{extra}</LatLonBox></GroundOverlay>")


def _kml(*parts, namespace="http://www.opengis.net/kml/2.2"):
    return f'<?xml version="1.0"?><kml xmlns="{namespace}"><Document>{"".join(parts)}</Document></kml>'


def _kmz(path, files):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return str(path)


@pytest.fixture
def metashape_like(tmp_path):
    """Two levels like Metashape writes them: an overview in doc.kml and the detail in a linked folder; the detail
    misses the north-east tile, and one tile is half transparent."""
    half = _pixels(2)
    half[:, : SIDE // 2, 3] = 0
    tiles = {(0, 0): _pixels(1), (0, 1): half, (1, 1): _pixels(3)}
    files = {"doc.kml": _kml(_overlay("a.png", 0, 0, size=2.0)), "a.png": _picture(_pixels(9)),
             "d0/doc.kml": _kml(*(_overlay(f"t%20{c}{r}.png", c, r) for c, r in tiles))}
    files.update({f"d0/t {c}{r}.png": _picture(p) for (c, r), p in tiles.items()})
    return _kmz(tmp_path / "NOZA 2D.kmz", files), tiles


async def test_the_most_detailed_tiles_are_copied_unchanged_into_one_geotiff(metashape_like, tmp_path):
    kmz, tiles = metashape_like
    target = str(tmp_path / "map.tif")
    kmz_map.write_geotiff(kmz, kmz_map.map_tiles(kmz), target)
    with rasterio.open(target) as out:
        assert (out.width, out.height, out.count) == (2 * SIDE, 2 * SIDE, 4)
        assert out.crs.to_epsg() == 4326
        assert out.bounds == pytest.approx((WEST, NORTH - 2 * STEP, WEST + 2 * STEP, NORTH))
        assert out.colorinterp[3] == ColorInterp.alpha  # or the gaps would be drawn as solid colour
        pixels = np.moveaxis(out.read(), 0, 2)
    for (column, row), expected in tiles.items():
        got = pixels[row * SIDE:(row + 1) * SIDE, column * SIDE:(column + 1) * SIDE]
        np.testing.assert_array_equal(got, expected)
    assert not pixels[:SIDE, SIDE:].any()  # no tile there: transparent, not filled from the overview


async def test_jpg_tiles_and_one_single_picture_work(tmp_path):
    kmz = _kmz(tmp_path / "one.kmz", {"doc.kml": _kml(_overlay("files/o.jpg", 0, 0), namespace="http://earth.google.com/kml/2.1"),
                                      "files/o.jpg": _picture(_pixels(4), "JPEG")})
    target = str(tmp_path / "one.tif")
    kmz_map.write_geotiff(kmz, kmz_map.map_tiles(kmz), target)
    with rasterio.open(target) as out:
        assert (out.width, out.height) == (SIDE, SIDE)
        assert (out.read(4) == 255).all()


async def test_only_a_picture_map_takes_the_new_path(metashape_like, tmp_path):
    assert isinstance(await handler_for(".KMZ", metashape_like[0]), KmzMapUploadHandler)
    placemark = "<Placemark><Point><coordinates>29.5,-2.2</coordinates></Point></Placemark>"
    files = {"a.png": _picture(_pixels(1))}
    mixed = _kmz(tmp_path / "mixed.kmz", files | {"doc.kml": _kml(_overlay("a.png", 0, 0), placemark)})
    icons = _kmz(tmp_path / "icons.kmz", files | {"doc.kml": _kml(placemark)})
    online = _kmz(tmp_path / "online.kmz", files | {"doc.kml": _kml(_overlay("http://example.com/a.png", 0, 0))})
    not_a_zip = tmp_path / "broken.kmz"
    not_a_zip.write_bytes(b"not a zip")
    nowhere = _kmz(tmp_path / "nowhere.kmz", files | {"doc.kml": _kml(_overlay("a.png", float("nan"), 0))})
    for other in (mixed, icons, online, nowhere, str(not_a_zip), "test_fixtures/VancouverNeighborhoods.kmz"):
        assert isinstance(await handler_for(".kmz", other), VectorUploadHandler), other


async def test_a_large_outlines_file_with_an_icon_stays_a_vector_file(tmp_path, monkeypatch):
    monkeypatch.setattr(kmz_map, "MAX_KML_BYTES", 10_000)
    icon = {"pin.png": _picture(_pixels(1))}
    outlines = "<Placemark><Polygon/></Placemark>"
    for kml in (_kml(outlines * 1_000), _kml("<Folder/>" * 5_000)):  # stops at the first outline; or past the limit
        assert kmz_map.map_tiles(_kmz(tmp_path / "parcels.kmz", icon | {"doc.kml": kml})) == []
    with pytest.raises(kmz_map.UnreadableMap, match="too many pictures"):
        kmz_map.map_tiles(_kmz(tmp_path / "map.kmz", icon | {"doc.kml": _kml(_overlay("pin.png", 0, 0) * 5_000)}))


@pytest.mark.parametrize("encoding", ["GB2312", "no-such-encoding"])
async def test_a_kml_in_an_unknown_encoding_is_left_to_the_vector_path(tmp_path, encoding):
    kml = _kml(_overlay("a.png", 0, 0)).replace('version="1.0"', f'version="1.0" encoding="{encoding}"')
    kmz = _kmz(tmp_path / "other.kmz", {"doc.kml": kml.encode(), "a.png": _picture(_pixels(1))})
    assert isinstance(await handler_for(".kmz", kmz), VectorUploadHandler)


async def test_one_picture_placed_twice_is_drawn_twice(tmp_path):
    kmz = _kmz(tmp_path / "twice.kmz", {"doc.kml": _kml(_overlay("a.png", 0, 0), _overlay("a.png", 1, 0)),
                                        "a.png": _picture(_pixels(1))})
    target = str(tmp_path / "twice.tif")
    kmz_map.write_geotiff(kmz, kmz_map.map_tiles(kmz), target)
    with rasterio.open(target) as out:
        assert out.width == 2 * SIDE and (out.read(4) == 255).all()


async def test_coordinates_rounded_to_centimetres_still_make_one_grid(tmp_path):
    step, files = 0.00001234, {"a.png": _picture(_pixels(1))}  # 1.4 m tiles; 8 decimals are 1 mm
    boxes = "".join(
        f"<GroundOverlay><Icon><href>a.png</href></Icon><LatLonBox><west>{29.5 + c * step:.8f}</west>"
        f"<east>{29.5 + (c + 1) * step:.8f}</east><south>{-2.2 - step:.8f}</south><north>-2.2</north></LatLonBox>"
        "</GroundOverlay>" for c in range(150))
    kmz = _kmz(tmp_path / "rounded.kmz", files | {"doc.kml": _kml(boxes)})
    target = str(tmp_path / "rounded.tif")
    kmz_map.write_geotiff(kmz, kmz_map.map_tiles(kmz), target)
    with rasterio.open(target) as out:
        assert out.width == 150 * SIDE


async def test_a_geotiff_cut_short_by_a_full_disk_is_not_accepted(metashape_like, tmp_path, monkeypatch):
    real = kmz_map._check_whole

    def cut_short(target, blocks):
        assert blocks == {(0, 0), (0, 1), (1, 1)}
        real(target, blocks)
        os.truncate(target, os.path.getsize(target) - 2_000)
        real(target, blocks)

    monkeypatch.setattr(kmz_map, "_check_whole", cut_short)
    with pytest.raises((OSError, rasterio.errors.RasterioError)):
        kmz_map.write_geotiff(metashape_like[0], kmz_map.map_tiles(metashape_like[0]), str(tmp_path / "cut.tif"))


async def test_only_blocks_that_show_something_are_expected_in_the_file():
    alpha = np.zeros((300, 300), dtype=np.uint8)  # a tile from pixel (300, 600), over blocks of 512
    alpha[0, 211] = alpha[0, 212] = 255  # the last pixel of block column 0, the first of column 1
    assert kmz_map._visible_blocks(alpha, 300, 600, 512, 512) == [(0, 1), (1, 1)]
    assert kmz_map._visible_blocks(np.zeros((32, 32), dtype=np.uint8), 0, 0, 32, 32) == []


async def test_a_kml_that_declares_entities_is_not_expanded(tmp_path):
    entities = '<!DOCTYPE kml [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
    kml = _kml(_overlay("a.png", 0, 0), "<name>&b;</name>").replace("<kml", entities + "<kml", 1)
    kmz = _kmz(tmp_path / "entities.kmz", {"doc.kml": kml, "a.png": _picture(_pixels(1))})
    assert kmz_map.map_tiles(kmz) == []


@pytest.mark.parametrize("overlays, reason", [
    ([("a.png", 0, 0, 1.0, "<rotation>12</rotation>")], "turned"),
    ([("a.png", 0, 0), ("b.png", 1.4, 0)], "line up"),
    ([("a.png", 0, 0), ("b.png", 0, 0)], "line up"),
    ([("a.png", 0, 0), ("small.png", 1, 0)], "different sizes"),
    ([("a.png", 0, 0), ("damaged.png", 1, 0)], "damaged"),
    ([("a.png", 0, 0), ("b.png", 80_000, 0)], "too large"),
    ([("a.png", 0, 0), ("b.png", 10, 0, 2.0)], "more than one map"),
    ([("a.png", 0, 0, 4.0), ("b.png", 4, 0, 4.0), ("edge.png", 8, 0, 1.0)], "more than one map"),
    ([("grey16.png", 0, 0)], "not colours"),
    ([("huge.png", 0, 0)], "too large"),
    ([("a.png", 0, 0), ("padded.png", 1, 0)], "too large"),
])
async def test_a_map_that_cannot_be_joined_is_refused_with_a_plain_reason(tmp_path, overlays, reason):
    kmz = _kmz(tmp_path / "bad.kmz", {
        "doc.kml": _kml(*(_overlay(*o) for o in overlays)), "a.png": _picture(_pixels(1)), "b.png": _picture(_pixels(2)),
        "small.png": _picture(_pixels(3)[:16, :16]), "damaged.png": b"\x89PNG broken",
        "edge.png": _picture(_pixels(5)[:, :8]), "grey16.png": _grey16(), "huge.png": _claims_to_be_huge(),
        "padded.png": _picture(_pixels(6)) + bytes(2 * 1024 ** 2)})
    with pytest.raises(kmz_map.UnreadableMap, match=reason) as refused:
        kmz_map.write_geotiff(kmz, kmz_map.map_tiles(kmz), str(tmp_path / "bad.tif"))
    assert "GeoTIFF" in str(refused.value)  # what to do instead


def _context(kmz, conn=None):
    return UploadContext(
        map_id="M1", layer_id="L1", layer_name="NOZA_2D", file_basename="NOZA_2D", user_id="u1", project_id="P1",
        temp_file_path=kmz, file_ext=".kmz", file_size_bytes=os.path.getsize(kmz), s3_key="uploads/u1/P1/L1.kmz",
        metadata_dict={"original_filename": "NOZA_2D.kmz"}, conn=conn, bucket_name="b")


async def test_the_upload_becomes_a_raster_layer_stored_as_a_geotiff(metashape_like, monkeypatch):
    saved = []

    async def execute(_sql, *values):
        saved.append(values)

    async def info(path, *, stats=False):
        assert path.endswith("L1.tif")
        return {"size": [64, 64], "bands": [{"band": 1}, {"band": 2}, {"band": 3}, {"band": 4, "colorInterpretation": "Alpha"}],
                 "cornerCoordinates": {"upperLeft": [29, -2], "lowerRight": [30, -3]},
                 "coordinateSystem": {"wkt": 'GEOGCRS["WGS 84",ID["EPSG",4326]]'}}

    monkeypatch.setattr("src.upload.handlers.raster_handler.gdalinfo_json", info)
    ctx = _context(metashape_like[0], SimpleNamespace(execute=execute))
    handler = KmzMapUploadHandler()
    result = await handler.preprocess(ctx)
    assert result.layer_type == "raster" and result.updated_s3_key == "uploads/u1/P1/L1.tif"
    assert not result.keep_uploaded_file  # the GeoTIFF has the same pixels; the KMZ would be a second copy
    assert os.path.dirname(result.temp_dir_to_cleanup) == os.path.dirname(ctx.temp_file_path)
    ctx.s3_key = result.updated_s3_key
    result = await handler.create_layers(ctx, result)
    assert result.created_layer_ids == ["L1"]
    _, _, name, kind, metadata, _, _, _, key, size, _ = saved[0]
    assert (name, kind, key) == ("NOZA_2D", "raster", "uploads/u1/P1/L1.tif")
    assert size == os.path.getsize(result.updated_temp_file_path)  # of the stored GeoTIFF, not the KMZ
    assert json.loads(metadata) | {"band_count": 4, "alpha_band": 4, "original_format": "kmz_map_tiles"} == \
        json.loads(metadata)


async def test_a_refused_map_answers_400_and_leaves_no_files(tmp_path):
    kmz = _kmz(tmp_path / "bad.kmz", {"doc.kml": _kml(_overlay("a.png", 0, 0)), "a.png": b"broken"})
    with pytest.raises(HTTPException) as refused:
        await KmzMapUploadHandler().preprocess(_context(kmz))
    assert refused.value.status_code == 400 and "damaged" in refused.value.detail
    assert os.listdir(tmp_path) == ["bad.kmz"]


async def test_a_failed_save_leaves_no_geotiff_behind(metashape_like, tmp_path, monkeypatch):
    """The other way in (POST /api/maps/{id}/layers) removes the GeoTIFF also when storing it fails."""
    from src.services import map_service

    class Connection:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class Storage:
        async def upload_file(self, path, *_, **options):
            assert os.path.exists(path) and path.endswith(".tif")
            assert "Config" not in options  # sent in parts, never as one request held in memory
            raise ConnectionError("storage is away")

    async def storage():
        return Storage()

    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(work))
    monkeypatch.setattr(map_service, "get_async_db_connection", Connection)
    monkeypatch.setattr(map_service, "get_async_s3_client", storage)
    monkeypatch.setattr(map_service, "get_bucket_name", lambda: "b")
    with open(metashape_like[0], "rb") as source:
        async def read(size):
            return source.read(size)

        upload = SimpleNamespace(filename="NOZA_2D.kmz", read=read)
        with pytest.raises(ConnectionError):
            await map_service.internal_upload_layer("M1", upload, "NOZA_2D", True, "u1", "P1")
    assert os.listdir(work) == []

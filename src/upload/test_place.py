"""A file lands at its own place or is refused in plain words (src/upload/place.py)."""

import json
import shutil
from typing import Any, cast

import numpy as np
import pytest
from fastapi import HTTPException

from src.upload import place
from src.upload.base import UploadContext
from src.upload.handlers.raster_handler import RasterUploadHandler

FIELD = [29.52, -2.03, 29.523, -2.0275]


def test_what_is_a_place():
    assert place.must_lie_on_earth(FIELD) == FIELD
    place.must_lie_on_earth([-2.5, 48.5, -2.4, 48.6])  # Brittany, the right way round
    assert place.must_lie_on_earth(None) is None
    assert place.must_lie_on_earth([-180.125, -90.125, 179.875, 90.125]) == [-180, -90, 179.875, 90]  # a climate map of the whole earth
    for wrong, why in (([780328.9, 9775404.1, 780663.2, 9775681.2], place.NO_MAP_SYSTEM), ([0, 0, float("nan"), 1], place.NO_MAP_SYSTEM),
                       ([29.5, -92, 29.6, 1], place.NO_MAP_SYSTEM), ([-2.03, 29.52, -2.0275, 29.523], place.WRONG_WAY_ROUND)):
        with pytest.raises(HTTPException) as refused:
            place.must_lie_on_earth(wrong)
        assert (refused.value.status_code, refused.value.detail) == (400, why)


def _picture(path, **how):
    rasterio = pytest.importorskip("rasterio")
    pixels = np.random.default_rng(1).integers(1, 255, (3, 700, 900), dtype="uint8")
    with rasterio.open(path, "w", driver="GTiff", width=900, height=700, count=3, dtype="uint8",
                       transform=rasterio.transform.from_bounds(780328, 9775404, 780662, 9775680, 900, 700), **how) as out:
        out.write(pixels)
    return path


def _context(path: Any) -> UploadContext:
    return UploadContext(map_id="M", layer_id="L", layer_name="x", file_basename="x", user_id="u", project_id="P", temp_file_path=str(path),
                         file_ext=".tif", file_size_bytes=1, s3_key="k", metadata_dict={}, conn=cast(Any, None), bucket_name="b")


@pytest.mark.skipif(not shutil.which("gdallocationinfo"), reason="GDAL's programs are not here")
@pytest.mark.anyio
async def test_a_picture_without_a_system_cut_off_or_no_picture_is_refused(tmp_path, monkeypatch):
    async def bounds_of(path):
        return await RasterUploadHandler()._extract_metadata(_context(path))

    async def refused(path) -> str:
        with pytest.raises(HTTPException) as said:
            await bounds_of(path)
        assert said.value.status_code == 400
        return said.value.detail

    for how in ({}, {"tiled": True, "blockxsize": 256, "blockysize": 256, "compress": "deflate"}, {"interleave": "band", "compress": "lzw"}):
        whole = _picture(tmp_path / "whole.tif", crs="EPSG:32735", **how)
        assert await bounds_of(whole) == pytest.approx([29.52, -2.03, 29.523, -2.0275], abs=2e-5)
        for part in (0.5, 0.97):
            cut = tmp_path / "cut.tif"
            cut.write_bytes(whole.read_bytes()[: int(whole.stat().st_size * part)])
            assert await refused(cut) in (place.CUT_OFF, place.NOT_A_PICTURE)
    assert await refused(_picture(tmp_path / "metres.tif")) == place.NO_MAP_SYSTEM
    words = tmp_path / "words.tif"
    words.write_text("this is not a picture")
    assert await refused(words) == place.NOT_A_PICTURE


@pytest.mark.anyio
async def test_a_store_that_is_away_for_a_moment_is_asked_again(monkeypatch):
    from src.upload.handlers import raster_handler

    answers = [(1, "", "timeout"), (0, json.dumps({"size": [2, 2], "bands": [], "wgs84Extent": {"coordinates": [
        [[29.52, -2.03], [29.523, -2.03], [29.523, -2.0275], [29.52, -2.0275]]]}}), ""), (0, "1", "")]

    async def gdal(path, *command):
        return answers.pop(0)

    monkeypatch.setattr(raster_handler, "_gdal", gdal)
    assert await RasterUploadHandler()._extract_metadata(_context("/vsis3/b/k.tif")) == FIELD and not answers

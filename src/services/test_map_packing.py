"""A map packed smaller is the same picture; a new map is packed smaller than before."""
import subprocess
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from src.services import map_packing

PHOTO = Path(__file__).parent.parent.parent / "test_fixtures" / "waterboard.tif"


@pytest.fixture(scope="module")
def drone_map(tmp_path_factory) -> str:
    """A photo as the app stores it: four bands, see-through outside the flight, with its smaller sizes."""
    folder = tmp_path_factory.mktemp("maps")
    with rasterio.open(PHOTO) as ds:
        colour = np.tile(ds.read(1)[:700, :700], (3, 2, 2))[:, :1300, :1300]
    seen = np.full(colour.shape[1:], 255, np.uint8)
    seen[:300] = 0
    raw, stored = str(folder / "raw.tif"), str(folder / "stored.tif")
    with rasterio.open(raw, "w", driver="GTiff", width=1300, height=1300, count=4, dtype="uint8", crs="EPSG:3857",
                       transform=from_origin(3286588, -246546, 0.03, 0.03), photometric="RGB", alpha="YES") as ds:
        ds.write(np.concatenate([np.where(seen, colour, 0), seen[None]]).astype(np.uint8))
    subprocess.run(["gdal_translate", "-q", *map_packing.NEW_MAP, raw, stored], check=True)
    assert map_packing.same_picture(raw, raw)
    return stored


def _changed(source: str, target: Path, at: tuple[int, int, int], value: int) -> str:
    with rasterio.open(source) as ds:
        picture, profile = ds.read(), ds.profile
    picture[at] = value
    plain = target.with_suffix(".plain.tif")
    with rasterio.open(plain, "w", **{**profile, "driver": "GTiff"}) as ds:
        ds.write(picture)
    subprocess.run(["gdal_translate", "-q", *map_packing.NEW_MAP, str(plain), str(target)], check=True)
    return str(target)


def test_a_stored_map_is_packed_smaller_and_is_the_same_picture(drone_map, tmp_path):
    packed = str(tmp_path / "packed.tif")
    assert map_packing.can_be_smaller(drone_map)
    map_packing.pack_smallest(drone_map, packed)  # raises when the picture is not the same
    assert Path(packed).stat().st_size < Path(drone_map).stat().st_size
    with rasterio.open(packed) as ds, rasterio.open(drone_map) as before:
        assert ds.tags(ns="IMAGE_STRUCTURE")["COMPRESSION_REVERSIBILITY"].startswith("LOSSLESS")
        assert ds.overviews(1) == before.overviews(1) != []
    assert not map_packing.can_be_smaller(packed)  # done once


def test_one_changed_pixel_is_another_picture(drone_map, tmp_path):
    with rasterio.open(drone_map) as ds:
        was = int(ds.read(2)[901, 77])
    assert not map_packing.same_picture(drone_map, _changed(drone_map, tmp_path / "visible.tif", (1, 901, 77), was ^ 1))
    assert not map_packing.same_picture(drone_map, _changed(drone_map, tmp_path / "hole.tif", (3, 901, 77), 0))


def test_a_colour_nobody_sees_does_not_count(drone_map, tmp_path):
    assert map_packing.same_picture(drone_map, _changed(drone_map, tmp_path / "below.tif", (1, 100, 77), 9))


def test_a_height_map_or_a_map_packed_with_loss_keeps_its_packing(drone_map, tmp_path):
    heights, lossy = tmp_path / "heights.tif", str(tmp_path / "lossy.tif")
    with rasterio.open(heights, "w", driver="GTiff", width=64, height=64, count=1, dtype="float32", crs="EPSG:3857",
                       transform=from_origin(0, 0, 1, 1), compress="deflate") as ds:
        ds.write(np.ones((1, 64, 64), np.float32))
    subprocess.run(["gdal_translate", "-q", "-of", "COG", "-co", "COMPRESS=JPEG", "-b", "1", "-b", "2", "-b", "3",
                    drone_map, lossy], check=True)
    assert not map_packing.can_be_smaller(str(heights))
    assert not map_packing.can_be_smaller(lossy)

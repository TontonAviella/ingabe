"""Sentinel-2's passes from two archives: which file of the one is which of the other, and the same numbers from either."""

from __future__ import annotations

from datetime import date

import numpy as np
import pytest
import rasterio
from rasterio.enums import Resampling

from src.services import satellite_season, sentinel_passes as sp, satellite_view as sv

ZONE, WEST, NORTH = "EPSG:32735", 780_000.0, 9_775_400.0


def _far(name: str, day: str, at: str = "08:13:01") -> dict:
    return {"id": name, "datetime": f"{day}T{at}Z", "assets": {band: {"href": f"far/{name}/{band}"} for band in sp.NAMES}}


def _near(satellite: str, tile: str, day: str, processed: str, baseline: str = "05.12") -> dict:
    taken = day.replace("-", "") + "T081301"
    name = f"{satellite}_MSIL2A_{taken}_R078_T{tile}_{processed}"
    return {"id": name, "properties": {"datetime": f"{day}T08:13:01Z", "s2:processing_baseline": baseline},
            "assets": {asset: {"href": f"near/{name}/{asset}"} for asset in sp.NAMES.values()}}


def test_a_pass_is_known_in_both_archives_by_its_satellite_tile_and_day():
    found = sp.paired([_far("S2A_35MQT_20261220_0_L2A", "2026-12-20"), _far("S2C_35MQT_20261222_0_L2A", "2026-12-22")],
                      [_near("S2C", "35MQT", "2026-12-22", "20261222T114004"), _near("S2C", "35MQT", "2026-12-22", "20261223T010101"),
                       _near("S2B", "35MRT", "2026-12-21", "20261221T114004"), _near("S2A", "35MQT", "2026-12-20", "20261220T1", baseline="03.01")])
    assert [(one.day, one.tile, bool(one.far), bool(one.near)) for one in found] == [
        (date(2026, 12, 22), "35MQT", True, True), (date(2026, 12, 21), "35MRT", False, True),
        (date(2026, 12, 20), "35MQT", True, False)]  # before baseline 4 the near archive's numbers stand on another foot
    assert "20261223T010101" in found[0].near["red"]  # processed again: the later one


def test_two_halves_of_one_pass_are_both_read_and_from_the_far_archive_only():
    """Nothing says which of the near archive's files is which half."""
    found = sp.paired([_far("S2A_35MQT_20261220_0_L2A", "2026-12-20"), _far("S2A_35MQT_20261220_1_L2A", "2026-12-20")],
                      [_near("S2A", "35MQT", "2026-12-20", "20261220T114004")])
    assert len(found) == 2 and all(one.far and not one.near for one in found)


def test_one_archive_that_does_not_answer_is_said_and_neither_is_an_error(monkeypatch):
    def down(*_):
        raise sv.NoPicture("not now")

    days = ([29.0, -2.0, 29.1, -1.9], date(2026, 12, 1), date(2026, 12, 24))
    monkeypatch.setattr(satellite_season, "search", lambda *_: [_far("S2A_35MQT_20261220_0_L2A", "2026-12-20")])
    monkeypatch.setattr(sp, "_near_items", lambda *_: [_near("S2B", "35MRT", "2026-12-21", "20261221T114004")])
    assert [len(sp.search(*days)[0]), sp.search(*days)[1]] == [2, True]
    monkeypatch.setattr(sp, "_near_items", down)
    assert [len(sp.search(*days)[0]), sp.search(*days)[1]] == [1, False]
    monkeypatch.setattr(satellite_season, "search", down)
    with pytest.raises(sv.NoPicture):
        sp.search(*days)


@pytest.fixture
def both(tmp_path):
    """One band as each archive holds it: the far one's numbers with its own averages, the near one's 1,000 higher without."""
    rng = np.random.default_rng(7)
    values = rng.integers(1, 6000, (2400, 1200)).astype(np.uint16)
    values[:300, 500:] = 0  # where the satellite did not look
    for name, data in (("far", values), ("near", np.where(values > 0, values + 1000, 0).astype(np.uint16))):
        with rasterio.open(tmp_path / f"{name}.tif", "w", driver="GTiff", width=1200, height=2400, count=1, dtype="uint16", crs=ZONE, nodata=0,
                           transform=rasterio.Affine(10, 0, WEST, 0, -10, NORTH), tiled=True) as out:
            out.write(data, 1)
            if name == "far":
                out.build_overviews([2, 4], Resampling.average)
    return sp.Pass(date(2026, 12, 22), "35MQT", "S2C", {"red": str(tmp_path / "far.tif")}, {"red": str(tmp_path / "near.tif")}), values


@pytest.mark.parametrize("side", [10, 20, 40])
def test_both_archives_give_the_same_numbers(both, side):
    one, values = both
    grid = (ZONE, (float(side), 0.0, WEST + 400, 0.0, -float(side), NORTH - 800), (18_000 // side, 8_000 // side))
    far = sp.band(sp.Pass(one.day, one.tile, one.name, one.far, {}), "red", grid)
    near = sp.band(sp.Pass(one.day, one.tile, one.name, {}, one.near), "red", grid)
    assert np.array_equal(far, near) and (far > 0).any() and (far == 0).any()
    if side == 10:  # read in strips of 1,024 rows, and nothing is lost or moved between them
        assert np.array_equal(far, values[80:80 + 1800, 40:40 + 800])


def test_a_file_that_cannot_be_read_is_read_from_the_other_archive(both, tmp_path):
    one, _ = both
    grid = (ZONE, (10.0, 0.0, WEST, 0.0, -10.0, NORTH), (50, 50))
    right = sp.band(one, "red", grid)
    broken = {"red": str(tmp_path / "gone.tif")}
    assert np.array_equal(sp.band(sp.Pass(one.day, one.tile, one.name, one.far, broken), "red", grid), right)
    assert np.array_equal(sp.band(sp.Pass(one.day, one.tile, one.name, broken, one.near), "red", grid), right)
    with pytest.raises(rasterio.errors.RasterioIOError):
        sp.band(sp.Pass(one.day, one.tile, one.name, broken, broken), "red", grid)


def test_an_error_is_logged_without_the_key_in_its_address():
    said = sp.told(OSError("'/vsicurl/https://account.blob.core.windows.net/c/B02.tif?st=2026&sig=SECRET' not recognized"))
    assert "B02.tif" in said and "SECRET" not in said and "not recognized" in said


def test_haze_over_a_corner_of_a_wide_square_does_not_take_it_and_cloud_does():
    """Every part asked to be free of haze, a district lost its bare ground and read 0.006 greener (24 December 2026)."""
    clear, hazy, cloud = sp.SHARP, sp.HAZY, sp.UNSEEN
    four = lambda a, b, c, d: np.array([[a, b], [c, d]], dtype=np.uint8)  # noqa: E731
    squares = np.hstack([four(clear, clear, clear, clear), four(clear, hazy, clear, clear), four(hazy, hazy, clear, clear),
                         four(hazy, hazy, hazy, clear), four(clear, clear, clear, cloud)])
    assert sp.sharp_of(squares, 2).tolist() == [[True, True, True, False, False]]
    assert sp.sharp_of(squares, 1).sum() == (squares == clear).sum()


def test_an_archive_that_let_a_search_wait_is_left_out_for_a_while(monkeypatch):
    """A question asks for the last days three times: 30 s each time, and the place was "still being read" for as long as it lasted."""
    now, asked = [1000.0], []

    def far(*_):
        asked.append("far")
        return []

    def near(*_):
        asked.append("near")
        now[0] += 30
        raise TimeoutError()

    monkeypatch.setattr(sp, "_silent", {})
    monkeypatch.setattr(sp.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(sp.satellite_season, "search", far)
    monkeypatch.setattr(sp, "_near_items", near)
    days = date(2026, 12, 20), date(2026, 12, 24)
    assert [sp.search((29, -2, 30, -1), *days)[1] for _ in range(3)] == [False] * 3 and asked.count("near") == 1
    now[0] += sp._SILENT_S
    sp.search((29, -2, 30, -1), *days)
    assert asked.count("near") == 2 and asked.count("far") == 4
    monkeypatch.setattr(sp, "_silent", {"near": now[0] + 60, "far": now[0] + 60})
    sp.search((29, -2, 30, -1), *days)
    assert asked.count("near") == 3  # both silent: asked all the same

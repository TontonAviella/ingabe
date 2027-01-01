"""Two flights over one land are compared place by place, by the days they were flown (flight_change, compare_rasters, the insurance check)."""

import json
import random
import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import transform_bounds, transform_geom
from scipy.ndimage import gaussian_filter

from src.services import flight_change, forecast_fusion
from src.services.rain_verdict import Between
from src.tools import chat_layers, raster_interpret, raster_query

WEST, NORTH, CRS = 500_000, 9_780_000, "EPSG:32736"  # 300 x 300 m of made-up land, a figure every half metre
LAND = gaussian_filter(np.random.default_rng(4).normal(size=(600, 600)), 12)
LAND = 0.25 + 0.5 * (LAND - LAND.min()) / (LAND.max() - LAND.min())


def _flight(path, land, left=0.0, top=0.0, width=300.0, height=300.0, pixel=0.5, crs=CRS, whole_numbers=False):
    """A map of the part of the land inside its frame; outside the land it holds nothing."""
    frame = from_origin(WEST + left, NORTH - top, pixel, pixel)
    size = (round(height / pixel), round(width / pixel))
    ys, xs = (np.floor((np.arange(n) + 0.5) * pixel * 2 + 2 * begin).astype(int) for n, begin in zip(size, (top, left)))
    inside = ((ys >= 0) & (ys < 600))[:, None] & ((xs >= 0) & (xs < 600))[None, :]
    data = np.where(inside, land[ys.clip(0, 599)[:, None], xs.clip(0, 599)[None, :]], np.nan)
    kind, nothing = ("uint8", 255) if whole_numbers else ("float32", -9999.0)
    with rasterio.open(path, "w", driver="GTiff", count=1, width=size[1], height=size[0], dtype=kind, nodata=nothing, crs=crs, transform=frame) as out:
        out.write(np.where(np.isfinite(data), (data + 1) * 127.5 if whole_numbers else data, nothing).astype(kind), 1)
    return str(path)


@pytest.mark.parametrize("frame", [{}, {"left": 5.0}, {"left": 20.0}, {"left": 90.0}, {"left": -15.0, "top": -15.0, "width": 330.0, "height": 330.0},
                                   {"pixel": 0.8}, {"left": 150.0, "top": 120.0}], ids=str)
def test_land_that_did_not_change_is_told_so_whatever_the_frames(tmp_path, frame):
    """Until 2027-01-01 a frame 20 m further east told 2.6 of 9 ha as fallen."""
    change = flight_change.measure(_flight(tmp_path / "a.tif", LAND), _flight(tmp_path / "b.tif", LAND, **frame), 1)
    assert change.fell_ha == 0.0 and abs(change.mean) < 0.003 and abs(change.p10) < 0.02
    wide, high = 300 - max(0, frame.get("left", 0)), 300 - max(0, frame.get("top", 0))
    assert change.compared_ha == pytest.approx(wide * high / 10_000, rel=0.02)


def test_the_part_that_fell_is_measured_where_it_lies(tmp_path):
    dice = random.Random(2)
    for n in range(12):
        later, x, y, w, h = LAND + 0.03, dice.randrange(0, 300, 10), dice.randrange(0, 300, 10), dice.randrange(60, 290, 10), dice.randrange(60, 290, 10)
        later[y:y + h, x:x + w] -= 0.30
        frame = {"left": dice.choice((0.0, 7.0, 33.0, -20.0)), "pixel": dice.choice((0.5, 0.6)), "whole_numbers": dice.random() < 0.5}
        change = flight_change.measure(_flight(tmp_path / f"{n}a.tif", LAND), _flight(tmp_path / f"{n}b.tif", later, **frame), 1)
        lost = (max(0, min(600, x + w) - max(x, 2 * max(0, frame["left"]))) / 2) * (h / 2) / 10_000
        assert change.fell_ha == pytest.approx(lost, abs=0.04 + 0.05 * lost), (n, frame)


def test_only_the_insured_field_counts(tmp_path):
    later = LAND.copy()
    later[:, 300:] -= 0.4  # the eastern half fell: the neighbour's
    files = _flight(tmp_path / "a.tif", LAND), _flight(tmp_path / "b.tif", later)
    west = transform_geom(CRS, "EPSG:4326", {"type": "Polygon", "coordinates": [[
        (WEST + 10, NORTH - 10), (WEST + 140, NORTH - 10), (WEST + 140, NORTH - 290), (WEST + 10, NORTH - 290), (WEST + 10, NORTH - 10)]]})
    assert flight_change.measure(*files, 1).fell_ha == pytest.approx(4.5, abs=0.1)
    inside = flight_change.measure(*files, 1, west)
    assert inside.fell_ha == 0.0 and inside.compared_ha == pytest.approx(3.64, abs=0.05)


def test_a_field_of_which_little_was_seen_twice_is_refused_and_the_share_is_told(tmp_path):
    """A tenth of a field was compared, and the answer spoke of the field."""
    field = transform_geom(CRS, "EPSG:4326", {"type": "Polygon", "coordinates": [[
        (WEST, NORTH), (WEST + 300, NORTH), (WEST + 300, NORTH - 300), (WEST, NORTH - 300), (WEST, NORTH)]]})
    whole = _flight(tmp_path / "a.tif", LAND)
    for left in (30.0, 120.0, 180.0, 270.0):
        part = _flight(tmp_path / f"{left}.tif", LAND - 0.2, left=left, width=300.0 - left)
        if left > 150:
            with pytest.raises(flight_change.NotComparable, match=f"only {100 - left / 3:.0f}% of this field"):
                flight_change.measure(whole, part, 1, field)
        else:
            change = flight_change.measure(whole, part, 1, field)
            assert change.field_share == pytest.approx(1 - left / 300, abs=0.02) and change.fell_share == 1.0
    assert flight_change.measure(whole, part, 1).field_share is None  # no field was named


def test_a_strip_where_two_maps_touch_is_no_ground_to_compare(tmp_path):
    """Its hectares rounded to nothing, and the share that fell was divided by it."""
    with pytest.raises(flight_change.NotComparable, match="square metres of the same ground"):
        flight_change.measure(_flight(tmp_path / "a.tif", LAND), _flight(tmp_path / "b.tif", LAND, left=292.0, top=292.0), 1)


def test_maps_of_other_ground_or_of_no_index_are_refused(tmp_path):
    here = _flight(tmp_path / "a.tif", LAND)
    with pytest.raises(flight_change.NotComparable, match="same ground"):
        flight_change.measure(here, _flight(tmp_path / "b.tif", LAND, left=400.0), 1)
    with pytest.raises(flight_change.NotComparable, match="no index"):
        flight_change.measure(here, _flight(tmp_path / "c.tif", LAND * 3000), 1)


def test_what_is_told_always_agrees_with_the_figures():
    """Every change, every usual change and every rain: the direction is right, and rain is blamed only when it is known."""
    rains = [None, Between(5, 5), Between(5, 700), Between(19.9, 19.9), Between(40, 40), Between(40, 300)]
    for change in np.round(np.arange(-0.8, 0.81, 0.02), 2):
        for usual in [None, *np.round(np.arange(-0.5, 0.51, 0.05), 2)]:
            for rain in rains:
                name, said = flight_change.told(float(change), None if usual is None else float(usual), rain)
                assert ("fell" not in said.split(";")[0].split(":")[0]) or change < 0, said
                assert ("rose" not in said) or change > 0, said
                assert name != "drought_signature" or (rain is not None and rain.most < 20)
                assert name not in ("vigorous_growth", "mild_rise", "above_expected") or usual is not None or change > 0
                assert ("disease" not in said) or (rain is not None and rain.least >= 20)


# --- the tools --------------------------------------------------------------------------------------------------------------


@pytest.fixture
def maps(monkeypatch, tmp_path):
    """Two maps of the land; the one flown FIRST was added LAST, and the land is greener in the later one."""
    before, after = _flight(tmp_path / "before.tif", LAND - 0.2), _flight(tmp_path / "after.tif", LAND, left=20.0)
    now = datetime(2026, 12, 30, tzinfo=timezone.utc)
    bounds = list(transform_bounds(CRS, "EPSG:4326", WEST, NORTH - 300, WEST + 300, NORTH))
    rows = {"Lold": {"layer_id": "Lold", "name": "October flight", "type": "raster", "s3_key": before, "bounds": bounds, "metadata": json.dumps({"flown_on": "2026-10-20"}),
                     "size_bytes": 1, "created_on": now, "uploaded_it": False},
            "Lnew": {"layer_id": "Lnew", "name": "November flight", "type": "raster", "s3_key": after, "bounds": bounds, "metadata": json.dumps({"flown_on": "2026-11-19"}),
                     "size_bytes": 1, "created_on": now - timedelta(days=9), "uploaded_it": False}}

    async def read(meta, *layer_ids):
        return {layer_id: rows[layer_id] for layer_id in layer_ids}

    class Store:
        async def generate_presigned_url(self, _, Params, ExpiresIn):
            return Params["Key"]

    async def store():
        return Store()

    async def nothing(**_):
        return None

    rain = {(date(2026, 10, 1) + timedelta(days=n)).isoformat(): 3.0 for n in range(90)}
    monkeypatch.setattr(chat_layers, "read", read)
    monkeypatch.setattr("src.utils.get_async_s3_client", store)
    monkeypatch.setattr("src.services.raster_brain_link.record_raster_analysis", nothing)
    monkeypatch.setattr(raster_query, "_detect_raster_type", lambda *_: ("ndvi_single_band", ""))
    monkeypatch.setattr(forecast_fusion, "fetch_chirps_daily", lambda lat, lon, days, timeout_s=None: ({day: rain.get(day) for day in days}, set()))
    rows["rain"] = rain
    return rows


def _meta():
    return SimpleNamespace(user_uuid=str(uuid.uuid4()), map_id="M1", project_id="P1", conversation_id=1)


async def _compare(first, second, crop="maize"):
    return await raster_interpret.compare_rasters(raster_interpret.CompareRastersArgs(layer_id_a=first, layer_id_b=second, band=1, crop=crop), _meta())


@pytest.mark.anyio
@pytest.mark.parametrize("given", [("Lold", "Lnew"), ("Lnew", "Lold")])
async def test_the_earlier_flight_is_the_one_flown_first_not_the_one_added_first(maps, given):
    """A field that got greener was told as falling when its older flight was added last."""
    told = await _compare(*given)
    evidence = told["evidence"]
    assert (evidence["layer_t1"]["layer_id"], evidence["layer_t2"]["layer_id"], evidence["interval_days"]) == ("Lold", "Lnew", 30)
    assert evidence["delta_mean_ndvi"] == pytest.approx(0.2, abs=0.005) and evidence["declining_area_ha"] == 0.0
    assert (evidence["rainfall_mm_between_captures"], evidence["rainfall_days_with_data"]) == (90.0, 30)
    assert "rose by 0.20" in told["message"] and told["limits"] == flight_change.LIMITS


@pytest.mark.anyio
async def test_without_a_flight_day_nothing_is_said_of_before_and_after(maps):
    maps["Lold"]["metadata"] = "{}"
    told = await _compare("Lold", "Lnew")
    assert told["error"] == "not_comparable" and "October flight was flown is not known" in told["message"]
    maps["Lold"]["metadata"] = maps["Lnew"]["metadata"]
    assert "same day" in (await _compare("Lold", "Lnew"))["message"]


async def _insured(polygon=""):
    return await raster_interpret.evaluate_insurance_trigger(raster_interpret.EvaluateInsuranceTriggerArgs(
        layer_id_before="Lold", layer_id_after="Lnew", band=1, crop="maize", polygon_geojson=polygon), _meta())


@pytest.mark.anyio
async def test_the_insurance_check_measures_the_share_that_fell(maps, tmp_path):
    """Its third sign was never used without a drawn field: the field's size was missing, and it said that there was no baseline."""
    later = LAND - 0.2
    later[:, :300] -= 0.35
    maps["Lnew"]["s3_key"] = _flight(tmp_path / "fell.tif", later)
    told = await _insured()
    share = told["signals"]["declining_area_share"]
    assert share["status"] == "TRIGGERED" and share["declining_pct"] == pytest.approx(50.0, abs=1.0) and share["compared_area_ha"] == pytest.approx(9.0, abs=0.1)
    east = transform_geom(CRS, "EPSG:4326", {"type": "Polygon", "coordinates": [[
        (WEST + 160, NORTH - 10), (WEST + 290, NORTH - 10), (WEST + 290, NORTH - 290), (WEST + 160, NORTH - 290), (WEST + 160, NORTH - 10)]]})
    for polygon in (east, {"type": "Feature", "geometry": east}, {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": east}]}):
        field = await _insured(json.dumps(polygon))
        assert field["signals"]["declining_area_share"]["declining_pct"] == 0.0
        assert field["displayable_geojson"]["geojson"]["features"][0]["geometry"] == json.loads(json.dumps(east))
    assert (await _insured("not a polygon"))["error"] == "bad_polygon"


@pytest.mark.anyio
async def test_rain_with_missing_days_is_no_drought(maps):
    for day in list(maps["rain"])[29:]:
        del maps["rain"][day]  # the record ends on 29 October
    told = await _insured()
    assert told["signals"]["drought_context"]["status"] == "NOT_APPLICABLE" and "10 of the 30 days" in told["signals"]["drought_context"]["message"]


@pytest.mark.anyio
async def test_one_flight_is_judged_by_the_day_it_was_flown_never_by_today(maps, monkeypatch):
    async def stats(args, meta):
        return {"mean": 0.5, "min": 0.2, "max": 0.8, "p10": 0.3, "p50": 0.5, "p90": 0.7, "valid_pixel_pct": 100.0, "polygon_used": False}

    monkeypatch.setattr(raster_interpret, "compute_zonal_stats", stats)

    async def told(layer, said=""):
        answer = await raster_interpret.interpret_raster_health(raster_interpret.InterpretRasterHealthArgs(
            layer_id=layer, polygon_geojson="", band=1, crop="maize", captured_date=said), _meta())
        return answer["evidence"]

    assert ((await told("Lold"))["flown_on"], (await told("Lold"))["growth_stage"]) == ("2026-10-20", "vegetative")
    assert (await told("Lold", "2026-09-20"))["growth_stage"] == "planting"  # as the person says it now
    maps["Lold"]["metadata"] = "{}"
    unknown = await told("Lold")
    assert unknown["flown_on"].startswith("not known") and unknown["growth_stage"] == "_any" and unknown["expected_healthy_ndvi_range"] == [0.40, 0.70]

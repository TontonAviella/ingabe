# Copyright (C) 2025 Ingabe Ltd.
# Tests for SAR services: sentinel1_service, sar_water, sar_ndvi.

"""Unit tests for SAR service pure-computation functions.

These tests exercise the algorithms with synthetic data and don't
require network access or Docker.
"""

import numpy as np
import pytest


# ── sentinel1_service tests ──


class TestSentinel1Service:
    def test_singleton_returns_same_instance(self):
        from src.services.sentinel1_service import get_sentinel1_service
        svc1 = get_sentinel1_service()
        svc2 = get_sentinel1_service()
        assert svc1 is svc2

    def test_sign_href_leaves_other_urls_alone(self):
        from src.services.planetary_store import signed
        assert signed("https://example.com/test.tif") == "https://example.com/test.tif"

    def test_sign_href_fetches_one_token_per_container_with_a_time_limit(self, monkeypatch):
        """planetary_computer.sign fetched the token with no timeout; a stalled request held a thread for minutes."""
        from datetime import datetime, timedelta, timezone
        from src.services import planetary_store as store

        calls = []

        def get(url, timeout, headers):
            calls.append((url, timeout))
            expiry = (datetime.now(timezone.utc) + timedelta(minutes=45)).strftime("%Y-%m-%dT%H:%M:%SZ")
            return type("R", (), {"raise_for_status": lambda self: None,
                                  "json": lambda self: {"msft:expiry": expiry, "token": "st=a&se=b&sig=c"}})()

        monkeypatch.setattr(store, "_tokens", {})
        monkeypatch.setattr(store.httpx, "get", get)
        blob = "https://sentinel1euwestrtc.blob.core.windows.net/sentinel1-grd-rtc/GRD/2026/9/30/x/measurement/vv.tif"
        assert store.signed(blob) == f"{blob}?st=a&se=b&sig=c"
        assert store.signed(blob.replace("vv.tif", "vh.tif")).endswith("?st=a&se=b&sig=c")
        assert store.signed(f"{blob}?st=a&se=b&sig=c") == f"{blob}?st=a&se=b&sig=c"  # already signed
        assert len(calls) == 1
        assert calls[0][0].endswith("/sentinel1euwestrtc/sentinel1-grd-rtc")
        assert calls[0][1].read is not None and calls[0][1].connect is not None

    def test_sign_href_returns_the_url_unsigned_when_the_token_fails(self, monkeypatch):
        import httpx
        from src.services import planetary_store as store

        def get(*args, **kwargs):
            raise httpx.ReadTimeout("token endpoint stalled")

        monkeypatch.setattr(store, "_tokens", {})
        monkeypatch.setattr(store.httpx, "get", get)
        blob = "https://sentinel1euwestrtc.blob.core.windows.net/sentinel1-grd-rtc/GRD/vv.tif"
        assert store.signed(blob) == blob


# ── sar_water tests ──


class TestMultilook:
    def test_basic_multilook(self):
        from src.services.sar_water import _multilook
        arr = np.array([
            [1, 2, 3, 4],
            [5, 6, 7, 8],
            [9, 10, 11, 12],
            [13, 14, 15, 16],
        ], dtype=np.float32)
        result = _multilook(arr, factor=2)
        assert result.shape == (2, 2)
        assert result[0, 0] == pytest.approx(3.5)  # mean of 1,2,5,6
        assert result[0, 1] == pytest.approx(5.5)  # mean of 3,4,7,8
        assert result[1, 0] == pytest.approx(11.5)  # mean of 9,10,13,14
        assert result[1, 1] == pytest.approx(13.5)  # mean of 11,12,15,16

    def test_multilook_with_nan(self):
        from src.services.sar_water import _multilook
        arr = np.array([
            [1, np.nan, 3, 4],
            [5, 6, 7, 8],
        ], dtype=np.float32)
        result = _multilook(arr, factor=2)
        assert result.shape == (1, 2)
        assert result[0, 0] == pytest.approx(4.0)  # nanmean of 1,nan,5,6

    def test_multilook_trims_odd_dimensions(self):
        from src.services.sar_water import _multilook
        arr = np.ones((5, 7), dtype=np.float32)
        result = _multilook(arr, factor=2)
        assert result.shape == (2, 3)


class TestWaterThreshold:
    def test_threshold_with_water_and_land(self):
        """Synthetic image: water (low values) in top-left, land (high values) elsewhere."""
        from src.services.sar_water import _compute_water_threshold
        rng = np.random.RandomState(42)
        arr = np.full((32, 32), -5.0, dtype=np.float32)  # land at -5 dB
        arr += rng.normal(0, 0.5, arr.shape).astype(np.float32)
        # Water region: top-left 16x16
        arr[:16, :16] = -18.0 + rng.normal(0, 0.3, (16, 16)).astype(np.float32)

        threshold = _compute_water_threshold(arr, tile_size=8, sub_tile_size=4)
        # Threshold should be between water (-18) and land (-5)
        assert -20.0 < threshold < -5.0

    def test_threshold_all_land(self):
        """All-land image should produce conservative threshold."""
        from src.services.sar_water import _compute_water_threshold
        arr = np.full((32, 32), -8.0, dtype=np.float32)
        arr += np.random.RandomState(42).normal(0, 0.5, arr.shape).astype(np.float32)
        threshold = _compute_water_threshold(arr, tile_size=8, sub_tile_size=4)
        # Should be well below the data (conservative = few false positives)
        assert threshold < -8.0

    def test_threshold_small_image_fallback(self):
        """Image smaller than tile_size should use global fallback."""
        from src.services.sar_water import _compute_water_threshold
        arr = np.array([[-10.0, -20.0], [-5.0, -15.0]], dtype=np.float32)
        threshold = _compute_water_threshold(arr, tile_size=8, sub_tile_size=4)
        # Fallback: mean - std
        assert np.isfinite(threshold)


class TestWaterMask:
    def test_detects_water_region(self):
        """Synthetic image with clear water/land separation.

        Water region offset from tile boundaries so quadtree tiling
        produces mixed water/land tiles with high CV, which is how the
        algorithm identifies the water threshold.
        """
        from src.services.sar_water import _water_mask
        rng = np.random.RandomState(42)
        arr = np.full((64, 64), -7.0, dtype=np.float32)  # land
        arr += rng.normal(0, 0.3, arr.shape).astype(np.float32)
        # Water region offset from tile boundaries (not multiple of tile_size=8)
        arr[:30, :30] = -20.0 + rng.normal(0, 0.2, (30, 30)).astype(np.float32)

        mask, threshold = _water_mask(arr, tile_size=8, sub_tile_size=4, min_area_pixels=4)
        # Most of the water region should be detected
        water_in_water_region = mask[:30, :30].sum()
        water_in_land_region = mask[32:, 32:].sum()

        assert water_in_water_region > 150  # majority of 30x30 = 900 pixels
        assert water_in_land_region < 50  # few false positives


class TestComputeAreaHa:
    def test_area_in_degrees(self):
        from src.services.sar_water import _compute_area_ha
        from rasterio.transform import Affine
        # 10m pixels in degree terms: ~0.0001 degrees
        transform = Affine(0.0001, 0, 29.0, 0, -0.0001, -1.5)
        mask = np.ones((100, 100), dtype=bool)  # 100x100 = 10000 pixels
        area = _compute_area_ha(mask, transform)
        # At ~2° lat: 0.0001° ≈ 11.1m. So 100x100 pixels ≈ 1.11km × 1.11km ≈ 123 ha
        assert 100 < area < 150  # reasonable range

    def test_area_zero_mask(self):
        from src.services.sar_water import _compute_area_ha
        from rasterio.transform import Affine
        transform = Affine(10, 0, 0, 0, -10, 0)
        mask = np.zeros((10, 10), dtype=bool)
        assert _compute_area_ha(mask, transform) == 0.0

    def test_area_in_meters(self):
        from src.services.sar_water import _compute_area_ha
        from rasterio.transform import Affine
        # 10m pixels in projected CRS
        transform = Affine(10, 0, 500000, 0, -10, 9800000)
        mask = np.ones((100, 100), dtype=bool)
        area = _compute_area_ha(mask, transform)
        # 100*10m x 100*10m = 1km² = 100 ha
        assert area == pytest.approx(100.0, abs=1)


class TestMaskToGeojson:
    def test_geojson_structure(self):
        from src.services.sar_water import _mask_to_geojson
        from rasterio.transform import Affine
        mask = np.zeros((10, 10), dtype=bool)
        mask[2:5, 2:5] = True
        transform = Affine(0.001, 0, 29.0, 0, -0.001, -1.5)
        geojson = _mask_to_geojson(mask, transform, "EPSG:4326")
        assert geojson["type"] == "FeatureCollection"
        assert len(geojson["features"]) >= 1
        assert geojson["features"][0]["type"] == "Feature"
        assert geojson["features"][0]["geometry"]["type"] in ("Polygon", "MultiPolygon")

    def test_empty_mask_returns_empty_collection(self):
        from src.services.sar_water import _mask_to_geojson
        from rasterio.transform import Affine
        mask = np.zeros((10, 10), dtype=bool)
        transform = Affine(0.001, 0, 29.0, 0, -0.001, -1.5)
        geojson = _mask_to_geojson(mask, transform, "EPSG:4326")
        assert geojson["type"] == "FeatureCollection"
        assert len(geojson["features"]) == 0


# ── sar_ndvi tests ──


class TestExtractFeatures:
    def test_basic_feature_extraction(self):
        from src.services.sar_ndvi import _extract_features
        dates = ["2025-01-01", "2025-01-07", "2025-01-13", "2025-01-19", "2025-01-25"]
        vv = [-10.0, -9.5, -9.0, -8.5, -8.0]
        vh = [-18.0, -17.5, -17.0, -16.5, -16.0]
        vv_std = [1.0, 1.1, 1.2, 1.3, 1.4]
        vh_std = [0.8, 0.9, 1.0, 1.1, 1.2]

        features = _extract_features(dates, vv, vh, vv_std, vh_std)
        assert features is not None
        assert features.shape == (120,)  # 30 days × 4 stats

    def test_feature_extraction_with_ndvi_anchor(self):
        from src.services.sar_ndvi import _extract_features
        dates = ["2025-01-01", "2025-01-07", "2025-01-13"]
        vv = [-10.0, -9.5, -9.0]
        vh = [-18.0, -17.5, -17.0]
        vv_std = [1.0, 1.1, 1.2]
        vh_std = [0.8, 0.9, 1.0]

        features = _extract_features(dates, vv, vh, vv_std, vh_std, last_known_ndvi=0.65)
        assert features is not None
        assert features.shape == (121,)  # 120 + 1 anchor
        assert features[-1] == pytest.approx(0.65)

    def test_insufficient_dates_returns_none(self):
        from src.services.sar_ndvi import _extract_features
        features = _extract_features(["2025-01-01"], [-10.0], [-18.0], [1.0], [0.8])
        assert features is None

    def test_iso_datetime_format(self):
        """Should handle ISO datetime strings with T and Z."""
        from src.services.sar_ndvi import _extract_features
        dates = ["2025-01-01T00:00:00Z", "2025-01-07T12:30:00Z", "2025-01-13T06:15:00Z"]
        vv = [-10.0, -9.5, -9.0]
        vh = [-18.0, -17.5, -17.0]
        vv_std = [1.0, 1.1, 1.2]
        vh_std = [0.8, 0.9, 1.0]

        features = _extract_features(dates, vv, vh, vv_std, vh_std)
        assert features is not None
        assert features.shape == (120,)


class TestEmpiricalPrediction:
    def test_bare_soil_prediction(self):
        """Low VH/VV ratio (bare soil) should give low NDVI."""
        from src.services.sar_ndvi import get_sar_ndvi_predictor
        pred = get_sar_ndvi_predictor()
        # VV=-8 dB, VH=-20 dB → linear ratio ≈ 10^(-20/10) / 10^(-8/10) ≈ 0.063
        ts = {
            "dates": ["2025-01-01", "2025-01-07"],
            "vv_means": [-8.0, -8.0],
            "vh_means": [-20.0, -20.0],
            "vv_stds": [1.0, 1.0],
            "vh_stds": [0.8, 0.8],
        }
        result = pred._empirical_prediction(ts)
        assert result["status"] == "success"
        assert result["predicted_ndvi"] < 0.25  # bare soil range

    def test_dense_vegetation_prediction(self):
        """High VH/VV ratio (dense veg) should give high NDVI."""
        from src.services.sar_ndvi import get_sar_ndvi_predictor
        pred = get_sar_ndvi_predictor()
        # VV=-10 dB, VH=-13 dB → linear ratio ≈ 0.05 / 0.1 = 0.5
        ts = {
            "dates": ["2025-01-01", "2025-01-07"],
            "vv_means": [-10.0, -10.0],
            "vh_means": [-13.0, -13.0],
            "vv_stds": [1.0, 1.0],
            "vh_stds": [0.8, 0.8],
        }
        result = pred._empirical_prediction(ts)
        assert result["status"] == "success"
        assert result["predicted_ndvi"] > 0.5  # vegetation range

    def test_empty_time_series(self):
        from src.services.sar_ndvi import get_sar_ndvi_predictor
        pred = get_sar_ndvi_predictor()
        result = pred._empirical_prediction({"vv_means": [], "vh_means": [], "dates": []})
        assert result["status"] == "error"


class TestConfidence:
    def test_confidence_increases_with_scenes(self):
        from src.services.sar_ndvi import SARNDVIPredictor
        pred = SARNDVIPredictor()
        ts_few = {"dates": ["a", "b"]}
        ts_many = {"dates": ["a", "b", "c", "d", "e"]}
        c_few = pred._compute_confidence(ts_few)
        c_many = pred._compute_confidence(ts_many)
        assert c_many > c_few

    def test_confidence_capped(self):
        from src.services.sar_ndvi import SARNDVIPredictor
        from src.services.sar_ndvi import _AreaModel
        pred = SARNDVIPredictor()
        area = _AreaModel(model=None, rmse=0.05, r2=0.9, n_samples=50, trained_at=0.0)
        ts = {"dates": list(range(10))}
        confidence = pred._compute_confidence(ts, area)
        assert confidence <= 0.95


# ── Integration-level tests (still no network) ──


class TestSARWaterService:
    def test_singleton(self):
        from src.services.sar_water import get_sar_water_service
        svc1 = get_sar_water_service()
        svc2 = get_sar_water_service()
        assert svc1 is svc2


class TestSARNDVIPredictor:
    def test_singleton(self):
        from src.services.sar_ndvi import get_sar_ndvi_predictor
        pred1 = get_sar_ndvi_predictor()
        pred2 = get_sar_ndvi_predictor()
        assert pred1 is pred2

    def test_a_training_already_running_is_waited_for_not_started_again(self, monkeypatch):
        """A report that stops waiting leaves the training running; the next one must not start another."""
        import threading
        import time
        from src.services import sar_ndvi

        series = {"status": "success", "dates": ["2026-09-01T03:00:00Z", "2026-09-13T03:00:00Z"],
                  "vv_means": [-9.0, -8.5], "vh_means": [-15.0, -14.5], "vv_stds": [1.0, 1.0], "vh_stds": [1.0, 1.0]}
        s1 = type("S1", (), {"get_time_series": lambda self, *a, **k: series})()
        monkeypatch.setattr("src.services.sentinel1_service.get_sentinel1_service", lambda: s1)
        pred = sar_ndvi.SARNDVIPredictor()
        trainings = []

        def generate(bbox, days_back=180):
            trainings.append(bbox)
            time.sleep(0.3)
            raise sar_ndvi.TrainingDataUnavailable("3 Sentinel-2 NDVI observations in the last 180 days, need at least 5")

        monkeypatch.setattr(sar_ndvi, "_generate_training_data", generate)
        threads = [threading.Thread(target=pred.predict_ndvi, args=((30.0, -2.0, 30.1, -1.9),)) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        # The second caller waited for the first training and reused its outcome (here, its failure).
        assert len(trainings) == 1


def test_a_key_that_cannot_be_had_is_not_asked_for_again_at_once(monkeypatch):
    """Thirty passes of four files each asked 120 times, each up to half a minute, though the other archive had them all."""
    import httpx
    from src.services import planetary_store as store, sentinel_passes

    asked = []

    def silent(url, **_):
        asked.append(url)
        raise httpx.ReadTimeout("no answer")

    monkeypatch.setattr(store, "_tokens", {})
    monkeypatch.setattr(store, "_no_key", {})
    monkeypatch.setattr(store.httpx, "get", silent)
    near = {name: f"https://account.blob.core.windows.net/container/{name}.tif" for name in sentinel_passes.NAMES}
    far = {name: f"https://elsewhere/{name}.tif" for name in sentinel_passes.NAMES}
    from datetime import date
    both = sentinel_passes.Pass(date(2026, 12, 22), "35MQT", "S2A", far, near)
    assert all(sentinel_passes.signed(both).near == {} for _ in range(30)) and len(asked) == 1
    only_near = sentinel_passes.Pass(date(2026, 12, 22), "35MQT", "S2A", {}, near)
    assert sentinel_passes.signed(only_near).near == near  # nothing else has it: tried all the same
    # once can be chance: it is asked again soon; an archive that fails again is left alone for minutes
    now = store.time.monotonic()
    monkeypatch.setattr(store.time, "monotonic", lambda: now + 16)
    store.signed(near["red"])
    monkeypatch.setattr(store.time, "monotonic", lambda: now + 60)
    store.signed(near["red"])
    assert len(asked) == 2


class TestSentinel1TimeSeries:
    def test_parallel_reads_keep_each_scene_with_its_own_bands(self, monkeypatch):
        import time
        from src.services import sentinel1_service as s1

        items = [{"properties": {"datetime": f"2026-09-{d:02d}T03:00:00Z"},
                  "assets": {"vv": {"href": f"vv-{d}"}, "vh": {"href": f"vh-{d}"}}} for d in (1, 7, 13, 19, 25)]
        del items[2]["assets"]["vh"]  # a scene without VH is left out, as before
        linear = {f"{band}-{d}": 10 ** (db / 10) for d, (vv, vh) in zip((1, 7, 13, 19, 25), [(-8, -14), (-9, -15), (-7, -13), (-10, -16), (-6, -12)])
                  for band, db in (("vv", vv), ("vh", vh))}

        def read(href, bbox):
            time.sleep(0.2 if href.endswith("-1") else 0.05)  # the first scene finishes last
            return np.full((4, 4), linear[href], dtype=np.float32), None, "EPSG:32735"

        monkeypatch.setattr(s1, "_search_items", lambda *a, **k: items)
        monkeypatch.setattr(s1, "_read_band_window", read)
        started = time.monotonic()
        ts = s1.Sentinel1Service().get_time_series((30.0, -2.0, 30.1, -1.9), "2026-09-01/2026-09-30")
        assert time.monotonic() - started < 0.6  # 8 reads of 0.05-0.2 s, not one after another
        assert ts["dates"] == ["2026-09-01T03:00:00Z", "2026-09-07T03:00:00Z", "2026-09-19T03:00:00Z", "2026-09-25T03:00:00Z"]
        assert ts["vv_means"] == pytest.approx([-8, -9, -10, -6], abs=1e-4)
        assert ts["vh_means"] == pytest.approx([-14, -15, -16, -12], abs=1e-4)


class TestToolsJsonIntegrity:
    def test_tools_json_valid(self):
        import json
        import pathlib
        tools_path = pathlib.Path(__file__).parent.parent / "geoprocessing" / "tools.json"
        with open(tools_path) as f:
            tools = json.load(f)
        assert isinstance(tools, list)

        tool_names = [t["function"]["name"] for t in tools]
        assert "predict_ndvi_from_sar" in tool_names
        assert "detect_flood_extent" in tool_names

    def test_new_tools_have_required_fields(self):
        import json
        import pathlib
        tools_path = pathlib.Path(__file__).parent.parent / "geoprocessing" / "tools.json"
        with open(tools_path) as f:
            tools = json.load(f)

        for tool in tools:
            func = tool["function"]
            assert "name" in func
            assert "description" in func
            assert "parameters" in func

        # Check detect_flood_extent requires bbox + both dates
        flood_tool = next(t for t in tools if t["function"]["name"] == "detect_flood_extent")
        required = flood_tool["function"]["parameters"]["required"]
        assert "bbox" in required
        assert "date_before" in required
        assert "date_after" in required

# Copyright (C) 2025 Ingabe Ltd.
# Tests for SAR services: sentinel1_service, sar_water, sar_ndvi.

"""Unit tests for SAR service pure-computation functions.

These tests exercise the algorithms with synthetic data and don't
require network access or Docker.
"""

import numpy as np
from datetime import timedelta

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

        def get(url, timeout, headers, verify):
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


class TestNewWater:
    """Radar pictures whose truth is known: land at -5 to -13 dB as Rwanda's hills are, water at -20 dB, each with the flicker of radar."""

    SIDE = 200  # squares of 20 m: 4 by 4 km
    SQUARE_HA = 0.04

    def _picture(self, rng, hills, water):
        light = 10 ** (np.where(water, -20.0, -9.0 + hills) / 10)
        return 10 * np.log10(light * rng.gamma(16, 1 / 16, light.shape))

    def _scene(self, seed):
        from scipy.ndimage import gaussian_filter
        rng = np.random.default_rng(seed)
        hills = gaussian_filter(rng.normal(size=(self.SIDE, self.SIDE)), 12)
        return rng, np.clip(hills / hills.std() * 1.5, -4, 4)

    def _water(self, before, after, flat=None, seed=1):
        from src.services.sar_water import new_water
        rng, hills = self._scene(seed)
        flat = np.ones((self.SIDE, self.SIDE), bool) if flat is None else flat
        was, new = new_water(self._picture(rng, hills, before), self._picture(rng, hills, after), flat, self.SQUARE_HA)
        return was.sum() * self.SQUARE_HA, new.sum() * self.SQUARE_HA

    def _box(self, top, left, side):
        box = np.zeros((self.SIDE, self.SIDE), bool)
        box[top:top + side, left:left + side] = True
        return box

    @pytest.mark.parametrize("seed", range(8))
    def test_dry_hills_are_no_flood(self, seed):
        none = np.zeros((self.SIDE, self.SIDE), bool)
        assert self._water(none, none, seed=seed) == (0.0, 0.0)

    def test_a_lake_that_was_there_is_no_flood(self):
        lake = self._box(20, 20, 60)
        was, new = self._water(lake, lake)
        assert was == pytest.approx(144, rel=0.03)
        assert new == 0.0

    @pytest.mark.parametrize("side", [10, 20, 60])
    def test_a_flood_is_found_with_its_size(self, side):
        lake = self._box(5, 5, 40)
        was, new = self._water(lake, lake | self._box(100, 100, side))
        assert was == pytest.approx(64, rel=0.03)
        assert new == pytest.approx(side * side * self.SQUARE_HA, rel=0.05)

    def test_a_dark_hillside_is_no_water(self):
        dark = self._box(100, 100, 40)
        assert self._water(self._box(0, 0, 0), dark, flat=~dark) == (0.0, 0.0)

    def test_what_was_not_seen_is_no_water(self):
        from src.services.sar_water import new_water
        seen, flat = np.full((50, 50), -9.0), np.ones((50, 50), bool)
        unseen = np.full((50, 50), np.nan)
        assert not new_water(seen, unseen, flat, self.SQUARE_HA)[1].any()
        assert not new_water(unseen, np.full((50, 50), -20.0), flat, self.SQUARE_HA)[1].any()


class TestDetectFlood:
    BOX = (30.0, -2.0, 30.02, -1.98)

    @pytest.fixture
    def archive(self, monkeypatch):
        """An archive with one pass of each orbit every 12 days; the dark square stands under water from 20 April."""
        from datetime import date, timedelta

        from src.services import sar_water, sentinel1_service

        def picture(one, frame):
            light = np.full((frame.height, frame.width), -9.0)
            if one.orbit == "descending 21":  # the other side of each hill: it must never be compared with the first orbit
                light[:, : frame.width // 2] = -19.0
            if one.day >= date(2026, 4, 20):
                light[10:40, 60:90] = -20.0
            return light

        days = [date(2026, 3, 1) + timedelta(days=n) for n in range(0, 90)]
        every = [sentinel1_service.Pass(day, orbit, ("x",)) for n, day in enumerate(days)
                 for orbit, at in (("ascending 174", 0), ("descending 21", 5)) if n % 12 == at]
        monkeypatch.setattr(sentinel1_service.Pass, "vv_db", picture)
        monkeypatch.setattr(sar_water, "passes", lambda box, first, last: [one for one in every if first <= one.day <= last])
        monkeypatch.setattr(sar_water, "_flat", lambda box, frame: np.ones((frame.height, frame.width), bool))
        monkeypatch.setattr(sar_water, "enrich_with_validation", lambda result, box: result)
        return every

    def test_a_flood_has_its_size_its_place_and_its_days(self, archive):
        import json

        from shapely.geometry import shape

        from src.services.sar_water import detect_flood

        told = detect_flood(self.BOX, "2026-04-02", "2026-05-02")
        assert told["status"] == "success"
        assert told["new_flood_ha"] == pytest.approx(36.0)  # 30 by 30 squares of 20 m
        assert told["open_water_before_ha"] in (0.0, pytest.approx(told["seen_ha"] / 2, rel=0.03))
        (spot,) = json.loads(json.dumps(told))["geojson"]["features"]
        west, south, east, north = shape(spot["geometry"]).bounds
        assert 30.0 < west < east < 30.02 and -2.0 < south < north < -1.98
        assert told["before_date"] < told["after_date"]

    def test_the_two_passes_are_of_one_orbit(self, archive):
        from datetime import date, timedelta

        from src.services.sar_water import _pair

        for n in range(20, 60):
            first, second = date(2026, 3, 1) + timedelta(days=n), date(2026, 3, 1) + timedelta(days=n + 15)
            before, after = _pair(archive, archive, first, second)
            assert before.orbit == after.orbit and before.day < after.day
            assert before.day <= first and after.day >= second  # a pass of the day before may have seen no flood yet

    def test_only_an_earlier_pass_is_there_and_that_is_said(self, archive, monkeypatch):
        from src.services import sar_water

        last = max(one.day for one in archive)
        asked = (last + timedelta(days=3)).isoformat()
        assert last.isoformat() in sar_water.detect_flood(self.BOX, "2026-04-02", asked)["warning"]
        assert "warning" not in sar_water.detect_flood(self.BOX, "2026-04-02", "2026-05-02")
        first = min(one.day for one in archive)
        late = sar_water.detect_flood(self.BOX, (first - timedelta(days=3)).isoformat(), (first + timedelta(days=20)).isoformat())
        assert f"The first pass is of {late['before_date']}" in late["warning"] and "does not count as new" in late["warning"]

    @pytest.mark.parametrize("days, words", [(("2026-05-02", "2026-04-02"), "earlier"), (("2026-04-02", "2026-04-02"), "earlier")])
    def test_days_the_wrong_way_round_are_said(self, archive, days, words):
        from src.services.sar_water import detect_flood

        assert words in detect_flood(self.BOX, *days)["error"]

    def test_a_missing_pass_and_a_silent_archive_are_two_things_and_both_can_be_written_down(self, archive, monkeypatch):
        import json

        from src.services import sar_water

        nothing = sar_water.detect_flood(self.BOX, "2026-04-02", "2026-11-02")
        assert nothing["status"] == "no_data" and "no two radar passes" in json.loads(json.dumps(nothing))["error"]
        monkeypatch.setattr(sar_water, "passes", lambda box, first, last: None)
        assert "did not answer" in sar_water.detect_flood(self.BOX, "2026-04-02", "2026-05-02")["error"]

    def test_without_heights_nothing_is_called_water(self, archive, monkeypatch):
        from src.services import sar_water

        monkeypatch.setattr(sar_water, "_flat", lambda box, frame: None)
        assert sar_water.detect_flood(self.BOX, "2026-04-02", "2026-05-02")["status"] == "error"

    def test_a_province_is_too_wide(self, archive):
        from src.services.sar_water import detect_flood

        assert "wider than" in detect_flood((29.0, -2.5, 30.0, -1.5), "2026-04-02", "2026-05-02")["error"]


class TestReadOnFrame:
    def test_two_pictures_with_different_edges_give_one_place_the_same_square(self, tmp_path):
        import rasterio
        from rasterio.transform import from_origin

        from src.services.sar_water import frame_of
        from src.services.sentinel1_service import _read_on_frame_raw

        frame = frame_of((30.0, -2.0, 30.02, -1.98))
        read = []
        for n, shift in enumerate((0, 370)):
            left, top = frame.transform.c - 500 - shift, frame.transform.f + 500 + shift
            light = np.full((500, 500), 0.1, "float32")
            col, row = round((frame.transform.c + 1000 - left) / 10), round((top - (frame.transform.f - 600)) / 10)
            light[row:row + 20, col:col + 20] = 0.01
            with rasterio.open(tmp_path / f"{n}.tif", "w", driver="GTiff", width=500, height=500, count=1, dtype="float32",
                               crs=frame.crs, transform=from_origin(left, top, 10, 10)) as file:
                file.write(light, 1)
            read.append(_read_on_frame_raw(str(tmp_path / f"{n}.tif"), frame, {}))
        assert np.allclose(read[0], read[1], equal_nan=True)
        assert (read[0] < 0.05).sum() == 100  # 200 by 200 m in squares of 20 m
        assert (read[0][30:40, 50:60] < 0.05).all()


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

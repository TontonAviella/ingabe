"""The second weather source against a made-up NOAA whose every figure is known: whole days of the place, right between four points."""

import http.client
import urllib.error
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest
import rasterio
import rasterio.shutil
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from src.services import forecast_noaa_fallback as noaa, forecast_openmeteo, forecast_service, land_slope

LATS, LONS = np.arange(90, -90.1, -1.0), np.arange(0, 360, 1.0)  # a coarse world, as NOAA lays it: from Greenwich eastwards


def _message(tmp_path, values: np.ndarray) -> bytes:
    plain, grib = tmp_path / "plain.tif", tmp_path / "one.grib2"
    with rasterio.open(plain, "w", driver="GTiff", width=values.shape[1], height=values.shape[0], count=1, dtype="float32", crs="EPSG:4326",
                       transform=from_origin(-0.5, 90.5, 1, 1)) as out:
        out.write(values.astype("float32"), 1)
    rasterio.shutil.copy(plain, grib, driver="GRIB", DATA_ENCODING="IEEE_FLOATING_POINT")
    return grib.read_bytes()


def test_a_value_is_read_at_its_place(tmp_path):
    """Until 2027-01-01 the files could not be read at all, and the answer was a success without a day in it."""
    world = np.add.outer(LATS * 2, LONS)  # a slope in both directions: every place has its own value
    message = _message(tmp_path, world)
    with MemoryFile(message, ext=".grib2") as held, held.open() as file:
        assert file.driver == "GRIB"
    square = noaa._square(message, (-5, 25))
    assert square.shape == (6, 6) and square[0, 0] == pytest.approx(25) and square[5, 5] == pytest.approx(-10 + 30)
    for lat, lon in ((-1.95, 29.4), (-0.01, 25.0), (-4.99, 29.99), (-2.0, 29.0)):
        assert noaa._at(square, (-5, 25), lat, lon) == pytest.approx(2 * lat + lon, abs=0.001)
    square[2, 4] = np.nan
    assert noaa._at(square, (-5, 25), -1.95, 29.4) is None


def test_the_index_gives_the_last_six_hours_and_nothing_else():
    index = "\n".join(["5:10:d=2027010100:HGT:surface:anl:ens mean", "13:100:d=2027010100:TMAX:2 m above ground:6-12 hour max fcst:ens mean",
                       "14:200:d=2027010100:TMIN:2 m above ground:6-12 hour min fcst:ens mean", "18:300:d=2027010100:APCP:surface:0-12 hour acc fcst:ens mean",
                       "19:400:d=2027010100:APCP:surface:6-12 hour acc fcst:ens mean"])
    assert noaa._places_of(index, 12) == {"height": (10, 100), "warmest": (100, 200), "coldest": (200, 300), "rain": (400, None)}


@pytest.fixture
def world(monkeypatch):
    """NOAA's runs without files: at every hour of the world, rain = the hour of the day (UTC) its six hours begin, + 1."""
    runs: dict = {"newest": datetime(2027, 1, 2, 6, tzinfo=timezone.utc), "broken": set(), "asked": []}

    def get(url, span=None):
        run = datetime.strptime("".join(url.split("/")[3:5]), "gefs.%Y%m%d%H").replace(tzinfo=timezone.utc)
        if run > runs["newest"]:
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)  # type: ignore[arg-type]
        return b""

    def step(run, hour, tile):
        runs["asked"].append((run, hour))
        if hour in runs["broken"]:
            raise OSError("no answer")
        if hour == 0:
            return {"height": np.full((21, 21), 1500.0)}
        begin = run + timedelta(hours=hour - 6)
        day = (begin.date() - date(2027, 1, 1)).days
        return {"rain": np.full((21, 21), begin.hour + 1.0), "warmest": np.full((21, 21), 20.0 + begin.hour / 2 + day), "coldest": np.full((21, 21), 10.0 + begin.hour / 2 + day)}

    monkeypatch.setattr(noaa, "_get", get)
    monkeypatch.setattr(noaa, "_step", step)
    monkeypatch.setattr(land_slope, "height", lambda lat, lon: 1500.0)
    return runs


def test_days_are_whole_and_those_of_the_place(world):
    """At 23:30 in Kigali the day is still today; at 00:30 it is tomorrow's, though London has not reached it."""
    for utc, first in ((datetime(2027, 1, 2, 21, 30, tzinfo=timezone.utc), "2027-01-02"), (datetime(2027, 1, 2, 22, 30, tzinfo=timezone.utc), "2027-01-03")):
        told = noaa.fetch_gefs(-1.95, 30.06, 3, now=utc)
        assert [day["date"] for day in told["daily"]] == [(date.fromisoformat(first) + timedelta(days=n)).isoformat() for n in range(3)]
        for day in told["daily"]:
            n = (date.fromisoformat(day["date"]) - date(2027, 1, 1)).days
            assert day["precipitation_mm"]["mean"] == 1 + 7 + 13 + 19  # the whole day, not what is left of it
            assert (day["temperature_max"]["mean"], day["temperature_min"]["mean"]) == (29.0 + n, 10.0 + n)
        assert told["source"] == noaa.SOURCE and told["limits"] == noaa.LIMITS and told["risk_summary"]


def test_a_day_with_a_step_missing_has_no_figure_and_the_others_stay(world):
    world["broken"] = {36}  # of the second day
    now = datetime(2027, 1, 2, 9, tzinfo=timezone.utc)
    assert [day["date"] for day in noaa.fetch_gefs(-1.95, 30.06, 3, now=now)["daily"]] == ["2027-01-02", "2027-01-04"]


def test_the_files_end_after_ten_days(world):
    now = datetime(2027, 1, 3, 23, tzinfo=timezone.utc)  # the newest run is from before today
    told = noaa.fetch_gefs(-1.95, 30.06, 16, now=now)
    assert max(hour for _, hour in world["asked"]) == 240 and told["daily"][-1]["date"] == "2027-01-11"  # the last day whose every hour is held


def test_when_neither_source_answers_there_is_no_day_and_no_success(world, monkeypatch):
    world["newest"] = datetime(2020, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr(forecast_service, "fetch_openmeteo_multimodel", lambda *_: {"daily": [], "error": "away"})
    monkeypatch.setattr(forecast_service, "_MEM_CACHE", {})
    told = forecast_service.get_farm_forecast(-1.95, 30.06, 5)
    assert told["daily"] == [] and told["error"]


def test_one_model_is_never_called_agreement(world):
    told = noaa.fetch_gefs(-1.95, 30.06, 5, now=datetime(2027, 1, 2, 9, tzinfo=timezone.utc))
    assert "agree" not in str(told["risk_summary"]).lower()
    assert all(forecast_openmeteo._model_confidence(day["precipitation_mm"]) == "SINGLE_MODEL" for day in told["daily"])


def test_a_file_cut_off_on_the_way_is_asked_again(monkeypatch):
    """A connection that ends in the middle of a file is no OSError: it was not asked again, and the whole forecast failed."""
    asked = []

    class Answer:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            asked.append(1)
            if len(asked) == 1:
                raise http.client.IncompleteRead(b"half", 4)
            return b"whole"

    monkeypatch.setattr(noaa.urllib.request, "urlopen", lambda *_, **__: Answer())
    assert noaa._get("https://example.test/a") == b"whole" and len(asked) == 2
    assert issubclass(http.client.IncompleteRead, noaa.UNREAD) and not issubclass(http.client.IncompleteRead, OSError)

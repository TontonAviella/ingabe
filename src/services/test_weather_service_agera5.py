"""AgERA5 requests match CDS version 2_0, and downloads are readable in this image."""

from __future__ import annotations

import zipfile
from datetime import date
from pathlib import Path

import numpy as np
import pytest
import rasterio
import rasterio.shutil
from rasterio.transform import from_origin

from src.services import weather_service as ws


class _RecordingClient:
    def __init__(self):
        self.requests: list[dict] = []

    def retrieve(self, dataset, request, target):
        self.requests.append(request)
        open(target, "wb").close()  # empty file: reading fails, which is fine here


def test_requests_use_version_2_0_and_no_statistic_for_flux_variables(monkeypatch):
    service = ws.WeatherService()
    client = _RecordingClient()
    monkeypatch.setattr(service, "_get_client", lambda: client)

    service.download_agera5_day(date(2026, 9, 20))

    by_var = {(r["variable"][0], tuple(r.get("statistic", []))) for r in client.requests}
    assert all(r["version"] == ["2_0"] for r in client.requests)
    assert ("precipitation_flux", ()) in by_var
    assert ("solar_radiation_flux", ()) in by_var
    assert ("2m_temperature", ("24_hour_mean",)) in by_var


def _archive(folder: Path, grids: dict[str, float]) -> Path:
    """A download as Copernicus sends it: a zip with one NetCDF a day, the day in the file's name."""
    archive = folder / "download.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for stamp, first in grids.items():
            tif = folder / f"{stamp}.tif"
            data = first + np.arange(6, dtype="float32").reshape(2, 3)
            with rasterio.open(
                tif, "w", driver="GTiff", width=3, height=2, count=1, dtype="float32",
                crs="EPSG:4326", transform=from_origin(29.0, -1.0, 0.1, 0.1),
            ) as dst:
                dst.write(data, 1)
            nc = folder / f"Precipitation-Flux_C3S-glob-agric_AgERA5_{stamp}_final-v2.0.0.area-subset.0.0.31.0.-3.0.28.5.nc"
            rasterio.shutil.copy(tif, nc, driver="netCDF")
            zf.write(nc, nc.name)
    return archive


def test_netcdf_download_is_read_through_gdal(tmp_path):
    grid = ws.WeatherService()._read_archive(str(_archive(tmp_path, {"20260920": 1.5})), "precipitation")[date(2026, 9, 20)]

    assert grid["values"].shape == (2, 3)
    assert float(np.nanmean(grid["values"])) == 4.0
    assert np.allclose(sorted(grid["lats"]), [-1.15, -1.05])
    assert np.allclose(grid["lons"], [29.05, 29.15, 29.25])


def test_a_month_is_one_request_a_variable_and_every_day_keeps_its_own_grid(tmp_path, monkeypatch):
    archive = _archive(tmp_path, {"20260201": 1.0, "20260228": 11.0})

    class Client(_RecordingClient):
        def retrieve(self, dataset, request, target):
            self.requests.append(request)
            if request["variable"] == ["solar_radiation_flux"]:
                raise RuntimeError("the queue is full")
            Path(target).write_bytes(archive.read_bytes())

    service, client = ws.WeatherService(), Client()
    monkeypatch.setattr(service, "_get_client", lambda: client)

    month = service.download_agera5_month([date(2026, 2, 28), date(2026, 2, 1)])

    assert len(client.requests) == len(ws.AGERA5_VARIABLES)
    assert all(r["day"] == ["01", "28"] and r["month"] == ["02"] for r in client.requests)
    rain = {day: float(np.nanmean(grids["precipitation"]["values"])) for day, grids in month["days"].items()}
    assert rain == {date(2026, 2, 1): 3.5, date(2026, 2, 28): 13.5}
    assert month["errors"] == ["solar_radiation 2026-02: the queue is full"]


def test_days_of_two_months_are_refused():
    with pytest.raises(ValueError, match="One month at a time"):
        ws.WeatherService().download_agera5_month([date(2026, 1, 31), date(2026, 2, 1)])

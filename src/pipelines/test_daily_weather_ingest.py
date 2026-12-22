"""The weather record: rain is never deleted, and the days missing from it fill themselves."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, timedelta

import numpy as np
import pytest

pytest.importorskip("dagster")

from dagster import DagsterInstance, materialize  # noqa: E402

from src.pipelines import rwanda_assets  # noqa: E402
from src.pipelines.resources import PostgresResource  # noqa: E402
from src.services import forecast_fusion, weather_service  # noqa: E402

DISTRICTS = [("Bugesera", 29.0, -3.0, 30.0, -2.0), ("Huye", 30.0, -3.0, 31.0, -2.0)]
START = rwanda_assets.WEATHER_RECORD_START


class _Table:
    """weather_daily_cache as the jobs' connection sees it, and every statement sent."""

    def __init__(self):
        self.rows, self.statements = [], []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return self

    def commit(self):
        pass

    def execute(self, sql, params=None):
        self.statements.append(sql)

    def executemany(self, sql, rows):
        self.rows.extend(rows)

    def fetchall(self):
        assert "precipitation IS NOT NULL" in self.statements[-1]
        return [(row["district"], row["observation_date"]) for row in self.rows if row["precipitation"] is not None]

    def fetchone(self):
        return (0,)


class _Weather(weather_service.WeatherService):
    def __init__(self, failing=()):
        super().__init__()
        self.asked, self.failing = [], failing

    def is_configured(self):
        return True

    def download_agera5_month(self, days):
        self.asked.append(days)
        grid = {"values": np.full((3, 4), 300.0), "lats": np.array([-2.2, -2.5, -2.8]), "lons": np.array([29.2, 29.8, 30.2, 30.8])}
        variables = {key: grid for key in weather_service.AGERA5_VARIABLES if key not in self.failing}
        return {"days": {day: variables for day in days}, "errors": [f"{key}: refused" for key in self.failing]}


@pytest.fixture
def chirps_asked():
    return []


@pytest.fixture
def run(monkeypatch, chirps_asked):
    def _run(asset, table, weather=None):
        @contextmanager
        def connection(self):
            yield table

        monkeypatch.setattr(forecast_fusion, "fetch_chirps_daily", lambda lat, lon, days, timeout_s: chirps_asked.append(days) or ({}, set()))
        monkeypatch.setattr(weather_service, "get_weather_service", lambda: weather)
        monkeypatch.setattr(PostgresResource, "get_sync_connection", connection)
        monkeypatch.setattr(PostgresResource, "execute_query", lambda self, sql: DISTRICTS)
        postgres = PostgresResource(host="", database="", user="", password="")
        with DagsterInstance.ephemeral() as instance:
            done = materialize([asset], resources={"postgres": postgres}, instance=instance, raise_on_error=False)
        return done.output_for_node(asset.key.path[-1]) if done.success else None
    return _run


def test_the_nightly_cleanup_never_deletes_the_rain(run):
    table = _Table()
    result = run(rwanda_assets.nightly_cache_cleanup, table)
    deleted = [sql for sql in table.statements if "DELETE" in sql]
    assert deleted and not any("weather_daily_cache" in sql for sql in deleted)
    assert "weather_daily_cache" in result["kept_forever"]


def test_the_past_fills_newest_month_first_until_nothing_is_missing_and_no_day_is_written_twice(run):
    table, weather = _Table(), _Weather()
    for _ in range(100):
        result = run(rwanda_assets.daily_weather_ingest, table, weather)
        if result["status"] == "up_to_date":
            break
    assert all(len({(d.year, d.month) for d in days}) == 1 for days in weather.asked)
    assert [days[0] for days in weather.asked] == sorted((days[0] for days in weather.asked), reverse=True)
    written = [(row["district"], row["observation_date"]) for row in table.rows]
    end = max(day for _, day in written)
    assert len(written) == len(set(written)) == 2 * ((end - START).days + 1)
    assert min(day for _, day in written) == START


def test_a_day_that_only_one_district_has_is_asked_for_again_and_only_the_other_is_added(run):
    table, weather = _Table(), _Weather()
    while run(rwanda_assets.daily_weather_ingest, table, weather)["status"] != "up_to_date":
        pass
    lost = {"district": "Huye", "observation_date": START + timedelta(days=40)}
    table.rows = [r for r in table.rows if (r["district"], r["observation_date"]) != tuple(lost.values())]
    weather.asked.clear()
    result = run(rwanda_assets.daily_weather_ingest, table, weather)
    assert weather.asked == [[lost["observation_date"]]] and result["total_rows"] == 1
    assert (table.rows[-1]["district"], table.rows[-1]["observation_date"]) == tuple(lost.values())


def test_a_day_without_all_its_variables_is_not_written_and_the_job_fails(run):
    table = _Table()
    assert run(rwanda_assets.daily_weather_ingest, table, _Weather(failing=("solar_radiation",))) is None
    assert table.rows == []


def test_a_new_day_that_is_not_out_yet_is_no_alarm(run):
    table, weather = _Table(), _Weather()
    while run(rwanda_assets.daily_weather_ingest, table, weather)["status"] != "up_to_date":
        pass
    newest = max(r["observation_date"] for r in table.rows)
    table.rows = [r for r in table.rows if r["observation_date"] != newest]
    result = run(rwanda_assets.daily_weather_ingest, table, _Weather(failing=("precipitation",)))
    assert result["status"] == "ok" and result["reason"] and result["total_rows"] == 0


def test_a_row_without_rain_is_a_missing_day(run):
    table, weather = _Table(), _Weather()
    while run(rwanda_assets.daily_weather_ingest, table, weather)["status"] != "up_to_date":
        pass
    table.rows[-1]["precipitation"] = None
    weather.asked.clear()
    assert run(rwanda_assets.daily_weather_ingest, table, weather)["total_rows"] == 1
    assert weather.asked == [[table.rows[-1]["observation_date"]]]


def test_the_independent_rain_is_kept_ready_every_day(run, chirps_asked):
    run(rwanda_assets.daily_weather_ingest, _Table(), _Weather())
    assert len(chirps_asked) == 1 and len(chirps_asked[0]) == rwanda_assets.CHIRPS_DAYS_KEPT_READY


def test_missing_days_come_a_month_at_a_time():
    on_record = {("Huye", date(2026, 2, 1))}
    assert rwanda_assets.missing_weather_days(on_record, ["Huye"], date(2026, 1, 31), date(2026, 2, 2)) == [
        [date(2026, 2, 2)], [date(2026, 1, 31)]]

"""A scan or a night that runs twice leaves what one run leaves, and a job that made nothing says so (src/pipelines/rwanda_assets.py)."""

import contextlib
import os
import threading

import psycopg2
import pytest

from src.pipelines import rwanda_assets
from src.pipelines.posthog_observability import raise_if_failed
from src.services import deafrica_stac

TABLES = ("yield_risk_cache", "drought_cache", "phenology_cache", "anomaly_alerts_cache")


class Postgres:
    @contextlib.contextmanager
    def get_sync_connection(self):
        with contextlib.closing(psycopg2.connect(host=os.environ["POSTGRES_HOST"], port=os.environ["POSTGRES_PORT"], dbname=os.environ["POSTGRES_DB"],
                                                 user=os.environ["POSTGRES_USER"], password=os.environ.get("POSTGRES_PASSWORD") or None)) as conn:
            yield conn

    def read(self, sql):
        with self.get_sync_connection() as conn, conn.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()

    def run(self, sql):
        with self.get_sync_connection() as conn, conn.cursor() as cur:
            cur.execute(sql)
            conn.commit()


@pytest.fixture
def postgres():
    db = Postgres()
    db.run("DELETE FROM drought_cache WHERE district LIKE 'Twice%'")
    yield db
    db.run("DELETE FROM drought_cache WHERE district LIKE 'Twice%'")


ROWS = [(f"Twice {n}", "normal", 60.0, 0.5, None, 0, "fine") for n in range(5)]
COLUMNS = ("district", *rwanda_assets.DROUGHT_CACHE_KEYS)


def test_two_runs_a_day_leave_one_set_and_older_scans_stay(postgres):
    postgres.run("INSERT INTO drought_cache (district, drought_status, computed_at) VALUES ('Twice old', 'watch', now() - interval '7 days')")
    for _ in range(3):
        rwanda_assets.store_scan(postgres, "drought_cache", COLUMNS, ROWS)
    rows = postgres.read("SELECT district FROM drought_cache WHERE district LIKE 'Twice%' ORDER BY district")
    assert [r[0] for r in rows] == [*(f"Twice {n}" for n in range(5)), "Twice old"]
    assert postgres.read("SELECT count(DISTINCT computed_at) FROM drought_cache WHERE district LIKE 'Twice _'") == [(1,)]


def test_a_scan_that_could_read_nothing_takes_nothing_away(postgres):
    rwanda_assets.store_scan(postgres, "drought_cache", COLUMNS, ROWS)
    with pytest.raises(ValueError, match="no district"):
        rwanda_assets.store_scan(postgres, "drought_cache", COLUMNS, [])
    assert postgres.read("SELECT count(*) FROM drought_cache WHERE district LIKE 'Twice%'") == [(5,)]


def test_a_week_without_a_picture_is_kept_as_not_known(postgres):
    """A stored week that rested on one picture, which ESA has taken back since."""
    week = ("Twice week", "2026-10-19")
    try:
        with postgres.get_sync_connection() as conn, conn.cursor() as cur:
            assert rwanda_assets.store_district_week(cur, *week, deafrica_stac.together([])) is None
            conn.commit()
        assert postgres.read("SELECT ndvi_mean, valid_pixels FROM agri_indices_cache WHERE admin_name = 'Twice week'") == [(None, 0)]
        assert postgres.read("SELECT count(*) FROM ndvi_field_cache WHERE district = 'Twice week'") == [(0,)]
    finally:
        postgres.run("DELETE FROM agri_indices_cache WHERE admin_name = 'Twice week'")


def test_two_runs_at_one_moment_leave_one_set(postgres):
    together = [threading.Thread(target=rwanda_assets.store_scan, args=(postgres, "drought_cache", COLUMNS, ROWS)) for _ in range(6)]
    for one in together:
        one.start()
    for one in together:
        one.join()
    assert postgres.read("SELECT count(*) FROM drought_cache WHERE district LIKE 'Twice%'") == [(5,)]


def test_every_kept_figure_has_its_column(postgres):
    for table, keys in zip(TABLES, (rwanda_assets.YIELD_RISK_CACHE_KEYS, rwanda_assets.DROUGHT_CACHE_KEYS, rwanda_assets.PHENOLOGY_CACHE_KEYS)):
        columns = {r[0] for r in postgres.read(f"SELECT column_name FROM information_schema.columns WHERE table_name = '{table}'")}
        assert set(keys) <= columns, table


@pytest.mark.parametrize("result, noticed", [
    ({"status": "ok", "rows": 3}, False), ({"status": "up_to_date"}, False), ({"status": "exists"}, False),
    ({"status": "no_data"}, True), ({"status": "skipped", "reason": "no_district_boundaries"}, True), ({"status": "error"}, True),
])
def test_a_job_that_made_nothing_is_noticed(result, noticed):
    if noticed:
        with pytest.raises(Exception, match=result["status"]):
            raise_if_failed("a job", result)
    else:
        raise_if_failed("a job", result)

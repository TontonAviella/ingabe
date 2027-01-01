"""The nightly district NDVI job: a district too cloudy to tell that week has no value."""

from __future__ import annotations

from contextlib import contextmanager

import pytest

pytest.importorskip("dagster")

from dagster import DagsterInstance, materialize  # noqa: E402

from src.pipelines import rwanda_assets  # noqa: E402
from src.pipelines.resources import PostgresResource  # noqa: E402
from src.services import deafrica_stac  # noqa: E402

SQUARE = '{"type": "Polygon", "coordinates": [[[30, -1], [30.1, -1], [30.1, -1.1], [30, -1]]]}'


def _interval(ndvi, pixels):
    return {name: {"middle": ndvi, "valid_pixels": pixels} for name in deafrica_stac.AGRI_INDICES}


def _stats(clear_share, *intervals, middle=None):
    return {"intervals": list(intervals), "interval_count": len(intervals), "clear_share": clear_share,
            "middle": dict.fromkeys(deafrica_stac.AGRI_INDICES, middle)}


@pytest.fixture
def run(monkeypatch):
    """Run the job over {district: get_agri_stats result}; returns (result, rows written per table)."""
    def _run(by_district):
        answers, written = iter(by_district.values()), {"agri_indices_cache": [], "ndvi_field_cache": []}

        class Dea:
            def get_agri_stats(self, geometry, date_from, date_to):
                return next(answers)

        class Cursor:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, sql, params):
                if "INSERT INTO" in sql:
                    written[sql.split("INSERT INTO")[1].split()[0]].append(params)

        class Connection:
            def cursor(self):
                return Cursor()

            def commit(self):
                pass

        @contextmanager
        def connection(self):
            yield Connection()

        monkeypatch.setattr(deafrica_stac, "get_deafrica_service", Dea)
        monkeypatch.setattr(PostgresResource, "get_sync_connection", connection)
        monkeypatch.setattr(PostgresResource, "execute_query",
                            lambda self, sql: [(name, SQUARE) for name in by_district])
        postgres = PostgresResource(host="", database="", user="", password="")
        with DagsterInstance.ephemeral() as instance:
            done = materialize([rwanda_assets.nightly_field_ndvi], resources={"postgres": postgres}, instance=instance)
        return done.output_for_node("nightly_field_ndvi"), written
    return _run


def test_below_the_bar_the_week_is_unknown_and_at_it_the_mean_is_kept(run):
    bar = deafrica_stac.NDVI_MIN_CLEAR
    result, written = run({
        "Nyabihu": _stats(bar - 0.01, _interval(-0.08, 41_388)),
        "Bugesera": _stats(bar, _interval(0.4, 900_000), _interval(0.5, 800_000), middle=0.44),
    })
    cloudy, clear = written["agri_indices_cache"]
    # The cloudy district still gets its row (the freshness alarm reads the newest one), with no index in it.
    assert cloudy[0] == "Nyabihu" and set(cloudy[2:14]) == {None} and cloudy[14] == 41_388
    # the middle value of all clear pixels, not of the two days
    assert clear[0] == "Bugesera" and clear[2] == 0.44 and clear[3] == pytest.approx(0.05)
    assert [row[0] for row in written["ndvi_field_cache"]] == ["Bugesera"]
    assert result["too_cloudy"] == ["Nyabihu"] and result["districts_processed"] == 2


def test_a_week_with_no_clear_view_at_all_is_not_an_error(run):
    # 2026-12-15: the log line formatted None and the district was reported as failed after its row was written.
    result, written = run({"Rubavu": _stats(0.0, _interval(None, 0))})
    assert result["errors"] == [] and result["too_cloudy"] == ["Rubavu"]
    assert written["ndvi_field_cache"] == []

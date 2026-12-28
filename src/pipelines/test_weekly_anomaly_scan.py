"""The weekly alert scan: an alert is stored with the figure it saw and the one it expected (both were empty until 2026-12-28)."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, timedelta

import pytest

pytest.importorskip("dagster")

from dagster import DagsterInstance, materialize  # noqa: E402

from src.pipelines import rwanda_assets  # noqa: E402
from src.pipelines.resources import PostgresResource  # noqa: E402


def test_an_alert_keeps_the_figure_it_saw_and_the_one_it_expected(monkeypatch):
    first, seen = date(2026, 11, 1), [0.6, 0.61, 0.6, 0.59, 0.6, 0.61, 0.3]
    written = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, params=None):
            if "INSERT INTO anomaly_alerts_cache" in sql:
                written.append(params)

        def fetchall(self):
            return [("Karongi", first + timedelta(days=7 * n), value) for n, value in enumerate(seen)]

    class Connection:
        def cursor(self):
            return Cursor()

        def commit(self):
            pass

    @contextmanager
    def connection(self):
        yield Connection()

    monkeypatch.setattr(PostgresResource, "get_sync_connection", connection)
    postgres = PostgresResource(host="", database="", user="", password="")
    with DagsterInstance.ephemeral() as instance:
        materialize([rwanda_assets.weekly_anomaly_scan], resources={"postgres": postgres}, instance=instance)

    (district, day, observed, expected, z_score, severity), = written
    assert (district, day, observed, severity) == ("Karongi", "2026-12-13", 0.3, "moderate")
    assert expected == pytest.approx(sum(seen) / len(seen), abs=1e-3) and z_score < -2

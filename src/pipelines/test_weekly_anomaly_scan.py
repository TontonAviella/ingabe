"""The weekly alert scan: what it stores of a district that dropped, of one that is well, and of one it could not judge."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, timedelta

import pytest

pytest.importorskip("dagster")

from dagster import DagsterInstance, materialize  # noqa: E402

from src.pipelines import rwanda_assets  # noqa: E402
from src.pipelines.resources import PostgresResource  # noqa: E402


def test_a_scan_leaves_one_transaction_with_a_row_for_every_district_it_judged(monkeypatch):
    """An alert keeps the figure it saw and the one it expected (both were stored empty until 2026-12-28)."""
    first, seen = date(2026, 11, 1), [0.6, 0.61, 0.6, 0.59, 0.6, 0.61, 0.3]
    weeks = {"Karongi": seen, "Huye": [0.6, 0.6, 0.61], "Rutsiro": [0.6, 0.2]}
    written, commits = [], []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, params=None):
            pass

        def executemany(self, sql, rows):
            assert "INSERT INTO anomaly_alerts_cache" in sql
            written.extend(rows)

        def fetchall(self):
            return [(name, first + timedelta(days=7 * n), 9_000 + n, value) for name, values in weeks.items() for n, value in enumerate(values)]

    class Connection:
        def cursor(self):
            return Cursor()

        def commit(self):
            commits.append(len(written))

    @contextmanager
    def connection(self):
        yield Connection()

    monkeypatch.setattr(PostgresResource, "get_sync_connection", connection)
    postgres = PostgresResource(host="", database="", user="", password="")
    with DagsterInstance.ephemeral() as instance:
        materialize([rwanda_assets.weekly_anomaly_scan], resources={"postgres": postgres}, instance=instance)

    (district, day, observed, expected, z_score, severity), well = written
    assert well == ("Huye", "2026-11-15", 0.61, None, None, "none")  # Rutsiro: two weeks are too few to judge
    assert commits == [2]
    assert (district, day, observed, severity) == ("Karongi", "2026-12-13", 0.3, "moderate")
    assert expected == pytest.approx(sum(seen) / len(seen), abs=1e-3) and z_score < -2

"""The weekly cell NDVI job as a whole (rwanda_assets.weekly_cell_ndvi): when last week's figures are replaced, and when they stay."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

dagster = pytest.importorskip("dagster")

from src.pipelines import rwanda_assets  # noqa: E402
from src.services import deafrica_stac  # noqa: E402


class Table:
    """The cells asked about, and what was written."""

    def __init__(self, cells):
        self.cells, self.wrote = cells, []

    def execute_query(self, query):
        return self.cells

    def get_sync_connection(self):
        return self

    cursor = get_sync_connection

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, values):
        self.wrote.append("old ones out")

    def executemany(self, query, rows):
        self.wrote.append(len(list(rows)))

    def commit(self):
        self.wrote.append("kept")


def _week(monkeypatch, *cells):
    """The job over cells that were "seen", "cloudy" or "failed": its result (None when the run is red) and what it wrote."""
    answers = {"seen": {"clear_share": .9, "middle": {"ndvi": .5}, "intervals": [{"ndvi": {"middle": .5, "valid_pixels": 100}}]},
               "cloudy": {"clear_share": .05, "middle": {"ndvi": .5}, "intervals": []}, "failed": {"error": "away"}}
    reader = SimpleNamespace(get_agri_stats=lambda geometry, **kwargs: answers[geometry["said"]])
    monkeypatch.setenv("PIPELINE_EVIDENCE_DISABLED", "1")  # nothing noted on this computer
    monkeypatch.setattr(deafrica_stac, "get_deafrica_service", lambda: reader)
    table = Table([(n, f"cell {n}", "a district", json.dumps({"said": said})) for n, said in enumerate(cells)])
    job = rwanda_assets.weekly_cell_ndvi.op.compute_fn.decorated_fn
    try:
        job(SimpleNamespace(log=logging.getLogger("job")), postgres=table)
    except dagster.Failure:
        return "red", table.wrote
    return "done", table.wrote


def test_the_cells_seen_replace_the_week(monkeypatch):
    assert _week(monkeypatch, *["seen"] * 8, "cloudy", "failed") == ("done", ["old ones out", 8, "kept"])


@pytest.mark.parametrize("cells", [["seen"] * 3 + ["failed"] * 4, ["cloudy"] * 5], ids=["more than a quarter failed", "nothing seen"])
def test_a_week_that_could_not_be_read_leaves_what_is_there_and_is_red(monkeypatch, cells):
    assert _week(monkeypatch, *cells) == ("red", [])

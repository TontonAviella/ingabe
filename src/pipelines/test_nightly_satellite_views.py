"""The night job that draws the satellites' maps again: it says so when it had no time for most of the places."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

pytest.importorskip("dagster")

from src.pipelines import rwanda_assets  # noqa: E402
from src.services import satellite_ahead  # noqa: E402


@pytest.mark.parametrize("not_reached, failed, says", [(0, [], None), (6, [], None), (7, [], "Only 2 of 9 places"), (0, ["cell:a"], "1 places could not be")])
def test_a_night_without_time_for_two_places_in_three_fails_and_one_that_left_a_few_says_how_many(monkeypatch, not_reached, failed, says):
    """It was told as a good night while most maps stayed on their old day (2027-01-02)."""
    async def farms(rows, today):
        return {"maps": 1, "drawn": 2, "failed": []}

    async def places(rows, today):
        return {"places": 9, "drawn": 3, "failed": failed, "not_reached": not_reached}

    monkeypatch.setattr(satellite_ahead, "photo_boxes", lambda rows: [("L1", [30.0, -2.0, 30.01, -1.99])])
    monkeypatch.setattr(satellite_ahead, "make_ahead", lambda photos, today, **_: {"photos": 1, "fresh": 1, "done": {"made": 1}, "failed": [], "not_reached": 0,
                                                                                  "seconds": 1.0})
    monkeypatch.setattr(satellite_ahead, "draw_again", farms)
    monkeypatch.setattr(satellite_ahead, "draw_places_again", places)
    monkeypatch.setattr(satellite_ahead, "quiet_since", lambda photos, today: None)
    monkeypatch.setenv("PIPELINE_EVIDENCE_DISABLED", "1")  # nothing noted on this computer
    work = rwanda_assets.nightly_satellite_views.op.compute_fn.decorated_fn
    context, database = SimpleNamespace(log=logging.getLogger("job")), SimpleNamespace(execute_query=lambda sql, args: [])
    if says:
        with pytest.raises(RuntimeError, match=says):
            work(context, postgres=database)
        return
    night = work(context, postgres=database)
    assert (night["status"], night["drawn_again"], night["places_not_reached"]) == ("ok", 5, not_reached)

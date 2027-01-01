"""The night job that keeps up with the satellites: it adds the new passes and the land map, and says so when it falls behind."""

from __future__ import annotations

from datetime import date, timedelta

import httpx
import pytest

pytest.importorskip("dagster")

from dagster import DagsterInstance, materialize  # noqa: E402

from src import worldcover  # noqa: E402
from src.pipelines import rwanda_assets, schedules  # noqa: E402
from src.services import clear_days, place_land, withdrawn_pictures  # noqa: E402


@pytest.mark.parametrize("days_behind, silent, well", [(0, None, True), (30, None, False), (0, 3, True), (0, 20, False)])
def test_a_night_that_falls_behind_fails_after_doing_what_it_can(monkeypatch, days_behind, silent, well):
    """`silent`: how many days ago ESA last said which pictures it has taken back, when it does not answer tonight."""
    did = []

    def add(first, today, budget_s):
        did.append((first, budget_s))
        return {"passes": 1900, "made": 6, "failed": [], "left": 0, "until": (today - timedelta(days=days_behind)).isoformat()}

    def look(box, ours, today):
        if silent is not None:
            raise httpx.ConnectTimeout("silent")
        return withdrawn_pictures.Withdrawn(frozenset(), today)

    monkeypatch.setattr(withdrawn_pictures, "look", look)
    monkeypatch.setattr(withdrawn_pictures, "known", lambda: withdrawn_pictures.Withdrawn(frozenset(), date.today() - timedelta(days=silent or 0)))
    monkeypatch.setattr(clear_days, "known", lambda: None)
    monkeypatch.setattr(clear_days, "add", add)
    monkeypatch.setattr(worldcover, "newest_year", lambda: 2024)
    monkeypatch.setattr(worldcover, "keep", lambda year: did.append(year) or ["35M", "36M"])
    monkeypatch.setattr(rwanda_assets.os, "nice", lambda by: None)
    with DagsterInstance.ephemeral() as instance:
        night = materialize([rwanda_assets.nightly_clear_days], instance=instance, raise_on_error=False)
    assert did == [(place_land.first_day(date.today()), rwanda_assets.CLEAR_DAYS_S), 2024] and night.success is well
    if well:
        assert night.output_for_node("nightly_clear_days")["made"] == 6


def test_it_is_done_before_the_places_are_drawn_again():
    minute, hour = schedules.nightly_clear_days_schedule.cron_schedule.split()[:2]
    assert schedules.nightly_satellite_views_schedule.cron_schedule.startswith("0 0 ")
    assert (24 - int(hour)) * 60 - int(minute) >= rwanda_assets.CLEAR_DAYS_S / 60

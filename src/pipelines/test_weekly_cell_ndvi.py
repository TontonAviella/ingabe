"""The weekly cell NDVI job: per-cell aggregation and its schedule."""

from __future__ import annotations

import pytest

pytest.importorskip("dagster")

from src.pipelines import rwanda_assets  # noqa: E402

CELL = {"type": "Polygon", "coordinates": [[[30, -1], [30.01, -1], [30.01, -1.01], [30, -1]]]}


class FakeDEA:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def get_agri_stats(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


def _week(clear_share, *scenes, middle=0.5):
    return {"clear_share": clear_share, "middle": {"ndvi": middle},
            "intervals": [{"ndvi": {"middle": value, "valid_pixels": pixels}} for value, pixels in scenes]}


def test_a_cells_week_is_the_middle_of_its_clear_pixels_and_how_the_days_differ():
    dea = FakeDEA(_week(0.2, (0.6, 1500), (0.3, 500), (None, 0), middle=0.57))
    assert rwanda_assets._cell_ndvi_row(dea, CELL, "2026-10-15", "2026-10-22") == (0.57, pytest.approx(0.15), 0.3, 0.6, 2000)
    assert dea.calls == [{"geometry": CELL, "date_from": "2026-10-15", "date_to": "2026-10-22", "indices": ("ndvi",)}]


@pytest.mark.parametrize("week", [_week(0.19, (0.3, 1200), (0.4, 700)), _week(None), _week(0.0, (None, 0))])
def test_cell_row_is_none_when_the_week_saw_too_little(week):
    assert rwanda_assets._cell_ndvi_row(FakeDEA(week), CELL, "2026-10-15", "2026-10-22") is None


def test_cell_row_raises_on_a_reader_error():
    dea = FakeDEA({"error": "DE Africa search failed"})
    with pytest.raises(RuntimeError, match="search failed"):
        rwanda_assets._cell_ndvi_row(dea, CELL, "2026-10-15", "2026-10-22")


def test_weekly_cell_ndvi_is_scheduled_sunday_evening_and_running():
    from dagster import DefaultScheduleStatus

    from src.pipelines.schedules import weekly_cell_ndvi_schedule

    assert weekly_cell_ndvi_schedule.cron_schedule == "0 20 * * 0"
    assert weekly_cell_ndvi_schedule.job_name == "weekly_cell_ndvi_job"
    assert weekly_cell_ndvi_schedule.default_status == DefaultScheduleStatus.RUNNING


def test_weekly_cell_ndvi_job_is_registered():
    from src.pipelines import defs

    assert defs.get_job_def("weekly_cell_ndvi_job") is not None

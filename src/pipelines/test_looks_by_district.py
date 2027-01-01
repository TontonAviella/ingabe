"""Each picture is counted once in the weekly scans (src/pipelines/rwanda_assets.py)."""

from datetime import date, timedelta

from src.pipelines.rwanda_assets import looks_by_district
from src.services.ml_inference import get_ml_service


def _rows(looks, days_each):
    """One row a day: every look comes back on `days_each` days, as in the record."""
    day, rows = date(2026, 10, 1), []
    for squares, ndvi in looks:
        for _ in range(days_each):
            rows.append(("Huye", day, squares, ndvi))
            day += timedelta(days=1)
    return rows


def test_a_picture_that_comes_back_every_day_is_one_look():
    looks = [(900, 0.50), (1100, 0.50), (1100, 0.48), (900, 0.50)]  # the same figure of other ground, and a figure of before, are looks
    series = looks_by_district(_rows(looks, 4) + [("Nyanza", date(2026, 10, 1), 7, 0.3)])
    assert [look["mean_ndvi"] for look in series["Huye"]] == [0.50, 0.50, 0.48, 0.50]
    assert [look["date"] for look in series["Huye"]] == ["2026-10-01", "2026-10-05", "2026-10-09", "2026-10-13"]
    assert len(series["Nyanza"]) == 1


def test_an_alert_does_not_come_from_counting_a_picture_six_times():
    """One district in July 2026: three looks about alike, and a fourth of another part of the district."""
    looks = [(1648, 0.468), (3834, 0.499), (2186, 0.522), (1364, 0.442)]
    detect = get_ml_service().detect_anomalies
    assert detect(looks_by_district(_rows(looks, 1))["Huye"])["anomalies"] == []
    assert detect(looks_by_district(_rows(looks, 6))["Huye"])["anomalies"] == []
    assert detect([{"date": "", "mean_ndvi": v} for v in [0.5] * 9 + [0.522] * 9 + [0.442]])["anomalies"]  # what the old way saw


def test_a_real_fall_is_told():
    looks = [(3000, v) for v in (0.60, 0.61, 0.59, 0.60, 0.62, 0.61, 0.60, 0.45)]
    (alert,) = get_ml_service().detect_anomalies(looks_by_district(_rows(looks, 2))["Huye"])["anomalies"]
    assert alert["ndvi"] == 0.45


def test_the_water_in_the_leaves_goes_along():
    rows = [("Huye", date(2026, 10, 1), 5, 0.5, None), ("Huye", date(2026, 10, 2), 5, 0.5, None), ("Huye", date(2026, 10, 9), 6, 0.5, 0.1)]
    assert [look["mean_ndwi"] for look in looks_by_district(rows, "mean_ndwi")["Huye"]] == [None, 0.1]

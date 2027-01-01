"""The stored weeks again by the new rule: what the nightly job would have written, each picture read once, the old rows kept aside."""

import importlib.util
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from src.pipelines.resources import PostgresResource
from src.services import deafrica_stac as dea

_FILE = Path(__file__).resolve().parents[2] / "scripts" / "redo_green_history.py"
_SPEC = importlib.util.spec_from_file_location("redo_green_history", _FILE)
redo = importlib.util.module_from_spec(_SPEC)  # type: ignore[arg-type]
_SPEC.loader.exec_module(redo)  # type: ignore[union-attr]
SQUARE = {"type": "Polygon", "coordinates": [[[30, -2], [30.1, -2], [30.1, -1.9], [30, -1.9], [30, -2]]]}
NAME = "Redone district"


def _reading(values, when: str, seen: float = 1.0) -> dea.Reading:
    clear = np.ones(len(values), dtype=bool)
    interval, middles = {"date_from": when, "date_to": when}, {}
    for index in dea.AGRI_INDICES:
        interval[index], middles[index] = dea._stats_from_array(np.asarray(values, float), clear), dea._Middle()
        middles[index].add(np.asarray(values, float))
    points = dea._points_inside(SQUARE)[0].size
    return dea.Reading(interval, middles, np.arange(points) < seen * points, np.zeros(points, bool))


def test_each_picture_is_read_once_and_each_week_is_its_own_seven_days():
    dice, days = np.random.default_rng(3), [date(2026, 8, 1) + timedelta(days=int(n)) for n in (0, 3, 6, 7, 11, 20)]
    values = {f"S{n}": dice.uniform(0, 0.9, 50 + 10 * n) for n in range(len(days))}
    scenes = [{"id": f"S{n}", "properties": {"datetime": f"{day.isoformat()}T08:20:00Z"}} for n, day in enumerate(days)]
    asked = []

    def read(scene, geometry, points):
        asked.append(scene["id"])
        return None if scene["id"] == "S5" else _reading(values[scene["id"]], scene["properties"]["datetime"])

    starts = [date(2026, 7, 28) + timedelta(days=n) for n in range(30)]
    told = dict(redo.weeks_of(scenes, SQUARE, starts, read))
    assert sorted(asked) == sorted(values) and list(told) == starts
    for start, stats in told.items():
        mine = [values[f"S{n}"] for n, day in enumerate(days) if start <= day < start + timedelta(days=7) and n != 5]
        if mine:
            assert stats["middle"]["ndvi"] == pytest.approx(float(np.median(np.concatenate(mine))), abs=1e-4)
        assert stats["interval_count"] == len(mine) and stats["scenes_lost"] == int(start <= days[5] < start + timedelta(days=7))


def _rows(cur, table, order="week_start"):
    name = "district" if table == "ndvi_field_cache" else "admin_name"
    cur.execute(f"SELECT week_start, {'mean_ndvi' if name == 'district' else 'ndvi_mean'}, computed_at FROM {table} WHERE {name} = %s ORDER BY {order}", (NAME,))
    return cur.fetchall()


def test_the_new_weeks_stand_in_the_place_of_the_old_ones_and_the_old_ones_come_back(tmp_path, monkeypatch, capsys):
    starts, made = [date(2026, 8, 1), date(2026, 8, 2)], [datetime(2026, 8, 8, 2), datetime(2026, 8, 9, 2)]
    database = PostgresResource.from_env()
    monkeypatch.setattr(redo, "KEPT", "_redo_test")
    with database.get_sync_connection() as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM agri_indices_cache; DELETE FROM ndvi_field_cache")
        for start, day in zip(starts, made):
            cur.execute("INSERT INTO ndvi_field_cache (district, week_start, mean_ndvi, computed_at) VALUES (%s, %s, 0.4, %s)", (NAME, start, day))
            cur.execute("INSERT INTO agri_indices_cache (admin_level, admin_name, week_start, ndvi_mean, computed_at) VALUES ('district', %s, %s, 0.4, %s)", (NAME, start, day))
        cur.execute("INSERT INTO agri_indices_cache (admin_level, admin_name, week_start, ndvi_mean) VALUES ('sector', 'Somewhere', '2026-08-20', 0.4)")
        conn.commit()
        whole = {**dea.together([_reading([0.1, 0.6, 0.7], "2026-08-02T08:00:00Z")]), "scenes_lost": 0}
        cloudy = {**dea.together([_reading([0.1, 0.6, 0.7], "2026-08-03T08:00:00Z", seen=0.1)]), "scenes_lost": 0}
        place = tmp_path / f"{NAME}.jsonl"
        try:
            place.write_text(json.dumps({"week_start": "2026-08-01", "stats": whole}) + "\n")
            with pytest.raises(SystemExit, match="1 stored weeks were not read again"):
                place.write_text(json.dumps({"week_start": "2026-08-02", "stats": whole}) + "\n")
                redo.store(tmp_path)
            write = lambda *all_stats: place.write_text("".join(  # noqa: E731
                json.dumps({"week_start": start.isoformat(), "stats": stats}) + "\n" for start, stats in zip(starts, all_stats)))
            write(whole, {**dea.together([]), "scenes_lost": 0})
            with pytest.raises(SystemExit, match="1 weeks had a figure and have no picture now"):
                redo.store(tmp_path)
            write(whole, cloudy)
            cur.execute("DELETE FROM ndvi_field_cache WHERE week_start = %s", (starts[0],))  # the old rule saw too little of it
            conn.commit()
            redo.store(tmp_path)
            assert "1 of them had a figure and are unknown now" in capsys.readouterr().out
            assert _rows(cur, "ndvi_field_cache") == [(starts[0], 0.6, made[0])]  # the second week was seen too little
            assert _rows(cur, "agri_indices_cache") == [(starts[0], 0.6, made[0]), (starts[1], None, made[1])]
            cur.execute("SELECT count(*) FROM agri_indices_cache WHERE admin_level = 'sector'")
            assert cur.fetchone() == (0,)
            conn.commit()
            with pytest.raises(Exception, match="already exists"):  # a second time would put the new ones aside as the old
                redo.store(tmp_path)
            # a night after it, and a sector somebody asked about: neither is in the tables that were kept
            cur.execute("INSERT INTO ndvi_field_cache (district, week_start, mean_ndvi) VALUES (%s, '2026-08-03', 0.9)", (NAME,))
            cur.execute("INSERT INTO agri_indices_cache (admin_level, admin_name, week_start, ndvi_mean) VALUES ('district', %s, '2026-08-03', 0.9)", (NAME,))
            conn.commit()
            redo.back()
            cur.execute("DELETE FROM ndvi_field_cache WHERE mean_ndvi = 0.9")
            assert cur.rowcount == 1
            cur.execute("DELETE FROM agri_indices_cache WHERE ndvi_mean = 0.9")
            assert cur.rowcount == 1
            assert [row[1] for row in _rows(cur, "ndvi_field_cache")] == [0.4]
            assert [row[1] for row in _rows(cur, "agri_indices_cache")] == [0.4, 0.4]
        finally:
            conn.rollback()
            cur.execute("DROP TABLE IF EXISTS ndvi_field_cache_redo_test, agri_indices_cache_redo_test; DELETE FROM agri_indices_cache; DELETE FROM ndvi_field_cache")
            conn.commit()


def test_half_a_line_of_a_run_that_was_stopped_is_read_again(tmp_path):
    place = tmp_path / "x.jsonl"
    whole = json.dumps({"week_start": "2026-08-01", "stats": {"scenes_lost": 0}}) + "\n"
    place.write_text(whole + '{"week_start": "2026-08-02", "sta')
    assert [week["week_start"] for week in redo._weeks_read(place)] == ["2026-08-01"]
    with place.open("a") as out:  # the next run goes on behind it
        out.write(whole.replace("-01", "-02"))
    assert [week["week_start"] for week in redo._weeks_read(place)] == ["2026-08-01", "2026-08-02"] and redo._weeks_read(tmp_path / "none") == []


def test_a_week_of_which_a_picture_was_lost_is_a_failed_one():
    answer = {"scenes_found": 3, "scenes_lost": 1, "intervals": [1, 2]}
    reader = redo._Whole(SimpleNamespace(get_agri_stats=lambda **asked: answer))
    assert "1 of 3" in reader.get_agri_stats(geometry={})["error"]
    answer = {"scenes_found": 3, "scenes_lost": 0, "intervals": [1, 2, 3]}
    assert reader.get_agri_stats(geometry={}) is answer


@pytest.mark.parametrize("seen, replaced", [(8, True), (7, False), (0, False)])
def test_cells_stay_as_they_were_when_far_fewer_were_seen(monkeypatch, seen, replaced):
    """Pictures that could not be read gave no rows and no error, and the whole week's figures were deleted."""
    start, asked = date(2026, 12, 20), []

    def read_cells(reader, outlines, first, last, log):
        asked.append((first, last))
        return [(n, f"cell {n}", "a district", first, 0.6, 0.0, 0.6, 0.6, 100) for n in range(seen)], 9 - seen, [{"cell_id": 9, "error": "away"}]

    monkeypatch.setattr(redo, "KEPT", "_redo_test")
    monkeypatch.setattr(redo, "read_cells", read_cells)
    with PostgresResource.from_env().get_sync_connection() as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM ndvi_cell_cache")
        for n in range(10):
            cur.execute("INSERT INTO ndvi_cell_cache (cell_id, cell_name, district_name, week_start, mean_ndvi, computed_at) VALUES "
                        "(%s, %s, 'a district', %s, 0.4, now() - interval '3 days')", (n, f"cell {n}", start))
        conn.commit()
        try:
            if replaced:
                redo.cells()
            else:
                with pytest.raises(SystemExit, match=f"only {seen} cells were seen, and 10 stand"):
                    redo.cells()
            cur.execute("SELECT count(*), max(mean_ndvi), max(computed_at) < now() - interval '2 days' FROM ndvi_cell_cache")
            assert cur.fetchone() == ((seen + 1, 0.6, True) if replaced else (10, 0.4, True))
            cur.execute("SELECT mean_ndvi FROM ndvi_cell_cache WHERE cell_id = 9")
            assert cur.fetchone() == (0.4,)  # it could not be read, and keeps what it had
            assert asked == [("2026-12-20", "2026-12-26")]  # seven days, and the picture of the eighth is the next week's
        finally:
            conn.rollback()
            cur.execute("DROP TABLE IF EXISTS ndvi_cell_cache_redo_test; DELETE FROM ndvi_cell_cache")
            conn.commit()

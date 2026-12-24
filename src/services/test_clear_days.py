"""What each satellite pass saw sharply, kept on our own disk: the same squares as the files give, and kept up night after night."""

from __future__ import annotations

import dataclasses
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.enums import Resampling

from src.services import clear_days as cd, kept_files, raster_process, satellite_view as sv, sentinel_passes as sp

ZONE, WEST, NORTH = "EPSG:32735", 780_000.0, 9_775_400.0
TODAY, FIRST = date(2026, 12, 24), date(2026, 11, 1)
BOX = (29.52, -2.05, 29.53, -2.04)
PLACE = (ZONE, (20.0, 0.0, WEST + 1000, 0.0, -20.0, NORTH - 1000), (200, 200))


@pytest.fixture
def archives(tmp_path, monkeypatch):
    """Passes on this disk in place of both archives; `down`: from which day on only one of them answers."""
    monkeypatch.setattr(kept_files, "ROOT", tmp_path / "kept")
    monkeypatch.setattr(raster_process, "run", lambda work, *args: work(*args))
    monkeypatch.setattr(cd, "_held", None)
    monkeypatch.setattr(cd, "_boxes", {})
    state = {"passes": [], "asked": [], "down": None}

    def flown(day: str, clouds: slice = slice(0, 0), haze: slice = slice(0, 0)) -> sp.Pass:
        folder = tmp_path / day
        folder.mkdir()
        classes, blue = np.full((400, 400), 4, dtype=np.uint8), np.full((800, 800), 500, dtype=np.uint16)
        classes[clouds], blue[haze] = 9, 2000
        for name, data, step in (("scl", classes, 20), ("blue", blue, 10)):
            with rasterio.open(folder / f"{name}.tif", "w", driver="GTiff", width=data.shape[1], height=data.shape[0], count=1, dtype=data.dtype,
                               crs=ZONE, transform=rasterio.Affine(step, 0, WEST, 0, -step, NORTH), tiled=True) as out:
                out.write(data, 1)
                if name == "blue":
                    out.build_overviews([2, 4], Resampling.average)
        one = sp.Pass(date.fromisoformat(day), "35MQT", f"S2A_35MQT_{day}", {name: str(folder / f"{name}.tif") for name in ("scl", "blue")}, {})
        state["passes"].append(one)
        return one

    def search(bbox, since, until):
        state["asked"].append((since, until))
        found = sorted((one for one in state["passes"] if since <= one.day <= until), key=lambda one: one.day, reverse=True)
        return found, state["down"] is None or until < state["down"]

    monkeypatch.setattr(sp, "search", search)
    state["flown"] = flown
    return state


def test_what_is_kept_is_what_the_files_say(archives):
    one = archives["flown"]("2026-12-20", clouds=slice(0, 120), haze=slice(500, 600))
    night = cd.add(FIRST, TODAY, 60)
    assert (night["passes"], night["made"], night["failed"], night["left"]) == (1, 1, [], 0)
    squares, crs, transform = sp.seen(one, PLACE, lambda *_: True)
    read = sp.sharp_on(squares, crs, transform, PLACE)
    path = cd.kept(one)
    assert path is not None and np.array_equal(cd.squares(path, PLACE), read) and 0.3 < read.mean() < 0.95
    wide = (ZONE, (40.0, 0.0, WEST + 1000, 0.0, -40.0, NORTH - 1000), (100, 100))
    assert np.array_equal(cd.squares(path, wide), sp.sharp_on(squares, crs, transform, wide))


def test_a_question_asks_the_archives_only_for_the_last_days_and_for_what_lies_before(archives):
    archives["flown"]("2026-11-20")
    archives["flown"]("2026-12-23")
    assert cd.over(BOX, FIRST, TODAY) == ([], [(FIRST, TODAY)])  # before the first night
    cd.add(FIRST, TODAY, 60)
    known, rest = cd.over(BOX, FIRST, TODAY)
    assert [one.day for one in known] == [date(2026, 11, 20)] and rest == [(TODAY - timedelta(days=cd.SETTLED_DAYS - 1), TODAY)]
    assert cd.over(BOX, date(2026, 10, 1), date(2026, 10, 9)) == ([], [(date(2026, 10, 1), date(2026, 10, 9))])
    assert cd.over((30.5, -1.5, 30.6, -1.4), FIRST, date(2026, 12, 1))[0] == []  # the pass did not see that place


def test_the_next_night_looks_at_the_last_days_only_and_finds_a_pass_that_came_late(archives):
    archives["flown"]("2026-12-01")
    cd.add(FIRST, TODAY, 60)
    archives["asked"].clear()
    archives["flown"]("2026-12-21")  # reached the archive after the first night
    archives["flown"]("2026-12-25")
    night = cd.add(FIRST, TODAY + timedelta(days=1), 60)
    assert (night["passes"], night["made"]) == (3, 2) and min(archives["asked"])[0] == TODAY - timedelta(days=cd.SETTLED_DAYS)


def test_when_the_time_is_up_the_newest_are_there_and_the_rest_is_made_the_next_night(archives):
    for day in ("2026-12-01", "2026-12-11", "2026-12-21"):
        archives["flown"](day)
    ticks = iter([0, 0, 1, 99, 99, 99, 99])
    night = cd.add(FIRST, TODAY, 60, clock=lambda: next(ticks))
    newest, _, oldest = cd.known().passes
    assert night["left"] == 1 and night["made"] == 2 and cd.kept(newest) and not cd.kept(oldest)
    assert cd.add(FIRST, TODAY, 60)["made"] == 1


def test_what_nobody_can_ask_for_any_more_is_let_go(archives):
    old, new = archives["flown"]("2026-11-05"), archives["flown"]("2026-12-20")
    cd.add(FIRST, TODAY, 60)
    cd.add(date(2026, 12, 1), TODAY, 60)
    assert cd.kept(old) is None and cd.kept(new) and [one.day for one in cd.known().passes] == [new.day]


def test_a_pass_that_cannot_be_read_is_said_and_tried_again(archives, tmp_path):
    archives["flown"]("2026-12-10")
    broken = archives["flown"]("2026-12-20")
    (tmp_path / "2026-12-20" / "blue.tif").rename(tmp_path / "blue.tif")
    night = cd.add(FIRST, TODAY, 60)
    assert night["failed"] == [broken.name] and night["made"] == 1 and cd.behind(night, TODAY) is None
    (tmp_path / "blue.tif").rename(tmp_path / "2026-12-20" / "blue.tif")
    assert cd.add(FIRST, TODAY, 60)["made"] == 1


def test_a_pass_that_hangs_or_kills_its_worker_does_not_stop_the_night(archives, monkeypatch):
    archives["flown"]("2026-12-10")
    newest = archives["flown"]("2026-12-20")

    def run(work, *args):
        if args[0].name == newest.name:
            raise TimeoutError()
        return work(*args)

    monkeypatch.setattr(raster_process, "run", run)
    night = cd.add(FIRST, TODAY, 60)
    assert night["failed"] == [newest.name] and night["made"] == 1


def test_a_file_a_full_disk_cut_off_is_not_kept(archives, monkeypatch):
    """It opens well and reads 0 everywhere: the pass would have seen nothing, for 13 months."""
    one = archives["flown"]("2026-12-20")
    real = rasterio.open

    def cut_off(path, *args, **more):
        if str(path).endswith(".part") and not args:
            with real(path, "r+") as out:
                out.write(np.zeros(out.shape, dtype=np.uint8), 1)
        return real(path, *args, **more)

    monkeypatch.setattr(cd.rasterio, "open", cut_off)
    assert cd.add(FIRST, TODAY, 60)["failed"] == [one.name] and cd.kept(one) is None
    assert not list((kept_files.ROOT / "clear-days").rglob("*.part"))


def test_one_silent_archive_costs_a_night_nothing_and_days_of_it_raise_the_alarm(archives):
    archives["flown"]("2026-12-01")
    archives["flown"]("2026-12-22")
    cd.add(FIRST, TODAY, 60)
    archives["down"] = date(2026, 1, 1)
    archives["passes"] = [one for one in archives["passes"] if one.day.day != 22]  # the archive that answers does not have it
    archives["flown"]("2026-12-25")
    night = cd.add(FIRST, TODAY + timedelta(days=1), 60)
    assert (night["passes"], night["made"], night["until"]) == (3, 1, TODAY.isoformat())
    assert cd.behind(night, TODAY + timedelta(days=1)) is None and cd.behind(night, TODAY + timedelta(days=5)) is not None


def test_a_night_with_the_near_archive_alone_leaves_what_was_known_as_it_was(archives, monkeypatch):
    """The same pass came back under its other name: its good file was deleted and made again, and a second half was lost."""
    first = archives["flown"]("2026-12-20")
    second = dataclasses.replace(first, name=f"{first.name}_1")
    archives["passes"].append(second)
    cd.add(FIRST, TODAY, 60)
    made = {one.name: Path(cd.kept(one)).stat().st_mtime_ns for one in (first, second)}
    other = dataclasses.replace(first, name="S2A_35MQT_20261220_near", far={}, near=first.far)
    monkeypatch.setattr(sp, "search", lambda *_: ([other], False))
    night = cd.add(FIRST, TODAY, 60)
    assert {one.name for one in cd.known().passes} == set(made) and night["made"] == 0
    assert {one.name: Path(cd.kept(one)).stat().st_mtime_ns for one in (first, second)} == made


def test_neither_archive_answering_stops_only_a_first_night(archives, monkeypatch):
    def down(*_):
        raise sv.NoPicture("not now")

    archives["flown"]("2026-12-20")
    search = sp.search
    monkeypatch.setattr(sp, "search", down)
    with pytest.raises(sv.NoPicture):
        cd.add(FIRST, TODAY, 60)
    monkeypatch.setattr(sp, "search", search)
    cd.add(FIRST, TODAY, 60)
    monkeypatch.setattr(sp, "search", down)
    assert cd.add(FIRST, TODAY, 60)["passes"] == 1


def test_what_another_rule_made_is_not_read_and_goes(archives):
    one = archives["flown"]("2026-12-20")
    old = kept_files.ROOT / "clear-days" / "35MQT" / f"{one.name}.tif"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"of an earlier rule")
    assert cd.kept(one) is None
    cd.add(FIRST, TODAY, 60)
    assert cd.kept(one) and not old.exists()


def test_days_only_one_archive_answered_for_are_not_taken_as_known(archives):
    archives["flown"]("2026-12-20")
    archives["down"] = date(2026, 12, 10)
    night = cd.add(FIRST, TODAY, 60)
    assert date.fromisoformat(night["until"]) < date(2026, 12, 11)
    assert "has not answered for the days since" in cd.behind(night, TODAY)
    assert cd.over(BOX, date(2026, 12, 15), TODAY) == ([], [(date(2026, 12, 15), TODAY)])


def test_the_alarm_is_for_a_night_that_read_next_to_nothing():
    night = {"until": TODAY.isoformat(), "made": 5, "failed": ["a", "b"], "left": 0}
    assert cd.behind(night, TODAY) is None
    assert "6 passes could not be read" in cd.behind({**night, "failed": list("abcdef")}, TODAY)

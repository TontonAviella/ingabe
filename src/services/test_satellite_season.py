"""The land through the year: only new passes are read again, growth compares two whole looks, and a field's line follows the
rules of its own figure."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest

from src.services import kept_files, satellite_season as ss, satellite_view as sv

BOX = (29.52, -2.03, 29.524, -2.026)
GRID = sv.Grid("EPSG:32735", (10.0, 0.0, 780000.0, 0.0, -10.0, 9775400.0), (6, 6))
TODAY = date(2026, 12, 23)


def _flat(value: float) -> np.ndarray:
    return np.full(GRID.shape, value, dtype=np.float32)


def _season(*looks: tuple[date, np.ndarray]) -> ss.Season:
    return ss.Season(GRID, tuple(day for day, _ in looks), np.stack([ndvi for _, ndvi in looks]), looks[-1][0], None)


@pytest.fixture(autouse=True)
def own_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(kept_files, "ROOT", tmp_path)
    ss._held.clear()


@pytest.fixture
def sky(monkeypatch):
    """The passes of a made-up satellite: day -> (NDVI everywhere, share of the photo it saw)."""
    state = {"passes": {}, "searched": [], "read": [], "unreadable": set(), "tile": "35MQT"}

    class Search:
        def __init__(self, *_, **__):
            pass

        def search_imagery(self, bbox, datetime_range, **_):
            state["searched"].append(datetime_range)
            since, until = (date.fromisoformat(day) for day in datetime_range.split("/"))
            return {"items": [day for day in state["passes"] if since <= day <= until]}

    def clear(passes, bbox):
        seen = []
        for day, _, _ in passes:
            usable = np.zeros(GRID.shape, bool)
            usable[: round(GRID.shape[0] * state["passes"][day][1])] = True
            seen.append((day, {"red": f"{day}", "nir": "", "blue": "", "nir08": f"{day}", "swir16": ""}, GRID, usable))
        return None, seen, []

    def read_all(jobs):
        out = []
        for hrefs, _ in jobs:
            day = date.fromisoformat(hrefs[0])
            state["read"].append((day, len(hrefs)))
            if day in state["unreadable"]:
                out.append(("error", "the download broke off"))
                continue
            out.append(("bands", (_flat(100), _flat(100 * state["passes"][day][0]), _flat(0)) if len(hrefs) == 3 else (_flat(300), _flat(200))))
        return out

    monkeypatch.setattr(ss, "STACService", Search)
    monkeypatch.setattr(sv, "passes_of", lambda items, skip, keep, zone=None: [(day, state["tile"], {}) for day in sorted(items, reverse=True)])
    monkeypatch.setattr(sv, "clear_passes", clear)
    monkeypatch.setattr(sv, "newest_day", lambda items, tile: max(items, default=None) if tile in (None, state["tile"]) else None)
    monkeypatch.setattr(sv, "look_from_bands", lambda day, red, nir, blue, usable: type("Look", (), {"sharp": usable, "ndvi": nir / red}))
    monkeypatch.setattr(ss, "_read_all", read_all)
    return state


def test_a_day_that_could_not_be_downloaded_is_tried_again_the_next_night(sky):
    """The newest picture failed to download in a trial on 2026-12-23: the farm would have kept an older day until the next pass."""
    sky["passes"] = {date(2026, 3, 1): (0.6, 1.0), date(2026, 11, 29): (0.3, 1.0), date(2026, 12, 22): (0.5, 1.0)}
    sky["unreadable"] = {date(2026, 3, 1), date(2026, 12, 22)}
    assert ss.refresh(BOX, TODAY).days == (date(2026, 11, 29),)
    sky["unreadable"] = set()
    assert ss.refresh(BOX, TODAY).days == (date(2026, 11, 29), date(2026, 12, 22))
    # one missed long ago is let go: each night would read every pass since
    assert (sky["searched"][0][:10], sky["searched"][-2][-10:], sky["searched"][-1]) == ("2025-11-18", "2026-12-23", "2026-12-22/2026-12-23")


def test_the_first_year_is_searched_in_parts_that_leave_no_day_out(sky):
    """A search gives one page of 250; a photo two tiles cover has more passes than that in 13 months."""
    sky["passes"] = {date(2025, 12, 1): (0.4, 1.0), date(2026, 12, 22): (0.5, 1.0)}
    assert ss.refresh(BOX, TODAY).days == (date(2025, 12, 1), date(2026, 12, 22))
    parts = [tuple(date.fromisoformat(day) for day in one.split("/")) for one in sky["searched"]]
    assert len(parts) >= 5 and all((until - since).days < ss.SEARCH_DAYS for since, until in parts)
    assert all(after[0] - before[1] == timedelta(days=1) for before, after in zip(parts, parts[1:]))
    assert (parts[0][0], parts[-1][1]) == (TODAY - timedelta(days=ss.YEAR_DAYS), TODAY)


def test_a_photo_two_tiles_cover_keeps_its_own_and_the_others_pass_is_neither_added_nor_taken_as_seen(sky):
    sky["passes"] = {date(2026, 11, 29): (0.3, 1.0)}
    first = ss.refresh(BOX, TODAY)
    assert first.tile == "35MQT"
    sky["passes"], sky["tile"] = {date(2026, 12, 22): (0.9, 1.0)}, "35MRT"  # that night the search holds the other tile's only
    night = ss.refresh(BOX, TODAY)
    assert (night.days, night.newest_pass, night.tile) == (first.days, first.newest_pass, "35MQT")
    sky["tile"] = "35MQT"  # and the next one its own
    assert ss.refresh(BOX, TODAY).days == (date(2026, 11, 29), date(2026, 12, 22))


def test_pictures_that_could_not_be_downloaded_are_not_called_ground_no_satellite_saw(sky):
    sky["passes"] = {date(2026, 12, 22): (0.5, 1.0)}
    sky["unreadable"] = set(sky["passes"])
    with pytest.raises(sv.NoPicture, match="could not be read just now"):
        ss.refresh(BOX, TODAY)
    sky["passes"] = {}
    with pytest.raises(sv.NoPicture, match=ss.NOT_SEEN):
        ss.refresh(BOX, TODAY)


def test_what_is_kept_is_fine_enough_that_a_figure_is_not_rounded_twice(sky):
    sky["passes"] = {date(2026, 11, 29): (0.2, 1.0), date(2026, 12, 22): (0.62496, 1.0)}
    made = ss.refresh(BOX, TODAY)
    ss._held.clear()
    kept = ss.ready(BOX)
    assert kept is not None and np.abs(kept.ndvi - made.ndvi).max() < 2e-5 and f"{kept.ndvi[-1, 0, 0]:.2f}" == "0.62"


@pytest.mark.parametrize("unread, until", [([], 22), ([date(2026, 12, 22)], 21), ([date(2026, 12, 22), date(2026, 12, 17)], 16),
                                           ([date(2026, 11, 1)], 22)])
def test_a_picture_is_looked_at_until_the_day_before_one_that_could_not_be_read(unread, until):
    assert sv.looked_until(date(2026, 12, 22), unread, date(2026, 11, 29)) == date(2026, 12, until)


def test_the_first_reading_is_of_the_whole_year_and_the_next_one_only_of_the_passes_since(sky):
    sky["passes"] = {date(2026, 11, 29): (0.3, 1.0), date(2026, 12, 7): (0.5, 0.2), date(2026, 12, 14): (0.4, 0.5)}
    first = ss.refresh(BOX, TODAY)
    assert (sky["searched"][0][:10], sky["searched"][-1][-10:]) == ("2025-11-18", "2026-12-23")
    assert first.days == (date(2026, 11, 29), date(2026, 12, 14))  # a day that saw a fifth of the photo is not read
    assert np.isnan(first.ndvi[1][3:]).all() and first.ndvi[1][0, 0] == pytest.approx(0.4)
    assert first.water is not None and first.water.day == date(2026, 11, 29)  # the newest day that saw all of it
    assert first.water.ndmi[0, 0] == pytest.approx(0.2)

    sky["passes"][date(2026, 12, 22)] = (0.6, 1.0)
    sky["read"].clear()
    again = ss.refresh(BOX, date(2026, 12, 24))
    assert sky["searched"][-1] == "2026-12-15/2026-12-24" and {day for day, _ in sky["read"]} == {date(2026, 12, 22)}
    assert again.days == (date(2026, 11, 29), date(2026, 12, 14), date(2026, 12, 22)) and again.water.day == date(2026, 12, 22)


def test_what_is_kept_reads_back_the_same_and_no_season_is_none(sky):
    assert ss.ready(BOX) is None
    sky["passes"] = {date(2026, 11, 29): (0.1234, 1.0), date(2026, 12, 14): (0.4, 0.5)}
    made = ss.refresh(BOX, TODAY)
    ss._held.clear()  # another process reads the file
    back = ss.ready(BOX)
    assert back.days == made.days and back.newest_pass == made.newest_pass and back.grid == made.grid
    assert np.allclose(back.ndvi, made.ndvi, atol=0.0006, equal_nan=True) and np.allclose(back.water.ndmi, made.water.ndmi)


def test_a_night_with_nothing_new_keeps_the_year_and_a_year_with_no_clear_day_says_so(sky):
    sky["passes"] = {date(2026, 11, 29): (0.3, 1.0)}
    ss.refresh(BOX, TODAY)
    sky["read"].clear()
    assert ss.refresh(BOX, TODAY).days == (date(2026, 11, 29),) and sky["read"] == []
    sky["passes"] = {}
    with pytest.raises(sv.NoPicture, match="saw this ground clearly"):
        ss.refresh((30.0, -2.0, 30.004, -1.996), TODAY)


def test_growth_is_from_the_newest_whole_look_back_to_the_nearest_one_two_weeks_to_two_months_before():
    part = _flat(0.9)
    part[3:] = np.nan  # a day half under cloud is no picture of the farm
    season = _season((date(2026, 9, 1), _flat(0.1)), (date(2026, 11, 20), _flat(0.3)), (date(2026, 11, 29), _flat(0.36)),
                     (date(2026, 12, 14), _flat(0.6)), (date(2026, 12, 22), _flat(0.73)), (date(2026, 12, 23), part))
    grown = ss.growth(season)
    assert (grown.before, grown.now) == (date(2026, 11, 29), date(2026, 12, 22))  # 14 December is too near
    assert np.allclose(grown.change, 0.37)
    assert ss.growth(_season((date(2026, 9, 1), _flat(0.1)), (date(2026, 12, 22), _flat(0.7)))) is None  # nothing near enough
    assert ss.growth(_season((date(2026, 12, 22), part))) is None


def _outline(west: float, north: float, wide: float, high: float) -> dict:
    """A field in metres on the grid, as longitude and latitude."""
    from pyproj import Transformer
    from shapely.geometry import box, mapping
    from shapely.ops import transform

    back = Transformer.from_crs(GRID.crs, "EPSG:4326", always_xy=True).transform
    x, y = GRID.transform[2] + west, GRID.transform[5] - north
    return mapping(transform(back, box(x, y - high, x + wide, y)))


def test_a_fields_line_is_its_own_figure_on_every_day_and_ends_on_the_one_its_card_says(monkeypatch):
    rows = np.random.default_rng(3).uniform(0.1, 0.8, (3, *GRID.shape)).astype(np.float32)
    rows[1, 2:] = np.nan  # clouds over most of it on the second day
    days = (date(2026, 11, 29), date(2026, 12, 14), date(2026, 12, 22))
    monkeypatch.setattr(ss, "ready", lambda bbox: ss.Season(GRID, days, rows, days[-1], None))
    large, small = _outline(9.9, 9.9, 30.2, 30.2), _outline(12, 12, 24, 17)
    lines = ss.of_fields(BOX, {"large": large, "small": small, "tiny": _outline(12, 12, 6, 6)})
    assert [day for day, _ in lines["large"]] == ["2026-11-29", "2026-12-22"] == [day for day, _ in lines["small"]]
    assert lines["tiny"] == []  # under 100 square metres the satellite says nothing of it
    # the same day in the view gives the same figure: the card's number is the line's last point
    seen = np.full(GRID.shape, days[-1].toordinal(), dtype=np.int32)
    view = sv.View(bbox=BOX, today=TODAY, plants=sv.Plants(GRID, rows[2], seen, np.zeros(GRID.shape, bool), None, 1),
                   plants_missing=None, soil=None, soil_missing=None)
    for name, outline in (("large", large), ("small", small)):
        assert lines[name][-1][1] == pytest.approx(sv.field_seen(view, outline).ndvi, abs=0.0051)


def test_a_day_that_saw_only_a_corner_of_a_field_gives_it_no_figure_in_its_year(monkeypatch):
    """A field of 120 squares had 0.53 on 22 December from its one clear corner, under a card that said 0.08."""
    corner, most = _flat(0.3), _flat(0.5)
    corner[:, 3:] = np.nan
    most[0, :] = np.nan  # its edge only
    days = (date(2026, 11, 29), date(2026, 12, 17), date(2026, 12, 22))
    monkeypatch.setattr(ss, "ready", lambda bbox: _season(*zip(days, (_flat(0.2), most, corner))))
    outline = _outline(0.1, 0.1, GRID.shape[1] * 10 - 0.2, GRID.shape[0] * 10 - 0.2)
    share = (GRID.shape[0] - 1) / GRID.shape[0]
    assert share >= sv.FIELD_MOST and 3 / GRID.shape[1] < sv.FIELD_MOST
    line = ss.of_fields(BOX, {"field": outline})["field"]
    assert line == [("2026-11-29", 0.2), ("2026-12-17", 0.5)]
    assert ss.growth_of(line, ss.Growth(days[0], days[1], most)) == 0.3
    assert ss.growth_of(line, ss.Growth(days[0], days[2], most)) is None and ss.growth_of(line, None) is None


def test_no_season_kept_gives_no_line_and_a_broken_outline_loses_only_its_own(monkeypatch):
    assert ss.of_fields(BOX, {"one": _outline(10, 10, 30, 30)}) == {}
    monkeypatch.setattr(ss, "ready", lambda bbox: _season((date(2026, 11, 29), _flat(0.3)), (date(2026, 12, 22), _flat(0.7))))
    lines = ss.of_fields(BOX, {"broken": {"type": "Polygon", "coordinates": []}, "one": _outline(10, 10, 30, 30)})
    assert lines["one"] == [("2026-11-29", 0.3), ("2026-12-22", 0.7)] and lines.get("broken", []) == []

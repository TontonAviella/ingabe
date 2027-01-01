"""A picture ESA took back is left out of every search, and what was made from it is made again."""

from datetime import date, timedelta

import httpx
import pytest

from src.services import clear_days, deafrica_stac, kept_files, satellite_season, satellite_view, sentinel_passes, withdrawn_pictures
from src.services.stac_service import STACService

CLIENT = httpx.Client
TODAY = date(2027, 1, 1)
GONE = ("S2B", "35MRT", "2026-10-20")
BOX = (28.8, -2.9, 30.9, -1.0)


def far(satellite="S2B", tile="35MRT", day="20261020"):
    return f"{satellite}_{tile}_{day}_0_L2A"


def esa(satellite="S2B", tile="35MRT", day="20261020"):
    return f"{satellite}_MSIL2A_{day}T081301_N0513_R078_T{tile}_{day}T114004"


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(kept_files, "ROOT", tmp_path)
    monkeypatch.setattr(withdrawn_pictures, "_held", None)


@pytest.fixture
def esa_lists(monkeypatch):
    """ESA's list in pages of twenty; an exception instead of names is what the net does."""
    def lists(names, asked=None):
        def answer(request):
            if isinstance(names, Exception):
                raise names
            if asked is not None:
                asked.append(str(request.url))
            at = int(request.url.params.get("skip", 0))
            page = {"value": [{"Name": name} for name in names[at:at + 20]]}
            return httpx.Response(200, json=page | ({"@odata.nextLink": f"https://esa.test/?skip={at + 20}"} if at + 20 < len(names) else {}))

        monkeypatch.setattr(withdrawn_pictures.httpx, "Client", lambda **_: CLIENT(transport=httpx.MockTransport(answer)))

    return lists


DAYS = [f"2026{month:02d}{day:02d}" for month in (10, 11) for day in range(5, 26)]  # 42 pictures of one tile


def test_what_esa_lacks_is_withdrawn_and_what_is_only_late_is_not(esa_lists):
    ours = [far(day=day) for day in DAYS] + [far(day="20261230"), far("S2A"), "LC09_L2SP_173061_20261020", far(day="20250101")]
    asked: list[str] = []
    esa_lists([esa(day=day) for day in DAYS if day != "20261020"] + [esa("S2A")], asked)
    assert withdrawn_pictures.look(BOX, ours, TODAY) == withdrawn_pictures.known() == withdrawn_pictures.Withdrawn(frozenset({GONE}), TODAY)
    assert len(asked) == 3 and "28.8+-2.9" in asked[0].replace("%20", "+")  # every page, and the country's box alone


def test_a_picture_that_comes_back_is_used_again_and_an_old_one_stays_out(esa_lists):
    ours = [far(day=day) for day in DAYS]
    esa_lists([esa(day=day) for day in DAYS if day != "20261020"])
    withdrawn_pictures.look(BOX, ours, TODAY)
    esa_lists([esa(day=day) for day in DAYS])
    assert withdrawn_pictures.look(BOX, ours, TODAY + timedelta(days=1)).pictures == frozenset()
    esa_lists([esa(day=day) for day in DAYS if day != "20261020"])
    withdrawn_pictures.look(BOX, ours, TODAY)
    assert withdrawn_pictures.look(BOX, [one for one in ours if one != far()], TODAY + timedelta(days=1)).pictures == {GONE}  # our searches leave it out now
    much_later = TODAY + timedelta(days=200)  # no longer among the days that are asked for
    esa_lists([])
    assert withdrawn_pictures.look(BOX, ours, much_later).pictures == {GONE}


@pytest.mark.parametrize("answer", [httpx.ConnectTimeout("silent"), [], [esa(day=day) for day in DAYS[:30]]])
def test_an_answer_that_cannot_be_right_changes_nothing(esa_lists, answer):
    ours = [far(day=day) for day in DAYS]
    esa_lists([esa(day=day) for day in DAYS if day != "20261020"])
    before = withdrawn_pictures.look(BOX, ours, TODAY)
    esa_lists(answer)
    with pytest.raises((httpx.HTTPError, ValueError)):
        withdrawn_pictures.look(BOX, ours, TODAY + timedelta(days=1))
    assert withdrawn_pictures.known() == before


@pytest.fixture
def one_gone(monkeypatch):
    monkeypatch.setattr(withdrawn_pictures, "known", lambda: withdrawn_pictures.Withdrawn(frozenset({GONE}), TODAY))


def test_no_search_gives_it(one_gone, monkeypatch):
    found = STACService("earth_search", use_pystac=False)._wrap_search_results(
        [{"id": far()}, {"id": far("S2A")}, {"id": far(tile="36MTB")}], ["sentinel-2-l2a"], list(BOX), "x", 20)
    assert [item["id"] for item in found["items"]] == [far("S2A"), far(tile="36MTB")] and found["matched"] == 2

    page = {"features": [{"properties": {"datetime": f"2026-10-20T08:{n}:00Z", "sentinel:product_id": esa(one)}} for n, one in ((10, "S2A"), (20, "S2B"))]}
    monkeypatch.setattr(deafrica_stac, "_stac_page", lambda url, params: page)
    left = deafrica_stac._search_s2_items(BOX, "2026-10-20", "2026-10-20")
    assert [item["properties"]["sentinel:product_id"] for item in left] == [esa("S2A")]

    monkeypatch.setattr(satellite_season, "search", lambda *_: [])
    near = [{"id": f"{one}_MSIL2A_20261020T081301_R078_T35MRT_20261020T114004",
             "properties": {"datetime": "2026-10-20T08:13:01Z", "s2:processing_baseline": "05.13"},
             "assets": {asset: {"href": "https://near.test/x"} for asset in sentinel_passes.NAMES.values()}} for one in ("S2A", "S2B")]
    monkeypatch.setattr(sentinel_passes, "_near_items", lambda *_: near)
    passes, _ = sentinel_passes.search(BOX, date(2026, 10, 20), date(2026, 10, 20))
    assert [one.name for one in passes] == ["S2A_35MRT_20261020_near"]

    there = tuple(sentinel_passes.Pass(date(2026, 10, 20), "35MRT", name, {}, {}) for name in (far(), far("S2A")))
    monkeypatch.setattr(clear_days, "known", lambda: clear_days.Known(date(2026, 1, 1), TODAY, there))
    kept, _ = clear_days.over(BOX, date(2026, 10, 1), date(2026, 10, 30))
    assert [one.name for one in kept] == [far("S2A")]


def test_what_was_made_from_it_is_made_again(one_gone, monkeypatch):
    asked = []
    monkeypatch.setattr(satellite_season, "read", lambda bbox, today, old: asked.append(old) or "season")
    monkeypatch.setattr(satellite_season, "_keep", lambda *_: True)
    box = (30.0, -2.0, 30.01, -1.99)
    for tile, day, again in (("35MRT", date(2026, 10, 20), True), ("36MTB", date(2026, 10, 20), False), ("35MRT", date(2026, 10, 25), False)):
        old = satellite_season.Season(None, (day,), None, TODAY, None, tile)
        monkeypatch.setattr(satellite_season, "ready", lambda _, old=old: old)
        satellite_season.refresh(box, TODAY)
        assert (asked[-1] is None) is again


def test_a_kept_view_knows_every_day_it_rests_on():
    import numpy as np

    seen = np.array([[date(2026, 10, 20).toordinal(), 0], [date(2026, 12, 1).toordinal()] * 2])
    change = satellite_view.Change(date(2026, 12, 1), date(2026, 11, 5), 0.1, 2)
    plants = satellite_view.Plants(None, None, seen, None, change, 3)
    assert plants.days == [date(2026, 10, 20), date(2026, 12, 1), date(2026, 11, 5)]

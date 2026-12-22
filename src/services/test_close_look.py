"""The close look (close_look) with the vision model replaced by canned answers: close-ups asked in the sent
picture's pixels and kept in the photo's own, checks matched to the suggestions they are about, what is flagged for a
person, squares spread over the valid part of an orthomosaic, and the day's spending cap."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image
from pyproj import Geod
from shapely.geometry import shape

from src._test_anthropic_api import BASE_URL, OPUS_5_6, AnthropicApi
from src.services import close_look
from src.services.test_farm_records import _FakeS3


class _Redis:
    def __init__(self, spent=0.0):
        self.values = {"spent": spent}

    async def get(self, key):
        return self.values["spent"]

    async def incrbyfloat(self, key, amount):
        self.values["spent"] += amount

    async def expire(self, key, seconds):
        return True


def test_close_ups_are_kept_in_the_photos_pixels_and_checks_match_their_suggestions(monkeypatch):
    asked = []

    async def ask(redis, name, prompt, pictures, schema):
        asked.append((name, len(pictures)))
        if name == "tower_whole":
            return {"worries": [{"id": "structure", "can_see": "partly", "answer": "steel in view", "confidence": "medium",
                                 "needs": "close-ups of the joints"}],
                    "regions": [{"name": "a joint", "box": [100, 100, 300, 200], "why": "bolts"},
                                {"name": "a sliver", "box": [5, 5, 6, 6], "why": "too small"}]}
        if name == "tower_region":
            return {"what_is_shown": "a joint", "findings": [{"kind": "loose cable", "where": "left", "can_see": "yes",
                                                              "confidence": "medium", "flag": True}], "cannot_judge": []}
        return {"items": [{"n": 1, "really": "panel antenna", "agrees": "yes", "damage": "none seen", "confidence": "high"},
                          {"n": 2, "really": "fibre splice closure", "agrees": "no", "damage": "none seen", "confidence": "medium"}]}

    monkeypatch.setattr(close_look, "_ask", ask)
    photo = Image.new("RGB", (3136, 2090))  # sent at 1568 px wide: every box doubles
    shown = [close_look.Shown(id="j-1", part="tower_antenna", box=(10, 10, 60, 90)),
             close_look.Shown(id="j-2", part="tower_radio_unit", box=(200, 200, 260, 260))]
    result = asyncio.run(close_look.look_at_photo(_Redis(), photo, "taken 08:16", shown, {}))
    assert [n for n, _ in asked] == ["tower_whole", "tower_region", "tower_check"]
    (region,) = result["regions"]  # the 1 px region is too small to look at
    assert region["box"] == [160, 160, 640, 440]  # [200, 200, 600, 400] in the photo's pixels, plus a tenth around
    assert [(c["suggestion_id"], c["agrees"]) for c in result["checks"]] == [("j-1", "yes"), ("j-2", "no")]
    assert close_look.flags(result) == ["loose cable", "#2: fibre splice closure"]


def test_squares_are_spread_over_the_valid_part_and_the_same_for_the_same_photo():
    valid = np.zeros((100, 100), bool)
    valid[:, :60] = True  # the right part of the photo is empty (no data)
    squares = close_look.squares_in(10_000, 10_000, 1_000, valid, seed="photo-a")
    assert 3 <= len(squares) <= close_look.SQUARES
    assert all(x + 1_000 <= 6_000 for x, _ in squares)
    assert all(abs(a[0] - b[0]) >= 1_500 or abs(a[1] - b[1]) >= 1_500 for i, a in enumerate(squares) for b in squares[i + 1:])
    assert squares == close_look.squares_in(10_000, 10_000, 1_000, valid, seed="photo-a")
    assert close_look.squares_in(500, 500, 1_000, valid, seed="photo-a") == []


def test_a_days_spending_stops_at_the_cap(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("CLOSE_LOOK_DAILY_USD", "1.5")

    async def answer(kind, key, compute):
        return await compute(), False

    monkeypatch.setattr(close_look.llm_cache, "answer", answer)
    monkeypatch.setattr(close_look, "_client", lambda: (SimpleNamespace(base_url="https://api.anthropic.com/v1/"), "m"))
    with pytest.raises(close_look.OverBudget, match=r"\$1\.50"):
        asyncio.run(close_look._ask(_Redis(spent=1.6), "tower_whole", "q", [b"x"], close_look.WHOLE_SCHEMA))
    monkeypatch.setenv("CLOSE_LOOK", "0")
    with pytest.raises(close_look.Unavailable):
        asyncio.run(close_look._ask(_Redis(), "tower_whole", "q", [b"x"], close_look.WHOLE_SCHEMA))


def _close_look_asks(monkeypatch, api, model):
    """Close look wired to `api`, with an empty store of kept answers; returns the store."""
    kept = {}

    async def load(kind, key):
        return kept.get(key)

    async def save(kind, key, value):
        kept[key] = value

    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setattr(close_look.llm_cache, "_load", load)
    monkeypatch.setattr(close_look.llm_cache, "_save", save)
    monkeypatch.setattr(close_look, "_client", lambda: (api.client(), model))
    return kept


def test_an_unfinished_answer_counts_toward_the_days_money_but_is_never_used_or_kept(monkeypatch):
    api = AnthropicApi('{"worries": [], "regions": []}', "length")  # Opus 5.6: it never fitted the schema
    kept, redis = _close_look_asks(monkeypatch, api, OPUS_5_6), _Redis()

    def ask():
        return asyncio.run(close_look._ask(redis, "tower_whole", "q", [photo], close_look.WHOLE_SCHEMA))

    photo = close_look.jpeg(Image.new("RGB", (8, 8)))
    with pytest.raises(close_look.llm_cache.Unfinished):
        ask()
    assert kept == {} and len(api.sent) == 2  # asked once more, and no more than that
    assert redis.values["spent"] == pytest.approx(2 * 0.006)  # each time 1,000 tokens in at $4 a million, 100 out at $20
    api.finish_reason = "stop"
    assert ask() == ask() == {"worries": [], "regions": []}
    assert len(api.sent) == 3 and len(kept) == 1


def test_a_look_goes_on_when_an_unfinished_answer_is_whole_the_second_time(monkeypatch):
    class FirstTimeUnfinished(AnthropicApi):
        def _answer(self, request):
            self.finish_reason = "stop" if self.sent else "length"
            return super()._answer(request)

    api = FirstTimeUnfinished('{"worries": [], "regions": []}')
    kept = _close_look_asks(monkeypatch, api, OPUS_5_6)
    look = asyncio.run(close_look.look_at_photo(_Redis(), Image.new("RGB", (64, 64)), "taken 08:16", [], {}))
    assert look["worries"] == [] and len(api.sent) == 2 and len(kept) == 1


def test_a_model_whose_cost_nobody_can_tell_is_not_asked(monkeypatch):
    api = AnthropicApi("{}")
    _close_look_asks(monkeypatch, api, "claude-opus-9")
    monkeypatch.setenv("OPENAI_BASE_URL", BASE_URL)
    assert close_look.enabled()
    monkeypatch.setenv("CLOSE_LOOK_MODEL", "claude-opus-9")
    assert not close_look.enabled()
    with pytest.raises(close_look.Unavailable):
        asyncio.run(close_look._ask(_Redis(), "tower_whole", "q", [b"x"], close_look.WHOLE_SCHEMA))
    assert api.sent == []


def test_a_setting_left_empty_means_the_default(monkeypatch):
    # docker-compose.yml passes a setting nobody filled in as "".
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    for name in ("CLOSE_LOOK", "CLOSE_LOOK_MODEL", "CLOSE_LOOK_DAILY_USD"):
        monkeypatch.setenv(name, "")
    assert close_look.enabled() and close_look.daily_usd() == close_look.DAILY_USD
    assert close_look._client()[1] == close_look.MODEL


@pytest.mark.parametrize("name, value", [
    ("CLOSE_LOOK", "0"), ("CLOSE_LOOK", "False"), ("CLOSE_LOOK_DAILY_USD", "0"),
    ("CLOSE_LOOK_DAILY_USD", "2,50"),  # no number: read as $5 before, twice what was meant
])
def test_a_setting_that_says_no_or_cannot_be_read_switches_close_looks_off(monkeypatch, name, value):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    assert close_look.enabled()
    monkeypatch.setenv(name, value)
    assert not close_look.enabled()


def test_a_photos_facts_in_words():
    photo = SimpleNamespace(taken_at="2020-10-06T08:16:38", gimbal_yaw=-2.6, gimbal_pitch=-29.8, relative_altitude_m=64.2)
    assert close_look.facts_of(photo, lambda yaw: "north") == (
        "taken 2020-10-06 08:16 local time, camera heading 357° (north), tilted 30° down, 64 m above take-off")
    none = SimpleNamespace(taken_at=None, gimbal_yaw=None, gimbal_pitch=None, relative_altitude_m=None)
    assert close_look.facts_of(none, str) == "no camera facts recorded"


def test_counted_parts_are_outlined_when_the_outline_fits_and_left_to_check_otherwise(monkeypatch):
    # One model box [900, 100, 1010, 215] cut out with a margin: the crop starts at (859, 59) and is pasted unscaled at
    # (10, 50) of the sheet, so a point (x, y) on the sheet is (x + 849, y + 9) in the photo.
    async def ask(redis, name, prompt, pictures, schema):
        assert name == "tower_count"
        return {"parts": [
            {"closeup": 1, "type": "panel_antenna", "point": [81, 141], "confidence": "high"},
            {"closeup": 1, "type": "panel_antenna", "point": [86, 143], "confidence": "medium"},  # the same antenna
            {"closeup": 1, "type": "radio_unit", "point": [131, 141], "confidence": "high"},
            {"closeup": 1, "type": "microwave_dish", "point": [151, 191], "confidence": "low"},
            {"closeup": 1, "type": "panel_antenna", "point": [400, 400], "confidence": "high"},  # outside the close-up
            {"closeup": 2, "type": "panel_antenna", "point": [81, 141], "confidence": "high"},  # no such close-up
        ]}

    def rect(x0, y0, x1, y1):
        return SimpleNamespace(polygons=[[[x0, y0], [x1, y0], [x1, y1], [x0, y1]]], box=(x0, y0, x1, y1))

    def trace(rgb, x, y):
        if x < 950:
            return rect(915, 105, 945, 210)  # long and narrow: an antenna
        if x < 990:
            return rect(960, 105, 1000, 210)  # long side / short side 2.6: too long for a radio unit
        return None

    monkeypatch.setattr(close_look, "_ask", ask)
    monkeypatch.setattr(close_look.part_outlines, "trace", trace)
    shown = [close_look.Shown(id="j-1", part="tower_antenna", box=(900, 100, 1010, 215))]
    counted = asyncio.run(close_look.count_by_masks(_Redis(), Image.new("RGB", (2000, 1400)), shown))

    assert counted["method"] == close_look.COUNT_METHOD
    assert [(p["type"], p["point"], p["check"]) for p in counted["parts"]] == [
        ("panel_antenna", [930, 150], None),
        ("radio_unit", [980, 150], "too long for a radio unit"),
        ("microwave_dish", [1000, 200], "no outline could be traced"),
    ]
    assert counted["parts"][0]["box"] == [915, 105, 945, 210] and counted["parts"][0]["part"] == "tower_antenna"
    assert counted["parts"][1]["outline"] == [] and counted["parts"][1]["box"] == [965, 135, 995, 165]
    assert counted["counts"] == {"panel_antenna": {"outlined": 1, "to_check": 0},
                                 "radio_unit": {"outlined": 0, "to_check": 1},
                                 "microwave_dish": {"outlined": 0, "to_check": 1}}


def test_an_outline_larger_than_its_part_or_ragged_is_left_to_check():
    solid = {"area": 1000.0, "solidity": 0.9, "ratio": 3.0}
    assert close_look.why_to_check("panel_antenna", solid, 2000) is None
    assert close_look.why_to_check("panel_antenna", solid, 500) == "the outline is larger than the part (background)"
    assert close_look.why_to_check("panel_antenna", {**solid, "solidity": 0.4}, 2000) == "the outline is ragged (steel or ground)"
    assert close_look.why_to_check("panel_antenna", {**solid, "ratio": 1.2}, 2000) == "not the shape of a panel antenna"
    assert close_look.why_to_check("microwave_dish", {**solid, "ratio": 1.2}, 2000) is None


def test_a_look_told_what_people_named_is_that_projects_alone():
    """The same photo can sit in two partners' projects: what one partner's people named must not reach the other."""
    shared = close_look.raster_key("cog/a.tif")
    assert len({shared, close_look.raster_key("cog/a.tif", "PA"), close_look.raster_key("cog/a.tif", "PB")}) == 3
    assert close_look.named_words([]) == ""
    assert "beans and Irish potato" in close_look.named_words(["beans and Irish potato"])


def test_what_a_place_shows_is_said_in_short_lines_and_a_guess_as_a_guess():
    """A crop the model named with less than high confidence is a maybe, the plants it could not name are counted once, and
    a part it said nothing of has no line."""
    plant = {"where": "left", "stage": "", "confidence": "low"}
    square = {"n": 1, "bare_or_gaps": " ", "weeds": "grass lines the paths", "stress_or_disease": "No clear stress is visible.",
              "odd": "", "cannot_tell": ["Leaf disease"], "crops": [
                  {**plant, "crop": "banana", "stage": "young suckers, not yet fruiting", "confidence": "high"},
                  {**plant, "crop": "Likely beans", "confidence": "medium"},
                  {**plant, "crop": close_look.UNNAMED, "stage": "low leafy plants"}, {**plant, "crop": "Another kind of plant, not named yet."}]}
    assert close_look.seen_in(square) == [
        {"label": "Looks like", "text": "Banana. Young suckers, not yet fruiting."},
        {"label": "Maybe", "text": "Beans."},
        {"label": "Not known", "text": "2 other kinds of plant it could not name."},
        {"label": "Weeds", "text": "Grass lines the paths."},
        {"label": "Health", "text": "No clear stress is visible."}]
    alone = {**square, "crops": square["crops"][2:3], "weeds": "", "stress_or_disease": ""}
    assert close_look.seen_in(alone) == [{"label": "Not known", "text": "1 kind of plant it could not name."}]


def test_the_ground_of_a_place_is_the_40_metres_the_model_was_shown():
    ground = close_look.ground_of({"lon": 30.0, "lat": -2.0})
    west, south, east, north = shape(ground).bounds
    _, _, across = Geod(ellps="WGS84").inv(west, -2.0, east, -2.0)
    _, _, up = Geod(ellps="WGS84").inv(30.0, south, 30.0, north)
    assert across == pytest.approx(close_look.SQUARE_M, rel=0.01) and up == pytest.approx(close_look.SQUARE_M, rel=0.01)
    assert shape(ground).centroid.coords[0] == pytest.approx((30.0, -2.0))


@pytest.mark.anyio
async def test_a_photos_look_is_its_projects_own_else_the_shared_one_else_how_it_stands(monkeypatch):
    s3, busy, spent = _FakeS3(), set(), {"usd": None}

    async def exists(name):
        return name in busy

    async def get(name):
        return spent["usd"]

    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.delenv("CLOSE_LOOK", raising=False)

    async def look(project="P1"):
        found = await close_look.of_raster(SimpleNamespace(exists=exists, get=get), s3, "b", "a.tif", project)
        return found.state, found.result and found.result["place"], found.project_id

    async def keep(place, project=None, method=close_look.METHOD):
        await s3.put_object("b", f"{close_look.raster_key('a.tif', project)}/look.json",
                            json.dumps({"method": method, "place": place}).encode(), "application/json")

    assert await look() == ("none", None, None)
    monkeypatch.setenv("CLOSE_LOOK", "0")
    assert await look() == ("off", None, None)
    monkeypatch.delenv("CLOSE_LOOK")
    for whose in ("P1", None):  # the one told what this project's people named, and the photo's own
        busy.add(f"close_look:raster:{close_look.raster_key('a.tif', whose)}")
        assert await look() == ("working", None, None)
        busy.clear()
        busy.add(f"close_look:asked:raster:{close_look.raster_key('a.tif', whose)}")  # asked for, and it gave no answer
        assert await look() == ("failed", None, None)
        busy.add(f"close_look:raster:{close_look.raster_key('a.tif', whose)}")  # and asked for again
        assert await look() == ("working", None, None)
        busy.clear()
    spent["usd"] = str(close_look.daily_usd())  # nothing more is sent out today, whoever asks
    assert await look() == ("spent", None, None)
    spent["usd"] = None
    await keep("old questions", method="close-look/v0")
    assert await look() == ("none", None, None)
    await keep("shared")
    assert await look() == ("ready", "shared", None)
    await keep("told of the beans", "P1")
    assert await look() == ("ready", "told of the beans", "P1")
    assert await look("P2") == ("ready", "shared", None) and await look(None) == ("ready", "shared", None)


@pytest.mark.anyio
async def test_a_look_that_ends_while_it_is_asked_about_was_asked_for(monkeypatch):
    """It was looked for first and whether one runs after it: one that ended in between was neither, and for ten minutes the
    answer said "Nobody has asked for this yet"."""
    busy = {f"close_look:raster:{close_look.raster_key('a.tif', None)}"}

    async def exists(name):
        return name in busy

    async def not_kept_yet(*args):
        busy.clear()  # it is kept, and its lock given back, a moment after it was looked for
        return None

    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.delenv("CLOSE_LOOK", raising=False)
    monkeypatch.setattr(close_look, "load_raster", not_kept_yet)
    redis = SimpleNamespace(exists=exists, get=not_kept_yet)
    assert (await close_look.of_raster(redis, None, "b", "a.tif", None)).state == "working"

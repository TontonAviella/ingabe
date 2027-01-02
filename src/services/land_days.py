"""The maps of the land on a day a person chooses. What each map is and how it is drawn stays land_maps'.

Roger, 2026-12-24, on the date in the map's key: "what if someone can choose to change the dates and the numbers changes based on
what's that date holds in satellites data with total accuracy and the same thing with other fours?"

So only a day that is a picture of the whole farm is offered, and every figure is that day's own reading: nothing is worked out
between two days, and a cloudy day is not on the list. Plants and growth are read from the year that is kept
(satellite_season). Leaf water and soil moisture are read from their archives when a person asks: 3 s and half a second for one
farm (2026-12-24). A slope has no days.

A chosen day is one person's look: nothing here is saved on the map, which stays on the newest reading for everyone else.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
from typing import Any, Callable, Optional, Sequence, TypeVar

import numpy as np
from cachetools import TTLCache
from dateutil.relativedelta import relativedelta

from src.services import field_health, land_maps, ndvi_classes, place_land, raster_process, satellite_season, satellite_view, wapor_service
from src.services import satellite_layers as layers
from src.services.land_maps import Land

logger = logging.getLogger(__name__)
T = TypeVar("T")

SOURCE = "land-on-a-day"  # the name its data has on the map: no layer's, for it is none
# How far back each quick choice looks, in days, and how far from there the nearest picture may be to still be called that.
_BACK = (("A month ago", 30, 15), ("3 months ago", 91, 35), ("A year ago", 365, 35))
_CLOUDS = "Days when clouds hid part of the farm are left out."
_NOTE = {"plants": _CLOUDS, "leaf_water": _CLOUDS, "growth": f"How much greener it became up to the day you choose. {_CLOUDS}",
         "soil_moisture": "One reading for every ten days.", "slope": ""}


def _note(land: Land, key: str) -> str:
    if land.place and key not in _BY_ITSELF:
        by_month = land.place.place.by_month
        return (f"How much greener it became up to the {'month' if by_month else 'day'} you choose. " if key == "growth" else "") + (
            f"Each month is the middle of its clear days. Months that saw less than {place_land.WHOLE_MONTH:.0%} are left out."
            if by_month else "Days when clouds or haze hid part of it are left out.")
    return _NOTE[key]


_BY_ITSELF = (place_land.SOIL, place_land.SLOPE)  # a place's maps that go by no clear day: FAO's ten days, and hills


class NotThatDay(ValueError):
    """The day is not one of those this map can show here."""


def newest(land: Land, key: str) -> Optional[date]:
    """The day the map shows until a person chooses another: for soil moisture the first of its ten days."""
    if land.place:
        soil = land.place.pictures.get(place_land.SOIL)
        there = (soil.when,) if key == place_land.SOIL and soil else land.place.offered if key not in _BY_ITSELF else ()
        return there[0] if there else None
    if key == "plants":
        return land.view.plants.main_day if land.view and land.view.plants else None
    if key == "soil_moisture":
        return wapor_service.dekad_days(land.view.soil.period)[0] if land.view and land.view.soil else None
    grown = satellite_season.growth(land.season) if key == "growth" and land.season else None
    water = land.season.water if key == "leaf_water" and land.season else None
    return grown.now if grown else water.day if water else None


def earlier(land: Land, key: str) -> list[date]:
    """The days before that one this map can show, newest first."""
    last = newest(land, key)
    if last is None:
        return []
    if land.place and key != place_land.SOIL:
        there = land.place.offered
        return [day for day in there[1:] if key != "growth" or place_land.can_grow(land.place.place, there, day)]
    if key == "soil_moisture":
        period, days = wapor_service.dekad_of(last), []
        while (last - (day := wapor_service.dekad_days(period := wapor_service.dekad_before(period))[0])).days <= satellite_season.YEAR_DAYS:
            days.append(day)
        return days
    assert land.season is not None or key == "plants"
    whole = [day for day in satellite_season.whole_days(land.season) if day < last] if land.season else []
    if key == "growth" and land.season:
        whole = [day for day in whole if satellite_season.growth(satellite_season.until(land.season, day))]
    return whole[::-1]


def _said(land: Land, key: str, day: date) -> str:
    if _by_month(land, key):
        return land_maps.month_words(day)
    return (satellite_view.period_words(wapor_service.dekad_of(day), land.today) if key == "soil_moisture"
            else satellite_view.day_words(day, land.today))


def nearest(days: Sequence[date], to: date) -> Optional[date]:
    """The one of these days nearest to `to`; of two as near, the newer."""
    return min(days, key=lambda day: (abs((day - to).days), -day.toordinal()), default=None)


def listed(land: Land, key: str) -> dict[str, Any]:
    """What a person can choose from: {"newest": its words or None, "newest_day": its day, "quick": [{"says", "day", "when"}], "days": [{"day", "when"}]};
    "months" when each is a whole month, "reading" while more of a place's days are being looked at."""
    last, days = newest(land, key), earlier(land, key)
    old = last is not None and (land.today - last).days > _FAR_DAYS  # "a month ago" of a newest picture a month old is two months ago
    quick, taken = [], set()
    for says, back, apart in _BACK:
        near = nearest(days, last - timedelta(days=back)) if last else None
        if near and last and abs((last - near).days - back) <= apart and near not in taken:
            taken.add(near)
            quick.append({"says": says.replace("ago", "before") if old else says, "day": near.isoformat(), "when": _said(land, key, near)})
    return {"newest": _said(land, key, last) if last else None, "newest_day": last.isoformat() if last else None, "quick": quick, "note": _note(land, key),
            "days": [{"day": day.isoformat(), "when": _said(land, key, day)} for day in days],
            **({"months": True} if _by_month(land, key) else {}),
            **({"reading": True} if land.place and key not in _BY_ITSELF and not land.place.whole else {})}  # more of them come: the rest is still looked at


_read: TTLCache = TTLCache(maxsize=256, ttl=6 * 3600)  # (box, what, day) -> that day's leaf water or soil moisture
_reading: dict[tuple[Any, ...], threading.Lock] = {}
_read_lock = threading.Lock()
# An archive takes seconds a day and one person can press many: they wait for each other here, never in the threads that sign-in
# checks use (CODING_STANDARDS, 2026-12-19). As many as there are workers to read for them.
_THREADS = ThreadPoolExecutor(max_workers=raster_process.WORKERS, thread_name_prefix="land-day")


async def apart(work: Callable[..., T], *args: Any) -> T:
    """This work on the days' own threads."""
    return await asyncio.get_running_loop().run_in_executor(_THREADS, functools.partial(work, *args))


def _once(name: tuple[Any, ...], read: Callable[[], T]) -> T:
    """What was read under this name; asked for twice at once, it is read once."""
    with _read_lock:
        if name in _read:
            return _read[name]
        turn = _reading.setdefault(name, threading.Lock())
    with turn:
        with _read_lock:
            if name in _read:
                return _read[name]
        try:
            kept = read()
            with _read_lock:
                _read[name] = kept
            return kept
        finally:
            with _read_lock:
                _reading.pop(name, None)


def _seen(land: Land, plants: Optional[satellite_view.Plants], soil: Optional[satellite_view.Soil]) -> Land:
    """The land with a view of these alone, on the photo's own ground."""
    west, south, east, north = land.bbox
    view = satellite_view.View((west, south, east, north), land.today, plants, None, soil, None)
    return replace(land, view=satellite_view.on_land(view, land.ground))


def on(land: Land, key: str, day: date) -> Land:
    """The land as this map reads it on that day. Raises NotThatDay, and satellite_view.NoPicture with the reason when an archive
    could not be read."""
    if day not in earlier(land, key):
        raise NotThatDay(f"{key} has no picture of {day}")
    if land.place:
        there = land.place

        def that_day() -> place_land.Picture:
            if key == place_land.SOIL:
                return place_land.soil(there.place, land.today, day)
            seen = place_land.picture(there.place, there.days, day, place_land.PLANTS if key == place_land.GROWTH else key)
            return place_land.growth(there.place, there.days, seen, land.today)[1] if key == place_land.GROWTH else seen

        return replace(land, place=there.showing(key, _once((there.place.key, key, day), that_day)))
    if key == "soil_moisture":
        period = wapor_service.dekad_of(day)
        soil = _once((land.bbox, key, period), lambda: satellite_view.soil_on(land.bbox, period, land.today))
        return _seen(land, None, soil)
    year = land.season
    assert year is not None
    season = satellite_season.until(year, day)
    if key == "leaf_water":
        water = _once((land.bbox, key, day), lambda: satellite_season.water_on(land.bbox, year, day))
        return replace(land, season=replace(season, water=water))
    if key == "growth":
        return replace(land, season=season)
    ndvi = season.ndvi[-1]
    plants = satellite_view.Plants(grid=season.grid, ndvi=ndvi, seen=np.where(np.isfinite(ndvi), day.toordinal(), 0).astype(np.int32),
                                   hazy=np.zeros(ndvi.shape, dtype=bool), change=None, passes_read=1, tile=season.tile)
    return replace(_seen(land, plants, None), season=season)


def of_fields(there: Land, key: str, outlines: dict[str, dict[str, Any]]) -> dict[str, str]:
    """key of an outline -> its own figure on that day, as the map writes it, by the rules of its newest one
    (land_maps.words_of_fields). A field that day gave no figure is left out: its newest one would be another day's."""
    said: dict[str, str] = {}
    if key == "soil_moisture" and there.view:
        for name, outline in outlines.items():
            field = satellite_view.field_seen(there.view, outline)
            figure = satellite_view.field_words(field, there.today).soil_figure if field else None
            if figure:
                said[name] = figure
    elif key in ("plants", "growth") and there.season:
        season, grown = there.season, satellite_season.growth(there.season)
        days = season.days[-1:] if key == "plants" else (grown.before, grown.now) if grown else ()
        used = [season.days.index(day) for day in days]  # hundreds of plots take a second over a whole year
        for name, line in satellite_season.lines_of(replace(season, days=tuple(days), ndvi=season.ndvi[used]), outlines).items():
            change = satellite_season.growth_of(line, grown) if key == "growth" else None
            if key == "plants" and line:
                said[name] = f"{line[-1][1]:.2f}"
            elif change is not None:
                said[name] = land_maps.signed(change)
    return said


def _figure(land: Land, key: str) -> Optional[str]:
    """The farm's own figure on this map, as its key says it."""
    one = land_maps.BY_KEY[key]
    return one.plan(land, "").legend([]).get("value") if one.told(land) else None


def shown(land: Land, key: str, day: date, outlines: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The map on that day for one person's screen: {"day", "geojson", "layers", "legend", "fields",
    "fields_at"}: each field's figure, and how far along the strip it lies. The key says what the newest
    reading is, so a day long gone is never taken for today. Raises as `on` does."""
    there = on(land, key, day)
    picture = layers.loose(land_maps.BY_KEY[key].plan(there, ""), SOURCE)
    last, now = newest(land, key), _figure(land, key)
    if last and now:
        picture["legend"]["use"] = f"The newest reads {now}, {_said(land, key, last)}."
    fields, kind = of_fields(there, key, outlines), land_maps.BY_KEY[key].kind
    return {"day": day.isoformat(), **picture, "fields": fields,
            "fields_at": {outline: layers.share_along(kind, _number(figure)) for outline, figure in fields.items()}}


# Two readings are said to be alike up to the first; the land is said to have changed from the second; in between, perhaps. Measured
# on readings of land that had no time to change (clear days 2 to 5 days apart, 660 pairs at 71 random places, 2026; the FAO's first
# figures against those that replaced them, 48 pairs): 1 in 20 lies as far apart as the second.
_APART = {"plants": (ndvi_classes.STEADY, ndvi_classes.CHANGED), "leaf_water": (0.03, 0.06), "soil_moisture": (2.0, 15.0)}
_MAY_BE = {"plants": ndvi_classes.MAY_BE_HAZE, "leaf_water": "Two clear days of the same land can read up to 0.06 apart.",
           "soil_moisture": "The newest ten days are the FAO's first figure, which it often puts right later by up to 15 points."}
_NOW_IT_IS = {"plants": ("greener", "less green", "about as green"), "soil_moisture": ("wetter", "drier", "about as wet"),
              "leaf_water": ("with more water in the leaves", "with less water in the leaves", "with about as much water in the leaves")}
_WHAT = {"plants": "Plants (NDVI)", "growth": "Growth (NDVI)", "leaf_water": "Leaf water (NDMI)", "soil_moisture": "Soil moisture"}
_FAR_DAYS = 20  # a picture further than this from the day asked for: that is said


def _number(figure: str) -> float:
    return float(figure.replace("−", "-").rstrip("%"))


def months_before(land: Land, key: str, months: int) -> Optional[date]:
    """That many months before this map's newest reading, so that a month ago is a month before what it is compared with. Where a
    picture is a month, last month is the month before this one, whichever is the newest that has a picture."""
    last = land.today.replace(day=1) if _by_month(land, key) else newest(land, key)
    return last - relativedelta(months=months) if last else None


def _itself_from_then(last: date, today: date, months: Sequence[int]) -> Optional[str]:
    """"last month" when the newest reading is itself of the month asked for, or older; None when it is newer. Clouds can hide a
    place for weeks: on 24 December 2026 "last month" of a sector whose newest clear look was of 29 November showed 23 October."""
    back = next((back for back in months if back > 0 and last < today.replace(day=1) - relativedelta(months=back - 1)), None)
    return None if back is None else "last month" if back == 1 else f"{back} months ago"


def of_place(place: place_land.Place, today: date, months_back: Sequence[int] = (), day: Optional[date] = None,
             key: str = place_land.PLANTS) -> tuple[Land, list[date]]:
    """A place as a question about it needs it, and the days the question asks for: so many months before its newest picture, or a
    day it names. Seconds, half a minute the first time. Raises satellite_view.NoPicture."""
    # its newest picture is not known before it is read: the weeks so long before today are most of what the answer needs
    first = [today - relativedelta(months=months) for months in months_back if months > 0] + ([day] if day else [])
    land = land_maps.of_place(place_land.for_question(place, today, first, key), today)
    wanted = [then for months in months_back if months > 0 and (then := months_before(land, key, months))] + ([day] if day else [])
    if wanted and land.place and land.place.offered and key not in _BY_ITSELF:
        land = land_maps.of_place(place_land.for_question(place, today, wanted, key), today)
    return land, wanted


def _by_month(land: Land, key: str) -> bool:
    """Whether this map's pictures are months: a district's plants, their growth and the water in their leaves."""
    return key not in _BY_ITSELF and land.place is not None and land.place.place.by_month


def _day_for(land: Land, key: str, asked: date) -> Optional[date]:
    """The day this map has for the one asked for; None when that is the newest itself, or longer ago than is kept."""
    last, days = newest(land, key), earlier(land, key)
    if last is None or not days or asked >= last:
        return None
    if (days[-1] - asked).days > _FAR_DAYS and (land.place is None or land.place.whole or key == place_land.SOIL):
        return None  # of a place whose months were not all looked at, an older picture may well exist: the nearest known is shown
    if key == "soil_moisture":  # the ten days that hold it
        return next((day for day in days if day <= asked), days[-1])
    near = nearest([last, *days], asked)
    return near if near != last else None


def _moved(land: Land, there: Land, key: str, was: str, now: str) -> tuple[Optional[float], Optional[str]]:
    """(how far a place moved between two of its pictures, what to say of the ground that is counted on). Only the ground both saw
    counts: clouds sit on the hills, and a picture without its hills is no change of the plants."""
    assert land.place and there.place
    moved = place_land.change(land.place.place, there.place.pictures[key], land.place.pictures[key])
    if moved is None:
        return None, "Clouds hid different parts of it, so the two figures are not of the same ground."
    before, after = (f"{value:.2f}".replace("-", "−") for value in (moved.before, moved.now))
    return moved.now - moved.before, (f"On the ground seen both times ({moved.share:.0%} of it) it went from {before} to {after}."
                                      if (before, after) != (was, now) else None)


def _grew_between(land: Land, key: str) -> Optional[tuple[str, str]]:
    """The two days, or months, the growth of this land is measured between, in words; None for another map."""
    if key != "growth":
        return None
    if land.place:
        now = land.place.pictures.get(key)
        return (_said(land, key, now.before[0] if now.month else now.before[-1]), _said(land, key, now.when)) if now else None
    grown = satellite_season.growth(land.season) if land.season else None
    return (_said(land, key, grown.before), _said(land, key, grown.now)) if grown else None


def compared(land: Land, key: str, asked: Sequence[date], whose: str = "The whole farm",
             outline: Optional[dict[str, Any]] = None, months: Sequence[int] = ()) -> Optional[dict[str, Any]]:
    """This map on the days asked for beside its newest reading, in words, for the farm or for one field:
    {"what", "now": {"when", "figure"}, "then": [{"day", "when", "figure"}], "shown", "sentences", "care"}. `shown` is the one of
    `then` the map is to show; None for the newest, which is itself what `months` back means when clouds hid all since. Where nothing earlier can be
    shown the sentence is the newest figure with its date, and `care` says why. None when the newest reading has no figure to
    compare with. Raises as `on` does when an archive could not be read."""
    last = newest(land, key)
    kind, name, its_last = land_maps.BY_KEY[key].kind, field_health.key_of(outline) if outline else "", last
    if outline:
        words = land_maps.words_of_fields(land.bbox, {name: outline}).get(name)
        now = (words.figure if key == "plants" else words.on_map.get(kind)) if words else None
        if key == "plants" and words and words.day:  # clouds can have hidden this field on the day most of the farm was seen
            its_last = words.day
    else:
        now = _figure(land, key)
    if last is None or its_last is None or now is None:
        return None

    def figure(day: date) -> tuple[Land, Optional[str]]:
        there = on(land, key, day)
        return there, of_fields(there, key, {name: outline}).get(name) if outline else _figure(there, key)

    by_month = _by_month(land, key)
    during, now_when = "for" if key == "soil_moisture" else "in" if by_month else "on", _said(land, key, its_last)
    then, sentences, care = [], [], []
    if asked and not earlier(land, key):
        care.append("There is no earlier picture of it to compare with.")
    if its_last != last:
        care.append(f"The newest clear look at {whose} is of {now_when}; most of the farm was seen on {_said(land, key, last)}.")
    for want in ([one.replace(day=1) for one in asked] if by_month else asked):
        if by_month and want > last:
            care.append(f"In {_said(land, key, want)} the satellite has not seen enough of it clearly yet.")
            continue
        day = _day_for(land, key, want)
        when = _said(land, key, day) if day else ""
        if day is None or any(one["day"] == day.isoformat() for one in then):
            if day is None and want < last and (days := earlier(land, key)):
                oldest = _said(land, key, days[-1])
                care.append(f"The satellite's readings kept for this land go back to {oldest}."
                            if want < days[-1] else f"The reading nearest to {satellite_view.day_words(want, land.today)} is the newest one.")
            continue
        if day >= its_last:
            care.append(f"{whose} was not seen clearly between {now_when} and now, so there is nothing newer to compare {when} with."
                        if day > its_last else f"The reading nearest to {satellite_view.day_words(want, land.today)} is the newest one.")
            continue
        there, was = figure(day)
        if was is None:
            care.append(f"{whose} has no figure of its own {during} {when}.")
            continue
        then.append({"day": day.isoformat(), "when": when, "figure": was})
        if key != "soil_moisture" and abs((day - want).days) > _FAR_DAYS:
            care.append(f"The clear {'month' if by_month else 'day'} nearest to {_said(land, key, want)} is {when}.")
        if key == "growth":
            grown, now_grown = _grew_between(there, key), _grew_between(land, key)
            assert grown and now_grown  # a day without them is not offered
            sentences.append(f"{whose} changed by {was} from {grown[0]} to {when}, and by {now} from {now_grown[0]} to {now_when}.")
        else:
            apart, ground = _moved(land, there, key, was, now) if land.place and key != place_land.SOIL else (_number(now) - _number(was), None)
            more, less, alike = _NOW_IT_IS[key]
            near, sure = _APART[key]
            size = 0.0 if apart is None else round(abs(apart), 2)
            word = None if apart is None else alike if size <= near else more if apart > 0 else less
            # a month of a district is the middle of many squares over several days: its error is the smaller one
            if word and near < size < sure and not by_month:
                word = f"perhaps {word}"
                care.append(_MAY_BE[key])
            sentences.append(f"{whose} read {was} {during} {when} and reads {now} {during} {now_when}" + (f": {word}." if word else "."))
            if ground:
                care.append(ground)
    if key == "plants" and then and not land.place:  # a place's pictures in between would each have to be read
        first = min(date.fromisoformat(one["day"]) for one in then)
        between = [(_number(said), day) for day in earlier(land, key) if first < day < its_last and (said := figure(day)[1])]
        ends = [_number(now), *(_number(one["figure"]) for one in then)]
        for test, extreme, word in ((lambda v: round(min(ends) - v, 2) >= ndvi_classes.CHANGED, min, "lowest"),
                                    (lambda v: round(v - max(ends), 2) >= ndvi_classes.CHANGED, max, "highest")):
            beyond = [one for one in between if test(one[0])]
            if beyond:
                value, day = extreme(beyond)
                sentences.append(f"In between it was {word} on {_said(land, key, day)}: {value:.2f}.")
    if not sentences:
        grown = _grew_between(land, key)
        sentences.append(f"{whose} changed by {now} from {grown[0]} to {now_when}." if grown
                         else f"{whose} reads {now} {during} {now_when}.")
    if land.place:
        care.append(land_maps.counted(land.place.place, key))
    itself = _itself_from_then(its_last, land.today, months) if then else None
    if itself:
        care.insert(0, f"The newest reading, {now_when}, is itself from {itself}.")
    return {"what": _WHAT[key], "now": {"when": now_when, "figure": now}, "then": then, "shown": then[0] if then and not itself else None,
            "sentences": sentences, "care": list(dict.fromkeys(care))}

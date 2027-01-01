#!/usr/bin/env python3
"""The stored weeks of the districts again, by the rule the nightly job follows now (a rule and its history change together).

Until 2027-01-01 a week's figure was the average of its clear squares; it is their middle value now, as on the map. The tables are not
touched by the first step, and what stood in them is kept aside by the second:

    python scripts/redo_green_history.py read  FOLDER            reads every picture again, writes FOLDER/<district>.jsonl; goes on where it stopped
    python scripts/redo_green_history.py store FOLDER            puts the new weeks in; the old ones stay in *_before_middle
    python scripts/redo_green_history.py cells                   the cells' weeks of the last 30 days again (older ones are read by nobody)
    python scripts/redo_green_history.py back                    puts the old ones back

Run it beside the app (its image, its POSTGRES_* settings), at night: it reads some 2,500 pictures from Cape Town.
"""

from __future__ import annotations

import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from shapely.geometry import shape

from src.pipelines.resources import PostgresResource
from src.pipelines.rwanda_assets import CELL_MAX_ERROR_SHARE, read_cells, store_district_week
from src.services import deafrica_stac

TABLES = ("ndvi_field_cache", "agri_indices_cache")
CELLS = "ndvi_cell_cache"
KEPT = "_before_middle"
WORKERS = 3
CELLS_LEAST = 0.75  # a week of cells is put in the place of the old one only with at least this share of its rows


def _month_ends(first: date, last: date) -> list[tuple[date, date]]:
    """The time in pieces of 20 days: the archive does not answer for half a year at once."""
    pieces = []
    while first <= last:
        end = min(first + timedelta(days=19), last)
        pieces.append((first, end))
        first = end + timedelta(days=1)
    return pieces


def weeks_of(scenes: list[dict[str, Any]], geometry: dict[str, Any], starts: list[date], read: Any = deafrica_stac.read_scene) -> Any:
    """(first day, what get_agri_stats says of it) for each stored week, each picture read once. A week is the seven days from its
    first; the job ran on the night after them, before that day's own picture."""
    points = deafrica_stac._points_inside(geometry)
    held: dict[str, tuple[date, Any]] = {}
    for start in sorted(starts):
        end = start + timedelta(days=7)
        held = {name: one for name, one in held.items() if one[0] >= start}
        for scene in scenes:
            day = datetime.fromisoformat(scene["properties"]["datetime"].replace("Z", "+00:00")).date()
            if start <= day < end and scene["id"] not in held:
                held[scene["id"]] = (day, read(scene, geometry, points))
        mine = [reading for day, reading in sorted(held.values(), key=lambda one: one[0]) if day < end and reading is not None]
        lost = sum(1 for day, reading in held.values() if day < end and reading is None)
        yield start, {**deafrica_stac.together(mine), "scenes_lost": lost}


def _weeks_read(place: Path) -> list[dict[str, Any]]:
    """The weeks in a file. A run that was stopped may have left half a line at its end: that week is taken out and read again."""
    whole = []
    lines = place.read_text().splitlines() if place.exists() else []
    for line in lines:
        try:
            whole.append(json.loads(line))
        except ValueError:
            continue
    if len(whole) < len(lines):
        place.write_text("".join(json.dumps(week) + "\n" for week in whole))
    return whole


class _Whole:
    """The archive's reader, to which a week that lacks a picture is a failed one: what stands in the table had them all."""

    def __init__(self, reader: Any) -> None:
        self.reader = reader

    def get_agri_stats(self, **asked: Any) -> dict[str, Any]:
        stats: dict[str, Any] = self.reader.get_agri_stats(**asked)
        return {"error": f"{stats['scenes_lost']} of {stats['scenes_found']} pictures could not be read"} if stats.get("scenes_lost") else stats


def read(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    database = PostgresResource.from_env()
    districts = {name: json.loads(geometry) for name, geometry in
                 database.execute_query("SELECT district, ST_AsGeoJSON(geom) FROM rwanda_district_boundaries ORDER BY district")}
    stored: dict[str, list[date]] = {}
    for name, start in database.execute_query("SELECT DISTINCT admin_name, week_start FROM agri_indices_cache WHERE admin_level = 'district'"):
        stored.setdefault(name, []).append(start)

    def one(name: str) -> str:
        geometry, place = districts[name], folder / f"{name}.jsonl"
        done = {week["week_start"] for week in _weeks_read(place)}
        starts = [start for start in stored.get(name, []) if start.isoformat() not in done]
        if not starts:
            return f"{name}: nothing left to do"
        outline, scenes = shape(geometry), {}
        for first, last in _month_ends(min(starts), max(starts) + timedelta(days=7)):
            for scene in deafrica_stac._search_s2_items(outline.bounds, first.isoformat(), last.isoformat()):
                if shape(scene["geometry"]).intersects(outline):
                    scenes[scene["id"]] = scene
        with place.open("a") as out:
            for start, stats in weeks_of(list(scenes.values()), geometry, starts):
                out.write(json.dumps({"week_start": start.isoformat(), "stats": stats}) + "\n")
                out.flush()
        return f"{name}: {len(starts)} weeks from {len(scenes)} pictures"

    with ThreadPoolExecutor(WORKERS) as pool:
        for said in pool.map(one, districts):
            print(said, flush=True)


def store(folder: Path) -> None:
    weeks = [(place.stem, week) for place in sorted(folder.glob("*.jsonl")) for week in _weeks_read(place)]
    lost = [(name, week["week_start"]) for name, week in weeks if week["stats"]["scenes_lost"]]
    if lost:
        sys.exit(f"{len(lost)} weeks lack a picture that could not be read, the first {lost[0]}: take them out of the files and read again")
    with PostgresResource.from_env().get_sync_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT admin_name, week_start, ndvi_mean IS NOT NULL FROM agri_indices_cache WHERE admin_level = 'district'")
            stood = {(name, start.isoformat()): known for name, start, known in cur.fetchall()}
            missing = set(stood) - {(name, week["week_start"]) for name, week in weeks}
            # a week that had a figure had a picture: the archive's list was short that time
            empty = [(name, week["week_start"]) for name, week in weeks if stood.get((name, week["week_start"])) and not week["stats"]["interval_count"]]
            if empty:
                sys.exit(f"{len(empty)} weeks had a figure and have no picture now, the first {empty[0]}: take them out of the files and read again")
            oldest_missing = min((start for _, start in missing), default=None)
            newest_read = max((week["week_start"] for _, week in weeks), default="")
            if oldest_missing and oldest_missing <= newest_read:  # weeks that came since were written by the new rule already
                sys.exit(f"{len(missing)} stored weeks were not read again, the oldest of {oldest_missing}: run `read` once more")
            for table in TABLES:
                cur.execute(f"CREATE TABLE {table}{KEPT} AS TABLE {table}")  # fails, and nothing changes, when it was done before
            # sectors and cells asked for in the days before are measured again when somebody asks
            cur.execute("DELETE FROM agri_indices_cache WHERE admin_level <> 'district'")
            unknown = [store_district_week(cur, name, week["week_start"], week["stats"]) is None and stood.get((name, week["week_start"]), False)
                       for name, week in weeks]
            # The tables are read by the day a row was made, and that day is still the old one. A week whose land is seen enough only
            # by the new rule had no row in ndvi_field_cache: the day it was looked at stands in the other table.
            cur.execute(f"UPDATE ndvi_field_cache now SET computed_at = old.computed_at FROM agri_indices_cache{KEPT} old "
                        "WHERE old.admin_level = 'district' AND old.admin_name = now.district AND old.week_start = now.week_start")
            cur.execute(f"UPDATE ndvi_field_cache now SET computed_at = old.computed_at FROM ndvi_field_cache{KEPT} old "
                        "WHERE old.district = now.district AND old.week_start = now.week_start")
            cur.execute(f"UPDATE agri_indices_cache now SET computed_at = old.computed_at FROM agri_indices_cache{KEPT} old "
                        "WHERE old.admin_level = 'district' AND old.admin_name = now.admin_name AND old.week_start = now.week_start")
        conn.commit()
    print(f"{len(weeks)} weeks stored by the new rule, {sum(unknown)} of them had a figure and are unknown now; the old ones are in {', '.join(table + KEPT for table in TABLES)}")


def cells() -> None:
    database = PostgresResource.from_env()
    outlines = database.execute_query("SELECT cell_id, cell_name, district_name, ST_AsGeoJSON(geom) FROM rwanda_cell_boundaries WHERE geom IS NOT NULL")
    with database.get_sync_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(f"CREATE TABLE IF NOT EXISTS {CELLS}{KEPT} AS TABLE {CELLS}")
        conn.commit()
    # from what was kept aside: weeks the job wrote since are by the new rule already
    weeks = database.execute_query(f"SELECT week_start, min(computed_at), count(*) FROM {CELLS}{KEPT} WHERE computed_at > now() - interval '30 days' "
                                   "GROUP BY 1 ORDER BY 1 DESC")
    for start, made, before in weeks:
        # seven days, the last one included: with the eighth, the picture of a Sunday counted in two weeks
        rows, unseen, errors = read_cells(_Whole(deafrica_stac.get_deafrica_service()), outlines, start.isoformat(),
                                          (start + timedelta(days=6)).isoformat(), logging.getLogger("cells"))
        stay = "this week and those before it stay as they were"
        if len(errors) > CELL_MAX_ERROR_SHARE * len(outlines):
            sys.exit(f"{start}: {len(errors)} cells could not be read, the first: {errors[0]}; {stay}")
        if len(rows) < CELLS_LEAST * before:
            sys.exit(f"{start}: only {len(rows)} cells were seen, and {before} stand in the table; {stay}")
        with database.get_sync_connection() as conn:
            with conn.cursor() as cur:
                # a cell that could not be read keeps its old figure; once more, and it gets its new one
                cur.execute(f"DELETE FROM {CELLS} WHERE week_start = %s AND NOT cell_id = ANY(%s)", (start, [one["cell_id"] for one in errors]))
                cur.executemany(f"INSERT INTO {CELLS} (cell_id, cell_name, district_name, week_start, mean_ndvi, std_ndvi, min_ndvi, max_ndvi, valid_pixels, "
                                "computed_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)", [(*row, made) for row in rows])
            conn.commit()
        print(f"{start}: {len(rows)} cells, {unseen} seen too little, {len(errors)} not read", flush=True)


def back() -> None:
    with PostgresResource.from_env().get_sync_connection() as conn:
        with conn.cursor() as cur:
            for table in (*TABLES, CELLS):
                cur.execute("SELECT to_regclass(%s)", (table + KEPT,))
                if cur.fetchone()[0] is None:
                    continue
                # what the nights wrote since stays; sectors and cells, in the same table, may be kept under any day
                districts = "admin_level = 'district'" if table == "agri_indices_cache" else "TRUE"
                cur.execute(f"DELETE FROM {table} WHERE {districts} AND week_start <= (SELECT max(week_start) FROM {table}{KEPT} WHERE {districts})")
                cur.execute(f"INSERT INTO {table} SELECT * FROM {table}{KEPT}")
                cur.execute(f"DROP TABLE {table}{KEPT}")
        conn.commit()
    print("the old weeks stand again")


if __name__ == "__main__":
    what = sys.argv[1:]
    if len(what) == 2 and what[0] in ("read", "store"):
        {"read": read, "store": store}[what[0]](Path(what[1]))
    elif what in (["back"], ["cells"]):
        {"back": back, "cells": cells}[what[0]]()
    else:
        sys.exit(__doc__)

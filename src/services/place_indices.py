"""The six satellite indices of districts, sectors and cells over some days: kept weeks where they answer the question, else read now.

Until 2027-01-01 a question about October was answered with this week's kept figures, and October's reading was then kept as this
week's; places that share a name shared one figure and were all drawn when one was asked; the reading ran on the app's one loop, so
that nobody got an answer while the archive was slow; and a list of more than thirty places was cut without a word.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Iterable, Optional

import asyncpg

from src.database.pool import BorrowingConnection
from src.services import satellite_live
from src.services.deafrica_stac import AGRI_INDICES, NDVI_MIN_CLEAR, over_scenes

logger = logging.getLogger(__name__)

WEEK = timedelta(days=7)
KEPT_DAYS = 7  # a week read this long ago still answers a question about now
TOO_CLOUDY_HOURS = 36  # a week that was too cloudy to tell holds until the next pass only
MOST_PLACES = 30  # every district at once
MOST_READ = 12  # read now, for one question
DEADLINE_S = 75.0


@dataclass(frozen=True)
class Level:
    table: str
    name: str
    district: Optional[str]
    key: str


LEVELS = {
    "district": Level("rwanda_district_boundaries", "district", None, "district"),
    "sector": Level("rwanda_sector_boundaries", "sector_name", "district_name", "sector_id"),
    "cell": Level("rwanda_cell_boundaries", "cell_name", "district_name", "cell_id"),
}


@dataclass
class Found:
    """`rows`: one a place, {"key", "name", "district", "date_from", "date_to", "<index>_mean", "<index>_std", "valid_pixels", "source"}.
    An index of None: too little of the land was seen to tell."""

    rows: list[dict[str, Any]] = field(default_factory=list)
    places: int = 0  # that fit what was asked, also those left out
    kept: int = 0
    not_read: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    nothing_seen: list[str] = field(default_factory=list)
    bounds: Optional[list[float]] = None  # of the places drawn

    def note(self) -> Optional[str]:
        told = []
        if self.places > MOST_PLACES:
            told.append(f"{self.places} places fit; only the first {MOST_PLACES} by name were looked at.")
        if self.not_read:
            told.append(f"Not read yet, for reading takes long: {', '.join(self.not_read)}. Asking again reads more of them.")
        if self.failed:
            told.append(f"Could not be read just now: {', '.join(self.failed)}.")
        if self.nothing_seen:
            told.append(f"There is no satellite picture of these days: {', '.join(self.nothing_seen)}.")
        return f"{' '.join(told)} Say so; what is missing is unknown, not zero." if told else None


def _row(place: Any, since: date, until: date, source: str, figures: dict[str, Any]) -> dict[str, Any]:
    where = {"district": place["district"]} if place["district"] else {}
    return {"key": place["key"], "name": place["name"], **where, "date_from": since.isoformat(), "date_to": until.isoformat(), **figures, "source": source}


def _columns() -> list[str]:
    return [f"{index}_{what}" for index in AGRI_INDICES for what in ("mean", "std")]


def _said(place: Any) -> str:
    return f"{place['name']} ({place['district']})" if place["district"] else str(place["name"])


async def _kept(conn: asyncpg.Connection | BorrowingConnection, level: str, places: Iterable[Any], since: date, until: date, today: date) -> dict[Any, Any]:
    """{key: the kept week that answers the question}. A question about now: the newest week read in the last days. About another
    week: that week, when it was kept. A name two places of one district share does not say whose week it is."""
    alone = {(p["name"], p["district"]): p for p in places if p["same"] == 1}
    now = until >= today - timedelta(days=1) and since >= today - WEEK - timedelta(days=1)
    if not alone or not (now or timedelta(days=6) <= until - since <= timedelta(days=8)):
        return {}
    rows = await conn.fetch(
        f"SELECT admin_name, parent_name, week_start, {', '.join(_columns())}, valid_pixels FROM agri_indices_cache "
        "WHERE admin_level = $1 AND admin_name = ANY($2::text[]) AND CASE WHEN $3 THEN computed_at >= now() - make_interval(days => $4) "
        "AND (ndvi_mean IS NOT NULL OR computed_at >= now() - make_interval(hours => $5)) ELSE week_start = $6 END "
        "ORDER BY (ndvi_mean IS NULL), computed_at DESC",  # a week with values before a later one that was too cloudy to tell
        level, [name for name, _ in alone], now, KEPT_DAYS, TOO_CLOUDY_HOURS, since)
    found: dict[Any, Any] = {}
    for row in rows:
        place = alone.get((row["admin_name"], row["parent_name"]))
        if place is not None:
            found.setdefault(place["key"], row)
    return found


async def _keep(conn: asyncpg.Connection | BorrowingConnection, level: str, place: Any, since: date, figures: dict[str, Any]) -> None:
    columns = ["admin_level", "admin_name", "parent_name", "week_start", *_columns(), "valid_pixels"]
    values = [level, place["name"], place["district"], since, *(figures[c] for c in _columns()), figures["valid_pixels"]]
    try:
        await conn.execute(f"INSERT INTO agri_indices_cache ({', '.join(columns)}) VALUES ({', '.join(f'${n + 1}' for n in range(len(columns)))})", *values)
    except (asyncpg.PostgresError, OSError) as e:  # the answer stands; the next question reads the place again
        logger.warning("Indices of %s could not be kept: %s", _said(place), e)


async def of_places(conn: asyncpg.Connection | BorrowingConnection, level: str, name: Optional[str], district: Optional[str],
                    since: Optional[date], until: Optional[date]) -> Found:
    """The indices of every place whose name holds `name`, in districts whose name holds `district`; the last seven days unless
    others are asked for."""
    at, today = LEVELS[level], date.today()
    until = until or today
    since = since or until - WEEK
    if since > until:
        raise ValueError("The first day asked for comes after the last one.")
    rows = await conn.fetch(
        f"SELECT {at.key} AS key, {at.name} AS name, {at.district or 'NULL::text'} AS district, ST_AsGeoJSON(geom) AS geom, "
        "ST_XMin(geom) AS west, ST_YMin(geom) AS south, ST_XMax(geom) AS east, ST_YMax(geom) AS north, count(*) OVER () AS places, "
        f"count(*) OVER (PARTITION BY {at.name}, {at.district or 'NULL::text'}) AS same FROM {at.table} "
        f"WHERE ($1::text IS NULL OR {at.name} ILIKE '%' || $1 || '%') AND ($2::text IS NULL OR {at.district or at.name} ILIKE '%' || $2 || '%') "
        f"ORDER BY {at.name}, {at.key} LIMIT {MOST_PLACES}", name or None, district or None)
    found = Found(places=rows[0]["places"] if rows else 0)
    kept = await _kept(conn, level, rows, since, until, today)
    for place in rows:
        if row := kept.get(place["key"]):
            figures = {column: row[column] for column in (*_columns(), "valid_pixels")}
            found.rows.append(_row(place, row["week_start"], row["week_start"] + WEEK, "kept", figures))
    found.kept = len(found.rows)

    about_now = until >= today - timedelta(days=1) and until - since == WEEK
    live = await satellite_live.read_places([p for p in rows if p["key"] not in kept], since.isoformat(), until.isoformat(), MOST_READ, DEADLINE_S)
    found.not_read = [_said(p) for p in live.not_read]
    found.failed = {_said(p): why for p, why in live.failed}
    for place, stats in live.read:
        if not stats.get("intervals"):
            found.nothing_seen.append(_said(place))
            continue
        # As the nightly job: a few gaps in the cloud do not describe a place, and this answer is kept for others.
        known = stats.get("clear_share", 1.0) >= NDVI_MIN_CLEAR
        figures = {}
        for index in AGRI_INDICES:
            figures[f"{index}_mean"], figures[f"{index}_std"] = over_scenes(stats, index) if known else (None, None)
        figures["valid_pixels"] = sum(one["ndvi"].get("valid_pixels", 0) for one in stats["intervals"] if "ndvi" in one)
        found.rows.append(_row(place, since, until, stats.get("backend", "satellite"), figures))
        if about_now and place["same"] == 1:  # a kept week answers questions about now: another week, or another place, must not
            await _keep(conn, level, place, since, figures)
    found.rows.sort(key=lambda row: (row["name"], str(row["key"])))
    drawn = {row["key"] for row in found.rows if row["ndvi_mean"] is not None}
    edges = [(p["west"], p["south"], p["east"], p["north"]) for p in rows if p["key"] in drawn]
    if edges:
        west, south, east, north = zip(*edges)
        found.bounds = [min(west), min(south), max(east), max(north)]
    return found


def drawing(level: str, rows: Iterable[dict[str, Any]]) -> str:
    """The query behind the layer: these places with their figures, each by its own key. An index not measured is null, never 0; the
    type is named for a column that is null throughout."""
    at = LEVELS[level]
    values = ",".join("({},{})".format("'" + str(row["key"]).replace("'", "''") + "'", ",".join(
        "NULL::float8" if row[f"{index}_mean"] is None else f"{float(row[f'{index}_mean'])}::float8" for index in AGRI_INDICES)) for row in rows)
    return (f"SELECT ROW_NUMBER() OVER() AS id, d.{at.name} AS name, {', '.join(f'v.{index}' for index in AGRI_INDICES)}, d.geom "
            f"FROM {at.table} d JOIN (VALUES {values}) AS v(key,{','.join(AGRI_INDICES)}) ON d.{at.key}::text = v.key")

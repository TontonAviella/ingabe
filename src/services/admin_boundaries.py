"""Shared Rwanda admin boundary geometry lookup with LRU caching.

Canonical source for looking up GeoJSON geometries from PostGIS admin
boundary tables.  Used by worldcover_router, rwanda_routes, and any
other module that needs admin boundary geometries.
"""

import difflib
import json
import logging
import re

import asyncpg
from collections import OrderedDict
from datetime import date
from typing import Any, NamedTuple, Optional

from src.database.pool import get_async_read_connection
from src.services import registered_parcels

logger = logging.getLogger(__name__)

# Rwanda's 30 districts (official names).
RWANDA_DISTRICTS = [
    "Bugesera", "Gatsibo", "Kayonza", "Kirehe", "Ngoma", "Nyagatare",
    "Rwamagana", "Gasabo", "Kicukiro", "Nyarugenge", "Burera", "Gakenke",
    "Gicumbi", "Musanze", "Rulindo", "Gisagara", "Huye", "Kamonyi",
    "Muhanga", "Nyamagabe", "Nyanza", "Nyaruguru", "Ruhango",
    "Karongi", "Ngororero", "Nyabihu", "Nyamasheke", "Rubavu",
    "Rutsiro", "Rusizi",
]

# Admin level → (table_name, column_name)
_ADMIN_LEVELS = {
    "village": ("rwanda_village_boundaries", "village_name"),
    "cell": ("rwanda_cell_boundaries", "cell_name"),
    "sector": ("rwanda_sector_boundaries", "sector_name"),
    "district": ("rwanda_district_boundaries", "district"),
}

_READ_FROM = re.compile(r"\b(?:from|join)[\s(]+([\w.\"]+)", re.IGNORECASE)
_INNERMOST = re.compile(r"\(([^()]*)\)")
# "FROM a, b", also "FROM a JOIN c ON ..., b": b is read where nothing looks for it
_READS_A_LIST = re.compile(r"\bfrom\b(?:(?!\b(?:where|group|order|having|limit|union|window|offset)\b)[^,])*,", re.IGNORECASE)
_HARD_TO_READ = re.compile(r"--|/\*|\btable\b", re.IGNORECASE)  # a remark can stand between FROM and the table; TABLE reads one alone


def reads_only_borders(query: Optional[str]) -> bool:
    """Whether a layer's query reads Rwanda's borders and nothing else. They stay where they were when the layer was made, so the
    box kept with it holds all of them; any other table may have grown since."""
    if not query or _HARD_TO_READ.search(query):
        return False
    read = {table.replace('"', "").rsplit(".", 1)[-1].lower() for table in _READ_FROM.findall(query)} - {"select", "values"}
    parts, rest = [], query
    while inner := _INNERMOST.findall(rest):  # each pair of brackets on its own, so that a comma inside one is not the list's
        parts, rest = parts + inner, _INNERMOST.sub(" ", rest)
    return bool(read) and read <= {table for table, _ in _ADMIN_LEVELS.values()} and not any(_READS_A_LIST.search(p) for p in [*parts, rest])


# Priority order: most specific first
_ADMIN_PRIORITY = ("village", "cell", "sector", "district")

# Bounded LRU cache for geometry lookups
_CACHE_MAX = 2000
_cache: OrderedDict[str, dict] = OrderedDict()


def _resolve_admin_level(
    district: Optional[str] = None,
    sector: Optional[str] = None,
    cell: Optional[str] = None,
    village: Optional[str] = None,
) -> Optional[tuple[str, str]]:
    """Resolve which admin level to query.

    Returns (level, name) tuple or None if no filter specified.
    Priority: village > cell > sector > district.
    """
    values = {"village": village, "cell": cell, "sector": sector, "district": district}
    for level in _ADMIN_PRIORITY:
        if values[level]:
            return level, values[level]
    return None


async def resolve_admin_geometry(
    district: Optional[str] = None,
    sector: Optional[str] = None,
    cell: Optional[str] = None,
    village: Optional[str] = None,
    *,
    parcel: Optional[str] = None,
    conn=None,
) -> dict:
    """The one Rwanda admin unit asked for, with its GeoJSON geometry (read on `conn`, else a read connection); with `parcel`, a
    number of the land register, that registered parcel, the level below the village (registered_parcels.unit).

    The smallest level given is the unit; the larger ones given are its parents, and it must lie
    inside them: 286 cell names, 30 sector names and 1,814 village names are shared by several
    units, so a name alone may be several places. Same answer as resolve_admin_boundary
    ("success", "ambiguous", "not_found", "error"); "success" adds "geometry". A name that is several
    places is never guessed.
    """
    if parcel:
        return await registered_parcels.unit(parcel, date.today())
    resolved = _resolve_admin_level(district, sector, cell, village)
    if resolved is None:
        return {"status": "error", "error": "No place given."}
    level, name = resolved
    given = {"district": district, "sector": sector, "cell": cell}
    parents = {key: value for key, value in given.items()
               if value and _SIZE_ORDER.index(key) > _SIZE_ORDER.index(level)}
    cache_key = json.dumps([level, name.lower(), sorted((k, v.lower()) for k, v in parents.items())])

    if cache_key in _cache:
        _cache.move_to_end(cache_key)
        return dict(_cache[cache_key])

    if conn is None:
        async with get_async_read_connection() as read_conn:  # no user: public maps of the country
            return await resolve_admin_geometry(district, sector, cell, village, conn=read_conn)
    result = await resolve_admin_boundary(conn, {"admin_level": level, "name": name, **parents})
    if result.get("status") != "success":
        return result
    row = await conn.fetchrow(f"SELECT ST_AsGeoJSON(ST_Union(geom))::text FROM ({result['query']}) q")
    if not (row and row[0]):
        return {"status": "not_found", "admin_level": level, "admin_name": name}
    unit = {**result, "geometry": json.loads(row[0])}
    _cache[cache_key] = unit
    if len(_cache) > _CACHE_MAX:
        _cache.popitem(last=False)
    return dict(unit)


# What one unit is kept by: its level and its names from the largest down, "cell:Karongi:Ruganda:Kivumu". No name of the 17,409
# units holds a colon (2026-12-24), and those names together are one place. A parcel's number says by itself where it lies.
_CODE_PARTS = {"district": ("district",), "sector": ("district", "sector"), "cell": ("district", "sector", "cell"),
               "village": ("district", "sector", "cell", "village"), "parcel": ("parcel",)}


def unit_code(level: str, name: str, within: dict[str, str]) -> str:
    names = {**within, level: name}
    return ":".join((level, *(names[part] for part in _CODE_PARTS[level])))


def unit_names(code: str) -> Optional[dict[str, str]]:
    """The names in a unit_code, as resolve_admin_geometry takes them; None for anything else."""
    level, *names = code.split(":")
    parts = _CODE_PARTS.get(level, ())
    return dict(zip(parts, names)) if parts and len(names) == len(parts) and all(names) else None


async def lookup_admin_geometry(
    district: Optional[str] = None,
    sector: Optional[str] = None,
    cell: Optional[str] = None,
    village: Optional[str] = None,
) -> Optional[dict]:
    """GeoJSON geometry of the one admin unit asked for (see resolve_admin_geometry), or None when it
    is not exactly one place or the lookup failed (logged)."""
    try:
        result = await resolve_admin_geometry(district, sector, cell, village)
    except Exception as e:
        logger.warning("Admin geometry lookup failed for %s/%s/%s/%s: %s", district, sector, cell, village, e)
        return None
    return result["geometry"] if result.get("status") == "success" else None


# Map outlines per level: (table, id column, name column, parent columns).
_OUTLINE_SPEC = {
    "district": ("rwanda_district_boundaries", "district", "district", ()),
    "sector": ("rwanda_sector_boundaries", "sector_id", "sector_name", ("district_name",)),
    "cell": ("rwanda_cell_boundaries", "cell_id", "cell_name", ("sector_name", "district_name")),
    "village": ("rwanda_village_boundaries", "village_id", "village_name",
                ("cell_name", "sector_name", "district_name")),
}
# Simplification tolerance (degrees, ~1 m per 0.00001): coarse enough to keep
# responses small, fine enough that a unit's outline stays recognisable.
_OUTLINE_TOLERANCE = {"district": 0.002, "sector": 0.0008, "cell": 0.0003, "village": 0.0001}
OUTLINE_LIMIT = 4000


async def admin_outlines(conn, level: str, bbox: Optional[tuple[float, float, float, float]]) -> dict:
    """Outlines of every ``level`` unit intersecting ``bbox`` (west, south, east, north).

    Sectors, cells and villages need a bbox; at most OUTLINE_LIMIT units are
    returned and ``truncated`` says when more were cut.
    """
    if level not in _OUTLINE_SPEC:
        raise ValueError(f"level must be one of {', '.join(_OUTLINE_SPEC)}")
    if bbox is None and level != "district":
        raise ValueError(f"a bbox is needed for {level} outlines")
    table, id_col, name_col, parents = _OUTLINE_SPEC[level]
    parent_sql = "".join(f", {p}" for p in parents)
    where = "WHERE geom && ST_MakeEnvelope($1, $2, $3, $4, 4326)" if bbox else ""
    rows = await conn.fetch(
        f"SELECT {id_col}::text AS id, {name_col} AS name{parent_sql}, "
        f"ST_AsGeoJSON(ST_SimplifyPreserveTopology(geom, {_OUTLINE_TOLERANCE[level]}), 5) AS geometry "
        f"FROM {table} {where} ORDER BY {id_col} LIMIT {OUTLINE_LIMIT + 1}",
        *(bbox or ()),
    )
    features = [
        {
            "type": "Feature",
            "geometry": json.loads(r["geometry"]),
            "properties": {"id": r["id"], "name": r["name"], "level": level,
                           **{p.removesuffix("_name"): r[p] for p in parents}},
        }
        for r in rows[:OUTLINE_LIMIT] if r["geometry"]
    ]
    return {"type": "FeatureCollection", "level": level,
            "truncated": len(rows) > OUTLINE_LIMIT, "features": features}


# Listing units: level -> (table, name column, parent columns from nearest to farthest).
_LIST_SPEC = {
    "district": ("rwanda_district_boundaries", "district", ()),
    "sector": ("rwanda_sector_boundaries", "sector_name", ("district_name",)),
    "cell": ("rwanda_cell_boundaries", "cell_name", ("sector_name", "district_name")),
    "village": ("rwanda_village_boundaries", "village_name",
                ("cell_name", "sector_name", "district_name")),
}
LIST_LIMIT = 1000


async def list_admin_units(
    conn, level: str, *, district: str = "", sector: str = "", cell: str = ""
) -> dict:
    """The ``level`` units inside the named parents, with an exact count.

    Parent names match case-insensitively. Each row is one boundary polygon, so
    a name the source data repeats is listed (and counted) twice. Raises
    ValueError, with a message the model can act on, when no parent is given,
    a parent name is unknown (with close matches) or a sector/cell name exists
    in more than one place.
    """
    if level not in _LIST_SPEC:
        raise ValueError(f"level must be one of {', '.join(_LIST_SPEC)}")
    table, name_col, parent_cols = _LIST_SPEC[level]
    given = {
        col: value.strip()
        for col, value in (("district_name", district), ("sector_name", sector), ("cell_name", cell))
        if col in parent_cols and value and value.strip()
    }
    if parent_cols and not given:
        raise ValueError(f"name the district (or sector or cell) whose {level}s to list")

    where = " AND ".join(f"lower({col}) = lower(${i})" for i, col in enumerate(given, 1))
    params = list(given.values())
    within: dict[str, str] = {}
    if given:
        # The most specific named parent must be one place, not a name shared by several.
        nearest, place_cols, places = await _nearest_parent_places(conn, table, parent_cols, given)
        if not places:
            raise ValueError(await _unknown_parent_message(conn, level, given))
        if len(places) > 1:
            options = "; ".join(", ".join(r[c] for c in place_cols) for r in places)
            label = nearest.removesuffix("_name")
            raise ValueError(
                f"{label} {given[nearest]!r} exists in more than one place ({options}); "
                f"name its district too"
            )
        within = {c.removesuffix("_name"): places[0][c] for c in place_cols}
        detail_cols = parent_cols[:parent_cols.index(nearest)]
    else:
        detail_cols = ()

    where_sql = f"WHERE {where}" if where else ""
    count = await conn.fetchval(f"SELECT count(*) FROM {table} {where_sql}", *params)
    columns = ", ".join((name_col, *detail_cols))
    rows = await conn.fetch(
        f"SELECT {columns} FROM {table} {where_sql} "
        f"ORDER BY {', '.join((*reversed(detail_cols), name_col))} LIMIT {LIST_LIMIT}",
        *params,
    )
    units = [
        {"name": r[name_col], **{c.removesuffix("_name"): r[c] for c in detail_cols}}
        for r in rows
    ]
    return {"level": level, "within": within, "count": count, "units": units,
            "truncated": count > len(units)}


async def _nearest_parent_places(
    conn, table: str, parent_cols: tuple[str, ...], given: dict[str, str]
) -> tuple[str, tuple[str, ...], list]:
    """The places in `table` that the named parents pick out: the most specific named parent column,
    it and the columns above it, and their distinct values. More than one place means the name is shared."""
    where = " AND ".join(f"lower({col}) = lower(${i})" for i, col in enumerate(given, 1))
    nearest = next(col for col in parent_cols if col in given)
    place_cols = parent_cols[parent_cols.index(nearest):]
    places = await conn.fetch(
        f"SELECT DISTINCT {', '.join(place_cols)} FROM {table} WHERE {where}", *given.values()
    )
    return nearest, place_cols, places


async def _close_names(
    conn, table: str, name_col: str, value: str, *, cutoff: float = 0.6, within: Optional[dict[str, str]] = None
) -> list[str]:
    """Up to three real names in `table` closest to `value` (a misspelling), `within` the parents given by column."""
    where = " AND ".join(f"lower({col}) = lower(${i})" for i, col in enumerate(within or {}, 1)) or "TRUE"
    rows = await conn.fetch(f"SELECT DISTINCT {name_col} FROM {table} WHERE {where}", *(within or {}).values())
    by_lower = {r[0].lower(): r[0] for r in rows if r[0]}
    return [by_lower[m] for m in difflib.get_close_matches(value.lower(), list(by_lower), n=3, cutoff=cutoff)]


async def _unknown_parent_message(conn, level: str, given: dict[str, str]) -> str:
    """Say which named parent does not exist (with the closest real names), or
    where the most specific one really is when the names do not fit together."""
    for col, value in given.items():
        label = col.removesuffix("_name")
        table, name_col, _ = _LIST_SPEC[label]
        exists = await conn.fetchval(
            f"SELECT 1 FROM {table} WHERE lower({name_col}) = lower($1) LIMIT 1", value
        )
        if not exists:
            close = await _close_names(conn, table, name_col, value)
            hint = f"; did you mean {', '.join(close)}?" if close else ""
            return f"no {label} named {value!r}{hint}"
    nearest = next((c for c in ("cell_name", "sector_name") if c in given), None)
    if nearest is None:
        return f"no {level}s are recorded for district {given['district_name']!r}"
    label = nearest.removesuffix("_name")
    table, name_col, parents = _LIST_SPEC[label]
    rows = await conn.fetch(
        f"SELECT DISTINCT {', '.join(parents)} FROM {table} WHERE lower({name_col}) = lower($1)",
        given[nearest],
    )
    places = "; ".join(", ".join(r[c] for c in parents) for r in rows)
    return f"{label} {given[nearest]!r} is not in the place named; it is in: {places}"


async def districts_in(conn, bbox: tuple[float, float, float, float]) -> list[str]:
    """The districts that a box (west, south, east, north) lies in, by name: two or more on a border."""
    rows = await conn.fetch("SELECT district FROM rwanda_district_boundaries "
                            "WHERE ST_Intersects(geom, ST_MakeEnvelope($1, $2, $3, $4, 4326)) ORDER BY district", *bbox)
    return [r["district"] for r in rows]


async def units_per_district(conn) -> dict[str, dict[str, int]]:
    """How many sectors, cells and villages each district has, keyed by lower-case name."""
    counts: dict[str, dict[str, int]] = {}
    for level in ("sector", "cell", "village"):
        table = _OUTLINE_SPEC[level][0]
        for r in await conn.fetch(f"SELECT lower(district_name) AS d, count(*) AS n FROM {table} GROUP BY 1"):
            counts.setdefault(r["d"], {})[level] = r["n"]
    return counts


def _admin_sql_literal(value: object) -> str:
    return "'" + str(value).replace("'", "''") + "'"


# Levels a single unit can be shown at: (table, name column, parent columns nearest first).
_SHOW_SPEC = {"province": ("rwanda_province_boundaries", "province", ()), **_LIST_SPEC}
ALL_UNITS = frozenset({"*", "all"})
_SIZE_ORDER = ("village", "cell", "sector", "district", "province")


def _place(row, cols: tuple[str, ...]) -> dict[str, str]:
    """{"name": ..., "district": ..., ...} for a row of `cols` (name column first)."""
    return {"name": row[cols[0]], **{c.removesuffix("_name"): row[c] for c in cols[1:]}}


async def resolve_admin_boundary(
    conn,
    args: dict[str, object],
) -> dict[str, object]:
    """Resolve a request to show one Rwanda admin unit, or every unit of a level inside one parent.

    `args`: admin_level (province|district|sector|cell|village|auto), name ("*" or "all" for every
    unit), and optional district / sector / cell parents. Only what was asked is delivered:

    - "success": exactly one unit (or the units inside exactly one parent place), with the PostGIS
      `query` that draws it, its `bounds` and `within` (its parents);
    - "ambiguous": the name, or the parent of "all units in", is several places; no query, the
      `candidates` say where each one is;
    - "not_found": no such unit (where the parents say); `error` says why, with close spellings
      or where units of that name really are;
    - "error": a missing name or an unknown level.
    """
    requested_level = str(args.get("admin_level") or "auto").strip().lower()
    name = str(args.get("name") or "").strip()
    if not name:
        return {"status": "error", "error": "Missing boundary name."}
    given = {
        f"{key}_name": str(args[key]).strip()
        for key in ("district", "sector", "cell")
        if args.get(key) and str(args[key]).strip()
    }
    if requested_level == "auto":
        # A unit named "in" a parent is smaller than that parent: "Murambi in Rangiro sector" is a cell or village.
        smallest_parent = min((_SIZE_ORDER.index(col.removesuffix("_name")) for col in given), default=len(_SIZE_ORDER))
        levels = [level for level in _SHOW_SPEC if _SIZE_ORDER.index(level) < smallest_parent]
    else:
        levels = [requested_level]
    if not levels or not all(level in _SHOW_SPEC for level in levels):
        return {"status": "error", "error": f"Unknown admin level {requested_level!r}."}

    for level in levels:
        result = await _resolve_at_level(conn, level, name, given)
        if result["status"] != "not_found":
            return result
    return {
        "status": "not_found",
        "admin_level": requested_level,
        "admin_name": name,
        "error": await _not_found_message(conn, levels, name, given),
    }


async def one_place(conn, args: dict[str, object]) -> dict[str, Any]:
    """The one unit that `args` names (as for resolve_admin_boundary): `said` ("Gahondo cell, Busasamana sector, Nyanza district"),
    `level`, `name`, `within` (its parents), `bounds`, its `outline` (GeoJSON) and its `centre` (lat, lon). Raises ValueError, in words that say what to ask,
    when there is no such unit or the name is several places: until 2027-01-01 the first one found was taken without a word."""
    found = await resolve_admin_boundary(conn, args)
    if found["status"] == "ambiguous":
        raise ValueError(f"{_what_it_is(found)}. Ask which one is meant, and name what it lies in.")
    if found["status"] != "success":
        raise ValueError(str(found["error"]))
    row = await conn.fetchrow(
        f"SELECT ST_AsGeoJSON(geom) AS outline, ST_Y(ST_Centroid(geom)) AS lat, ST_X(ST_Centroid(geom)) AS lon FROM ({found['query']}) AS place")
    return {"said": _what_it_is(found), "level": found["admin_level"], "name": found["admin_name"], "within": found["within"],
            "bounds": found["bounds"], "outline": json.loads(row["outline"]), "centre": (float(row["lat"]), float(row["lon"]))}


async def _resolve_at_level(conn, level: str, name: str, given: dict[str, str]) -> dict[str, object]:
    table, name_col, parent_cols = _SHOW_SPEC[level]
    cols = (name_col, *parent_cols)
    parents = {col: value for col, value in given.items() if col in parent_cols}
    all_units = name.lower() in ALL_UNITS

    if all_units and parents:
        # "the cells of Busasamana": the parent must be one place, not every place of that name.
        nearest, place_cols, places = await _nearest_parent_places(conn, table, parent_cols, parents)
        if not places:
            return {"status": "not_found", "admin_level": level}
        if len(places) > 1:
            parent_level = nearest.removesuffix("_name")
            return {
                "status": "ambiguous",
                "admin_level": parent_level,
                "admin_name": places[0][nearest],
                "units_of": level,
                "match_count": len(places),
                "candidates": [_place(row, place_cols) for row in places],
            }

    filters: list[str] = []
    params: list[object] = []
    if not all_units:
        params.append(name)
        filters.append(f"lower({name_col}) = lower(${len(params)})")
    for col, value in parents.items():
        params.append(value)
        filters.append(f"lower({col}) = lower(${len(params)})")
    where = " AND ".join(filters) or "TRUE"
    try:
        rows = await conn.fetch(
            f"""
            SELECT {', '.join(cols)},
                   ST_XMin(ST_Extent(geom)) AS xmin, ST_YMin(ST_Extent(geom)) AS ymin,
                   ST_XMax(ST_Extent(geom)) AS xmax, ST_YMax(ST_Extent(geom)) AS ymax,
                   COUNT(*) OVER() AS match_count
            FROM {table}
            WHERE {where}
            GROUP BY {', '.join(cols)}
            ORDER BY {', '.join(cols)}
            LIMIT 12
            """,
            *params,
        )
    except asyncpg.exceptions.UndefinedTableError:
        logger.warning("Admin boundary table missing: %s", table)
        return {"status": "not_found", "admin_level": level}
    if not rows:
        return {"status": "not_found", "admin_level": level}
    total = int(rows[0]["match_count"])

    if not all_units and total > 1:
        # Several units share the name: deliver none of them and say where each one is.
        return {
            "status": "ambiguous",
            "admin_level": level,
            "admin_name": rows[0][name_col],
            "given": {col.removesuffix("_name"): value for col, value in parents.items()},
            "match_count": total,
            "candidates": [_place(row, cols) for row in rows],
        }

    # The layer stores its query as SQL text, so values are inlined as escaped literals.
    sql_filters = [
        f"LOWER({col}) = LOWER({_admin_sql_literal(value)})"
        for col, value in ([(name_col, name)] if not all_units else []) + list(parents.items())
    ]
    query = (
        f"SELECT ROW_NUMBER() OVER()::bigint AS id, {', '.join(cols)}, geom "
        f"FROM {table} WHERE {' AND '.join(sql_filters) or 'TRUE'}"
    )
    if all_units:
        extent = await conn.fetchrow(
            f"""
            SELECT ST_XMin(ST_Extent(geom)) AS xmin, ST_YMin(ST_Extent(geom)) AS ymin,
                   ST_XMax(ST_Extent(geom)) AS xmax, ST_YMax(ST_Extent(geom)) AS ymax
            FROM {table} WHERE {where}
            """,
            *params,
        )
    else:
        extent = rows[0]
    bounds = [float(extent["xmin"]), float(extent["ymin"]), float(extent["xmax"]), float(extent["ymax"])]
    display_name = f"{level.title()} Boundaries" if all_units else str(rows[0][name_col])
    within = (
        {col.removesuffix("_name"): value for col, value in parents.items()}
        if all_units
        else {k: v for k, v in _place(rows[0], cols).items() if k != "name"}
    )
    return {
        "status": "success",
        "admin_level": level,
        "admin_name": display_name,
        "within": within,
        "query": query,
        "bounds": bounds,
        "feature_count": total if all_units else 1,
        "attribute_columns": list(cols),
        "layer_name": display_name if all_units else f"{display_name} {level.title()} Boundary",
    }


def _parents_text(row, parent_cols: tuple[str, ...]) -> str:
    """"Gatare sector, Nyamagabe district" for a row's parent columns."""
    return ", ".join(f"{row[col]} {col.removesuffix('_name')}" for col in parent_cols)


async def _not_found_message(conn, levels: list[str], name: str, given: dict[str, str]) -> str:
    """Why nothing matched: a named parent that does not exist, the places a unit of that name
    really is in, or the closest real names."""
    level_text = " or ".join(levels) if len(levels) < 3 else ", ".join(levels[:-1]) + " or " + levels[-1]
    nowhere = f"There is no Rwanda {level_text} named {name!r}."
    parents = {col: value for col, value in given.items() if col.removesuffix("_name") in _LIST_SPEC}
    if parents:
        for col, value in parents.items():
            table, name_col, _ = _LIST_SPEC[col.removesuffix("_name")]
            if not await conn.fetchval(f"SELECT 1 FROM {table} WHERE lower({name_col}) = lower($1) LIMIT 1", value):
                close = await _close_names(conn, table, name_col, value)
                hint = f" Did you mean {', '.join(close)}?" if close else ""
                return f"There is no {col.removesuffix('_name')} named {value!r} in Rwanda.{hint}"
        if name.lower() not in ALL_UNITS:
            where_text = ", ".join(f"{value} {col.removesuffix('_name')}" for col, value in parents.items())
            elsewhere: list[str] = []
            for level in levels:
                table, name_col, parent_cols = _SHOW_SPEC[level]
                if not parent_cols:
                    continue
                rows = await conn.fetch(
                    f"SELECT DISTINCT {name_col}, {', '.join(parent_cols)} FROM {table} "
                    f"WHERE lower({name_col}) = lower($1) ORDER BY {', '.join(parent_cols)} LIMIT 6",
                    name,
                )
                elsewhere += [f"{row[name_col]} {level} ({_parents_text(row, parent_cols)})" for row in rows]
            nowhere = f"There is no {level_text} named {name!r} in {where_text}."
            if elsewhere:
                return f"{nowhere} Elsewhere: {'; '.join(elsewhere[:6])}{'; ...' if len(elsewhere) > 6 else ''}."
    close: list[str] = []
    for level in levels:
        table, name_col, parent_cols = _SHOW_SPEC[level]
        within = {col: value for col, value in parents.items() if col in parent_cols}
        close += [n for n in await _close_names(conn, table, name_col, name, within=within) if n not in close]
    # The nearest of all levels first: for "Gahondoo" the cell Gahondo, not the sector Muhondo.
    close.sort(key=lambda near: -difflib.SequenceMatcher(None, near.lower(), name.lower()).ratio())
    return nowhere + (f" Did you mean {', '.join(close[:3])}?" if close else "")


# ── A place in a person's own words ──────────────────────────────────
#
# A sentence is read against the register's own names, never cut into a name by guess: "Show me Gahondo from Nyanza on map" was
# looked up as one name, and the answer was "There is no ... named 'Gahondo from Nyanza on map'" (the live site, 2026-12-27).
# The way of GBrain's retrieval reflex (github.com/garrytan/gbrain, MIT, v0.60): exact names only, longest first, what a name
# does not settle is left open, and nothing is said when nothing is named.

# "on my map" says where to show a place, not where it lies.
ON_THE_MAP = re.compile(r"(?i)\b(?:on|onto|in)\s+(?:(?:the|a|my|our|this|your)\s+)?map\b")
# What a drone map or file is called is no place, though it may be named after one: "Murambi field map", Cyampirita_Orthophoto.
_FILE_NAMES = re.compile(r"\"[^\"]*\"|\u201c[^\u201d]*\u201d|\S*_\S*")
# So with a picture, a park or a tower beside its name: "Akagera park", "Lake Kivu", "the Rebero tower".
_OTHER_THINGS = frozenset("map photo orthophoto picture image park forest wetland lake river marsh tower cooperative".split())
_WORD = re.compile(r"[^\W_](?:[^\W_]|['-])*")
_MOST_WORDS = 4  # the longest names of the register: "Nyamata y' Umujyi"
_MOST_NESTED = 4  # a village, its cell, its sector and its district
_LEVEL_WORDS = frozenset(_SIZE_ORDER)
_DISTRICTS_LOWER = frozenset(d.lower() for d in RWANDA_DISTRICTS)
_LIES_IN = frozenset("from in of within inside under at".split())
_SEVERAL = frozenset("and or vs versus with to near between than".split())  # between two names: two places, not one inside the other
# Words of a request to see a place, which name none.
_ASKING = frozenset(
    "show display locate find draw outline map maps put zoom go to where is see view look at take bring me us i we please again the a an "
    "on onto this that want wanna would like love can could you for it its location boundary boundaries "
    "border borders called named now just also rwanda rwandan".split()) | _LIES_IN
# Names of the register that are also everyday words: read as a place only with a capital inside a sentence, or their level beside them.
_ALSO_WORDS = frozenset("bare base hope maya muse peru plage saga sake save site sure triangle".split())


class _Named(NamedTuple):
    name: str  # as the person wrote it
    level: Optional[str]  # the level said beside it: "Gahondo cell", "the cell of Gahondo"
    start: int  # its first word, counted in the sentence
    end: int  # the word after its last
    level_at: Optional[int]  # where its level stands
    sure: bool  # a capital, its level, or a sector or larger: "amahoro" and hundreds of other everyday words are villages


async def _names_in(conn, text: str) -> tuple[list[_Named], list[str]]:
    """The names of the register in `text`, in its order, and its words (lower case)."""
    written = _WORD.findall(text.replace("\u2019", "'"))
    written = [word if len(word) < 3 else word.removesuffix("'s").strip("'-") for word in written]  # "y'" is part of a name
    words = [word.lower() for word in written]
    runs = {" ".join(words[i:i + n]) for n in range(1, _MOST_WORDS + 1) for i in range(len(words) - n + 1)}
    runs = {run for run in runs if run and not all(word in _ASKING or word in _LEVEL_WORDS for word in run.split())}
    if not runs:
        return [], words
    try:
        rows = await conn.fetch(" UNION ".join(
            f"SELECT lower({name_col}) AS name, '{level}' AS level FROM {table} WHERE lower({name_col}) = ANY($1::text[])"
            for level, (table, name_col, _) in _SHOW_SPEC.items()), sorted(runs))
    except asyncpg.exceptions.UndefinedTableError:
        logger.warning("The register of places is not in this database: no place is read in the question")
        return [], words
    known = {row["name"] for row in rows}
    large = {row["name"] for row in rows if row["level"] not in ("cell", "village")}
    named: list[_Named] = []
    said: set[int] = set()  # the level words that belong to a name already
    at = 0
    while at < len(words):
        size = next((n for n in range(min(_MOST_WORDS, len(words) - at), 0, -1) if " ".join(words[at:at + n]) in known), 0)
        if not size:
            at += 1
            continue
        end = at + size
        before = at - 2 if at > 1 and words[at - 1] in ("of", "called", "named") else at - 1
        beside = next((i for i in (before, end) if 0 <= i < len(words) and words[i] in _LEVEL_WORDS and i not in said), None)
        capital = at > 0 and written[at][0].isupper()  # the first word of a sentence has one anyway
        if beside is not None or size > 1 or words[at] not in _ALSO_WORDS or capital:
            sure = beside is not None or capital or " ".join(words[at:end]) in large
            named.append(_Named(" ".join(written[at:end]), None if beside is None else words[beside], at, end, beside, sure))
            said |= {beside} if beside is not None else set()
        at = end
    return named, words


async def _unit_among(conn, unit: _Named, others: list[_Named]) -> Optional[dict[str, object]]:
    """The place called `unit` that lies in all the `others`, as resolve_admin_boundary tells it ("success", or "ambiguous" when
    several do); None when none does. The largest level that has one is meant, as when a name stands alone."""
    for level, (table, name_col, parent_cols) in _SHOW_SPEC.items():
        lies_in = [[f"lower({col})" for col in parent_cols if other.level in (None, col.removesuffix("_name"))] for other in others]
        if (unit.level and unit.level != level) or not all(lies_in):
            continue
        params = [unit.name.lower(), *(other.name.lower() for other in others)]
        filters = [f"lower({name_col}) = $1", *(f"${i} IN ({', '.join(columns)})" for i, columns in enumerate(lies_in, 2))]
        cols = (name_col, *parent_cols)
        rows = await conn.fetch(
            f"SELECT {', '.join(cols)}, COUNT(*) OVER() AS match_count FROM {table} WHERE {' AND '.join(filters)} "
            f"GROUP BY {', '.join(cols)} ORDER BY {', '.join(cols)} LIMIT 12", *params)
        if len(rows) == 1:
            place = _place(rows[0], cols)
            return await resolve_admin_boundary(conn, {"admin_level": level, **place})
        if rows:
            return {"status": "ambiguous", "admin_level": level, "admin_name": rows[0][name_col], "given": {},
                    "match_count": int(rows[0]["match_count"]), "candidates": [_place(row, cols) for row in rows]}
    return None


async def _read_together(conn, named: list[_Named], words: list[str]) -> Optional[dict[str, object]]:
    """The one unit that all the names of a sentence speak of: "Gahondo from Nyanza" is what is called Gahondo and lies in a
    Nyanza. With "from", "in" and the like the first name is the unit; without them any may be, but only one reading may fit."""
    between = [words[a.end:b.start] for a, b in zip(named, named[1:])]
    if len(named) > _MOST_NESTED or any(word in _SEVERAL for gap in between for word in gap):
        return None
    joined = bool(between) and any(word in _LIES_IN for word in between[0])
    if not joined and sum(n.name.lower() in _DISTRICTS_LOWER for n in named) > 1:
        return None  # "Nyanza, Huye": two districts, though a village of Huye is called Nyanza
    units = named[:1] if joined or len(named) == 1 else named
    found = [place for unit in units if (place := await _unit_among(conn, unit, [n for n in named if n is not unit]))]
    return found[0] if len(found) == 1 else None


async def place_asked_for(conn, text: str, args: dict[str, object]) -> Optional[dict[str, object]]:
    """What to answer a request to see a place: `args` is what its wording says (sage_routing), `text` its words, read against the
    register when that does not come out as one place, or left out a place that was named. None when it is not known to be about a
    place at all: only a question that says a level, or a name one letter or two from a real one, may be told that there is no such
    place."""
    name = str(args.get("name") or "")
    known_only_by_name = args.get("admin_level") == "auto"
    if known_only_by_name and name in _ALSO_WORDS and not any(args.get(level) for level in _SIZE_ORDER):
        return None  # "show me site": no place unless written as a name
    found = await resolve_admin_boundary(conn, args)
    named, words = await _names_in(conn, ON_THE_MAP.sub(" ", text))
    told = " ".join(str(value) for value in args.values()).lower()
    all_told = all(n.name.lower() in told for n in named)
    if found["status"] == "success" and all_told:
        return found
    # Every word must be a name, its level or a word of asking: "my village in Nyanza" is not Nyanza.
    taken = {i for n in named for i in (*range(n.start, n.end), n.level_at)}
    whole = bool(named) and name != "*" and all(i in taken or word in _ASKING for i, word in enumerate(words))
    read = await _read_together(conn, named, words) if whole else None
    if found["status"] == "success" or (read and (read["status"] == "success" or found["status"] == "not_found")):
        return read
    if found["status"] == "ambiguous" or not known_only_by_name:
        return found if all_told else None
    like_a_name = len(name.split()) <= 2 and any(
        [await _close_names(conn, table, name_col, name, cutoff=0.8) for table, name_col, _ in _SHOW_SPEC.values()])
    return found if like_a_name else None


async def places_named(conn, text: str, most: int = 3) -> tuple[list[str], list[str]]:
    """The places that a message of a chat names, for Sage to know before she looks anything up: what each is ("Gahondo, Nyanza =
    Gahondo cell, Busasamana sector, Nyanza district"), and their names in lower case. The name of a drone map or a file is none."""
    named, words = await _names_in(conn, _FILE_NAMES.sub(" , ", text))
    named = [n for n in named if not _OTHER_THINGS.intersection((*words[max(n.start - 1, 0):n.start], *words[n.end:n.end + 1]))
             and words[n.end:n.end + 2] != ["field", "map"]]
    together = await _read_together(conn, named, words) if len(named) > 1 else None
    if together:
        return [f"{', '.join(n.name for n in named)} = {_what_it_is(together)}"], [n.name.lower() for n in named]
    sure = list({n.name.lower(): n for n in named if n.sure}.values())[:most]
    told = [f"{n.name} = {_what_it_is(place)}" for n in sure if (place := await _unit_among(conn, n, []))]
    return told, [n.name.lower() for n in sure]


def _what_it_is(place: dict[str, object]) -> str:
    level, name = str(place["admin_level"]), str(place["admin_name"])
    if place["status"] == "ambiguous":
        candidates = place["candidates"]
        assert isinstance(candidates, list)
        shown = "; ".join(", ".join(f"{c[p]} {p}" for p in _SIZE_ORDER if c.get(p)) or str(c["name"]) for c in candidates[:4])
        return f"{place['match_count']} {level}s are called {name}: {shown}{'; ...' if len(candidates) > 4 else ''}"
    within = place.get("within")
    assert isinstance(within, dict)
    unit = name if name.lower().endswith(level) else f"{name} {level}"
    return ", ".join([unit, *(f"{within[p]} {p}" for p in _SIZE_ORDER if within.get(p))])

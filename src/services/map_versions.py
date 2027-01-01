"""A map's versions and the layers on them. Every change of which layers a map shows goes through here.

Adding or removing a layer makes a new version, so two windows, or a window and Sage, change one map at the same moment. Each
read the list, changed it and wrote it back, and the later one wiped what the earlier had added (2027-01-01: in 300 of 300 pairs
at the same moment, and in 30 of 30 when two windows started from one version). Three rules hold now:

* one change at a time in one project (a lock that ends with the transaction);
* a new version is made from the newest one, whichever the window had open;
* what is added to or taken off a version is added to or taken off the versions made from it meanwhile.
"""

from __future__ import annotations

from typing import Any, Callable, Optional, Sequence


async def lock(conn: Any, project_id: str) -> None:
    """Waits until nobody else changes this project's versions, and holds that until the transaction ends. What is read
    after it, in a new statement, is the newest."""
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", f"map_versions:{project_id}")


async def newest(conn: Any, project_id: str, otherwise: str) -> str:
    """The version people are shown when they open the project; `otherwise` when the project lists none that is left."""
    return await conn.fetchval(
        """
        SELECT m.id FROM user_mundiai_projects p, unnest(p.maps) WITH ORDINALITY AS listed(id, place)
        JOIN user_mundiai_maps m ON m.id = listed.id AND m.soft_deleted_at IS NULL
        WHERE p.id = $1 AND m.project_id = p.id ORDER BY place DESC LIMIT 1
        """,
        project_id,
    ) or otherwise


def put_on(layers: Sequence[Optional[str]], layer_id: str, before: Optional[Sequence[Optional[str]]]) -> list[str]:
    """A map's layers with this one on it. Where the version of the map before had it, it goes back to its place, so
    taking a layer off and putting it back leaves what is drawn over what as it was; a new one goes last, on top."""
    rest = [one for one in layers if one and one != layer_id]
    had = list(before or [])
    if layer_id not in had:
        return [*rest, layer_id]
    under = [one for one in had[: had.index(layer_id)] if one in rest]
    at = rest.index(under[-1]) + 1 if under else 0
    return [*rest[:at], layer_id, *rest[at:]]


# A version of a map and every version made from it since; $1 the version, $2 its project.
_WITH_LATER = """
            WITH RECURSIVE later AS (
                SELECT id FROM user_mundiai_maps WHERE id = $1
                UNION SELECT m.id FROM user_mundiai_maps m JOIN later ON m.parent_map_id = later.id WHERE m.project_id = $2
            )
"""


async def _change(conn: Any, map_id: str, change: Callable[[list[str]], list[str]]) -> bool:
    """Changes the layers of a version and of every version made from it. False when there is no such map."""
    async with conn.transaction():
        project_id = await conn.fetchval("SELECT project_id FROM user_mundiai_maps WHERE id = $1", map_id)
        if project_id is None:
            return False
        await lock(conn, project_id)
        rows = await conn.fetch(
            f"{_WITH_LATER} SELECT m.id, m.layers FROM user_mundiai_maps m JOIN later USING (id)",
            map_id, project_id,
        )
        for row in rows:
            now = [one for one in row["layers"] or [] if one]
            then = change(now)
            if then != now:
                await conn.execute("UPDATE user_mundiai_maps SET layers = $1, last_edited = CURRENT_TIMESTAMP WHERE id = $2",
                                   then, row["id"])
        return bool(rows)


async def set_basemap(conn: Any, map_id: str, basemap: str) -> bool:
    """The picture under a map, also on the versions made from it meanwhile: a window that had an older version open changed only that
    one until 2027-01-01, and its next load showed the picture from before."""
    async with conn.transaction():
        project_id = await conn.fetchval("SELECT project_id FROM user_mundiai_maps WHERE id = $1", map_id)
        if project_id is None:
            return False
        await lock(conn, project_id)
        await conn.execute(f"{_WITH_LATER} UPDATE user_mundiai_maps SET basemap = $3, last_edited = CURRENT_TIMESTAMP FROM later "
                           "WHERE user_mundiai_maps.id = later.id", map_id, project_id, basemap)
    return True


async def add_layers(conn: Any, map_id: str, layer_ids: Sequence[str], *, instead_of: Sequence[str] = ()) -> bool:
    """New layers on a map, on top, each with the style it has on this version. `instead_of`: layers they take the place of."""
    added = await _change(conn, map_id, lambda now: [
        *(one for one in now if one not in instead_of), *(one for one in layer_ids if one not in now)])
    if added:
        await conn.execute(
            """
            INSERT INTO map_layer_styles (map_id, layer_id, style_id)
            SELECT m.id, s.layer_id, s.style_id FROM map_layer_styles s, user_mundiai_maps m
            WHERE s.map_id = $1 AND s.layer_id = ANY($2::text[]) AND m.id <> $1 AND s.layer_id = ANY(m.layers)
              AND m.project_id = (SELECT project_id FROM user_mundiai_maps WHERE id = $1)
            ON CONFLICT DO NOTHING
            """,
            map_id, list(layer_ids),
        )
    return added


async def put_back(conn: Any, map_id: str, layer_id: str) -> bool:
    """A layer that exists already on a map: where the version before had it, else on top."""
    before = await conn.fetchval(
        "SELECT b.layers FROM user_mundiai_maps m JOIN user_mundiai_maps b ON b.id = m.parent_map_id WHERE m.id = $1", map_id)
    return await _change(conn, map_id, lambda now: now if layer_id in now else put_on(now, layer_id, before))


async def take_off(conn: Any, map_id: str, layer_id: str) -> bool:
    """A layer off a map. Versions from before keep it."""
    return await _change(conn, map_id, lambda now: [one for one in now if one != layer_id])

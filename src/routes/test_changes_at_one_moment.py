"""Two changes of one map at the same moment are both there afterwards (src/services/map_versions.py, layer_facts.py)."""

import asyncio
import json
import re
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.dag import ForkReason
from src.database.pool import get_async_db_connection
from src.dependencies import dag
from src.services import layer_facts, map_versions

TAG = uuid.uuid4().hex[:6]


@pytest.fixture
async def farm():
    """A project with one version that shows one photo, and the person who owns it."""
    who, project, first, photo = str(uuid.uuid4()), f"P{uuid.uuid4().hex[:9]}", f"M{uuid.uuid4().hex[:9]}", f"L{uuid.uuid4().hex[:9]}"
    async with get_async_db_connection() as conn:
        await conn.execute("INSERT INTO users (internal_uuid, email) VALUES ($1, $2)", who, f"{project}@example.test")
        await conn.execute("INSERT INTO user_mundiai_projects (id, owner_uuid, maps) VALUES ($1, $2::uuid, ARRAY[$3])", project, who, first)
        await conn.execute("INSERT INTO map_layers (layer_id, owner_uuid, name, type, metadata) VALUES ($1, $2::uuid, 'photo', 'raster', '{}')",
                           photo, who)
        await conn.execute("INSERT INTO user_mundiai_maps (id, project_id, owner_uuid, title, layers) VALUES ($1, $2, $3::uuid, 'm', ARRAY[$4])",
                           first, project, who, photo)
    yield SimpleNamespace(who=who, project=project, first=first, photo=photo,
                          session=SimpleNamespace(get_user_id=lambda: who, get_org_id=lambda: None))
    async with get_async_db_connection() as conn:
        await conn.execute("DELETE FROM map_layer_styles WHERE map_id IN (SELECT id FROM user_mundiai_maps WHERE project_id = $1)", project)
        await conn.execute("DELETE FROM layer_styles WHERE created_by = $1::uuid", who)
        await conn.execute("DELETE FROM user_mundiai_maps WHERE project_id = $1", project)
        await conn.execute("DELETE FROM user_mundiai_projects WHERE id = $1", project)
        await conn.execute("DELETE FROM map_layers WHERE owner_uuid = $1::uuid", who)
        await conn.execute("DELETE FROM users WHERE internal_uuid = $1", who)


async def _newest(farm) -> list[str]:
    async with get_async_db_connection() as conn:
        return list(await conn.fetchval("SELECT layers FROM user_mundiai_maps WHERE id = $1",
                                        await map_versions.newest(conn, farm.project, otherwise=farm.first)) or [])


async def _add(farm, map_id: str, *layers: str) -> None:
    async with get_async_db_connection(user_id=farm.who) as conn:
        await map_versions.add_layers(conn, map_id, layers)


@pytest.mark.anyio
async def test_eight_layers_added_at_once_are_all_there(farm):
    names = [f"L{n}" for n in range(8)]
    await asyncio.gather(*(_add(farm, farm.first, name) for name in names))
    assert sorted(await _newest(farm)) == sorted([farm.photo, *names])


@pytest.mark.anyio
async def test_two_windows_on_one_version_each_add_a_layer(farm):
    """The second window's version was made from the one it had open, without the first window's layer."""
    async def window(name: str) -> None:
        made = await dag.forked_map(farm.first, farm.session, ForkReason.USER_EDIT)
        await _add(farm, str(made.id), name)

    await window("Lone")
    await window("Ltwo")
    assert await _newest(farm) == [farm.photo, "Lone", "Ltwo"]
    await asyncio.gather(*(window(f"Lsame{n}") for n in range(5)))
    assert sorted(await _newest(farm)) == sorted([farm.photo, "Lone", "Ltwo", *(f"Lsame{n}" for n in range(5))])


@pytest.mark.anyio
async def test_the_picture_under_the_map_is_also_on_the_version_made_meanwhile(farm):
    made = await dag.forked_map(farm.first, farm.session, ForkReason.USER_EDIT)
    async with get_async_db_connection(user_id=farm.who) as conn:
        assert await map_versions.set_basemap(conn, farm.first, "hybrid")
        assert not await map_versions.set_basemap(conn, "Mnothere", "hybrid")
    async with get_async_db_connection() as conn:
        under = await conn.fetch("SELECT id, basemap FROM user_mundiai_maps WHERE project_id = $1", farm.project)
    assert {row["id"]: row["basemap"] for row in under} == {farm.first: "hybrid", str(made.id): "hybrid"}


@pytest.mark.anyio
async def test_what_sage_adds_to_an_older_version_is_on_the_newest_with_its_style(farm):
    made = await dag.forked_map(farm.first, farm.session, ForkReason.USER_EDIT)
    layer, style = f"L{uuid.uuid4().hex[:9]}", f"S{uuid.uuid4().hex[:9]}"
    async with get_async_db_connection(user_id=farm.who) as conn:
        await conn.execute("INSERT INTO map_layers (layer_id, owner_uuid, name, type, metadata) VALUES ($1, $2::uuid, 'dots', 'vector', '{}')",
                           layer, farm.who)
        await conn.execute("INSERT INTO layer_styles (style_id, layer_id, style_json, created_by) VALUES ($1, $2, '[]', $3::uuid)",
                           style, layer, farm.who)
        await conn.execute("INSERT INTO map_layer_styles (map_id, layer_id, style_id) VALUES ($1, $2, $3)", farm.first, layer, style)
        await map_versions.add_layers(conn, farm.first, [layer])
        assert await conn.fetchval("SELECT style_id FROM map_layer_styles WHERE map_id = $1 AND layer_id = $2", made.id, layer) == style
    assert await _newest(farm) == [farm.photo, layer]


@pytest.mark.anyio
async def test_an_editors_layer_comes_with_its_look_to_the_version_somebody_else_made(farm):
    made = await dag.forked_map(farm.first, farm.session, ForkReason.USER_EDIT)
    editor, layer, style = str(uuid.uuid4()), f"L{uuid.uuid4().hex[:9]}", f"S{uuid.uuid4().hex[:9]}"
    async with get_async_db_connection() as conn:
        await conn.execute("INSERT INTO users (internal_uuid, email) VALUES ($1, $2)", editor, f"{style}@example.test")
        await conn.execute("UPDATE user_mundiai_projects SET editor_uuids = ARRAY[$2::uuid] WHERE id = $1", farm.project, editor)
    try:
        async with get_async_db_connection(user_id=editor) as conn:
            await conn.execute("INSERT INTO map_layers (layer_id, owner_uuid, name, type, metadata) VALUES ($1, $2::uuid, 'dots', 'vector', '{}')",
                               layer, editor)
            await conn.execute("INSERT INTO layer_styles (style_id, layer_id, style_json, created_by) VALUES ($1, $2, '[]', $3::uuid)",
                               style, layer, editor)
            await conn.execute("INSERT INTO map_layer_styles (map_id, layer_id, style_id) VALUES ($1, $2, $3)", farm.first, layer, style)
            await map_versions.add_layers(conn, farm.first, [layer])
        async with get_async_db_connection() as conn:
            assert await conn.fetchval("SELECT style_id FROM map_layer_styles WHERE map_id = $1 AND layer_id = $2", made.id, layer) == style
    finally:
        async with get_async_db_connection() as conn:
            await conn.execute("DELETE FROM map_layer_styles WHERE layer_id = $1", layer)
            await conn.execute("DELETE FROM layer_styles WHERE style_id = $1", style)
            await conn.execute("DELETE FROM map_layers WHERE layer_id = $1", layer)
            await conn.execute("DELETE FROM users WHERE internal_uuid = $1", editor)


@pytest.mark.anyio
async def test_a_layer_taken_off_while_another_is_added(farm):
    await _add(farm, farm.first, "Lold")
    made = await dag.forked_map(farm.first, farm.session, ForkReason.USER_EDIT)

    async def take_off() -> None:
        async with get_async_db_connection(user_id=farm.who) as conn:
            await map_versions.take_off(conn, str(made.id), "Lold")

    await asyncio.gather(take_off(), _add(farm, str(made.id), "Lnew"))
    assert await _newest(farm) == [farm.photo, "Lnew"]
    async with get_async_db_connection(user_id=farm.who) as conn:
        assert await conn.fetchval("SELECT layers FROM user_mundiai_maps WHERE id = $1", farm.first) == [farm.photo, "Lold"]
        assert await map_versions.put_back(conn, str(made.id), "Lold")
        assert await map_versions.add_layers(conn, "Mnowhere", ["Lx"]) is False
    assert await _newest(farm) == [farm.photo, "Lold", "Lnew"]  # back where it lay


@pytest.mark.anyio
async def test_facts_written_at_one_moment_are_all_kept(farm):
    async def write(n: int) -> None:
        async with get_async_db_connection(user_id=farm.who) as conn:
            await layer_facts.change(conn, farm.photo, {f"fact{n}": n}, ("gone",))

    async with get_async_db_connection(user_id=farm.who) as conn:
        before = await layer_facts.change(conn, farm.photo, {"gone": 1, "kept": {"a": None}})
        quiet = await layer_facts.change(conn, farm.photo, {"note": "x"}, new_version=False)
        assert quiet and before and quiet.last_edited == before.last_edited
    await asyncio.gather(*(write(n) for n in range(8)))
    async with get_async_db_connection(user_id=farm.who) as conn:
        now = json.loads(str(await conn.fetchval("SELECT metadata::text FROM map_layers WHERE layer_id = $1", farm.photo)))
        assert now == {"kept": {"a": None}, "note": "x", **{f"fact{n}": n for n in range(8)}}
        later = await layer_facts.change(conn, farm.photo, {})
        assert later and later.last_edited > before.last_edited
        assert await layer_facts.change(conn, "Lnowhere", {"a": 1}) is None


def test_nobody_else_writes_a_maps_layers_or_all_of_a_layers_facts():
    src = Path(__file__).resolve().parents[1]
    wrong = []
    for path in src.rglob("*.py"):
        if path.name.startswith("test_") or path.name in ("map_versions.py", "layer_facts.py"):
            continue
        text = re.sub(r"\s+", " ", path.read_text())
        wrong += [f"{path.relative_to(src)}: {found}" for found in re.findall(
            r"UPDATE user_mundiai_maps SET layers ?=.{0,40}|UPDATE map_layers SET metadata ?= ?\$.{0,40}", text)]
    assert not wrong, "\n".join(wrong)


@pytest.mark.anyio
async def test_the_strength_somebody_chose_stays_on_the_next_version(farm):
    async with get_async_db_connection(user_id=farm.who) as conn:
        await conn.execute("INSERT INTO layer_paint_overrides (map_id, layer_id, overrides_json) VALUES ($1, $2, $3::jsonb)",
                           farm.first, farm.photo, '{"opacity": 0.4}')
    made = await dag.forked_map(farm.first, farm.session, ForkReason.USER_EDIT)
    async with get_async_db_connection() as conn:
        assert await conn.fetchval("SELECT overrides_json->>'opacity' FROM layer_paint_overrides WHERE map_id = $1 AND layer_id = $2",
                                   made.id, farm.photo) == "0.4"

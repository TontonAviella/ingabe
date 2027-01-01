"""Packing stored maps smaller, at night and by hand: a map keeps its name and its picture, one that changed is left alone,
and the map server lets go of a map before its file changes and after."""
import importlib.util
import uuid
from pathlib import Path

import pytest

from src.services import disk_room, map_packing, map_repacking, raster_engine
from src.services.test_map_packing import drone_map  # noqa: F401 - the fixture
from src.utils import get_async_s3_client, get_bucket_name

_spec = importlib.util.spec_from_file_location("repack_maps", Path(__file__).resolve().parents[2] / "scripts" / "repack_maps.py")
by_hand = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(by_hand)


class Store:
    """Two stored maps of this test's own, and what the map server was told while which file was stored. Opened inside the
    test (`async with`): the storage client belongs to the loop it is made in, and a fixture may run in another."""

    def __init__(self, tag: str, drone_map: str):  # noqa: F811
        self.bucket, self.path, self.map = get_bucket_name(), drone_map, Path(drone_map).read_bytes()
        self.one, self.other = f"cog/layer/{tag}-one.cog.tif", f"cog/layer/{tag}-other.cog.tif"
        self.told: list[tuple[str, bool]] = []  # (map, whether its old file was still there)

    async def __aenter__(self) -> "Store":
        self.s3 = await get_async_s3_client()
        for key in (self.one, self.other):
            await self.s3.upload_file(self.path, self.bucket, key)
        return self

    async def __aexit__(self, *_) -> None:
        for prefix in (map_repacking.MAPS, map_repacking.PACKED):
            for key in await map_repacking.stored(self.s3, self.bucket, prefix):
                await self.s3.delete_object(Bucket=self.bucket, Key=key)

    async def read(self, key: str) -> bytes:
        async with (await self.s3.get_object(Bucket=self.bucket, Key=key))["Body"] as body:
            return await body.read()

    async def let_go(self, key: str) -> None:
        if key in (self.one, self.other):  # not the night's first word, which names no map
            self.told.append((key, await self.read(key) == self.map))


@pytest.fixture
def store(drone_map, monkeypatch):  # noqa: F811
    tag = uuid.uuid4().hex[:8]
    monkeypatch.setattr(map_repacking, "MAPS", f"cog/layer/{tag}-")
    monkeypatch.setattr(map_repacking, "PACKED", f"packed-{tag}/")
    monkeypatch.setattr(map_repacking, "SMALL", 0)
    monkeypatch.setattr(disk_room, "KEEP_FREE", 0)
    monkeypatch.setattr(map_repacking, "QUIET_S", -60)  # the store's clock may be a little ahead of this one
    store = Store(tag, drone_map)
    monkeypatch.setattr(raster_engine, "let_go", store.let_go)
    return store


async def _is_packed(store: Store, key: str, folder: Path) -> bool:
    now = folder / "now.tif"
    now.write_bytes(await store.read(key))
    before = folder / "before.tif"
    before.write_bytes(store.map)
    assert map_packing.same_picture(str(before), str(now))
    return now.stat().st_size < len(store.map)


@pytest.mark.anyio
async def test_by_hand_the_maps_are_packed_beside_and_then_switched(store, tmp_path, capsys):
    async with store:
        assert await by_hand.main(switching=False) == 0
        assert await store.read(store.one) == store.map and store.told == []  # nothing changed yet
        await store.s3.put_object(Bucket=store.bucket, Key=store.other, Body=b"another map since")

        assert await by_hand.main(switching=True) == 0
        assert await _is_packed(store, store.one, tmp_path)
        assert await store.read(store.other) == b"another map since"
        assert not await map_repacking.stored(store.s3, store.bucket, map_repacking.PACKED)  # nothing left beside
        assert store.told == [(store.one, True), (store.one, False)]  # before the file changed, and after


@pytest.mark.anyio
async def test_a_night_packs_the_new_maps_and_the_next_finds_nothing_to_do(store, tmp_path):
    async with store:
        said: list[str] = []
        done = await map_repacking.tonight(said.append)
        assert sorted(done.switched) == [store.one, store.other] and not done.failed and not done.waiting
        assert done.after < done.before == 2 * len(store.map)
        assert await _is_packed(store, store.one, tmp_path) and await _is_packed(store, store.other, tmp_path)

        assert await map_repacking.tonight(said.append) == map_repacking.Packing()


@pytest.mark.anyio
async def test_a_short_night_packs_one_map_and_leaves_the_rest_for_the_next(store, monkeypatch):
    async with store:
        monkeypatch.setattr(map_repacking, "NIGHT_S", 0)
        first = await map_repacking.tonight(print)
        assert len(first.switched) == len(first.waiting) == 1
        second = await map_repacking.tonight(print)
        assert second.switched == first.waiting and not second.waiting


@pytest.mark.anyio
async def test_a_map_that_failed_takes_its_part_of_the_night(store, monkeypatch):
    async with store:
        def fails(*_) -> None:
            raise RuntimeError("the packed map is not the same picture")

        monkeypatch.setattr(map_repacking, "NIGHT_S", 0)
        monkeypatch.setattr(map_packing, "pack_smallest", fails)
        done = await map_repacking.tonight(print)
        assert len(done.failed) == len(done.waiting) == 1 and not done.switched


@pytest.mark.anyio
async def test_a_map_that_has_just_come_waits_for_the_next_night(store, monkeypatch):
    async with store:
        monkeypatch.setattr(map_repacking, "QUIET_S", 3600)
        assert await map_repacking.tonight(print) == map_repacking.Packing()


@pytest.mark.anyio
async def test_a_map_that_changes_while_the_ones_before_it_are_switched_keeps_its_change(store, monkeypatch):
    async with store:
        async def and_someone_uploads(key: str) -> None:
            if key in (store.one, store.other):
                rest = store.other if key == store.one else store.one
                await store.s3.put_object(Bucket=store.bucket, Key=rest, Body=b"another map since")

        monkeypatch.setattr(raster_engine, "let_go", and_someone_uploads)
        done = await map_repacking.tonight(print)
        assert len(done.packed) == 2 and len(done.switched) == 1
        changed = store.other if done.switched == [store.one] else store.one
        assert await store.read(changed) == b"another map since"


@pytest.mark.anyio
async def test_a_full_disk_leaves_every_map_as_it_is(store, monkeypatch):
    async with store:
        monkeypatch.setattr(disk_room, "KEEP_FREE", 10**18)
        monkeypatch.setattr(disk_room, "KEEP_FREE_SHARE", 2.0)
        done = await map_repacking.tonight(print)
        assert sorted(done.failed) == [store.one, store.other] and not done.packed
        assert await store.read(store.one) == await store.read(store.other) == store.map


@pytest.mark.anyio
async def test_a_map_server_that_cannot_let_go_is_found_out_before_the_work(store, monkeypatch):
    async with store:
        async def old_one(key: str) -> None:
            raise ConnectionError("404: it has no such word")

        monkeypatch.setattr(raster_engine, "let_go", old_one)
        with pytest.raises(ConnectionError):
            await map_repacking.tonight(print)
        assert not await map_repacking.stored(store.s3, store.bucket, map_repacking.PACKED)


@pytest.mark.anyio
async def test_no_file_changes_when_the_map_server_cannot_be_told(store, monkeypatch):
    async with store:
        async def gone(key: str) -> None:
            if key in (store.one, store.other):  # it went away during the packing
                raise ConnectionError("the map server does not answer")

        monkeypatch.setattr(raster_engine, "let_go", gone)
        with pytest.raises(ConnectionError):
            await map_repacking.tonight(print)
        assert await store.read(store.one) == await store.read(store.other) == store.map

        monkeypatch.setattr(raster_engine, "let_go", store.let_go)
        done = await map_repacking.tonight(print)  # what was packed is not packed again
        assert sorted(done.switched) == [store.one, store.other] and not done.packed


@pytest.mark.anyio
async def test_the_map_server_is_told_the_name_it_opened_the_map_by(monkeypatch):
    import httpx

    asked: list[tuple[str, str]] = []

    async def post(self, address, params):
        asked.append((address, params["url"]))
        return httpx.Response(500 if "broken" in params["url"] else 200, request=httpx.Request("POST", address))

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setenv("RASTER_TILE_ENGINE_URL", "http://rasterd:8877/")
    monkeypatch.setenv("RASTER_TILE_ENGINE_DIRECT_S3", "1")
    await raster_engine.let_go("cog/layer/L1.cog.tif")
    assert asked == [("http://rasterd:8877/forget", raster_engine.asset_url("cog/layer/L1.cog.tif"))]
    with pytest.raises(httpx.HTTPStatusError):
        await raster_engine.let_go("cog/layer/broken.cog.tif")

    monkeypatch.setenv("RASTER_TILE_ENGINE_DIRECT_S3", "0")  # short-lived addresses: nothing is open by this name
    await raster_engine.let_go("cog/layer/L1.cog.tif")
    assert len(asked) == 2

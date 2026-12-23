"""Packing stored maps smaller, at night and by hand: a map keeps its name and its picture, one that changed is left alone,
and the map server lets go of a map before its file changes and after."""
import importlib.util
import uuid
from pathlib import Path

import pytest

from src.services import map_packing, map_repacking, raster_engine
from src.services.test_map_packing import drone_map  # noqa: F401 - the fixture
from src.utils import get_async_s3_client, get_bucket_name

_spec = importlib.util.spec_from_file_location("repack_maps", Path(__file__).resolve().parents[2] / "scripts" / "repack_maps.py")
by_hand = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(by_hand)


class Store:
    """Two stored maps of this test's own, and what the map server was told while which file was stored."""

    def __init__(self, s3, bucket: str, tag: str, drone_map: str):  # noqa: F811
        self.s3, self.bucket, self.map = s3, bucket, Path(drone_map).read_bytes()
        self.one, self.other = f"cog/layer/{tag}-one.cog.tif", f"cog/layer/{tag}-other.cog.tif"
        self.told: list[tuple[str, bool]] = []  # (map, whether its old file was still there)

    async def read(self, key: str) -> bytes:
        async with (await self.s3.get_object(Bucket=self.bucket, Key=key))["Body"] as body:
            return await body.read()

    async def let_go(self, key: str) -> None:
        self.told.append((key, await self.read(key) == self.map))


@pytest.fixture
async def store(drone_map, monkeypatch):  # noqa: F811
    tag = uuid.uuid4().hex[:8]
    monkeypatch.setattr(map_repacking, "MAPS", f"cog/layer/{tag}-")
    monkeypatch.setattr(map_repacking, "PACKED", f"packed-{tag}/")
    monkeypatch.setattr(map_repacking, "SMALL", 0)
    monkeypatch.setattr(map_repacking, "ROOM_LEFT", 0)
    s3, bucket = await get_async_s3_client(), get_bucket_name()
    store = Store(s3, bucket, tag, drone_map)
    monkeypatch.setattr(raster_engine, "let_go", store.let_go)
    for key in (store.one, store.other):
        await s3.upload_file(drone_map, bucket, key)
    yield store
    for prefix in (map_repacking.MAPS, map_repacking.PACKED):
        for key in await map_repacking.stored(s3, bucket, prefix):
            await s3.delete_object(Bucket=bucket, Key=key)


async def _is_packed(store: Store, key: str, folder: Path) -> bool:
    now = folder / "now.tif"
    now.write_bytes(await store.read(key))
    before = folder / "before.tif"
    before.write_bytes(store.map)
    assert map_packing.same_picture(str(before), str(now))
    return now.stat().st_size < len(store.map)


@pytest.mark.anyio
async def test_by_hand_the_maps_are_packed_beside_and_then_switched(store, tmp_path, capsys):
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
    said: list[str] = []
    done = await map_repacking.tonight(said.append)
    assert sorted(done.switched) == [store.one, store.other] and not done.failed and not done.waiting
    assert done.after < done.before == 2 * len(store.map)
    assert await _is_packed(store, store.one, tmp_path) and await _is_packed(store, store.other, tmp_path)

    assert await map_repacking.tonight(said.append) == map_repacking.Packing()


@pytest.mark.anyio
async def test_a_short_night_packs_one_map_and_leaves_the_rest_for_the_next(store, monkeypatch):
    monkeypatch.setattr(map_repacking, "NIGHT_S", 0)
    first = await map_repacking.tonight(print)
    assert len(first.switched) == len(first.waiting) == 1
    second = await map_repacking.tonight(print)
    assert second.switched == first.waiting and not second.waiting


@pytest.mark.anyio
async def test_a_full_disk_leaves_every_map_as_it_is(store, monkeypatch):
    monkeypatch.setattr(map_repacking, "ROOM_LEFT", 10**18)
    done = await map_repacking.tonight(print)
    assert sorted(done.failed) == [store.one, store.other] and not done.packed
    assert await store.read(store.one) == await store.read(store.other) == store.map


@pytest.mark.anyio
async def test_no_file_changes_when_the_map_server_cannot_be_told(store, monkeypatch):
    async def gone(key: str) -> None:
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

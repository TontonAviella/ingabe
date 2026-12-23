"""The command that packs stored maps smaller: a map keeps its name and its picture, and one that changed is left alone."""
import importlib.util
import uuid
from pathlib import Path

import pytest

from src.services import map_packing
from src.services.test_map_packing import drone_map  # noqa: F401 - the fixture
from src.utils import get_async_s3_client, get_bucket_name

_spec = importlib.util.spec_from_file_location("repack_maps", Path(__file__).resolve().parents[1] / "scripts" / "repack_maps.py")
repack_maps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(repack_maps)


@pytest.mark.anyio
async def test_stored_maps_are_packed_beside_and_then_switched(drone_map, tmp_path, monkeypatch, capsys):  # noqa: F811
    tag = uuid.uuid4().hex[:8]
    monkeypatch.setattr(repack_maps, "MAPS", f"cog/layer/{tag}-")
    monkeypatch.setattr(repack_maps, "PACKED", f"packed-{tag}/")
    monkeypatch.setattr(repack_maps, "SMALL", 0)
    s3, bucket = await get_async_s3_client(), get_bucket_name()
    kept, changed = f"cog/layer/{tag}-kept.cog.tif", f"cog/layer/{tag}-changed.cog.tif"

    async def stored(key: str) -> bytes:
        async with (await s3.get_object(Bucket=bucket, Key=key))["Body"] as body:
            return await body.read()

    before = Path(drone_map).read_bytes()
    try:
        for key in (kept, changed):
            await s3.upload_file(drone_map, bucket, key)
        assert await repack_maps.main(switching=False) == 0
        assert await stored(kept) == before  # nothing changed yet
        await s3.put_object(Bucket=bucket, Key=changed, Body=b"another map since")

        assert await repack_maps.main(switching=True) == 0
        now = tmp_path / "now.tif"
        now.write_bytes(await stored(kept))
        assert now.stat().st_size < len(before)
        assert map_packing.same_picture(drone_map, str(now))
        assert await stored(changed) == b"another map since"
        assert not await repack_maps._stored(s3, bucket, repack_maps.PACKED)  # nothing left beside

        await s3.delete_object(Bucket=bucket, Key=changed)
        capsys.readouterr()
        assert await repack_maps.main(switching=False) == 0  # a second run finds nothing to do
        assert "packed" not in capsys.readouterr().out
    finally:
        for key in (kept, changed, f"packed-{tag}/{kept}", f"packed-{tag}/{changed}"):
            await s3.delete_object(Bucket=bucket, Key=key)

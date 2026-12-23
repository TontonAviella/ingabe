"""Packing the stored drone maps again, smaller and with the same picture (how: map_packing.py): every night the maps that
came since (`tonight`, src/pipelines), or by hand (scripts/repack_maps.py).

A map is packed and compared beside the stored one, and takes its place only when every pixel is the same. It keeps its
name, so its fields, counts and answers stay. A map that changed or was deleted meanwhile is left alone.

Whoever reads a map at the moment its file changes fails: a picture is drawn again, and a plant count, which opens the map
anew for each plot, says that a plot could not be counted. A new map is read for minutes after it arrives, so it waits.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from src.services import map_packing, raster_engine
from src.utils import get_async_s3_client, get_bucket_name

MAPS, PACKED = "cog/layer/", "packed/"
SMALL = 100_000_000  # a map under 100 MB is not worth the time
DONE = {"packed": "webp"}  # kept with a switched map, so that the next run need not read it
S_PER_GB = 420  # packing and comparing on the live server with four cores: 6 to 7 minutes per stored GB (2026-12-23)
NIGHT_S = 2.5 * 3600  # from 23:00 in Kigali: done before the next night job
QUIET_S = 2 * 3600  # a map stored since then may still be prepared or counted: the next night
ROOM_LEFT = 20_000_000_000  # bytes of the disk that packing never takes: the database is on the same disk


@dataclass
class Packing:
    """What a run did. Sizes are bytes of the maps that were switched."""

    packed: list[str] = field(default_factory=list)
    switched: list[str] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)  # no time left for them tonight
    failed: list[str] = field(default_factory=list)  # they stay as they were
    before: int = 0
    after: int = 0


async def stored(s3: Any, bucket: str, prefix: str) -> dict[str, dict]:
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
    return {one["Key"]: one async for page in pages for one in page.get("Contents", [])}


async def pack(s3: Any, bucket: str, done: Packing, say: Callable[[str], object], seconds: float | None = None) -> None:
    """Pack and compare each map beside the stored one, the smallest first; no map changes. Within `seconds`, but the
    first is always tried, or a map too large for one night would never be."""
    started = time.monotonic()
    ready = await stored(s3, bucket, PACKED)
    for key, one in sorted((await stored(s3, bucket, MAPS)).items(), key=lambda item: item[1]["Size"]):
        if one["Size"] < SMALL or PACKED + key in ready or time.time() - one["LastModified"].timestamp() < QUIET_S:
            continue
        if (await s3.head_object(Bucket=bucket, Key=key))["Metadata"].items() >= DONE.items():
            continue
        with tempfile.TemporaryDirectory() as folder:
            source, target = os.path.join(folder, "map.tif"), os.path.join(folder, "packed.tif")
            try:
                address = await s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=600)
                if not await asyncio.to_thread(map_packing.can_be_smaller, address):
                    continue
                left = float("inf") if seconds is None else seconds - (time.monotonic() - started)
                if (done.packed or done.failed) and one["Size"] / 1e9 * S_PER_GB > left:
                    done.waiting.append(key)
                    continue
                if shutil.disk_usage(folder).free < 3 * one["Size"] + ROOM_LEFT:  # the map, the packed one, its copy
                    raise RuntimeError("not enough room on the disk")
                await s3.download_file(bucket, key, source)
                await asyncio.to_thread(map_packing.pack_smallest, source, target)
                size = os.path.getsize(target)
                # The stored map this was made from: switch() leaves a map alone that changed since.
                await s3.upload_file(target, bucket, PACKED + key, ExtraArgs={"Metadata": {"made-from": one["ETag"].strip('"')}})
            except Exception as exc:  # noqa: BLE001 - one map must not stop the others; it is counted and stays as it is
                done.failed.append(key)
                say(f"NOT PACKED  {key}: {type(exc).__name__}: {exc}")
                continue
        done.packed.append(key)
        say(f"packed  {one['Size'] / 1e9:.2f} GB -> {size / 1e9:.2f} GB, same picture: {key}")


async def switch(s3: Any, bucket: str, done: Packing, say: Callable[[str], object]) -> None:
    """Put the packed maps in place of the stored ones. The map server lets go of each, and is asked to before the file
    changes: one that cannot be told would draw the new file wrong."""
    for packed_key, packed in (await stored(s3, bucket, PACKED)).items():
        key = packed_key.removeprefix(PACKED)
        head = await s3.head_object(Bucket=bucket, Key=packed_key)
        now = (await stored(s3, bucket, key)).get(key)  # each just before its turn: the ones before took minutes
        if now and head["Metadata"].get("made-from") == now["ETag"].strip('"'):
            await raster_engine.let_go(key)
            await s3.copy({"Bucket": bucket, "Key": packed_key}, bucket, key,  # the stored map stays until the copy is whole
                          ExtraArgs={"Metadata": DONE, "MetadataDirective": "REPLACE"})
            await raster_engine.let_go(key)
            if (await s3.head_object(Bucket=bucket, Key=key))["ContentLength"] != packed["Size"]:
                done.failed.append(key)
                say(f"NOT SWITCHED  {key}")
                continue
            done.switched.append(key)
            done.before, done.after = done.before + now["Size"], done.after + packed["Size"]
            say(f"switched  {key}")
        else:
            say(f"left alone, deleted or changed since it was packed: {key}")
        await s3.delete_object(Bucket=bucket, Key=packed_key)
    say(f"{done.before / 1e9:.1f} GB -> {done.after / 1e9:.1f} GB")


async def tonight(say: Callable[[str], object]) -> Packing:
    """Pack the maps that are not packed yet, as many as the night holds, and put them in place."""
    s3, bucket, done = await get_async_s3_client(), get_bucket_name(), Packing()
    await raster_engine.let_go(f"{MAPS}none")  # a map server that cannot do it is found out now, not after hours of packing
    await pack(s3, bucket, done, say, seconds=NIGHT_S)
    await switch(s3, bucket, done, say)
    return done

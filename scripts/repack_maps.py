#!/usr/bin/env python3
"""Pack the stored drone maps again, smaller and with the same picture: src/services/map_packing.py.

    python scripts/repack_maps.py            # packs and compares each map beside the stored one; no map changes
    python scripts/repack_maps.py --switch   # puts the packed maps in place of the stored ones

The first takes hours (5 minutes per stored GB, measured on a piece of a real map with four cores) and can be stopped
and started again. The second takes minutes. A map keeps its name, so its fields, counts and answers stay. RESTART rasterd right after --switch: it keeps
maps open and would read the new file with the old one's table of contents.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.services import map_packing  # noqa: E402
from src.utils import get_async_s3_client, get_bucket_name  # noqa: E402

MAPS, PACKED = "cog/layer/", "packed/"
SMALL = 100_000_000  # a map under 100 MB is not worth the time
DONE = {"packed": "webp"}  # kept with a switched map, so that the next run need not read it


async def _stored(s3, bucket: str, prefix: str) -> dict[str, dict]:
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
    return {one["Key"]: one async for page in pages for one in page.get("Contents", [])}


async def pack(s3, bucket: str) -> int:
    failed = 0
    ready = await _stored(s3, bucket, PACKED)
    for key, stored in sorted((await _stored(s3, bucket, MAPS)).items(), key=lambda one: one[1]["Size"]):
        if stored["Size"] < SMALL or PACKED + key in ready:
            continue
        if (await s3.head_object(Bucket=bucket, Key=key))["Metadata"].items() >= DONE.items():
            continue
        with tempfile.TemporaryDirectory() as folder:
            source, target = os.path.join(folder, "map.tif"), os.path.join(folder, "packed.tif")
            try:
                await s3.download_file(bucket, key, source)
                if not await asyncio.to_thread(map_packing.can_be_smaller, source):
                    continue
                await asyncio.to_thread(map_packing.pack_smallest, source, target)
                size = os.path.getsize(target)
                # The stored map this was made from: --switch leaves a map alone that changed since.
                await s3.upload_file(target, bucket, PACKED + key, ExtraArgs={"Metadata": {"made-from": stored["ETag"].strip('"')}})
            except Exception as exc:  # noqa: BLE001 - one map must not stop the others; it is counted and stays as it is
                failed += 1
                print(f"NOT PACKED  {key}: {type(exc).__name__}: {exc}", flush=True)
                continue
        print(f"packed  {stored['Size'] / 1e9:.2f} GB -> {size / 1e9:.2f} GB, same picture: {key}", flush=True)
    return failed


async def switch(s3, bucket: str) -> int:
    failed, before, after = 0, 0, 0
    maps = await _stored(s3, bucket, MAPS)
    for packed_key, packed in (await _stored(s3, bucket, PACKED)).items():
        key = packed_key.removeprefix(PACKED)
        head = await s3.head_object(Bucket=bucket, Key=packed_key)
        if key in maps and head["Metadata"].get("made-from") == maps[key]["ETag"].strip('"'):
            await s3.copy({"Bucket": bucket, "Key": packed_key}, bucket, key,  # the stored map stays until the copy is whole
                          ExtraArgs={"Metadata": DONE, "MetadataDirective": "REPLACE"})
            if (await s3.head_object(Bucket=bucket, Key=key))["ContentLength"] != packed["Size"]:
                failed += 1
                print(f"NOT SWITCHED  {key}", flush=True)
                continue
            before, after = before + maps[key]["Size"], after + packed["Size"]
            print(f"switched  {key}", flush=True)
        else:
            print(f"left alone, deleted or changed since it was packed: {key}", flush=True)
        await s3.delete_object(Bucket=bucket, Key=packed_key)
    print(f"{before / 1e9:.1f} GB -> {after / 1e9:.1f} GB. Now restart rasterd.", flush=True)
    return failed


async def main(switching: bool) -> int:
    s3, bucket = await get_async_s3_client(), get_bucket_name()
    return 1 if await (switch if switching else pack)(s3, bucket) else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--switch", action="store_true", help="put the packed maps in place of the stored ones")
    raise SystemExit(asyncio.run(main(parser.parse_args().switch)))

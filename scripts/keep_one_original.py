#!/usr/bin/env python3
"""Store each uploaded photo once: the originals uploaded before src/services/photo_content.py did so by itself.

    python scripts/keep_one_original.py          # says what it would do, changes nothing
    python scripts/keep_one_original.py --go

Reads every original of a photo layer once for its fingerprint (3 GB takes about a minute), then hands it to
photo_content.keep_one_original, which copies, checks, points the layers at the copy and only then deletes the upload.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.services import photo_content  # noqa: E402
from src.structures import async_conn  # noqa: E402
from src.utils import get_async_s3_client, get_bucket_name  # noqa: E402


async def main(go: bool) -> int:
    async with async_conn("keep_one_original.list") as conn:
        rows = await conn.fetch("SELECT s3_key, count(*) AS layers FROM map_layers WHERE type = 'raster' "
                                "AND s3_key LIKE 'uploads/%' GROUP BY s3_key ORDER BY s3_key")
    s3, bucket = await get_async_s3_client(), get_bucket_name()
    left = 0
    for row in rows:
        key, digest, size = row["s3_key"], hashlib.sha256(), 0
        try:
            async with (await s3.get_object(Bucket=bucket, Key=key))["Body"] as body:
                async for piece in body.content.iter_chunked(8 * 1024 * 1024):
                    digest.update(piece)
                    size += len(piece)
        except Exception as exc:  # noqa: BLE001 - one missing file must not stop the others; it is counted
            print(f"NOT READ  {key}: {type(exc).__name__}", flush=True)
            left += 1
            continue
        kept = photo_content.original_key(digest.hexdigest(), os.path.splitext(key)[1])
        if go:
            done = await photo_content.keep_one_original(s3, bucket, key, digest.hexdigest(), size)
            left += done != kept
            print(f"{'STORED ONCE' if done == kept else 'LEFT AS IT WAS'}  {size / 1e9:.2f} GB, {row['layers']} layer(s): {key} -> {done}", flush=True)
        else:
            print(f"would move  {size / 1e9:.2f} GB, {row['layers']} layer(s): {key} -> {kept}", flush=True)
    print(f"{len(rows)} originals, {left} left as they were" if go else f"{len(rows)} originals. Nothing changed: add --go to do it.")
    return 1 if left else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--go", action="store_true", help="do it; without this nothing changes")
    raise SystemExit(asyncio.run(main(parser.parse_args().go)))

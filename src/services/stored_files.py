"""Stored files: the sha256 of a file on disk, model weights kept in object storage that are fetched once into a
local cache and refused when they do not match, a JSON record kept in object storage, and how many layers use a file.

One home for these, so every model the app runs is checked the same way (crop fingerprints, the example finder),
an uploaded file is identified by the same hash everywhere, and a kept record is read the same way.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Optional, Union

_CHUNK = 8 * 1024 * 1024


def file_sha256(path: Union[str, Path]) -> str:
    """SHA-256 of a file, read in 8 MB pieces (a 5 GB orthophoto takes about 10 s)."""
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_local_copy(s3: Any, bucket: str, key: str, sha256: str, path: str, what: str) -> str:
    """The local path of `key` (e.g. model weights), fetched from object storage once and checked by sha256.

    A file already at `path` is kept when its sha256 matches; otherwise it is fetched again. A fetched file that
    does not match is deleted and RuntimeError is raised, naming `what`. `s3` is a synchronous boto3 client:
    call this from a thread in async code.
    """
    if not (os.path.exists(path) and file_sha256(path) == sha256):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        partial = path + ".part"
        s3.download_file(bucket, key, partial)
        if file_sha256(partial) != sha256:
            os.remove(partial)
            raise RuntimeError(f"the {what} in storage ({key}) does not match its sha256")
        os.replace(partial, path)
    return path


async def load_json(s3: Any, bucket: str, key: str) -> Optional[Any]:
    """The JSON record kept at `key` in object storage (an aiobotocore client), or None when there is none. Any other
    storage error raises."""
    try:
        response = await s3.get_object(Bucket=bucket, Key=key)
    except s3.exceptions.NoSuchKey:
        return None
    async with response["Body"] as body:
        return json.loads(await body.read())


async def hold(conn: Any, key: str) -> None:
    """Waits until nobody else decides about this stored file, and holds that until the transaction ends. Forgetting a file
    nobody uses and pointing a new layer at it must not cross (2027-01-01: 13 of 600 uploads of the same file within 10 ms of
    its removal lost their original)."""
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", f"stored_file:{key}")


async def layers_using(conn: Any, key: str) -> int:
    """How many layers point at the stored file `key`, in any of the places a layer names one. Identical uploads and maps
    given to somebody share files, so a file goes only when this is 0. Ask on a connection without a user: row security
    would hide other people's layers and undercount."""
    return int(await conn.fetchval(
        "SELECT count(*) FROM map_layers WHERE s3_key = $1 OR $1 IN (metadata->>'cog_key', "
        "metadata->>'cog_key_before_names', metadata->>'pmtiles_key', metadata->>'geoparquet_key', metadata->>'s3_key')",
        key,
    ))

"""One optimised photo per content: an upload whose bytes match an earlier upload shares that optimised photo, and
with it everything kept for the photo (plots, the crop survey, bare spots, every model answer about its pictures).

Plots, surveys and spots are stored under the optimised photo's key (`photo_plots.photo_key`), so pointing a new
layer at an existing optimised photo is all it takes for nothing to run twice. The index lives in object storage,
not in a table, so it works across partners: a layer only ever points at a photo whose bytes its owner uploaded.

Index entry: photo_content/v1/<sha256 of the uploaded file>-<target CRS>.json -> {"cog_key", "cog_srs"}.
The optimised photo depends on the bytes and the target CRS, so both are in the key.

The uploaded original is stored once too, under its own fingerprint: originals/<sha256><extension>, and every layer made
from those bytes points at it (`keep_one_original`). That key names no person, project or layer: someone who uploads a
file another partner has uploaded learns nothing of it. What a person says about their land (fields, names, corrections)
is kept per layer, never per photo.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Optional

from botocore.exceptions import ClientError

from src.database.pool import async_conn
from src.services import drone_plots, field_flights, stored_files

logger = logging.getLogger(__name__)

_INDEX_PREFIX = "photo_content/v1"
_ORIGINALS = "originals"


def index_key(sha256: str, target_srs: str) -> str:
    srs = re.sub(r"[^a-z0-9]+", "_", (target_srs or "native").lower()).strip("_")
    return f"{_INDEX_PREFIX}/{sha256}-{srs}.json"


async def find(s3: Any, bucket: str, sha256: str, target_srs: str) -> Optional[dict[str, Any]]:
    """The optimised photo made earlier from the same bytes and target CRS, if it is still stored; else None.
    Storage trouble returns None: the photo is then optimised again, as if never seen."""
    try:
        response = await s3.get_object(Bucket=bucket, Key=index_key(sha256, target_srs))
        async with response["Body"] as body:
            entry = json.loads(await body.read())
        await s3.head_object(Bucket=bucket, Key=entry["cog_key"])
        return entry
    except Exception as exc:  # noqa: BLE001 - missing entry, missing photo or storage trouble: optimise again
        if type(exc).__name__ not in ("NoSuchKey", "ClientError"):
            logger.warning("photo content index read failed for %s", sha256[:12], exc_info=True)
        return None


async def remember(s3: Any, bucket: str, sha256: str, target_srs: str, cog_key: str, cog_srs: Optional[str]) -> None:
    """Record which optimised photo these bytes made; failures only cost a future re-optimisation."""
    try:
        await s3.put_object(Bucket=bucket, Key=index_key(sha256, target_srs),
                            Body=json.dumps({"cog_key": cog_key, "cog_srs": cog_srs}).encode(),
                            ContentType="application/json")
    except Exception:  # noqa: BLE001
        logger.warning("photo content index write failed for %s", sha256[:12], exc_info=True)


def original_key(sha256: str, extension: str) -> str:
    return f"{_ORIGINALS}/{sha256}{extension.lower()}"


async def _stored_size(s3: Any, bucket: str, key: str) -> Optional[int]:
    """How many bytes are stored under `key`; None when nothing is. Other trouble goes up."""
    try:
        return int((await s3.head_object(Bucket=bucket, Key=key))["ContentLength"])
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey"):
            return None
        raise


async def keep_one_original(s3: Any, bucket: str, uploaded_key: str, sha256: str, size: int) -> str:
    """Store this uploaded original once, whoever uploads it, and point every layer that uses the upload at it. Returns
    the key that now holds it.

    `sha256` and `size` are of the file that was read. Every step leaves the layers with a whole original: copy, check
    the copy, point the layers at it, and only then delete the upload. Two people uploading the same file at once write
    the same bytes to the same key. An upload that is not the file that was read (a gzipped one) stays as it is, and so
    does one for which a step fails: that costs space, never a photo."""
    kept = original_key(sha256, os.path.splitext(uploaded_key)[1])
    if uploaded_key == kept:
        return kept
    try:
        if await _stored_size(s3, bucket, uploaded_key) != size:
            return uploaded_key
        if await _stored_size(s3, bucket, kept) != size:
            await s3.copy({"Bucket": bucket, "Key": uploaded_key}, bucket, kept)  # in parts when over 5 GB
            if await _stored_size(s3, bucket, kept) != size:
                raise OSError("the stored copy is not as long as the upload")
        # no user: every partner's layers are seen
        async with async_conn("photo_content.keep_one_original") as conn, conn.transaction():  # no user: two people can have uploaded one file
            await stored_files.hold(conn, kept)
            # Twice: the first waits for a map that is being given to somebody (map_copies locks its layers), and the
            # second then finds the copy. A map given after the first already takes the new key along.
            for _ in range(2):
                await conn.execute("UPDATE map_layers SET s3_key = $1 WHERE s3_key = $2", kept, uploaded_key)
            if await _stored_size(s3, bucket, kept) != size:  # its last layer was removed since it was looked at above
                await s3.copy({"Bucket": bucket, "Key": uploaded_key}, bucket, kept)
        await s3.delete_object(Bucket=bucket, Key=uploaded_key)
    except Exception:  # noqa: BLE001 - the layer works with either key
        logger.warning("the original of photo %s is stored more than once", sha256[:12], exc_info=True)
        return uploaded_key
    logger.info("the original of photo %s is stored once", sha256[:12])
    return kept


async def still_there(conn: Any, s3: Any, bucket: str, cog_key: str) -> bool:
    """Whether this optimised photo is stored; inside a transaction, it then stays until that ends."""
    await stored_files.hold(conn, cog_key)
    return await _stored_size(s3, bucket, cog_key) is not None


async def forget_if_unused(conn: Any, s3: Any, bucket: str, metadata: dict[str, Any]) -> list[str]:
    """Delete an optimised photo, its content-index entries, its found plots and what its file said of its day once
    no layer points at it any more.

    Call after a layer's row is deleted, on a connection without a user (row security would hide other partners'
    layers and undercount, deleting a photo they still use). Copies and identical uploads share one optimised photo,
    so it outlived every layer, and with it the analyses keyed by it (audit R1-23). Surveys, bare spots and field
    checks are keyed by hashes that include the photo's key: with the photo and its index entry gone they can no
    longer be reached, and the same bytes uploaded again make a new optimised photo. Returns the deleted keys."""
    cog_key = metadata.get("cog_key") if isinstance(metadata, dict) else None
    if not cog_key:
        return []
    async with conn.transaction():
        await stored_files.hold(conn, cog_key)
        if await stored_files.layers_using(conn, cog_key):
            return []
        keys = [cog_key, drone_plots.stored_plots_key(cog_key), field_flights.file_day_key(cog_key)]
        sha = metadata.get("content_sha256")
        if sha:
            listed = await s3.list_objects_v2(Bucket=bucket, Prefix=f"{_INDEX_PREFIX}/{sha}-")
            for item in listed.get("Contents", []):
                try:
                    response = await s3.get_object(Bucket=bucket, Key=item["Key"])
                    async with response["Body"] as body:
                        if json.loads(await body.read()).get("cog_key") == cog_key:
                            keys.append(item["Key"])
                except Exception:  # noqa: BLE001 - an unreadable entry is left; find() checks the photo still exists
                    logger.warning("photo content index entry %s unreadable", item["Key"], exc_info=True)
        deleted = []
        for key in keys:
            try:
                await s3.delete_object(Bucket=bucket, Key=key)
                deleted.append(key)
            except Exception:  # noqa: BLE001 - a missing object is already gone
                logger.warning("could not delete %s", key, exc_info=True)
    logger.info("Deleted unused optimised photo %s and %d related objects", cog_key, len(deleted) - 1)
    return deleted

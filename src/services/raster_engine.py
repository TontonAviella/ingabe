"""The map server that draws drone maps (services/rasterd): where it is, how it is told which stored map to draw, and
telling it that a map's file was replaced by another with the same name."""

from __future__ import annotations

import os

from src.services import web_tls
from src.utils import get_bucket_name


def url() -> str:
    """Where the map server answers; "" when there is none and the app draws by itself."""
    return os.environ.get("RASTER_TILE_ENGINE_URL", "").strip().rstrip("/")


def asset_url(s3_key: str | None) -> str | None:
    """The stored file as the map server opens it itself, or None when it is given short-lived addresses instead."""
    if not s3_key:
        return None
    direct_s3 = os.environ.get("RASTER_TILE_ENGINE_DIRECT_S3", "").strip().lower()
    if direct_s3 in {"1", "true", "yes", "on"}:
        return f"/vsis3/{get_bucket_name()}/{s3_key}"
    return None


async def let_go(s3_key: str) -> None:
    """Have the map server close this stored file, so that the next picture is drawn from the file as it is then. It
    keeps maps open, and would read a new file by the old one's table of contents: 60 of 64 pictures failed in a test
    (2026-12-23). Raises when it cannot be told."""
    import httpx

    kept_open_as = asset_url(s3_key)
    if not url() or kept_open_as is None:
        return  # it holds no map open under a name of ours
    # Asked again while it cannot be reached: it may be starting, and a changed file must not be left with it.
    async with httpx.AsyncClient(timeout=60, transport=httpx.AsyncHTTPTransport(retries=5, verify=web_tls.context())) as client:
        (await client.post(f"{url()}/forget", params={"url": kept_open_as})).raise_for_status()

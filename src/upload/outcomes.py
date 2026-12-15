"""How an upload's processing ended, kept for a browser whose request was cut off while waiting.

Preparing a large upload (a ZIP of drone photos is many gigabytes) can take longer than the proxy in front of the
app keeps a request open (Cloudflare answers 524 after about 100 seconds), while the work goes on here. The browser
then asks for the outcome. Kept two hours in Redis; without Redis the answer stays "working".
"""

from __future__ import annotations

import json
import logging
from typing import Any

from src.dependencies.redis_client import get_async_redis

logger = logging.getLogger(__name__)

WORKING = {"state": "working"}
_KEEP_SECONDS = 2 * 3600


def _key(layer_id: str) -> str:
    return f"upload-outcome:{layer_id}"


async def start(layer_id: str) -> None:
    """Processing begins (again): forget how an earlier try ended."""
    await _redis("delete", _key(layer_id))


async def done(layer_id: str, layer: dict[str, Any]) -> None:
    await _redis("set", _key(layer_id), json.dumps({"state": "done", "layer": layer}), ex=_KEEP_SECONDS)


async def failed(layer_id: str, detail: str) -> None:
    await _redis("set", _key(layer_id), json.dumps({"state": "failed", "detail": detail}), ex=_KEEP_SECONDS)


async def read(layer_id: str) -> dict[str, Any]:
    kept = await _redis("get", _key(layer_id))
    return json.loads(kept) if kept else WORKING


async def _redis(command: str, *args: Any, **kwargs: Any) -> Any:
    """Run one Redis command; a Redis fault is logged and never fails the upload itself."""
    client = get_async_redis()
    if client is None:
        return None
    try:
        return await getattr(client, command)(*args, **kwargs)
    except Exception:  # noqa: BLE001 - the upload's own answer does not depend on Redis
        logger.warning("upload outcome: Redis %s failed", command, exc_info=True)
        return None

"""Async Redis-backed raster tile cache.

Stores rendered tiles keyed by ``{fmt}:{layer_id}:{version}:{z}:{x}:{y}`` (``tile:``
PNG as drawn, ``webp:`` as the map loads them, ``mvt:`` vector) with a configurable
TTL (default 7 days).  ``version`` is the version of the layer the tile was drawn
from (``layer_version``): a tile drawn from an older version, even one a view still
drawing puts back after ``invalidate_layer``, is never read again and expires on its
own.  Tiles whose id already says what they are drawn from (WorldCover, a remote
COG) are kept without one (``NO_VERSION``).  Uses ``redis.asyncio`` so that cache
operations do not block the event loop.

The browser/CDN ``Cache-Control: public, max-age=3600`` header on tile
responses acts as the first-level cache (closest to the client).  This
Redis layer is the *server-side* cache that avoids re-rendering tiles from
the COG on repeated requests.

Usage::

    from src.tile_cache import tile_cache

    # In the tile endpoint (async), with the layer as read for this request:
    version = layer_version(layer.last_edited)
    cached = await tile_cache.get(layer_id, z, x, y, version=version)
    if cached is not None:
        return Response(content=cached, media_type="image/png", ...)

    # After rendering:
    await tile_cache.put(layer_id, z, x, y, png_bytes, version=version)

    # On layer data change (COG regeneration, re-upload), after moving last_edited:
    await tile_cache.invalidate_layer(layer_id)  # frees the memory; older versions are not read anyway
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

import redis.exceptions

logger = logging.getLogger(__name__)

# Default TTL in seconds — can be overridden via environment variable.
# 7 days for satellite tiles (imagery revisit is ~5 days).
_DEFAULT_TTL = 604800  # 7 days


def _ttl() -> int:
    return int(os.environ.get("TILE_CACHE_TTL", _DEFAULT_TTL))


# Prefixes of the keys a map layer's own tiles are kept under; invalidate_layer clears each of them.
RASTER_FMT = "tile"  # raster tiles as drawn (PNG); the default of get/put
WEBP_FMT = "webp"  # the same raster tiles as the map loads them (WebP)
MVT_FMT = "mvt"  # vector tiles
LAYER_FMTS = (RASTER_FMT, WEBP_FMT, MVT_FMT)
EMPTY_MVT_TTL = 300  # seconds an empty vector tile (no features in its square) is kept; others keep the usual TTL


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MICROSECOND = timedelta(microseconds=1)


def layer_version(last_edited: datetime) -> str:
    """Which version of a map layer its tiles are drawn from: the layer's last_edited stamp, to the microsecond, which
    every change to what its tiles show moves. The one stamp in the names its tiles are kept under, in a tile's check
    tag (ETag) and in the tile address the map asks for, so two changes within one second are two versions."""
    return str((last_edited.astimezone(timezone.utc) - _EPOCH) // _MICROSECOND)


# The version of tiles whose id already says everything they are drawn from (WorldCover's view and area, a remote
# COG's address and expression): they never change, and are kept under their names from before versions.
NO_VERSION = ""


def _enabled() -> bool:
    """Check if tile caching is enabled (default: True)."""
    return os.environ.get("TILE_CACHE_ENABLED", "true").lower() in ("true", "1", "yes")


from src.dependencies.redis_client import get_async_redis as _get_async_redis


class TileCache:
    """Async wrapper around ``redis.asyncio`` for tile caching.

    All public methods are coroutines so they integrate cleanly with the
    FastAPI async endpoints and never block the event loop.
    """

    # ------------------------------------------------------------------ #
    # Key helpers
    # ------------------------------------------------------------------ #

    @staticmethod
    def _key(layer_id: str, z: int, x: int, y: int, fmt: str = RASTER_FMT, *, version: str) -> str:
        return f"{fmt}:{layer_id}:{version}:{z}:{x}:{y}" if version else f"{fmt}:{layer_id}:{z}:{x}:{y}"

    @staticmethod
    def _pattern(layer_id: str, fmt: str = RASTER_FMT) -> str:
        return f"{fmt}:{layer_id}:*"

    # ------------------------------------------------------------------ #
    # Core API (all async)
    # ------------------------------------------------------------------ #

    async def get(
        self, layer_id: str, z: int, x: int, y: int, fmt: str = RASTER_FMT, *, version: str
    ) -> Optional[bytes]:
        """Return the tile kept for this version (``layer_version``, or ``NO_VERSION``), or ``None`` on miss / error."""
        if not _enabled():
            return None
        try:
            client = _get_async_redis()
            data = await client.get(self._key(layer_id, z, x, y, fmt, version=version))
            if data is not None:
                logger.debug("tile cache HIT %s/%s/%s/%s [%s]", layer_id, z, x, y, fmt)
            return data
        except redis.exceptions.RedisError as e:
            logger.warning("Redis error in tile cache get: %s", e)
            return None
        except Exception as e:
            logger.error("Unexpected error in tile cache get: %s", e, exc_info=True)
            return None

    async def put(
        self,
        layer_id: str,
        z: int,
        x: int,
        y: int,
        png_bytes: bytes,
        ttl: Optional[int] = None,
        fmt: str = RASTER_FMT,
        *,
        version: str,
    ) -> None:
        """Keep rendered tile bytes under the version they were drawn from (``layer_version``, or ``NO_VERSION``)."""
        if not _enabled():
            return
        try:
            client = _get_async_redis()
            await client.setex(
                self._key(layer_id, z, x, y, fmt, version=version),
                ttl or _ttl(),
                png_bytes,
            )
        except redis.exceptions.RedisError as e:
            logger.warning("Redis error in tile cache put: %s", e)
        except Exception as e:
            logger.error("Unexpected error in tile cache put: %s", e, exc_info=True)

    async def invalidate_layer(self, layer_id: str) -> int:
        """Delete all cached tiles (raster as PNG and WebP, and MVT) for *layer_id*, of every version.

        Frees memory: a request for the layer's current version never reads an older version's tiles anyway.

        Uses ``SCAN`` + ``DELETE`` to avoid blocking Redis with a single
        large ``KEYS`` call.

        Returns the number of keys deleted.
        """
        if not _enabled():
            return 0
        try:
            client = _get_async_redis()
            deleted = 0
            for fmt in LAYER_FMTS:
                pattern = self._pattern(layer_id, fmt)
                cursor: int = 0
                while True:
                    cursor, keys = await client.scan(cursor=cursor, match=pattern, count=200)
                    if keys:
                        deleted += await client.delete(*keys)
                    if cursor == 0:
                        break
            if deleted:
                logger.info(
                    "tile cache: invalidated %d tiles for layer %s",
                    deleted,
                    layer_id,
                )
            return deleted
        except redis.exceptions.RedisError as e:
            logger.warning("Redis error in tile cache invalidate: %s", e)
            return 0
        except Exception as e:
            logger.error("Unexpected error in tile cache invalidate: %s", e, exc_info=True)
            return 0

    async def invalidate_satellite(self) -> int:
        """Delete ALL cached satellite tiles (``sat:*`` keys).

        Uses ``SCAN`` + ``DELETE`` to avoid blocking Redis with a single
        large ``KEYS`` call.

        Returns the number of keys deleted.
        """
        if not _enabled():
            return 0
        try:
            client = _get_async_redis()
            deleted = 0
            pattern = "sat:*"
            cursor: int = 0
            while True:
                cursor, keys = await client.scan(cursor=cursor, match=pattern, count=200)
                if keys:
                    deleted += await client.delete(*keys)
                if cursor == 0:
                    break
            if deleted:
                logger.info("tile cache: invalidated %d satellite tiles", deleted)
            return deleted
        except redis.exceptions.RedisError as e:
            logger.warning("Redis error in tile cache invalidate_satellite: %s", e)
            return 0
        except Exception as e:
            logger.error("Unexpected error in tile cache invalidate_satellite: %s", e, exc_info=True)
            return 0

    async def invalidate_tile(self, layer_id: str, z: int, x: int, y: int, *, version: str) -> bool:
        """Delete one tile of one version in every format a layer's tiles are kept in. Returns True if any was kept."""
        if not _enabled():
            return False
        try:
            client = _get_async_redis()
            keys = (self._key(layer_id, z, x, y, fmt, version=version) for fmt in LAYER_FMTS)
            return bool(await client.delete(*keys))
        except redis.exceptions.RedisError as e:
            logger.warning("Redis error in tile cache invalidate_tile: %s", e)
            return False
        except Exception as e:
            logger.error("Unexpected error in tile cache invalidate_tile: %s", e, exc_info=True)
            return False


# Module-level singleton
tile_cache = TileCache()

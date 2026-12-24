"""Files of the Planetary Computer (Microsoft's open archive, held in the Netherlands): the key they are read with.

Its files are read with a token for their storage container. planetary_computer.sign fetches it with no timeout and ten
retries with growing pauses, so one stalled token request held a reading thread for minutes (2026-10-07); the token is
fetched here, with a time limit, and reused until a minute before it expires.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

API = "https://planetarycomputer.microsoft.com/api"
_TOKEN_TIMEOUT = httpx.Timeout(30.0, connect=20.0)  # connecting gets 20 s, as in gdal_http.GDAL_HTTP_TIMEOUTS
_tokens: dict[tuple[str, str], tuple[str, datetime]] = {}
_lock = threading.Lock()  # held while fetching, so parallel reads share one request
_RETRY_S = 300  # when the key could not be had: thirty passes of four files each asked 120 times, up to 30 s each
_no_key: dict[tuple[str, str], tuple[float, str]] = {}  # until when nobody asks again, and why


class NoKey(Exception):
    """The archive gave no key a short while ago."""


def _token(account: str, container: str) -> str:
    with _lock:
        cached = _tokens.get((account, container))
        if cached and (cached[1] - datetime.now(timezone.utc)).total_seconds() > 60:
            return cached[0]
        until, why = _no_key.get((account, container), (0.0, ""))
        if time.monotonic() < until:
            raise NoKey(why)
        try:
            answer = httpx.get(f"{API}/sas/v1/token/{account}/{container}", timeout=_TOKEN_TIMEOUT, headers={"User-Agent": "mundi.ai/1.0"})
            answer.raise_for_status()
        except httpx.HTTPError as failed:
            _no_key[(account, container)] = (time.monotonic() + _RETRY_S, f"no key a short while ago: {type(failed).__name__}")
            raise
        body = answer.json()
        _tokens[(account, container)] = (body["token"], datetime.fromisoformat(body["msft:expiry"].replace("Z", "+00:00")))
        return body["token"]


def needs_key(href: str) -> bool:
    parsed = urlparse(href)
    return parsed.netloc.endswith(".blob.core.windows.net") and "se=" not in parsed.query


def signed(href: str) -> str:
    """The address with its token, for reading; other addresses, and one whose token cannot be had, unchanged."""
    if not needs_key(href):
        return href
    parsed = urlparse(href)
    account, container = parsed.netloc.split(".")[0], parsed.path.lstrip("/").split("/")[0]
    try:
        return f"{href}?{_token(account, container)}"
    except NoKey:
        return href
    except Exception as why:  # noqa: BLE001 - read unsigned, the file answers with its own reason
        logger.warning("Failed to sign URL %s: %s", href, why)
        return href

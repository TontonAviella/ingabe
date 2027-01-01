"""The certificates this app trusts when it asks another server over the web, read once.

Python's urlopen and every new httpx client read all trusted certificates again, 20 to 90 ms each time, and nothing else in the
process runs meanwhile. The insurance report asks its weather sources some twenty times at one moment: everybody's maps and chats
then stood still for up to 2.9 s (measured 2027-01-01). So each request is given this one context; src/services/test_web_tls.py
holds every call in src/ to it.
"""

from __future__ import annotations

import functools
import ssl

import httpx


@functools.lru_cache(maxsize=1)
def context() -> ssl.SSLContext:
    """Safe to share between threads and clients. Honours SSL_CERT_FILE, as httpx does by itself."""
    return httpx.create_ssl_context()

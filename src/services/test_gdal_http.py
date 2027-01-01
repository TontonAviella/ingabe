"""Remote reads in Sage tool paths give up on a server that never answers (2026-10-07).

GDAL and pystac-client set no HTTP timeout by default. Each test points the real library at a local
server that accepts the connection and then says nothing: without the limits these reads hang until
pytest's own timeout kills the test.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator

import pytest
from rasterio.errors import RasterioIOError

from src.services import isdasoil_service, sentinel1_service, stac_service, wapor_service
from src.services.gdal_http import GDAL_HTTP_TIMEOUTS

SHORT = {**GDAL_HTTP_TIMEOUTS, "GDAL_HTTP_TIMEOUT": "2"}


@pytest.fixture
def silent_server() -> Iterator[str]:
    """Base URL of a server that accepts connections and never sends a byte."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(16)
    sock.settimeout(0.2)
    held: list[socket.socket] = []
    stop = threading.Event()

    def accept() -> None:
        while not stop.is_set():
            try:
                held.append(sock.accept()[0])
            except OSError:
                continue

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    stop.set()
    thread.join()
    for conn in held:
        conn.close()
    sock.close()


def test_the_limits_are_set():
    assert {k: wapor_service.GDAL_COG_ENV[k] for k in GDAL_HTTP_TIMEOUTS} == GDAL_HTTP_TIMEOUTS
    assert stac_service.STAC_HTTP_TIMEOUT is not None


def test_a_wapor_point_read_gives_up(silent_server, monkeypatch):
    monkeypatch.setattr(wapor_service, "GDAL_COG_ENV", {**wapor_service.GDAL_COG_ENV, **SHORT})
    started = time.monotonic()
    monkeypatch.setattr(wapor_service, "GCS_BASE", silent_server)
    assert wapor_service.point_series("L2-AETI-D", ["2026-09-D1"], -1.9, 30.1) == {"2026-09-D1": None}
    assert time.monotonic() - started < 20


def test_a_soil_point_read_gives_up(silent_server, monkeypatch):
    monkeypatch.setattr(isdasoil_service, "GDAL_HTTP_TIMEOUTS", SHORT)
    started = time.monotonic()
    with pytest.raises(RasterioIOError):
        isdasoil_service._read_point_from_source(f"{silent_server}/ph.tif", 29.5, -2.2, 1)
    assert time.monotonic() - started < 20


def test_a_sentinel1_window_read_gives_up(silent_server, monkeypatch):
    monkeypatch.setattr(sentinel1_service, "GDAL_HTTP_TIMEOUTS", SHORT)
    monkeypatch.setattr(sentinel1_service.planetary_store, "signed", lambda href: href)
    started = time.monotonic()
    assert sentinel1_service._read_band_window(f"{silent_server}/vv.tif", (30.0, -2.0, 30.1, -1.9)) is None
    assert time.monotonic() - started < 20


@pytest.fixture
def stac_server() -> Iterator[str]:
    """Base URL of a server that answers a minimal STAC API landing page."""
    import json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Landing(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({
                "type": "Catalog", "id": "local", "description": "test", "stac_version": "1.0.0",
                "conformsTo": ["https://api.stacspec.org/v1.0.0/core"], "links": [],
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Landing)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_a_stac_catalog_that_answers_is_opened_with_the_limits(stac_server, monkeypatch):
    monkeypatch.setitem(stac_service.STAC_CATALOGS, "local", stac_server)
    svc = stac_service.STACService("local")
    assert svc._pystac_client is not None
    assert svc._pystac_client._stac_io.timeout == stac_service.STAC_HTTP_TIMEOUT


def test_a_stac_catalog_that_never_answers_is_given_up(silent_server, monkeypatch):
    monkeypatch.setitem(stac_service.STAC_CATALOGS, "silent", silent_server)
    monkeypatch.setattr(stac_service, "STAC_HTTP_TIMEOUT", (2, 2))
    started = time.monotonic()
    svc = stac_service.STACService("silent")
    assert svc._pystac_client is None  # opening timed out; the service falls back to plain HTTP
    assert time.monotonic() - started < 20  # 3 tries of 2 s (STAC_HTTP_RETRIES)

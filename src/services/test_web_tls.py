"""The trusted certificates are read once, whoever asks another server (src/services/web_tls.py)."""

import ast
import ssl
from pathlib import Path

import httpx

from src.services import web_tls

SRC = Path(__file__).resolve().parents[1]
HTTPX = {"get", "post", "put", "head", "request", "stream", "Client", "AsyncClient", "HTTPTransport", "AsyncHTTPTransport"}


def _name(call: ast.Call) -> str:
    return ast.unparse(call.func)


def test_every_request_is_given_the_shared_certificates():
    without = []
    for path in SRC.rglob("*.py"):
        if path.name.startswith(("test_", "_test_", "conftest")):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.Call):
                continue
            name = _name(node)
            if name.endswith("urlopen"):
                needed = "context"
            elif name.startswith("httpx.") and name.split(".")[1] in HTTPX:
                needed = "verify"
            else:
                continue
            given = {word.arg for word in node.keywords}
            if needed not in given and "transport" not in given:
                without.append(f"{path.relative_to(SRC)}:{node.lineno} {name}")
    assert not without, f"each of these reads every certificate again and holds everybody up meanwhile; give it web_tls.context(): {without}"


def test_the_certificates_are_read_once_and_checked(monkeypatch):
    web_tls.context.cache_clear()
    read = []
    real = httpx.create_ssl_context  # what reads them, from wherever this machine keeps them
    monkeypatch.setattr(web_tls.httpx, "create_ssl_context", lambda *a, **k: (read.append(1), real(*a, **k))[1])
    clients = [httpx.Client(verify=web_tls.context()) for _ in range(25)]
    assert len(read) == 1
    assert web_tls.context().verify_mode == ssl.CERT_REQUIRED and web_tls.context().check_hostname
    for client in clients:
        client.close()

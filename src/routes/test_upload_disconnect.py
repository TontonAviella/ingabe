"""A person's connection dropping in the middle of an upload part is not a server fault."""

from unittest.mock import MagicMock

import pytest
from starlette.requests import Request

from src.routes import postgres_routes


@pytest.mark.anyio
async def test_a_dropped_connection_is_not_counted_as_a_server_error(monkeypatch):
    # 2026-12-15: 257 dropped parts were answered 500 and set off the server-error alarms.
    monkeypatch.setattr(postgres_routes, "_own_upload", lambda *a, **k: None)
    messages = iter([{"type": "http.request", "body": b"half", "more_body": True}, {"type": "http.disconnect"}])

    async def receive():
        return next(messages)

    request = Request({"type": "http", "method": "PUT", "headers": [], "path": "/"}, receive)
    response = await postgres_routes.upload_multipart_part(
        "M1", upload_id="u", s3_key="k", part_number=1, request=request, session=MagicMock())
    assert response.status_code == 499

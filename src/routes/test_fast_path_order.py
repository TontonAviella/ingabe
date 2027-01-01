"""The order in which the chat loop tries its deterministic fast paths (_run_first_fast_path)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import src.routes.message_routes as message_routes


def _patch_handlers(monkeypatch, calls: list[str], answers: dict[str, bool]) -> None:
    def handler(name: str):
        async def run(**kwargs):
            calls.append(name)
            assert kwargs["openai_messages"][-1]["content"] == "houses"
            return answers[name]

        return run

    monkeypatch.setattr(message_routes, "_maybe_run_fast_admin_boundary_turn", handler("admin"))
    monkeypatch.setattr(message_routes, "_maybe_run_fast_place_plants_turn", handler("place"))
    monkeypatch.setattr(message_routes, "_maybe_run_fast_raster_object_turn", handler("objects"))
    monkeypatch.setattr(message_routes, "_maybe_run_fast_satellite_view_turn", handler("satellite"))
    monkeypatch.setattr(message_routes, "_maybe_run_fast_photo_card_turn", handler("card"))
    monkeypatch.setattr(message_routes, "_maybe_run_fast_raster_context_turn", handler("context"))
    monkeypatch.setattr(message_routes, "_maybe_run_fast_raster_fact_turn", handler("facts"))


def _run() -> str | None:
    return asyncio.run(
        message_routes._run_first_fast_path(
            map_id="Mmap",
            session=SimpleNamespace(get_org_id=lambda: None),
            user_id="Uuser",
            conversation=SimpleNamespace(id="Cconversation"),
            openai_messages=[{"role": "user", "content": "houses"}],
        )
    )


def test_first_fast_path_stops_after_first_match(monkeypatch) -> None:
    calls: list[str] = []
    _patch_handlers(monkeypatch, calls, {"admin": False, "place": False, "objects": True, "satellite": True, "card": True, "context": True, "facts": True})

    assert _run() == "raster_object"
    assert calls == ["admin", "place", "objects"]


def test_no_fast_path_tries_all_in_order_and_leaves_the_turn_to_the_model(monkeypatch) -> None:
    calls: list[str] = []
    _patch_handlers(monkeypatch, calls, {"admin": False, "place": False, "objects": False, "satellite": False, "card": False, "context": False, "facts": False})

    assert _run() is None
    assert calls == ["admin", "place", "objects", "satellite", "card", "context", "facts"]


def test_the_photos_names_are_read_once_and_only_for_a_question_about_a_photo(monkeypatch) -> None:
    from contextlib import asynccontextmanager

    read: list[str] = []

    @asynccontextmanager
    async def conn(name, **kwargs):
        read.append(name)
        yield None

    async def rasters(_conn, map_id):
        return [{"name": "East field map"}]

    monkeypatch.setattr(message_routes, "async_conn", conn)
    monkeypatch.setattr(message_routes, "_map_rasters", rasters)
    monkeypatch.setattr(message_routes, "get_request_industry", lambda: "agriculture")

    def tool(text: str) -> str | None:
        call = asyncio.run(message_routes._fast_call(text, map_id="Mmap", user_id="Uuser", partner_id=None))
        return call.tool_name if call else None

    assert tool("Show me Karongi district") == "show_admin_boundary" and tool("hello") is None and read == []
    assert tool("When should beans be planted on East field map?") is None and len(read) == 1


def test_a_small_field_is_not_told_as_nothing():
    """0.04 ha was told as "0" (2027-01-01)."""
    said = {0.04: "0.04", 0.004: "less than 0.01", 0: "0", 0.1: "0.1", 2.0: "2", 14.87: "14.9", 1234.6: "1,235", None: "None"}
    assert {value: message_routes._format_fast_ha(value) for value in said} == said

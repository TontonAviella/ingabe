"""What Sage says of alerts, yield and growth is what the newest scan found (found 2026-12-28: alerts of weeks since put right were still told)."""
import uuid
from unittest.mock import AsyncMock

import pytest

from src.database.pool import get_async_db_connection
from src.services.legacy_tool_shim import LegacyToolContext, execute_legacy_tool

A = f"Here-{uuid.uuid4().hex[:8]}"


class _Undone(Exception):
    pass


async def _told(monkeypatch, tool: str, rows: list[str], key: str, **arguments) -> list[dict]:
    from src.routes import message_routes

    monkeypatch.setattr(message_routes, "_ensure_rwanda_postgis_connection", AsyncMock(return_value=None))
    async with get_async_db_connection() as conn:
        try:
            async with conn.transaction():
                for table in ("anomaly_alerts_cache", "yield_risk_cache", "phenology_cache"):
                    await conn.execute(f"DELETE FROM {table}")
                for row in rows:
                    await conn.execute(row.replace("HERE", A))
                result = await execute_legacy_tool(tool, LegacyToolContext(
                    user_id="u", partner_id="p", conversation_id=1, map_id="M", project_id="P", conn=conn, arguments=arguments))
                raise _Undone
        except _Undone:
            return result[key]


def _alert(ago: str, z: float, day: str = "2026-12-11") -> str:
    return ("INSERT INTO anomaly_alerts_cache (district, anomaly_date, observed_ndvi, expected_ndvi, z_score, severity, computed_at) "
            f"VALUES ('HERE', '{day}', 0.4, 0.6, {z}, 'moderate', now() - interval '{ago}')")


@pytest.mark.anyio
@pytest.mark.postgres
@pytest.mark.parametrize("rows, told", [
    ([_alert("3 hours", -4.0), _alert("1 minute", -2.2)], [-2.2]),  # a worse one of an older scan
    ([_alert("2 minutes", -2.2), _alert("1 minute", -2.2)], [-2.2]),  # a scan run twice
    ([_alert("1 minute", -2.2), _alert("1 minute", -2.6, "2026-12-18")], [-2.6, -2.2]),
    ([_alert("8 days", -4.0)], []),  # this week's scan found none
])
async def test_only_the_newest_scans_alerts_are_told(monkeypatch, rows, told):
    assert [a["z_score"] for a in await _told(monkeypatch, "get_anomaly_alerts", rows, "alerts")] == told


@pytest.mark.anyio
@pytest.mark.postgres
async def test_a_district_has_one_yield_answer_the_newest(monkeypatch):
    rows = [f"INSERT INTO yield_risk_cache (district, risk_level, computed_at) VALUES ('HERE', '{level}', now() - interval '{ago}')"
            for level, ago in (("critical", "3 hours"), ("normal", "1 minute"))]
    assert [a["risk_level"] for a in await _told(monkeypatch, "get_yield_risk", rows, "assessments")] == ["normal"]


@pytest.mark.anyio
@pytest.mark.postgres
async def test_a_district_that_left_a_stage_is_not_listed_under_it(monkeypatch):
    rows = [f"INSERT INTO phenology_cache (district, current_stage, computed_at) VALUES ('HERE', '{stage}', now() - interval '{ago}')"
            for stage, ago in (("peak", "7 days"), ("senescence", "1 minute"), ("dormant", "14 days"))]
    assert [d["current_stage"] for d in await _told(monkeypatch, "get_crop_growth_stage", rows, "districts", stage="senescence")] == ["senescence"]
    assert await _told(monkeypatch, "get_crop_growth_stage", rows, "districts", district=A) == [
        {"district": A, "current_stage": "senescence", "peak_ndvi": None, "peak_date": None, "green_up_start": None,
         "senescence_start": None, "harvest_date": None, "observations": None}]

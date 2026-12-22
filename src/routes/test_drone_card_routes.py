"""The list of a farm photo's questions, end to end (src/routes/drone_card_routes.py), on a small photo in real object
storage. The remote sources are replaced; everything between them and the page is not."""

from __future__ import annotations

import asyncio
import json

import numpy as np
import pytest
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from src._test_anthropic_api import AnthropicApi
from src.dependencies.session import verify_session_required
from src.routes import drone_card_routes as routes
from src.routes.test_field_tap_routes import _admin, _as, photo  # noqa: F401  (photo is a fixture)
from src.services import background_jobs, isdasoil_service, photo_context, place_readings, wapor_service
from src.services.test_document_pages import _pdf
from src.services.test_farm_records import SOIL_READING, _claude_reads
from src.utils import get_bucket_name, get_s3_client
from src.wsgi import app

SOIL = {"ph": {"label": "Soil pH", "value": 5.28, "unit": "", "likely_range": [5.11, 5.45]}}


@pytest.fixture
def sources(monkeypatch, tmp_path):
    """What the two open sources of a photo's place answer, and how often each was asked; nothing kept of any place."""
    state = {"water": 1.23, "asked": []}

    def soil(lon, lat, properties):
        state["asked"].append("soil")
        return {"status": "success", "properties": SOIL}

    def water(lat, lon, date_from, date_to):
        state["asked"].append("water")
        if state["water"] is None:
            return {"status": "error", "error": "offline"}
        return {"status": "success", "summary": {"mean_et_mm_per_day": state["water"]}}

    async def no_plots(*args, **kwargs):  # finding them takes minutes and a model
        return None, None

    monkeypatch.setattr(place_readings, "_KEEP_DIR", tmp_path / "readings")
    monkeypatch.setattr(isdasoil_service, "query_soil_point", soil)
    monkeypatch.setattr(wapor_service, "query_et", water)
    monkeypatch.setattr(routes, "_warm_satellite_view", lambda *args, **kwargs: None)  # remote reads of its own
    monkeypatch.setattr(photo_context, "_found_plots", no_plots)
    yield state
    app.dependency_overrides.pop(verify_session_required, None)


async def _green_photo(ids) -> str:
    """Put a green photo of 50 by 50 metres in Rwanda in storage as this layer's; the address of its questions."""
    west, south, east, north = 30.1240, -1.9450, 30.1245, -1.9445
    with MemoryFile() as memory:
        with memory.open(driver="GTiff", width=100, height=100, count=3, dtype="uint8", crs="EPSG:4326",
                         transform=from_origin(west, north, (east - west) / 100, (north - south) / 100)) as ds:
            ds.write(np.stack([np.full((100, 100), value, "uint8") for value in (80, 150, 60)]))
        get_s3_client().put_object(Bucket=get_bucket_name(), Key=ids["key"], Body=memory.read())
    conn = await _admin()
    try:
        await conn.execute("UPDATE map_layers SET bounds = $2 WHERE layer_id = $1", ids["layer"], [west, south, east, north])
    finally:
        await conn.close()
    return f"/api/layer/{ids['layer']}/cards"


async def _said(client, cards: str) -> dict[str, str]:
    """The one line under the soil's question and the water's in the list."""
    listed = await client.get(cards)
    assert listed.status_code == 200, listed.text
    return {card["id"]: card["preview"] for service in listed.json()["services"] for card in service["cards"]
            if card["id"] in ("soil", "water")}


async def _read(ids) -> None:
    """Wait for the reading of the place that the list started."""
    key = photo_context.readings_job_key(ids["layer"])
    for _ in range(500):
        job = background_jobs.status(key)
        if job is None or job.state != "running":
            return
        await asyncio.sleep(0.01)
    pytest.fail("the reading of the place did not end")


@pytest.mark.anyio
async def test_the_list_reads_the_soil_and_the_water_of_its_place_once_and_then_gives_the_figures(client, photo, sources):  # noqa: F811
    ids = await photo(prepared=False)
    cards = await _green_photo(ids)
    _as(ids["owner"])
    assert await _said(client, cards) == {"soil": "Reading the soil estimate for this place.",
                                          "water": "Reading the satellite's figure for this place."}
    await _read(ids)
    for _ in range(2):
        assert await _said(client, cards) == {
            "soil": "The soil here is probably acid: pH about 5.3. A first estimate.",
            "water": "About 1.2 mm a day over the last six weeks, seen from the satellite."}
    assert sources["asked"] == ["soil", "water"]


@pytest.mark.anyio
async def test_a_figure_that_could_not_be_read_is_in_the_list_once_its_answer_was_opened(client, photo, sources):  # noqa: F811
    ids = await photo(prepared=False)
    cards = await _green_photo(ids)
    _as(ids["owner"])
    sources["water"] = None
    await _said(client, cards)
    await _read(ids)
    for _ in range(2):  # the failure is said, and not asked about again at every look at the list
        assert await _said(client, cards) == {
            "soil": "The soil here is probably acid: pH about 5.3. A first estimate.",
            "water": "The satellite's figure for this place could not be read just now. Open this to try again."}
    assert sources["asked"] == ["soil", "water"]
    sources["water"] = 1.23
    answer = (await client.get(f"{cards}/water")).json()
    assert "about 1.2 mm of water a day" in answer["what"]
    assert (await _said(client, cards))["water"] == "About 1.2 mm a day over the last six weeks, seen from the satellite."
    assert sources["asked"] == ["soil", "water", "water"]


@pytest.mark.anyio
async def test_a_soil_report_added_as_a_pdf_answers_the_question_about_the_soil(client, photo, sources, monkeypatch):  # noqa: F811
    """From the file a person adds to the words they read; only Claude itself is stood in for."""
    api = AnthropicApi(json.dumps(SOIL_READING)[:300], "length")
    _claude_reads(monkeypatch, api)
    ids = await photo(prepared=False)
    cards = await _green_photo(ids)
    _as(ids["owner"])

    async def add():
        return await client.post(f"/api/layer/{ids['layer']}/records",
                                 files={"file": ("report.pdf", _pdf("Sample S1 pH 4.9"), "application/pdf")})

    cut = await add()
    assert (cut.status_code, cut.json()["detail"]) == (
        400, "This document could not be read to its end. Try again, or add it in smaller parts.")
    api.text, api.finish_reason = json.dumps(SOIL_READING), "stop"
    added = await add()
    assert added.status_code == 200, added.text
    assert added.json()["soil_samples"] == len(SOIL_READING["soil_samples"])
    assert (await add()).json()["id"] == added.json()["id"]  # sent twice, it counts once
    said = (await client.get(f"{cards}/soil")).json()["what"]
    assert f"has {len(SOIL_READING['soil_samples'])} samples" in said  # the report's own numbers, not the estimate

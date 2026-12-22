"""The list of a farm photo's questions, end to end (src/routes/drone_card_routes.py), on a small photo in real object
storage. The remote sources are replaced; everything between them and the page is not."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import uuid

import numpy as np
import pytest
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from src._test_anthropic_api import AnthropicApi
from src.dependencies.redis_client import get_async_redis
from src.dependencies.session import verify_session_required
from src.routes import drone_card_routes as routes
from src.routes.test_field_tap_routes import VIEWER, _admin, _as, photo  # noqa: F401  (photo is a fixture)
from src.services import background_jobs, close_look, isdasoil_service, photo_context, place_readings, wapor_service
from src.services.test_document_pages import _pdf
from src.services.test_farm_records import SOIL_READING, _claude_reads
from src.utils import get_bucket_name, get_s3_client
from src.wsgi import app

SOIL = {"ph": {"label": "Soil pH", "value": 5.28, "unit": "", "likely_range": [5.11, 5.45]}}
WATER_SAID = "About 1.2 litres of water a day on each square metre, over the last six weeks."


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


async def _green_photo(ids, dtype: str = "uint8") -> str:
    """Put a green photo of 50 by 50 metres in Rwanda in storage as this layer's, under a name of its own (what is read of a
    photo is kept by its name); the address of its questions."""
    ids["key"] = f"test/field_taps/{uuid.uuid4().hex}.tif"
    west, south, east, north = 30.1240, -1.9450, 30.1245, -1.9445
    with MemoryFile() as memory:
        with memory.open(driver="GTiff", width=100, height=100, count=3, dtype=dtype, crs="EPSG:4326",
                         transform=from_origin(west, north, (east - west) / 100, (north - south) / 100)) as ds:
            ds.write(np.stack([np.full((100, 100), value, dtype) for value in (80, 150, 60)]))
            for band, colour in enumerate(("Red", "Green", "Blue"), 1):
                ds.set_band_description(band, colour)
        get_s3_client().put_object(Bucket=get_bucket_name(), Key=ids["key"], Body=memory.read())
    conn = await _admin()
    try:
        await conn.execute("UPDATE map_layers SET bounds = $2, metadata = metadata || $3::jsonb WHERE layer_id = $1", ids["layer"],
                           [west, south, east, north], json.dumps({"cog_key": ids["key"]}))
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
            "water": WATER_SAID}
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
    assert "about 1.2 litres of water a day on each square metre" in answer["what"]
    assert (await _said(client, cards))["water"] == WATER_SAID
    assert sources["asked"] == ["soil", "water", "water"]


async def _close_look_card(client, cards: str):
    listed = (await client.get(cards)).json()
    return next((card for service in listed["services"] for card in service["cards"] if card["id"] == "close_look"), None)


@pytest.mark.anyio
async def test_a_close_look_is_taken_when_a_person_asks_and_answers_one_of_the_questions(client, photo, sources, monkeypatch):  # noqa: F811
    """It has no address of its own to read: the list says how it stands, and its answer what it saw."""
    ids = await photo(prepared=False)
    cards = await _green_photo(ids)
    asking, here, looked = asyncio.Event(), f"/api/layer/{ids['layer']}/close-look", []

    async def look_at_raster(redis, s3, bucket, cog_key, url, place, project_id=None, crops=()):
        looked.append(place)
        await asking.wait()
        await s3.put_object(Bucket=bucket, Key=f"{close_look.raster_key(cog_key, project_id)}/square1.jpg", Body=b"a picture",
                            ContentType="image/jpeg")
        return {"method": close_look.METHOD, "place": place, "field": {"worth_a_look": ["the track is worn"], "cannot_tell": []},
                "squares": [{"n": 1, "lon": 30.1242, "lat": -1.9447, "crops": [], "bare_or_gaps": "", "weeds": "",
                             "stress_or_disease": "", "odd": "a gate"}]}

    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.delenv("CLOSE_LOOK", raising=False)
    monkeypatch.setattr(close_look, "look_at_raster", look_at_raster)
    try:
        _as(ids["owner"])
        card = await _close_look_card(client, cards)
        assert (card["status"], card["must_ask"]) == ("partly", True)
        assert (await client.get(f"{cards}/close_look")).json()["look"]["state"] == "none"
        assert looked == []  # opening the questions sends nothing out

        _as(VIEWER)
        assert (await client.post(here)).status_code == 403
        assert looked == []

        _as(ids["owner"])
        for _ in range(2):  # a second press while it is being taken starts no other
            asked = await client.post(here)
            assert (asked.status_code, asked.json()) == (200, {"state": "working"})
        assert (await _close_look_card(client, cards))["status"] == "working"
        assert (await client.get(f"{here}/squares/1.jpg")).status_code == 404
        asking.set()
        for _ in range(200):
            if (await _close_look_card(client, cards))["status"] == "ready":
                break
            await asyncio.sleep(0.02)
        _as(VIEWER)  # who may only look reads what was found
        answer = (await client.get(f"{cards}/close_look")).json()
        assert answer["what"].startswith("1 thing to check on the ground.")
        assert answer["look"]["checks"] == ["The track is worn."]
        (place,) = answer["look"]["places"]
        assert place["said"] == [{"label": "Also seen", "text": "A gate."}]
        picture = await client.get(place["picture"])
        assert (picture.status_code, picture.content) == (200, b"a picture")
        assert len(looked) == 1
        _as(ids["owner"])
        assert (await client.post(here)).json() == {"state": "ready"}
        assert len(looked) == 1  # a kept look is not asked again
    finally:
        asking.set()
        s3, bucket = get_s3_client(), get_bucket_name()
        for item in s3.list_objects_v2(Bucket=bucket, Prefix=close_look.raster_key(ids["key"])).get("Contents", []):
            s3.delete_object(Bucket=bucket, Key=item["Key"])


@pytest.mark.anyio
async def test_there_is_no_close_look_at_a_photo_that_is_no_plain_picture(client, photo, sources, monkeypatch):  # noqa: F811
    """The model is shown the photo's red, green and blue as they are; values of sixteen bits are no picture."""
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.delenv("CLOSE_LOOK", raising=False)
    ids = await photo(prepared=False)
    cards = await _green_photo(ids, "uint16")
    _as(ids["owner"])
    assert set(await _said(client, cards)) == {"soil", "water"}
    assert await _close_look_card(client, cards) is None


@pytest.mark.anyio
async def test_a_close_look_that_takes_longer_than_its_lock_is_still_being_taken(monkeypatch):
    """A large photo is asked up to eleven questions, one after the other. When that took longer than the lock of a run that was
    cut off may stand, the answer said the look had failed, beside a button that started a second one."""
    monkeypatch.setattr(close_look, "LOCK_TTL_S", 2)
    redis, name, answered = get_async_redis(), f"raster:{uuid.uuid4().hex}", asyncio.Event()
    assert await close_look.run_once(redis, name, answered.wait)
    await asyncio.sleep(2.5)
    assert await close_look.running(redis, name)
    answered.set()
    await asyncio.gather(*close_look._tasks)
    assert not await close_look.running(redis, name) and not await close_look.unanswered(redis, name)


@pytest.mark.anyio
async def test_a_close_look_that_gave_no_answer_says_so_and_can_be_asked_for_again(client, photo, sources, monkeypatch):  # noqa: F811
    ids = await photo(prepared=False)
    cards = await _green_photo(ids)
    here, looked = f"/api/layer/{ids['layer']}/close-look", []

    async def look_at_raster(*args, **kwargs):
        looked.append(1)
        raise RuntimeError("the model did not answer")

    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.delenv("CLOSE_LOOK", raising=False)
    monkeypatch.setattr(close_look, "look_at_raster", look_at_raster)
    _as(ids["owner"])
    for times in (1, 2):
        assert (await client.post(here)).status_code == 200
        for _ in range(200):
            if (card := await _close_look_card(client, cards))["status"] != "working" and len(looked) == times:
                break
            await asyncio.sleep(0.02)
        assert (card["preview"], card["must_ask"]) == ("The close look did not work this time.", True)
        answer = (await client.get(f"{cards}/close_look")).json()
        assert (answer["what"], answer["look"]["state"]) == ("The close look did not work this time.", "failed")
    # with the day's money spent it says that before anyone asks, and asking starts nothing
    async def all_of_it(redis):
        return close_look.daily_usd()

    monkeypatch.setattr(close_look, "spent_today", all_of_it)
    assert (await _close_look_card(client, cards))["preview"] == "Ingabe has taken all the close looks it can for today."
    assert (await client.post(here)).json() == {"state": "spent"}
    assert len(looked) == 2


@pytest.mark.anyio
async def test_the_other_questions_are_there_when_the_close_look_cannot_be_read(client, photo, sources):  # noqa: F811
    ids = await photo(prepared=False)
    cards = await _green_photo(ids)
    s3, bucket, key = get_s3_client(), get_bucket_name(), f"{close_look.raster_key(ids['key'])}/look.json"
    s3.put_object(Bucket=bucket, Key=key, Body=json.dumps(["not a look"]).encode())
    try:
        _as(ids["owner"])
        assert await _close_look_card(client, cards) is None
        assert set(await _said(client, cards)) == {"soil", "water"}
    finally:
        s3.delete_object(Bucket=bucket, Key=key)


@pytest.mark.anyio
async def test_the_zones_file_is_the_zones_of_this_photo_without_the_colour_key_of_the_map(client, photo, sources, monkeypatch):  # noqa: F811
    ids = await photo(prepared=False)
    zones = (await _green_photo(ids)).replace("/cards", "/zones.geojson")
    _as(ids["owner"])
    none = await client.get(zones)
    assert none.status_code == 409 and none.json()["detail"] == "This photo has no field zones yet"

    square = {"type": "Polygon", "coordinates": [[[30.1241, -1.9449], [30.1242, -1.9449], [30.1242, -1.9448], [30.1241, -1.9449]]]}
    kept = {"geojson": {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": square, "properties": {"field": "Field 1", "zone": "low", "group": "least_green"}}]}}
    whole = photo_context.load

    async def with_zones(*args, **kwargs):
        context = await whole(*args, **kwargs)
        return dataclasses.replace(context, here=dataclasses.replace(context.here, zones=kept))

    monkeypatch.setattr(photo_context, "load", with_zones)
    got = await client.get(zones)
    assert got.status_code == 200, got.text
    assert got.json()["features"] == [{"type": "Feature", "geometry": square, "properties": {"field": "Field 1", "zone": "low"}}]
    assert got.headers["content-disposition"].endswith('_zones.geojson"') and got.headers["cache-control"] == "private, no-store"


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

"""Farm records read from documents, with the vision model replaced by fixed readings (no paid calls)."""

from __future__ import annotations

import asyncio
import base64
import io
import json

import numpy as np
import pytest
from PIL import Image

from src._test_anthropic_api import HAIKU, AnthropicApi
from src.services import document_pages, farm_records
from src.services.test_document_pages import _pdf, _photo_file, _shown

SOIL_READING = {
    "kind": "soil_report", "title": "Soil Analysis Report", "source": "Example Soil Laboratory", "date": "26/09/2026",
    "soil_samples": [
        {"sample": "S1", "place": "Block A-01", "depth": "0-20 cm", "ph": 5.2, "organic_carbon": 11.0,
         "organic_carbon_unit": "g/kg", "nitrogen": 0.9, "nitrogen_unit": "g/kg", "phosphorus": 6.4,
         "phosphorus_unit": "mg/kg", "phosphorus_method": "Bray II", "potassium": 70.4, "potassium_unit": "mg/kg",
         "texture": "Sandy clay loam"},
        {"sample": "S2", "place": "Block A-04", "depth": "0-20 cm", "ph": 5.8, "organic_carbon": 1.65,
         "organic_carbon_unit": "%", "nitrogen": 0.14, "nitrogen_unit": "%", "phosphorus": 11.2, "phosphorus_unit": "ppm",
         "phosphorus_method": "Bray II", "potassium": 0.31, "potassium_unit": "cmol(+)/kg", "texture": "Clay loam"},
    ],
    "harvests": [], "warnings": [],
}


def test_units_are_converted_in_code():
    assert farm_records.nitrogen_percent(0.9, "g/kg") == pytest.approx(0.09)
    assert farm_records.nitrogen_percent(0.14, "%") == 0.14
    assert farm_records.potassium_cmol_kg(70.4, "mg/kg") == pytest.approx(0.18, abs=0.001)
    assert farm_records.potassium_cmol_kg(0.31, "meq/100 g") == 0.31
    assert farm_records.phosphorus_mg_kg(6.4, "ppm") == 6.4
    assert farm_records.nitrogen_percent(3.0, "lbs/acre") is None  # a unit Ingabe does not know is not guessed


def test_a_soil_reading_becomes_samples_in_one_set_of_units():
    doc = farm_records.to_document(SOIL_READING, "report.pdf", "key", "openai/gpt-6-luna", "d1")
    assert doc.kind == farm_records.SOIL_REPORT and len(doc.soil_samples) == 2
    s1 = doc.soil_samples[0]
    assert (s1.nitrogen_percent, s1.organic_carbon_percent) == (pytest.approx(0.09), pytest.approx(1.1))
    assert s1.potassium_cmol_kg == pytest.approx(0.18, abs=0.001) and s1.phosphorus_method == "Bray II"
    assert doc.harvests == []


def test_harvest_yields_need_an_area():
    raw = {"kind": "harvest_records", "title": None, "source": None, "date": None, "soil_samples": [], "warnings": [],
           "harvests": [{"plot": "A-01", "farmer": "Test farmer 1", "crop": "maize", "season": "2026A",
                         "date": "18/07/2026", "harvest_kg": 210, "area_ha": 0.08},
                        {"plot": "A-02", "farmer": None, "crop": "maize", "season": "2026A", "date": None,
                         "harvest_kg": 500, "area_ha": None}]}
    doc = farm_records.to_document(raw, "register.jpg", "key", "m", "d2")
    assert doc.harvests[0].tonnes_per_ha == pytest.approx(2.625)
    assert doc.harvests[1].tonnes_per_ha is None


def test_other_documents_add_nothing():
    raw = {**SOIL_READING, "kind": "other"}
    doc = farm_records.to_document(raw, "invoice.pdf", "key", "m", "d3")
    assert doc.kind == "other" and doc.soil_samples == [] and doc.harvests == []


def _claude_reads(monkeypatch, api):
    """Documents read by Claude Haiku 5.5 at `api`, with an empty store of kept readings; returns the store."""
    kept = {}

    async def load(kind, key):
        return kept.get(key)

    async def save(kind, key, value):
        kept[key] = value

    monkeypatch.setattr(farm_records.llm_cache, "_load", load)
    monkeypatch.setattr(farm_records.llm_cache, "_save", save)
    monkeypatch.setattr(farm_records.drone_vision, "vision_client", lambda: (api.client(), HAIKU))
    return kept


def test_claude_reads_a_pdf_and_the_same_file_again_costs_nothing(monkeypatch):
    api = AnthropicApi(json.dumps(SOIL_READING))
    _claude_reads(monkeypatch, api)
    pdf = _pdf("Sample S1 pH 5.2")
    for _ in range(2):
        assert asyncio.run(farm_records.read_document(pdf, "report.pdf", "application/pdf")) == (SOIL_READING, HAIKU)
    assert len(api.sent) == 1
    assert api.sent[0]["max_tokens"] > 16_000  # 30 lab samples did not fit in the usual 4,096 (2026-12-22)
    # what document_pages says of a scan's text is a fact; what to do about it is said here
    assert "the picture of the page is what counts" in api.sent[0]["messages"][0]["content"]


def test_a_photo_goes_as_it_was_taken_unless_claude_would_refuse_its_size(monkeypatch):
    api = AnthropicApi(json.dumps(SOIL_READING))
    _claude_reads(monkeypatch, api)
    noise = np.random.default_rng(1).integers(0, 256, (2400, 3000, 3), np.uint8)
    usual = _photo_file(np.full((300, 400, 3), 200, np.uint8))
    heavy = _photo_file(noise, quality=100, held=6)
    wide = _photo_file(np.zeros((90, 8400, 3), np.uint8))
    assert len(heavy) > document_pages.MAX_PHOTO_BYTES > len(wide)
    for photo in (usual, heavy, wide):
        assert asyncio.run(farm_records.read_document(photo, "page.jpg", "image/jpeg")) == (SOIL_READING, HAIKU)
    sent = [request["messages"][1]["content"][0] for request in api.sent]
    assert base64.b64decode(sent[0]["image_url"]["url"].split(",")[1]) == usual
    assert _shown(sent[1]).size == (1600, 2000)  # and turned as the phone was held
    assert _shown(sent[2]).size == (2000, 21)


@pytest.mark.parametrize("inside, named", [
    ("JPEG", "image/png"), ("PNG", "image/jpeg"), ("WEBP", "image/jpeg"), ("MPO", "image/jpeg")])  # MPO: some phones' JPEG
def test_a_photo_is_called_by_what_is_in_it_whatever_its_name_says(monkeypatch, inside, named):
    api = AnthropicApi(json.dumps(SOIL_READING))
    _claude_reads(monkeypatch, api)
    out, page = io.BytesIO(), Image.new("RGB", (40, 30))
    page.save(out, inside, **({"save_all": True, "append_images": [page]} if inside == "MPO" else {}))
    assert asyncio.run(farm_records.read_document(out.getvalue(), "page", named)) == (SOIL_READING, HAIKU)


def test_a_document_read_only_in_part_is_refused_in_plain_words_and_not_kept(monkeypatch):
    whole = json.dumps(SOIL_READING)
    api = AnthropicApi(whole[:200], "length")  # a long list of harvests runs past the room for an answer
    kept = _claude_reads(monkeypatch, api)
    with pytest.raises(ValueError, match="smaller parts") as refused:
        asyncio.run(farm_records.read_document(b"plot,kg", "harvest.csv", "text/csv"))
    assert not isinstance(refused.value, json.JSONDecodeError) and kept == {}
    api.text, api.finish_reason = whole, "stop"
    assert asyncio.run(farm_records.read_document(b"plot,kg", "harvest.csv", "text/csv"))[0] == SOIL_READING


def test_a_reading_that_takes_too_long_is_given_up_in_plain_words(monkeypatch):
    async def slowly(*_):
        await asyncio.sleep(1)
        return []

    api = AnthropicApi(json.dumps(SOIL_READING))
    kept = _claude_reads(monkeypatch, api)
    monkeypatch.setattr(document_pages, "open_document", slowly)
    monkeypatch.setattr(farm_records, "READ_LIMIT_S", 0.05)
    with pytest.raises(ValueError, match="smaller parts"):
        asyncio.run(farm_records.read_document(b"plot,kg", "harvest.csv", "text/csv"))
    assert api.sent == [] and kept == {}


class _FakeS3:
    class exceptions:
        class NoSuchKey(Exception):
            pass

    def __init__(self):
        self.objects: dict[str, bytes] = {}

    async def put_object(self, Bucket, Key, Body, ContentType):
        self.objects[Key] = Body

    async def list_objects_v2(self, Bucket, Prefix, **_):
        return {"Contents": [{"Key": k} for k in self.objects if k.startswith(Prefix)]}

    async def delete_object(self, Bucket, Key):
        del self.objects[Key]

    async def get_object(self, Bucket, Key):
        if Key not in self.objects:
            raise self.exceptions.NoSuchKey()
        data = self.objects[Key]

        class _Body:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def read(self):
                return data

        return {"Body": _Body()}


def test_documents_are_kept_per_project_with_their_file(monkeypatch):
    async def fake_read(content, filename, content_type):
        return SOIL_READING, "openai/gpt-6-luna"

    monkeypatch.setattr(farm_records, "read_document", fake_read)
    s3 = _FakeS3()
    doc = asyncio.run(farm_records.add_document(s3, "b", "P1", b"%PDF", "report.pdf", "application/pdf"))
    assert s3.objects[doc.file_key] == b"%PDF"
    records = asyncio.run(farm_records.load_records(s3, "b", "P1"))
    assert [d.id for d in records] == [doc.id] and len(farm_records.soil_samples(records)) == 2
    assert asyncio.run(farm_records.load_records(s3, "b", "P2")) == []


def test_the_same_file_added_again_counts_once(monkeypatch):
    async def fake_read(content, filename, content_type):
        return SOIL_READING, "claude-haiku-5-5"

    async def add(name):
        return await farm_records.add_document(s3, "b", "P1", b"%PDF", name, "application/pdf")

    monkeypatch.setattr(farm_records, "read_document", fake_read)
    s3 = _FakeS3()
    first, again = asyncio.run(add("report.pdf")), asyncio.run(add("report (1).pdf"))
    records = asyncio.run(farm_records.load_records(s3, "b", "P1"))
    assert again == first and records == [first] and len(farm_records.soil_samples(records)) == 2
    assert [key for key in s3.objects if "/files/" in key] == [first.file_key]
    asyncio.run(farm_records.remove_document(s3, "b", "P1", first.id))
    assert asyncio.run(add("report.pdf")).id != first.id  # taken out, it can be added again


def test_the_reading_schema_stays_within_the_models_limit_and_empty_text_is_not_kept():
    def unions(schema):
        if isinstance(schema, dict):
            return int(isinstance(schema.get("type"), list)) + sum(unions(v) for v in schema.values())
        return sum(unions(v) for v in schema) if isinstance(schema, list) else 0

    assert unions(farm_records._SCHEMA) <= 16  # Anthropic refuses more either-or fields than this
    raw = {"kind": farm_records.SOIL_REPORT, "title": "", "source": " ", "date": "", "harvests": [], "warnings": [],
           "soil_samples": [{"sample": "S1", "place": "", "depth": "", "ph": 5.0, "coordinates": "", "texture": ""}]}
    doc = farm_records.to_document(raw, "f.csv", "k", "m", "d")
    assert doc.title is None and doc.source is None
    assert doc.soil_samples[0].place is None and doc.soil_samples[0].coordinates is None


def test_a_document_is_removed_with_its_file_and_the_others_stay(monkeypatch):
    async def fake_read(content, filename, content_type):
        return SOIL_READING, "m"

    monkeypatch.setattr(farm_records, "read_document", fake_read)
    s3 = _FakeS3()
    first = asyncio.run(farm_records.add_document(s3, "b", "P1", b"one", "one.pdf", "application/pdf"))
    second = asyncio.run(farm_records.add_document(s3, "b", "P1", b"two", "two.pdf", "application/pdf"))
    gone = asyncio.run(farm_records.remove_document(s3, "b", "P1", first.id))
    assert gone is not None and gone[0].id == first.id and gone[1] is True and first.file_key not in s3.objects
    # the list of documents is not rewritten (an upload on another worker at that moment is not lost, and a removed
    # document a racing upload wrote back stays removed)
    assert len(json.loads(s3.objects["farm_records/v1/P1/records.json"])) == 2
    assert [d.id for d in asyncio.run(farm_records.load_records(s3, "b", "P1"))] == [second.id]
    assert s3.objects[second.file_key] == b"two"
    assert asyncio.run(farm_records.remove_document(s3, "b", "P1", "nope")) is None  # nothing changes
    assert [d.id for d in asyncio.run(farm_records.load_records(s3, "b", "P1"))] == [second.id]


@pytest.mark.parametrize("unit", ["", None, "  "])
def test_a_figure_without_a_unit_on_the_paper_is_not_used(unit):
    """0.9 without a unit is 0.9 % or 0.9 g/kg, ten times apart. Until 2027-01-01 it was taken as %."""
    for to in (farm_records.nitrogen_percent, farm_records.organic_carbon_percent, farm_records.phosphorus_mg_kg, farm_records.potassium_cmol_kg):
        assert to(0.9, unit) is None

from datetime import datetime, timezone

import pytest

from src.services.brain_context import (
    build_brain_context_packet,
    extract_user_message_text,
)
from src.services.brain_service import Page, SearchResult


def _page(slug: str, title: str, truth: str) -> Page:
    return Page(
        id=1,
        slug=slug,
        type="field",
        title=title,
        compiled_truth=truth,
        timeline="",
        frontmatter={},
        content_hash=None,
        owner_uuid="00000000-0000-0000-0000-000000000001",
        viewer_uuids=[],
        editor_uuids=[],
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )


class AllInScope:
    """Every page is the user's own (scope filtering is tested separately)."""

    async def slugs_in_user_scope(self, conn, slugs):
        return set(slugs)

    async def pages_about(self, conn, names, limit=3):
        return []

    async def has_notes(self, conn):
        return False


class LayerOnlyBrain(AllInScope):
    async def search_hybrid(self, conn, query, embedding=None, limit=None, type=None):
        return [
            SearchResult(
                slug="layer-lold123",
                page_id=11,
                title="Old demo layer",
                type="field",
                chunk_text="This old layer should not appear on a blank current map.",
                chunk_source="compiled_truth",
                score=0.91,
            )
        ]

    async def get_pages_in_bbox(self, conn, bbox, limit=50, type=None, layer_ids=None, without_type=None):
        return [
            _page(
                "layer-lold123-f0",
                "Old demo feature",
                "This old feature intersects the viewport but is not visible on the map.",
            )
        ]

    async def list_pages(self, conn, limit=100, offset=0, type=None, tag=None):
        return [_page("layer-lold123", "Old demo layer", "Recent old layer fallback.")]


class FakeBrain(AllInScope):
    async def search_hybrid(self, conn, query, embedding=None, limit=None, type=None):
        return [
            SearchResult(
                slug="raster-rgb-1",
                page_id=10,
                title="RGB drone flight",
                type="field",
                chunk_text="Orthophoto shows storm-damaged maize in the eastern plots.",
                chunk_source="compiled_truth",
                score=0.82,
            )
        ]

    async def get_pages_in_bbox(self, conn, bbox, limit=50, type=None, layer_ids=None, without_type=None):
        return [_page("field-gasabo", "Gasabo maize field", "Field is inside the active viewport.")]

    async def list_pages(self, conn, limit=100, offset=0, type=None, tag=None):
        return [_page("recent-field", "Recent field", "Recent Brain fallback.")]


class FakeConn:
    """A register of places with nothing in it."""

    async def fetch(self, query, *args):
        return []


def test_extract_user_message_text_supports_content_parts():
    message = {
        "role": "user",
        "content": [
            {"type": "text", "text": "Find damage"},
            {"type": "input_text", "input_text": "near this field"},
        ],
    }

    assert extract_user_message_text(message) == "Find damage\nnear this field"


@pytest.mark.asyncio
async def test_build_brain_context_packet_includes_query_and_spatial_memory():
    packet = await build_brain_context_packet(
        FakeConn(),
        FakeBrain(),
        query_text="Where have we seen this damage before?",
        viewport_bounds=[30.0, -2.0, 30.2, -1.8],
    )

    assert packet is not None
    assert '<BrainContext format="memory_packet">' in packet
    assert "source=query" in packet
    assert "source=spatial" in packet
    assert "visual index:" not in packet


@pytest.mark.asyncio
async def test_brain_context_filters_layer_memories_when_current_map_has_no_layers():
    packet = await build_brain_context_packet(
        FakeConn(),
        LayerOnlyBrain(),
        query_text="What visible layers are on this map?",
        viewport_bounds=[-75.0, -75.0, 75.0, 75.0],
        visible_layer_ids=[],
    )

    assert packet is None


@pytest.mark.asyncio
async def test_brain_context_keeps_only_visible_layer_memories():
    packet = await build_brain_context_packet(
        FakeConn(),
        LayerOnlyBrain(),
        query_text="What visible layers are on this map?",
        viewport_bounds=[-75.0, -75.0, 75.0, 75.0],
        visible_layer_ids=["Lold123"],
    )

    assert packet is not None
    assert "Old demo layer" in packet
    assert "Old demo feature" in packet


# Pages other (random) owners wrote from test runs on the live database; the
# 2026-10-07 packet carried these as source=recent.
LEFTOVER_TEST_PAGES = [
    _page("test-spatial-butare-c955b58a", "Butare Spatial Field", "A test field in Butare."),
    _page("test-field-001-c955b58a", "Gasabo Test Field", "A 2-hectare banana field in Gasabo district, Kigali."),
    _page("bsf-public-7da427db", "Public Knowledge 7da427db", "Rwanda has two rainy seasons."),
    _page("flagtest-public-cf046a4a", "Public Retrieval Test", "unique_retrieval_marker_xyz public content"),
]


class OrthophotoBrain(AllInScope):
    """The 2026-10-07 turn: the question matched no page, and the only page in
    the viewport was the orthophoto of a layer on the current map. None of the
    pages is in the user's scope by ownership (the layer page counts because
    the layer is on the map)."""

    async def slugs_in_user_scope(self, conn, slugs):
        return set()

    async def search_hybrid(self, conn, query, embedding=None, limit=None, type=None):
        return []

    async def get_pages_in_bbox(self, conn, bbox, limit=50, type=None, layer_ids=None, without_type=None):
        return [
            _page(
                "raster-lrrlzvhe5zj1",
                "Raster: Cyampirita_Orthophoto",
                "Raster layer: Cyampirita_Orthophoto. Bounds: [30.4175, -1.7009, 30.4315, -1.6929].",
            )
        ]

    async def list_pages(self, conn, limit=100, offset=0, type=None, tag=None):
        return LEFTOVER_TEST_PAGES


@pytest.mark.asyncio
async def test_brain_context_keeps_the_raster_page_of_a_visible_layer():
    packet = await build_brain_context_packet(
        FakeConn(),
        OrthophotoBrain(),
        query_text="How is cassava doing this season around this photo?",
        viewport_bounds=[30.41, -1.71, 30.44, -1.69],
        visible_layer_ids=["LrrLzvhE5zj1", "LQmvuX9mQavb"],
    )

    assert packet is not None
    assert "source=spatial; slug=raster-lrrlzvhe5zj1" in packet
    assert "source=recent" not in packet
    for page in LEFTOVER_TEST_PAGES:
        assert page.slug not in packet


@pytest.mark.asyncio
async def test_brain_context_drops_the_raster_page_of_a_layer_not_on_the_map():
    packet = await build_brain_context_packet(
        FakeConn(),
        OrthophotoBrain(),
        query_text="How is cassava doing this season around this photo?",
        viewport_bounds=[30.41, -1.71, 30.44, -1.69],
        visible_layer_ids=["LQmvuX9mQavb"],
    )

    assert packet is None


class NothingMatchesBrain(AllInScope):
    async def search_hybrid(self, conn, query, embedding=None, limit=None, type=None):
        return []

    async def get_pages_in_bbox(self, conn, bbox, limit=50, type=None, layer_ids=None, without_type=None):
        return []

    async def list_pages(self, conn, limit=100, offset=0, type=None, tag=None):
        return LEFTOVER_TEST_PAGES


@pytest.mark.asyncio
async def test_brain_context_returns_nothing_when_nothing_matches():
    packet = await build_brain_context_packet(
        FakeConn(),
        NothingMatchesBrain(),
        query_text="How is cassava doing this season in Gatsibo?",
        viewport_bounds=[30.41, -1.71, 30.44, -1.69],
        visible_layer_ids=[],
    )

    assert packet is None


class MixedOwnersBrain:
    """Query and viewport both return the user's page and a stranger's."""

    async def has_notes(self, conn):
        return False

    async def pages_about(self, conn, names, limit=3):
        return [(_page("insurance-gatsibo-a-20261006", "Insurance: Gatsibo Season A", "Rain this season: 58mm, 93% of normal."), "Gatsibo district")]

    async def search_hybrid(self, conn, query, embedding=None, limit=None, type=None):
        return [
            SearchResult(
                slug="test-field-001-c955b58a",
                page_id=21,
                title="Gasabo Test Field",
                type="field",
                chunk_text="A 2-hectare banana field in Gasabo district, Kigali.",
                chunk_source="compiled_truth",
                score=0.6,
            ),
        ]

    async def get_pages_in_bbox(self, conn, bbox, limit=50, type=None, layer_ids=None, without_type=None):
        return [_page("test-spatial-kigali-c955b58a", "Kigali Spatial Field", "A test field in Kigali.")]

    async def slugs_in_user_scope(self, conn, slugs):
        self.asked = list(slugs)
        return {"insurance-gatsibo-a-20261006"} & set(slugs)


@pytest.mark.asyncio
async def test_brain_context_keeps_only_pages_in_the_users_scope():
    brain = MixedOwnersBrain()
    packet = await build_brain_context_packet(
        FakeConn(),
        brain,
        query_text="rain in Gatsibo and the banana field in Gasabo",
        viewport_bounds=[29.8, -2.0, 29.95, -1.9],
        visible_layer_ids=[],
    )

    assert packet is not None
    assert "slug=insurance-gatsibo-a-20261006" in packet
    assert "test-field-001-c955b58a" not in packet
    assert "test-spatial-kigali-c955b58a" not in packet
    assert set(brain.asked) == {
        "insurance-gatsibo-a-20261006",
        "test-field-001-c955b58a",
        "test-spatial-kigali-c955b58a",
    }


# 2026-12-27, the live site: "Show me Gahondo from Nyanza on map" was answered "There is no ...", and "That's not true" brought six
# drought reports about Kanyangese, Karama and Gatsibo, because the word "true" stands in them, and not a word about Gahondo.

class DroughtReportsBrain(AllInScope):
    async def pages_about(self, conn, names, limit=3):
        self.names = names
        return [(_page("insurance-karama-a", "Insurance: Karama Season A", "Rain below normal."), "Karama cell, Huye district")] if "karama" in names else []

    async def search_hybrid(self, conn, query, embedding=None, limit=None, type=None):
        return [SearchResult(slug=f"insurance-{place}-a", page_id=n, title=f"Insurance: {place} Season A", type="insurance_intelligence",
                             chunk_text="It is true that rain is late.", chunk_source="compiled_truth", score=0.03)
                for n, place in enumerate(("kanyangese", "karama", "gatsibo"))]

    async def get_pages_in_bbox(self, conn, bbox, limit=50, type=None, layer_ids=None, without_type=None):
        self.without_type = without_type
        return []


@pytest.fixture
def _gahondo(monkeypatch):
    async def places_named(conn, text):
        if "Gahondo" in text:
            return ["Gahondo, Nyanza = Gahondo cell, Busasamana sector, Nyanza district"], ["gahondo", "nyanza"]
        return (["Karama = Karama cell, Huye district"], ["karama"]) if "Karama" in text else ([], [])

    monkeypatch.setattr("src.services.brain_context.places_named", places_named)


@pytest.mark.asyncio
async def test_a_short_answer_is_about_the_place_named_just_before(_gahondo):
    brain = DroughtReportsBrain()
    packet = await build_brain_context_packet(
        FakeConn(), brain, query_text="That's not true", visible_layer_ids=[], viewport_bounds=[28.8, -2.9, 30.9, -1.0],
        said_before=[{"role": "system", "content": "<MapState> Karama"}, {"role": "user", "content": "Show me Gahondo from Nyanza on map"},
                     {"role": "assistant", "content": "There is no such place."}],
    )
    assert "Gahondo, Nyanza = Gahondo cell, Busasamana sector, Nyanza district" in packet
    assert "insurance-" not in packet, "a report about a place nobody named"
    assert brain.names == ["gahondo", "nyanza"], "only what was said is looked at, never the map's description"
    assert brain.without_type == "insurance_intelligence", "a map of the whole country holds every report"


@pytest.mark.asyncio
async def test_a_report_is_given_when_its_place_is_named_and_says_its_day(_gahondo):
    packet = await build_brain_context_packet(FakeConn(), DroughtReportsBrain(), query_text="is the rain late in Karama?", visible_layer_ids=[])
    assert packet.count("slug=insurance-") == 1 and "source=named; slug=insurance-karama-a" in packet
    assert "(Karama cell, Huye district)" in packet, "several places are called Karama"
    assert "; written=" in packet


@pytest.mark.asyncio
async def test_nothing_named_and_nothing_seen_gives_no_packet(_gahondo):
    assert await build_brain_context_packet(FakeConn(), DroughtReportsBrain(), query_text="That's not true", visible_layer_ids=[]) is None


class RecordingBrain(AllInScope):
    async def search_hybrid(self, conn, query, embedding=None, limit=None, type=None):
        return []

    async def get_pages_in_bbox(self, conn, bbox, limit=50, type=None, layer_ids=None, without_type=None):
        self.layer_ids = layer_ids
        return []


@pytest.mark.asyncio
async def test_brain_context_asks_the_viewport_query_for_this_maps_layers_only():
    brain = RecordingBrain()
    await build_brain_context_packet(
        FakeConn(), brain, query_text="q", viewport_bounds=[30.4, -1.7, 30.5, -1.6],
        visible_layer_ids=["LrrLzvhE5zj1", "LQmvuX9mQavb"],
    )
    assert brain.layer_ids == ["lqmvux9mqavb", "lrrlzvhe5zj1"]

    unknown_map = RecordingBrain()
    await build_brain_context_packet(
        FakeConn(), unknown_map, query_text="q", viewport_bounds=[30.4, -1.7, 30.5, -1.6],
    )
    assert unknown_map.layer_ids is None

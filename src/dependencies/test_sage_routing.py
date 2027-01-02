"""Tests for src.dependencies.sage_routing.

These cover the three observable contracts:
  1. Small-talk detection is conservative (no false positives on real
     domain asks) and triggers on the obvious cases.
  2. classify_intent picks the right category for clear domain language
     and returns empty when the message is ambiguous.
  3. filter_tools_by_categories preserves ALWAYS_ON tools, drops
     out-of-category tools, and keeps tools the router has never seen.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from src.dependencies.sage_routing import (
    build_project_fast_tool_call,
    PARCEL_TOOL,
    PLACE_PLANTS_TOOL,
    SATELLITE_VIEW_TOOL,
    AGRICULTURE,
    ALWAYS_ON,
    RASTER_OBJECT_CANDIDATES_TOOL,
    BRAIN,
    MAP_EDIT,
    SATELLITE,
    SPATIAL_INSIGHT,
    TOWERS,
    USER_RASTER,
    asks_about_farming,
    build_admin_boundary_tool_args,
    build_fast_tool_call,
    choose_geospatial_evidence_path,
    classify_intent,
    detect_admin_boundary_display,
    detect_raster_area_question,
    detect_raster_building_count_question,
    detect_raster_context_question,
    detect_raster_object_candidate_question,
    detect_small_talk,
    extract_last_user_text,
    filter_tools_by_categories,
    raster_context_domain,
    raster_layer_match_score,
    raster_object_target_classes,
    route_chat,
    routing_alignment_for_tool,
    tool_category_for_name,
)


# ---------------------------------------------------------------------------
# Small-talk detection
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "msg",
    [
        "hi",
        "Hi",
        "hello",
        "hey there"[:3],  # "hey"
        "yo",
        "thanks",
        "thank you",
        "thx",
        "ok",
        "cool",
        "got it",
        "sounds good",
        "good morning",
        "good afternoon",
        "yes",
        "no",
        "bye",
        "see ya",
        "what can you do?",
        "who are you",
        "Hello!",
        "thanks.",
        # Trailing apostrophe (real prod miss 2026-05-15 — user typed "hi'"
        # and hit the slow path because the regex's `$` anchor rejected it).
        "hi'",
        "hi`",
        # Other punctuation users actually send.
        "hi!!",
        "hi...",
        "hi ?",
        "hi !",
        "thanks!!",
        "ok.",
        "yes!",
        # Smart quotes from auto-correct.
        "hi’",  # right single quotation mark
        "thanks”",  # right double quotation mark
        # Trailing emoji.
        "hi \U0001f44b",  # waving hand
        "thanks \U0001f64f",  # folded hands
        "ok \U0001f44d",  # thumbs up
    ],
)
def test_detect_small_talk_positive(msg: str) -> None:
    assert detect_small_talk(msg) is True


@pytest.mark.parametrize(
    "msg",
    [
        "",
        "hi, can you show me the NDVI for Musanze?",
        "thanks for that — now show me the soil moisture",
        "what is the rainfall in Kigali this week",
        "show me my drone ortho",
        "hello — what's the yield risk in Huye?",
        # Long enough that it can't be small-talk regardless of words.
        "hi " * 30,
        "ok let me know how the crops are doing in Nyagatare",
        "hey can you analyze this raster",
        # Domain-blocker overrides even if it starts with a greeting word.
        "good morning, what's the weather forecast",
    ],
)
def test_detect_small_talk_negative(msg: str) -> None:
    assert detect_small_talk(msg) is False


# ---------------------------------------------------------------------------
# Intent classification
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "msg, expected",
    [
        ("show me the NDVI for Musanze", {SATELLITE}),
        ("compute the spectral index for January 2025", {SATELLITE}),
        ("what is the soil moisture in Kigali", {AGRICULTURE}),
        ("dry spell in Nyagatare last month", {AGRICULTURE}),
        # "rained" alone used to miss the weather tools: Sage then said rainfall was not available (2026-10-08).
        ("has it rained enough here this season?", {AGRICULTURE}),
        ("will it rain in Huye tomorrow", {AGRICULTURE}),
        ("analyze my drone ortho", {USER_RASTER}),
        ("what is happening in this drone image", {USER_RASTER, SPATIAL_INSIGHT}),
        (
            "what damage should we expect around this orthophoto",
            {USER_RASTER, SPATIAL_INSIGHT},
        ),
        ("is this agriculture or housing infrastructure on the map", {SPATIAL_INSIGHT}),
        ("compare this raster to last week's", {USER_RASTER}),
        ("find similar tiles to this one", {USER_RASTER}),
        ("who is RAB", {BRAIN}),
        ("what is the cooperative in Gabiro", {BRAIN}),
        ("buffer the layer by 100m", {MAP_EDIT}),
        ("reproject the layer to EPSG:32735", {MAP_EDIT}),
        ("show Open Buildings exposure for this village", {SPATIAL_INSIGHT}),
        ("how many houses are exposed to flood risk here", {SPATIAL_INSIGHT}),
    ],
)
def test_classify_intent_known_domains(msg: str, expected: set[str]) -> None:
    cats = classify_intent(msg)
    # We only assert the expected categories are present; classify_intent
    # may include others (e.g. "raster" matches both USER_RASTER and
    # MAP_EDIT keywords), and that's a safe over-approximation.
    assert expected.issubset(cats), f"{msg!r} -> {cats}"


@pytest.mark.parametrize(
    "msg",
    [
        "",
        "tell me a joke",
        "explain how this works",
        "i have a question",
    ],
)
def test_classify_intent_uncertain_returns_empty(msg: str) -> None:
    assert classify_intent(msg) == frozenset()


@pytest.mark.parametrize("msg", ["show the terrain around Kigali", "the marsh drained after the dam"])
def test_rain_words_do_not_match_inside_other_words(msg: str) -> None:
    assert AGRICULTURE not in classify_intent(msg)


@pytest.mark.parametrize(
    "msg, expected",
    [
        # NDVI by place and the anomaly alerts are agriculture tools (2026-10-08 picker test).
        ("NDVI for Nyagatare district", {AGRICULTURE, SATELLITE}),
        ("vegetation indices for Kirehe district", {AGRICULTURE}),
        ("display the latest optical image for Kayonza", {SATELLITE}),
        ("show me the problem zones in Plot9_NDVI", {USER_RASTER}),
        ("show us where there's crops in Farm_A_Orthophoto ?", {USER_RASTER}),
        ("compare my two NDVI flights of plot 7", {USER_RASTER}),
        ("okay analyze greenness using the GRVI index then", {USER_RASTER}),
        ("search our notes on Ruhango maize growers", {BRAIN}),
        ("remember that the farmer at plot 4 planted maize on 3 March", {BRAIN}),
    ],
)
def test_vegetation_named_rasters_and_notes_reach_their_tools(msg: str, expected: set[str]) -> None:
    assert expected.issubset(classify_intent(msg)), f"{msg!r} -> {classify_intent(msg)}"


_EVAL = Path(__file__).resolve().parents[2] / "evals" / "sage_routing"


def _eval_cases_with_a_tool() -> list[dict]:
    """Single requests, paraphrases and chains. Follow-ups are left out: the
    keyword rules read only the new message, so "break that down by sector"
    gets the full tool list or a guess, by design."""
    rows = [json.loads(line) for name in ("single.jsonl", "paraphrases.jsonl", "chains.jsonl")
            for line in (_EVAL / "cases" / name).read_text().splitlines() if line.strip()]
    return [row for row in rows if "any_of" in row["expect"]]


def test_routing_keeps_a_right_tool_for_every_eval_request() -> None:
    """The category filter must never hide every right answer from Sage."""
    tools = [{"function": {"name": n}} for n in json.loads((_EVAL / "tool_catalog.json").read_text())["model_tools"]]
    offered_names = {t["function"]["name"] for t in tools}
    dropped = []
    for case in _eval_cases_with_a_tool():
        decision = route_chat(case["text"])
        if decision.is_small_talk:
            dropped.append((case["id"], "small talk"))
            continue
        kept = tools
        if decision.selected_categories:
            kept = filter_tools_by_categories(tools, decision.selected_categories, decision.excluded_tool_names)
        names = {t["function"]["name"] for t in kept}
        # Fast-path tools (e.g. show_admin_boundary) never reach the model's list.
        if not any(tool in names or tool not in offered_names for tool in case["expect"]["any_of"]):
            dropped.append((case["id"], sorted(decision.selected_categories)))
    assert not dropped, dropped


# ---------------------------------------------------------------------------
# Tool filtering
# ---------------------------------------------------------------------------
def _tool(name: str) -> dict:
    return {"type": "function", "function": {"name": name, "parameters": {}}}


def test_filter_keeps_always_on() -> None:
    tools = [
        _tool("zoom_to_bounds"),
        _tool("add_layer_to_map"),
        _tool("search_location"),
        _tool("display_satellite_layer"),
        _tool("get_field_health"),  # AGRICULTURE
    ]
    out = filter_tools_by_categories(tools, {MAP_EDIT})
    names = {t["function"]["name"] for t in out}
    # ALWAYS_ON survives any filter
    assert "zoom_to_bounds" in names
    assert "add_layer_to_map" in names
    assert "search_location" in names
    # Satellite display is only available when satellite intent is selected.
    assert "display_satellite_layer" not in names
    # AGRICULTURE-only tool must be dropped under MAP_EDIT filter
    assert "get_field_health" not in names


def test_filter_keeps_selected_categories() -> None:
    tools = [
        _tool("get_field_health"),  # AGRICULTURE
        _tool("get_ndvi_stats"),  # AGRICULTURE
        _tool("describe_user_raster"),  # USER_RASTER
        _tool("set_layer_style"),  # MAP_EDIT
    ]
    out = filter_tools_by_categories(tools, {AGRICULTURE})
    names = {t["function"]["name"] for t in out}
    assert names == {"get_field_health", "get_ndvi_stats"}


def test_filter_keeps_uncategorized_tools() -> None:
    """Tools the router has never been taught about must not be silently
    dropped — the router should fail open."""
    tools = [
        _tool("brand_new_tool_we_havent_categorized_yet"),
        _tool("get_field_health"),  # AGRICULTURE
    ]
    out = filter_tools_by_categories(tools, {MAP_EDIT})
    names = {t["function"]["name"] for t in out}
    assert "brand_new_tool_we_havent_categorized_yet" in names
    assert "get_field_health" not in names


def test_filter_can_exclude_misleading_proxy_tools() -> None:
    tools = [
        _tool("create_raster_h3_context_layer"),
        _tool("analyze_raster_object_candidates"),
        _tool("describe_user_raster"),
    ]

    out = filter_tools_by_categories(
        tools,
        {SPATIAL_INSIGHT, USER_RASTER},
        excluded_tool_names={"create_raster_h3_context_layer"},
    )
    names = {t["function"]["name"] for t in out}

    assert "analyze_raster_object_candidates" in names
    assert "describe_user_raster" in names
    assert "create_raster_h3_context_layer" not in names


def test_tool_category_helpers_support_observability() -> None:
    assert tool_category_for_name("create_raster_h3_context_layer") == SPATIAL_INSIGHT
    assert tool_category_for_name("analyze_raster_object_candidates") == SPATIAL_INSIGHT
    assert tool_category_for_name("unknown_new_tool") == "uncategorized"
    assert (
        routing_alignment_for_tool(
            "create_raster_h3_context_layer",
            {SPATIAL_INSIGHT, USER_RASTER},
        )
        == "matched"
    )
    assert routing_alignment_for_tool("zoom_to_bounds", {USER_RASTER}) == "always_on"
    assert routing_alignment_for_tool("get_soil_moisture", {USER_RASTER}) == "mismatch"
    assert (
        routing_alignment_for_tool("unknown_new_tool", {USER_RASTER})
        == "uncategorized_kept"
    )
    assert routing_alignment_for_tool("get_soil_moisture", set()) == "full_toolset"


# ---------------------------------------------------------------------------
# route_chat top-level decisions
# ---------------------------------------------------------------------------
def test_route_chat_small_talk() -> None:
    decision = route_chat("hi", history=[])
    assert decision.is_small_talk is True
    assert decision.primary_model_override is not None
    assert decision.reason == "small_talk"


def test_route_chat_real_ask_filters_intent() -> None:
    decision = route_chat("what's the NDVI in Musanze", history=[])
    assert decision.is_small_talk is False
    assert SATELLITE in decision.selected_categories
    assert decision.reason.startswith("intent:")


def test_route_chat_plain_admin_place_prefers_boundary_tools() -> None:
    decision = route_chat("show me nyamagabe ?", history=[])
    assert decision.is_small_talk is False
    assert MAP_EDIT in decision.selected_categories
    assert SATELLITE not in decision.selected_categories


def test_admin_boundary_filter_excludes_satellite_tools() -> None:
    tools = [
        _tool("search_location"),
        _tool("new_layer_from_postgis"),
        _tool("set_layer_style"),
        _tool("search_satellite_imagery"),
        _tool("display_satellite_layer"),
    ]
    out = filter_tools_by_categories(tools, {MAP_EDIT})
    names = {t["function"]["name"] for t in out}
    assert "search_location" in names
    assert "new_layer_from_postgis" in names
    assert "set_layer_style" in names
    assert "search_satellite_imagery" not in names
    assert "display_satellite_layer" not in names


def test_explicit_satellite_place_keeps_satellite_tools() -> None:
    decision = route_chat("show Sentinel satellite imagery for Nyamagabe", history=[])
    assert MAP_EDIT in decision.selected_categories
    assert SATELLITE in decision.selected_categories

    tools = [
        _tool("new_layer_from_postgis"),
        _tool("display_satellite_layer"),
    ]
    out = filter_tools_by_categories(tools, decision.selected_categories)
    names = {t["function"]["name"] for t in out}
    assert "new_layer_from_postgis" in names
    assert "display_satellite_layer" in names


@pytest.mark.parametrize(
    "msg, expected",
    [
        ("show me Nyamagabe", {"admin_level": "auto", "name": "Nyamagabe"}),
        ("show me Musanze district", {"admin_level": "district", "name": "Musanze"}),
        (
            "i wanna see the Busasamana sector",
            {"admin_level": "sector", "name": "Busasamana"},
        ),
        ("view Busasamana sector", {"admin_level": "sector", "name": "Busasamana"}),
        ("locate Gasharu village", {"admin_level": "village", "name": "Gasharu"}),
        (
            "show me Southern Province",
            {"admin_level": "province", "name": "Southern Province"},
        ),
        (
            "I want to see all villages in Gasabo district",
            {"admin_level": "village", "name": "*", "district": "Gasabo"},
        ),
        (
            "show all villages in Gasabo district",
            {"admin_level": "village", "name": "*", "district": "Gasabo"},
        ),
        (
            "show me the sectors of nyanza ?",
            {"admin_level": "sector", "name": "*", "district": "nyanza"},
        ),
        (
            "show me sectors of nyanza ?",
            {"admin_level": "sector", "name": "*", "district": "nyanza"},
        ),
        (
            "show all sectors in Nyanza",
            {"admin_level": "sector", "name": "*", "district": "Nyanza"},
        ),
        (
            "show me the cells of Busasamana",
            {"admin_level": "cell", "name": "*", "sector": "Busasamana"},
        ),
        # The live site, 2026-12-27: the whole of "Gahondo from Nyanza on map" was looked up as one name.
        ("Show me Gahondo from Nyanza on map", {"admin_level": "auto", "name": "Gahondo", "district": "Nyanza"}),
        ("please show Kimironko, Gasabo on my map", {"admin_level": "auto", "name": "Kimironko", "district": "Gasabo"}),
        ("could you please take me to Karongi District", {"admin_level": "district", "name": "Karongi"}),
        ("show me Gahondo cell from Nyanza district on a map", {"admin_level": "cell", "name": "Gahondo", "district": "Nyanza"}),
        ("show me the cells of Busasamana from Nyanza on map", {"admin_level": "cell", "name": "*", "sector": "Busasamana", "district": "Nyanza"}),
    ],
)
def test_build_admin_boundary_tool_args(msg: str, expected: dict[str, object]) -> None:
    assert build_admin_boundary_tool_args(msg) == expected


@pytest.mark.parametrize(
    "msg",
    [
        "show me NDVI in Nyamagabe",
        "weather forecast for Kigali tomorrow",
        "predict floods in Western Province",
        "show satellite imagery for Musanze",
        "analyze crop risk in Ruhango",
    ],
)
def test_admin_boundary_fast_path_blocks_analysis(msg: str) -> None:
    assert detect_admin_boundary_display(msg) is False
    assert build_fast_tool_call(msg) is None


def test_build_fast_tool_call_admin_boundary() -> None:
    fast = build_fast_tool_call("show me Rulindo district")
    assert fast is not None
    assert fast.tool_name == "show_admin_boundary"
    assert fast.arguments == {"admin_level": "district", "name": "Rulindo"}


@pytest.mark.parametrize(
    "msg",
    [
        "tell me the hectares of Cyampirita_Orthophoto?",
        "how big is this drone orthophoto?",
        "what area does my uploaded raster cover?",
    ],
)
def test_detect_raster_area_question(msg: str) -> None:
    assert detect_raster_area_question(msg) is True


@pytest.mark.parametrize(
    "msg",
    [
        "tell me the hectares of Nyagatare Cells",
        "show me Rulindo district",
        "what happened in this conversation?",
    ],
)
def test_detect_raster_area_question_blocks_non_rasters(msg: str) -> None:
    assert detect_raster_area_question(msg) is False


def test_build_fast_tool_call_raster_area_routes_to_describer() -> None:
    fast = build_fast_tool_call("tell me the hectares of Cyampirita_Orthophoto?")

    assert fast is not None
    assert fast.tool_name == "describe_user_raster"
    assert fast.arguments == {}
    assert fast.reason == "fast:raster_area"


@pytest.mark.parametrize(
    "msg, expected_domain",
    [
        (
            "show me the analysis of where the most house is in this Cyampirita_Orthophoto file?",
            "housing",
        ),
        ("what is happening on this orthophoto?", "mixed"),
        (
            "where are the road and drainage issues in this drone image?",
            "infrastructure",
        ),
        ("analyze crop stress in this uploaded raster", "agriculture"),
    ],
)
def test_detect_raster_context_question(msg: str, expected_domain: str) -> None:
    assert detect_raster_context_question(msg) is True
    assert raster_context_domain(msg) == expected_domain


def test_build_fast_tool_call_raster_context_routes_surface_context_to_h3_layer() -> (
    None
):
    fast = build_fast_tool_call("analyze crop stress in this uploaded raster")

    assert fast is not None
    assert fast.tool_name == "create_raster_h3_context_layer"
    assert fast.reason == "fast:raster_context"
    assert fast.arguments["domain"] == "agriculture"
    assert fast.arguments["render_map"] is True
    assert "vegetation" in str(fast.arguments["analysis_goal"])


@pytest.mark.parametrize(
    "msg",
    [
        "show me house concentration zones in Cyampirita_Orthophoto",
        "show me where houses look concentrated in this orthophoto",
        "summarize the built up areas in Cyampirita_Orthophoto",
    ],
)
def test_build_fast_tool_call_routes_zone_summary_to_h3_layer(msg: str) -> None:
    fast = build_fast_tool_call(msg)

    assert fast is not None
    assert fast.tool_name == "create_raster_h3_context_layer"
    assert fast.reason == "fast:raster_context"
    assert fast.arguments["domain"] == "housing"
    assert fast.arguments["render_map"] is True


def test_build_fast_tool_call_routes_raster_area_to_metadata() -> None:
    fast = build_fast_tool_call("how many hectares is Cyampirita_Orthophoto")

    assert fast is not None
    assert fast.tool_name == "describe_user_raster"
    assert fast.reason == "fast:raster_area"


@pytest.mark.parametrize(
    "msg",
    [
        "show me where there's more house in that Cyampirita_Orthophoto file and how many houses?",
        "show me where the houses is and count them all in Cyampirita_Orthophoto?",
    ],
)
def test_build_fast_tool_call_routes_raster_house_count_to_object_candidates(
    msg: str,
) -> None:
    fast = build_fast_tool_call(msg)

    assert fast is not None
    assert fast.tool_name == "analyze_raster_object_candidates"
    assert fast.reason == "fast:object_candidate_count"
    assert fast.arguments["target_classes"] == ["building"]
    assert fast.arguments["engine_preference"] == "fastsam"
    assert fast.arguments["max_candidates"] == 1_500
    assert fast.arguments["max_sample_pixels"] == 4_000_000
    assert fast.arguments["confidence_threshold"] == 0.65
    assert fast.arguments["max_area_m2"] == 1500.0
    assert fast.arguments["render_map"] is True


def test_build_fast_tool_call_selects_multiple_raster_object_targets() -> None:
    fast = build_fast_tool_call(
        "detect houses, roads, trees, field boundaries, water, and playing areas in this drone file"
    )

    assert fast is not None
    assert fast.tool_name == "analyze_raster_object_candidates"
    assert fast.arguments["engine_preference"] == "fastsam"
    assert fast.arguments["target_classes"] == [
        "building",
        "road",
        "tree_canopy",
        "linear_boundary",
        "bare_rectangle",
        "water",
    ]
    assert fast.arguments["max_area_m2"] == 25_000.0


def test_build_fast_tool_call_selects_shown_raster_object_targets() -> None:
    fast = build_fast_tool_call(
        "show roads, trees, field boundaries, water, and playing areas in this orthophoto"
    )

    assert fast is not None
    assert fast.tool_name == "analyze_raster_object_candidates"
    assert fast.arguments["target_classes"] == [
        "road",
        "tree_canopy",
        "linear_boundary",
        "bare_rectangle",
        "water",
    ]


def test_detect_raster_object_candidate_question_for_non_house_targets() -> None:
    msg = "find roads and playing fields in this orthophoto"

    assert detect_raster_object_candidate_question(msg) is True
    assert raster_object_target_classes(msg) == ["road", "bare_rectangle"]


def test_route_chat_excludes_h3_proxy_for_raster_house_count() -> None:
    decision = route_chat(
        "show me where the houses is and count them all in Cyampirita_Orthophoto?",
        history=[],
    )

    assert decision.is_small_talk is False
    assert SPATIAL_INSIGHT in decision.selected_categories
    assert "create_raster_h3_context_layer" in decision.excluded_tool_names


@pytest.mark.parametrize(
    "msg",
    [
        "show me where there's more house in that Cyampirita_Orthophoto file and how many houses?",
        "show me where the houses is and count them all in Cyampirita_Orthophoto?",
        "count the buildings in this drone orthophoto",
        "what is the exact number of roofs in this raster?",
    ],
)
def test_detect_raster_building_count_question(msg: str) -> None:
    assert detect_raster_building_count_question(msg) is True


@pytest.mark.parametrize(
    "msg",
    [
        "show me analysis of this Cyampirita_Orthophoto",
        "where do houses look concentrated in this raster?",
        "count crop stress cells in this orthophoto",
    ],
)
def test_detect_raster_building_count_question_blocks_proxy_asks(msg: str) -> None:
    assert detect_raster_building_count_question(msg) is False


@pytest.mark.parametrize(
    "msg, expected",
    [
        (
            "show me Busasamana sector",
            ("admin_boundary", "display_boundary", "show_admin_boundary", True),
        ),
        (
            "tell me the hectares of Cyampirita_Orthophoto",
            ("uploaded_raster", "measure_area", "describe_user_raster", True),
        ),
        (
            "show me where there's more house in that Cyampirita_Orthophoto file and how many houses?",
            (
                "uploaded_raster",
                "object_candidate_count",
                "analyze_raster_object_candidates",
                True,
            ),
        ),
        (
            "show me where the houses is and count them all in Cyampirita_Orthophoto?",
            (
                "uploaded_raster",
                "object_candidate_count",
                "analyze_raster_object_candidates",
                True,
            ),
        ),
        (
            "show me where houses look concentrated in this orthophoto",
            (
                "uploaded_raster",
                "raster_zone_summary",
                "create_raster_h3_context_layer",
                True,
            ),
        ),
        (
            "summarize the built up areas in Cyampirita_Orthophoto",
            (
                "uploaded_raster",
                "raster_zone_summary",
                "create_raster_h3_context_layer",
                True,
            ),
        ),
        (
            "detect roads and field boundaries in this drone image",
            (
                "uploaded_raster",
                "object_candidate_screening",
                "analyze_raster_object_candidates",
                True,
            ),
        ),
        (
            "analyze crop stress in this uploaded raster",
            (
                "uploaded_raster",
                "raster_surface_screening",
                "create_raster_h3_context_layer",
                True,
            ),
        ),
        (
            "show Sentinel satellite imagery for Nyamagabe",
            (
                "satellite_product",
                "spectral_or_scene_analysis",
                "search_satellite_imagery",
                False,
            ),
        ),
        (
            "compute NDVI from satellite data for this area",
            (
                "satellite_product",
                "spectral_or_scene_analysis",
                "compute_spectral_index",
                False,
            ),
        ),
        (
            "count houses from the satellite basemap here",
            (
                "external_footprints",
                "building_count_or_exposure",
                None,
                False,
            ),
        ),
    ],
)
def test_choose_geospatial_evidence_path_selects_contextual_engine(
    msg: str, expected: tuple[str, str, str | None, bool]
) -> None:
    decision = choose_geospatial_evidence_path(msg)

    assert (
        decision.source_kind,
        decision.task,
        decision.primary_tool,
        decision.should_fast_route,
    ) == expected


@pytest.mark.parametrize(
    "msg, primary_tool",
    [
        (
            "show me where the houses is and count them all in Cyampirita_Orthophoto?",
            "analyze_raster_object_candidates",
        ),
        (
            "show me house concentration zones in Cyampirita_Orthophoto",
            "create_raster_h3_context_layer",
        ),
        (
            "analyze crop stress in this uploaded raster",
            "create_raster_h3_context_layer",
        ),
    ],
)
def test_uploaded_raster_decisions_keep_satellite_as_context(
    msg: str,
    primary_tool: str,
) -> None:
    decision = choose_geospatial_evidence_path(msg)

    assert decision.primary_tool == primary_tool
    assert "search_satellite_imagery" in decision.supporting_tools
    assert "compute_spectral_index" in decision.supporting_tools
    assert "display_satellite_layer" in decision.supporting_tools


def test_raster_context_does_not_capture_plain_place_analysis() -> None:
    assert detect_raster_context_question("show me NDVI in Nyamagabe") is False


def test_raster_layer_match_score_uses_distinctive_name_tokens() -> None:
    assert (
        raster_layer_match_score(
            "tell me the hectares of Cyampirita_Orthophoto?",
            "Cyampirita_Orthophoto",
        )
        == 1.0
    )
    assert (
        raster_layer_match_score(
            "tell me the hectares of this orthophoto?",
            "Cyampirita_Orthophoto",
        )
        == 0.0
    )


def test_route_chat_uncertain_falls_through() -> None:
    decision = route_chat("hmm let me think", history=[])
    assert decision.is_small_talk is False
    assert decision.selected_categories == frozenset()
    assert decision.reason == "default"


def test_route_chat_blocks_small_talk_when_tools_in_flight() -> None:
    """While the LLM is mid-tool-round (tool_calls issued, no follow-up
    assistant text yet), an "ok" might mean "yes proceed" — we must not
    strip tools from the request."""
    history = [
        {"role": "user", "content": "show me the NDVI in Huye"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "compute_spectral_index",
                        "arguments": "{}",
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "ok"},
    ]
    decision = route_chat("ok", history=history)
    assert decision.is_small_talk is False


def test_route_chat_allows_small_talk_after_completed_tool_round() -> None:
    """A finished tool round (assistant tool_calls -> tool responses ->
    assistant text) is closed. A "thanks" reply afterward is genuine
    small-talk and should take the fast-path."""
    history = [
        {"role": "user", "content": "show me the NDVI in Huye"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "compute_spectral_index",
                        "arguments": "{}",
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": '{"mean": 0.62}'},
        {
            "role": "assistant",
            "content": "NDVI in Huye averages 0.62 — healthy vegetation.",
        },
    ]
    decision = route_chat("thanks", history=history)
    assert decision.is_small_talk is True
    assert decision.reason == "small_talk"


# ---------------------------------------------------------------------------
# extract_last_user_text
# ---------------------------------------------------------------------------
def test_extract_last_user_text_string_content() -> None:
    msgs = [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "reply"},
        {"role": "user", "content": "second"},
    ]
    assert extract_last_user_text(msgs) == "second"


def test_extract_last_user_text_multipart() -> None:
    msgs = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "part one"},
                {"type": "text", "text": "part two"},
            ],
        },
    ]
    assert "part one" in extract_last_user_text(msgs)
    assert "part two" in extract_last_user_text(msgs)


def test_extract_last_user_text_no_user_msg() -> None:
    msgs = [{"role": "system", "content": "you are sage"}]
    assert extract_last_user_text(msgs) == ""


# Misfires found by the routing eval (evals/sage_routing): requests that are
# not admin-boundary displays or raster analyses must not take those
# deterministic fast paths; they fall through to the model.
@pytest.mark.parametrize(
    "msg",
    [
        "zoom to Lake Kivu",
        "zoom to Volcanoes National Park",
        "go to Akagera park",
        "map flooded areas in Rwamagana",
        "find ponds in Musanze with radar",
        "map small reservoirs in Karongi",
        "display the latest optical image for Kayonza",
        "show building exposure in Kigali using Open Buildings",
    ],
)
def test_admin_boundary_fast_path_skips_places_data_and_imagery(msg: str) -> None:
    assert detect_admin_boundary_display(msg) is False
    fast = build_fast_tool_call(msg)
    assert fast is None or fast.tool_name != "show_admin_boundary"


@pytest.mark.parametrize(
    "msg",
    [
        "put an NDVI layer for Gatsibo on the map",
        "draw a 500 m zone around the schools layer",
        "create a 1 km buffer around the roads layer",
        "cut the roads layer to the Rubavu boundary",
        "keep only the parts of the farms layer inside Kayonza",
        "clip the roads layer to Huye district",
        "colour the sectors layer by NDVI",
        "make the farms layer red",
        "log a field visit in Kayonza: beans look healthy",
        "where is the stress in my NDVI raster Plot7_NDVI?",
        "NDVI for my uploaded field boundaries this week",
        "create management zones for this field",
        "evaluate the insurance trigger on my two drone NDVI flights",
        "how many features are in the parcels layer?",
        "make an H3 insight layer of housing density in Musanze",
        "add the land cover layer for Rwanda",
        "field coverage and greenness in this orthophoto",
    ],
)
def test_raster_fast_paths_skip_other_tools_requests(msg: str) -> None:
    fast = build_fast_tool_call(msg)
    assert fast is None or fast.tool_name not in {
        "create_raster_h3_context_layer",
        "describe_user_raster",
    }


def test_fast_paths_never_misfire_on_routing_eval_cases() -> None:
    """Every case in evals/sage_routing: a fast path may stay silent, but when
    it fires it must pick a tool the case accepts. Asked as the chat loop asks: for the case's own industry
    (a farm project unless the case names another), since a farm project's crop question on a drone photo
    takes the satellite view and another industry's does not."""
    import json
    from pathlib import Path

    from evals.sage_routing import scoring
    from src.dependencies.sage_routing import FAST_PATH_TOOLS, build_project_fast_tool_call

    eval_dir = Path(__file__).resolve().parents[2] / "evals" / "sage_routing"
    catalog = json.loads((eval_dir / "tool_catalog.json").read_text())
    misfires = []
    for path in sorted((eval_dir / "cases").glob("*.jsonl")):
        for line in path.read_text().splitlines():
            if not line.strip():
                continue
            raw = json.loads(line)
            case = scoring.effective_case(raw, catalog)
            fast = build_project_fast_tool_call(case["text"], raw.get("industry") or "agriculture")
            accepted = set(case["expect"].get("any_of") or [])
            if fast and fast.tool_name in FAST_PATH_TOOLS and fast.tool_name not in accepted:
                misfires.append(f"{case['id']}: {fast.tool_name} for {case['text']!r}")
    assert misfires == []


# Requests the deterministic admin/raster fast paths missed before, with the
# arguments they must produce (Kinyarwanda / French need native review).
@pytest.mark.parametrize(
    ("msg", "expected"),
    [
        ("take me to Kirehe", {"admin_level": "auto", "name": "Kirehe"}),
        ("list the sectors in Kicukiro", {"admin_level": "sector", "name": "*", "district": "Kicukiro"}),
        ("how many sectors does Nyagatare have?", {"admin_level": "sector", "name": "*", "district": "Nyagatare"}),
        ("which sectors are in Burera district?", {"admin_level": "sector", "name": "*", "district": "Burera"}),
        ("tell me the sectors of nyanza ?", {"admin_level": "sector", "name": "*", "district": "nyanza"}),
        ("cells of nyagatare ?", {"admin_level": "cell", "name": "*", "district": "nyagatare"}),
        ("show me the cells in Nyagatare ?", {"admin_level": "cell", "name": "*", "district": "Nyagatare"}),
        ("show me nyagatare district with its cells on the map",
         {"admin_level": "cell", "name": "*", "district": "nyagatare"}),
        ("show me busasamana in nyanza ?", {"admin_level": "auto", "name": "busasamana", "district": "nyanza"}),
        ("karushuga , Nyagatare", {"admin_level": "auto", "name": "karushuga", "district": "Nyagatare"}),
        ("Nyereka akarere ka Nyanza ku ikarita", {"admin_level": "district", "name": "Nyanza"}),
        ("Montre-moi les secteurs de Huye sur la carte", {"admin_level": "sector", "name": "*", "district": "Huye"}),
    ],
)
def test_admin_fast_path_new_phrasings(msg: str, expected: dict) -> None:
    fast = build_fast_tool_call(msg)
    assert fast is not None and fast.tool_name == "show_admin_boundary"
    assert fast.arguments == expected


@pytest.mark.parametrize(
    ("msg", "tool"),
    [
        ("show where there is houses in Farm_C_Orthophoto3?", "analyze_raster_object_candidates"),
        ("Bara amazu ari muri Farm_A_Orthophoto", "analyze_raster_object_candidates"),
        ("tell us something about this Farm_A_Orthophoto ?", "create_raster_h3_context_layer"),
    ],
)
def test_raster_fast_path_new_phrasings(msg: str, tool: str) -> None:
    fast = build_fast_tool_call(msg)
    assert fast is not None and fast.tool_name == tool


@pytest.mark.parametrize(
    "msg",
    [
        "ok, thanks",          # not "<place>, <district>"
        "hello, Sage",
        "how many hectares are in Nyagatare district?",  # area, not a unit listing
        "tell me about soil in Huye district",
    ],
)
def test_admin_fast_path_still_ignores_non_displays(msg: str) -> None:
    fast = build_fast_tool_call(msg)
    assert fast is None or fast.tool_name != "show_admin_boundary"


# Asked for one unit "in" its parents: the parents travel with the request, so one unit is found,
# not every unit of that name (2026-10-08: "Remera sector in Gasabo district" drew all 4 Remeras).
@pytest.mark.parametrize(
    ("msg", "expected"),
    [
        ("show Remera sector in Gasabo district", {"admin_level": "sector", "name": "Remera", "district": "Gasabo"}),
        ("show Remera sector of Gasabo", {"admin_level": "sector", "name": "Remera", "district": "Gasabo"}),
        ("show Murambi cell in Rangiro sector", {"admin_level": "cell", "name": "Murambi", "sector": "Rangiro"}),
        ("show Murambi cell in Gatsibo district", {"admin_level": "cell", "name": "Murambi", "district": "Gatsibo"}),
        ("show Gasharu village in Ruganda cell", {"admin_level": "village", "name": "Gasharu", "cell": "Ruganda"}),
        (
            "show Gasharu village, Ruganda cell, Gatare sector, Nyamagabe district",
            {"admin_level": "village", "name": "Gasharu", "cell": "Ruganda", "sector": "Gatare", "district": "Nyamagabe"},
        ),
        ("show Murambi in Rangiro sector", {"admin_level": "auto", "name": "Murambi", "sector": "Rangiro"}),
        ("show Remera in Gasabo district", {"admin_level": "auto", "name": "Remera", "district": "Gasabo"}),
        (
            "show the cells of Busasamana sector in Nyanza district",
            {"admin_level": "cell", "name": "*", "sector": "Busasamana", "district": "Nyanza"},
        ),
        (
            "show the cells of Busasamana in Nyanza",
            {"admin_level": "cell", "name": "*", "sector": "Busasamana", "district": "Nyanza"},
        ),
        # A parent no larger than the unit is not a parent.
        ("show Remera sector in Kimironko cell", {"admin_level": "sector", "name": "Remera"}),
        ("Nyereka umudugudu wa Gasharu", {"admin_level": "village", "name": "Gasharu"}),
        # Some village names carry numbers.
        (
            "show Karambo Ya 1 village in Rusizi district",
            {"admin_level": "village", "name": "Karambo Ya 1", "district": "Rusizi"},
        ),
    ],
)
def test_admin_fast_path_keeps_the_parents_of_one_unit(msg: str, expected: dict) -> None:
    fast = build_fast_tool_call(msg)
    assert fast is not None and fast.tool_name == "show_admin_boundary"
    assert fast.arguments == expected


@pytest.mark.parametrize("text", [
    "count the plants in plot 42 of my drone photo",
    "How many maize plants are in plot 175 on Farm_Orthophoto?",
    "How many plots are on this photo and how big are they?",
    "How is my crop doing on Farm_Orthophoto?",
    "Which plots should I weed first?",
    # a numbered field, or one the person outlined, is theirs on the photo (routing eval, 2026-11-19)
    "count the maize in my field 3, the one I outlined on the drone photo",
    "field 4: count the cassava",
    "Count what grows in the field I outlined",
])
def test_plot_and_plant_questions_skip_the_fast_paths(text):
    """They need the drone tools; the fast paths drew house masks or screening cells for them."""
    assert build_fast_tool_call(text) is None


def test_house_counts_on_a_drone_photo_still_take_the_fast_path():
    call = build_fast_tool_call("count the houses in Farm_A_Orthophoto")
    assert call is not None and call.tool_name == RASTER_OBJECT_CANDIDATES_TOOL


@pytest.mark.parametrize("text", [
    "How is the maize doing on Cyampirita_Orthophoto?",
    "Count the plants in plot 175",
    "Which plots should I weed first?",
    "what's on this photo",
])
def test_drone_photo_questions_keep_the_drone_tools(text):
    """Layer names join words with '_': 'Cyampirita_Orthophoto' did not match the drone keywords, so the drone
    tools were filtered out and Sage answered a question about the photo from satellites only."""
    assert USER_RASTER in classify_intent(text)


# --- Tower and telecom wording, the project's industry, and the raster a fast path reads (PR 7) ---------------------

# Each of these took a raster fast path with no model call: the evidence path would still fast-route them.
@pytest.mark.parametrize("text", [
    "how many antennas are on this tower photo?",
    "where are the dishes in this photo",
    "describe the tower photo",
    "is there any damage on the tower in this image?",
    "Is there damage on the shelter roof in this image?",  # "roof" read as houses: house masks
    "Describe the Mast_site_Kicukiro photo",  # a word inside a layer name joined by "_"
])
def test_tower_questions_never_take_a_fast_path(text):
    assert choose_geospatial_evidence_path(text).should_fast_route
    assert build_fast_tool_call(text) is None


# French and Kinyarwanda (need native-speaker review): never a fast path either.
@pytest.mark.parametrize("text", [
    "Combien d'antennes y a-t-il sur cette photo du pylône ?",
    "Où sont les paraboles sur cette image du site télécom ?",
    "Y a-t-il des dégâts sur le mât dans cette image ?",
    "Ni antene zingahe ziri ku munara uri kuri iyi foto?",
    "Umunara w'itumanaho uri kuri iyi foto ufite ibyangiritse?",
])
def test_tower_questions_in_french_and_kinyarwanda_never_take_a_fast_path(text):
    assert build_fast_tool_call(text) is None


@pytest.mark.parametrize(("text", "expected"), [
    ("how many antennas are on this tower photo?", True),
    ("count the RRUs and the microwave dishes", True),
    ("which antenna sectors face north?", True),
    ("Describe the Mast_site_Kicukiro photo", True),
    ("Combien d'antennes sur le pylône ?", True),
    ("faisceaux hertziens du site", True),
    ("Ni antene zingahe ziri ku munara?", True),
    ("iminara y'itumanaho i Musanze", True),
    # Not tower words: an admin sector, a vegetable, a farm question.
    ("show the sectors of Gasabo district", False),
    ("radishes in plot 4", False),
    ("count the houses in Farm_A_Orthophoto", False),
])
def test_tower_vocabulary(text, expected):
    from src.dependencies.sage_routing import mentions_tower_equipment

    assert mentions_tower_equipment(text) is expected


def test_house_questions_still_take_the_fast_path_after_the_tower_check():
    call = build_fast_tool_call("where are most houses in Farm_A_Orthophoto?")
    assert call is not None and call.tool_name == RASTER_OBJECT_CANDIDATES_TOOL


@pytest.mark.parametrize("project_industry", ["agriculture", "telecom", None])
def test_shared_fast_paths_run_for_every_industry(project_industry):
    from src.dependencies.sage_routing import build_project_fast_tool_call

    call = build_project_fast_tool_call("describe this orthophoto", project_industry)
    assert call is not None and call.tool_name == "create_raster_h3_context_layer"
    admin = build_project_fast_tool_call("show me Rulindo district", project_industry)
    assert admin is not None and admin.tool_name == "show_admin_boundary"


def test_a_fast_path_runs_only_when_the_projects_industry_serves_its_tool(monkeypatch):
    """Every fast-path tool serves every industry today; one that did not must not run for another industry."""
    from src.dependencies.sage_routing import build_project_fast_tool_call
    from src.services import industry

    monkeypatch.setitem(industry.CAPABILITIES, "create_raster_h3_context_layer", industry.AGRICULTURE)
    text = "describe this orthophoto"
    assert build_project_fast_tool_call(text, "agriculture").tool_name == "create_raster_h3_context_layer"
    assert build_project_fast_tool_call(text, "telecom") is None
    assert build_project_fast_tool_call(text, None) is None  # industry not found: fail closed


def _raster(name="Site_photo", *, cog="ready", crs=True, bounds=(30.0589, -1.9536, 30.0646, -1.9489)):
    """A map_layers row as message_routes._map_rasters returns it (metadata as the upload and COG job leave it)."""
    metadata = {"band_count": 3, "cog_status": cog}
    metadata.update({"original_srid": 32735} if crs else {"crs_missing": True})
    if cog == "ready":
        metadata["cog_key"] = f"cog/layer/{name}.cog.tif"
    return {"layer_id": f"L{name}"[:12], "name": name, "metadata": metadata, "bounds": list(bounds)}


def test_a_raster_fast_path_reads_only_a_georeferenced_photo_with_a_ready_cog():
    from src.dependencies.sage_routing import select_ready_fast_raster_layer

    question = "describe this photo"
    assert select_ready_fast_raster_layer(question, [_raster()])["name"] == "Site_photo"
    # A phone picture: no coordinate system, its outline is its pixel corners (gdalinfo cornerCoordinates).
    assert select_ready_fast_raster_layer(question, [_raster(crs=False, bounds=(0, 3000, 4000, 0))]) is None
    # Pixel corners with no crs_missing mark (older uploads) are not a place either.
    assert select_ready_fast_raster_layer(question, [_raster(bounds=(0, 3000, 4000, 0))]) is None
    assert select_ready_fast_raster_layer(question, [_raster(crs=False)]) is None
    for cog in ("generating", "failed"):
        assert select_ready_fast_raster_layer(question, [_raster(cog=cog)]) is None


def test_the_ready_check_reads_metadata_stored_as_json_text():
    from src.dependencies.sage_routing import select_ready_fast_raster_layer

    row = _raster()
    assert select_ready_fast_raster_layer("describe this photo", [{**row, "metadata": json.dumps(row["metadata"])}])
    not_placed = _raster(crs=False)
    assert select_ready_fast_raster_layer(
        "describe this photo", [{**not_placed, "metadata": json.dumps(not_placed["metadata"])}]) is None


def test_the_ready_check_keeps_the_choice_of_raster():
    """A ready photo is not picked in place of the one asked for: "this photo" with two rasters stays ambiguous."""
    from src.dependencies.sage_routing import select_ready_fast_raster_layer

    rows = [_raster("Kabarama_Orthophoto"), _raster("Huye_Orthophoto", cog="generating")]
    assert select_ready_fast_raster_layer("describe this photo", rows) is None
    assert select_ready_fast_raster_layer("describe Huye_Orthophoto", rows) is None
    assert select_ready_fast_raster_layer("describe Kabarama_Orthophoto", rows)["name"] == "Kabarama_Orthophoto"


def test_tower_questions_route_to_the_towers_category():
    from src.dependencies.sage_routing import TOWERS

    for text in ("how many antennas are on this tower photo?", "Combien d'antennes sur le pylône ?",
                 "Ni antene zingahe ziri ku munara?"):
        assert TOWERS in classify_intent(text), text
    assert TOWERS not in classify_intent("show the sectors of Gasabo district")


def _tool_names(tools: list[dict]) -> list[str]:
    return [t["function"]["name"] for t in tools]


def test_a_towers_question_offered_no_tower_tool_does_not_narrow_the_tools():
    """Outside Telecom projects, or with TOWERS off, the turn is offered no tower tool: a question that names only
    towers keeps the full list (as before tower tools existed), and towers next to another category adds nothing."""
    from src.dependencies.sage_routing import offered_categories

    tools = [{"function": {"name": n}} for n in ("search_brain", "describe_user_raster", "search_location")]
    offered = offered_categories(tools)
    assert offered == frozenset({BRAIN, USER_RASTER, ALWAYS_ON})
    tower_only = route_chat("Is strong wind or a storm expected in Karongi in the next days? We have tower climbs "
                            "planned.", offered=offered)
    assert tower_only.selected_categories == frozenset()
    assert tower_only.reason == "intent:towers;no_tools_yet"
    with_notes = route_chat("Search our notes for the Kigali tower audit", offered=offered)
    assert _tool_names(filter_tools_by_categories(tools, with_notes.selected_categories)) == _tool_names(
        filter_tools_by_categories(tools, {BRAIN})) == ["search_brain", "search_location"]


def test_the_tower_tools_are_filed_under_towers():
    from src.dependencies.sage_routing import TOWERS, tool_category_for_name

    assert tool_category_for_name("get_tower_inspection_findings") == TOWERS
    assert tool_category_for_name("tower_photos_needing_review") == TOWERS


@pytest.mark.parametrize(("text", "expected"), [
    ("How many antennas are on this tower photo?", True),
    ("What equipment is on the Rebero tower?", True),
    ("Count the RRUs and microwave dishes on Mast_site_Kicukiro", True),
    ("Which photos of the Rebero mast still need checking?", True),
    ("Combien d'antennes y a-t-il sur cette photo du pylône ?", True),
    ("Quelles photos du pylône de Rebero reste-t-il à vérifier ?", True),
    ("Ni antene zingahe ziri ku munara uri kuri iyi foto?", True),
    ("Ni izihe foto z'umunara wa Rebero zitaragenzurwa?", True),
    # Tower words alone: the weather, a flood, a description or damage is not what the tower tools answer.
    ("Is strong wind or a storm expected in Karongi in the next days? We have tower climbs planned.", False),
    ("Describe the tower photo", False),
    ("Describe the Mast_site_Kicukiro photo", False),
    ("Is there flooding near our tower in Rubavu?", False),
    ("Y a-t-il des dégâts sur le mât dans cette image ?", False),
    ("Add a point for a new mast at -1.94, 30.08", False),
])
def test_tower_work_is_a_count_the_equipment_or_photos_to_check(text, expected):
    from src.dependencies.sage_routing import asks_about_tower_work

    assert asks_about_tower_work(text) is expected
    assert TOWERS in classify_intent(text)  # every one of them still names the towers category


@pytest.mark.parametrize("text", [
    "Is strong wind or a storm expected in Karongi in the next days? We have tower climbs planned.",
    "Describe the tower photo",
    "Is there flooding near our tower in Rubavu?",
])
def test_tower_words_alone_never_narrow_the_list_to_the_tower_tools(text):
    """Offered the tower tools (TOWERS on, Telecom), a question that only says "tower" keeps the full list, so the
    weather, flood and raster tools that answer it stay offered; the tower tools are in that list too."""
    from src.dependencies.sage_routing import offered_categories

    tools = [{"function": {"name": n}} for n in ("get_tower_inspection_findings", "get_forecast",
                                                 "detect_flood_extent", "describe_user_raster", "search_location")]
    decision = route_chat(text, offered=offered_categories(tools))
    assert decision.selected_categories == frozenset() and decision.named_categories == frozenset({TOWERS})
    assert decision.reason == "intent:towers;named_only"
    work = route_chat("How many antennas are on the Rebero tower?", offered=offered_categories(tools))
    assert work.selected_categories == frozenset({TOWERS})
    assert _tool_names(filter_tools_by_categories(tools, work.selected_categories)) == [
        "get_tower_inspection_findings", "search_location"]


def test_a_tool_filed_under_towers_is_offered_for_tower_questions(monkeypatch):
    from src.dependencies import sage_routing

    monkeypatch.setitem(sage_routing._TOOL_CATEGORIES, "count_antennas", sage_routing.TOWERS)
    decision = route_chat("how many antennas are on the Rebero mast?")
    assert decision.selected_categories == frozenset({sage_routing.TOWERS})
    tools = [{"function": {"name": n}} for n in ("count_antennas", "get_ndvi_stats", "search_location")]
    assert _tool_names(filter_tools_by_categories(tools, decision.selected_categories)) == [
        "count_antennas", "search_location"]


def test_the_word_checks_take_milliseconds_on_a_crafted_message():
    """Python's re holds the GIL (CODING_STANDARDS 2026-10-11): the tower and weather checks read at most 20,000
    characters of a message, with literal alternatives only."""
    import time

    from src.dependencies.sage_routing import (
        asks_about_tower_work,
        asks_about_weather_or_hazards,
        mentions_tower_equipment,
    )

    crafted = ("radio" + " " * 1000 + "stations" + " " * 500 + "de ") * 700  # ~1 MB of near-misses
    started = time.perf_counter()
    assert mentions_tower_equipment(crafted) is False
    assert asks_about_weather_or_hazards(crafted) is False
    assert asks_about_farming(crafted) is False
    assert asks_about_tower_work(crafted) is False
    # Near-misses of the bounded repeats: "-ngahe" and "genzur-" words, and a photo word without a check word.
    assert asks_about_tower_work("abcngah " * 3000 + "photo " + "ngenzu" * 2000) is False
    assert time.perf_counter() - started < 0.2
    assert mentions_tower_equipment("x" * 30_000 + " antenna") is False  # past the cap: not read
    assert asks_about_farming("x" * 30_000 + " maize") is False


@pytest.mark.parametrize(("text", "expected"), [
    ("is the maize stressed near the mast?", True),
    ("Is there drought in Kayonza this season?", True),
    ("Give me the payout for Season A in Gicumbi", True),
    ("Is vegetation growing into the line corridor? Check the NDVI.", True),
    ("food security outlook for Nyamagabe", True),
    # Words every industry says, and data sources: they select the agriculture category, but are not farm questions.
    ("Log a field visit to the Rebero mast", False),
    ("Add a point where the field crew parks", False),
    ("What is the yield of the Jabana feeder?", False),
    ("the alarm trigger at the shelter", False),
    ("Season A rainfall in Musanze", False),
    ("show the SAR backscatter around the substation", False),
    ("moisture in the equipment shelter", False),
])
def test_farm_vocabulary(text, expected):
    assert asks_about_farming(text) is expected
    assert AGRICULTURE in classify_intent(text)  # routing is unchanged: all of them still select agriculture


def test_a_tower_question_names_its_category_whether_or_not_it_is_offered_a_tool():
    """The abdication guard reads named_categories: towers stays named when the turn is offered no tower tool."""
    no_towers = frozenset({BRAIN, USER_RASTER, ALWAYS_ON})
    tower_only = route_chat("How many antennas are on this tower photo?", offered=no_towers)
    assert tower_only.named_categories == frozenset({"towers"}) and tower_only.selected_categories == frozenset()
    offered = route_chat("How many antennas are on this tower photo?")  # every category with a tool
    assert offered.named_categories == offered.selected_categories == frozenset({"towers"})
    with_notes = route_chat("Search our notes for the Kigali tower audit", offered=no_towers)
    assert with_notes.named_categories == with_notes.selected_categories == frozenset({BRAIN, "towers"})
    assert route_chat("hello there").named_categories == frozenset()


def test_categories_with_tools_follow_the_projects_industry(monkeypatch):
    from src.dependencies import sage_routing
    from src.dependencies.sage_routing import TOWERS, categories_with_tools
    from src.services import industry

    every = {BRAIN, MAP_EDIT, SATELLITE, SPATIAL_INSIGHT, USER_RASTER, AGRICULTURE}
    monkeypatch.delenv("TOWERS", raising=False)
    for project_industry in ("agriculture", "telecom", None):
        assert every <= categories_with_tools(project_industry)  # agriculture also files the weather tools
        assert TOWERS not in categories_with_tools(project_industry)  # TOWERS off: no tower tool anywhere
    monkeypatch.setenv("TOWERS", "1")
    assert TOWERS in categories_with_tools("telecom")
    for project_industry in ("agriculture", None):
        assert TOWERS not in categories_with_tools(project_industry)
    monkeypatch.delenv("TOWERS")
    monkeypatch.setitem(sage_routing._TOOL_CATEGORIES, "count_tower_equipment", TOWERS)
    monkeypatch.setitem(industry.CAPABILITIES, "count_tower_equipment", frozenset({"telecom"}))
    assert TOWERS in categories_with_tools("telecom")
    assert TOWERS not in categories_with_tools("agriculture")
    assert TOWERS not in categories_with_tools(None)  # industry not found: shared tools only


def test_in_a_farm_project_a_crop_question_about_a_drone_photo_goes_to_the_satellite_view():
    """Roger, 2026-11-22: crops on a drone photo are answered with satellite NDVI and soil moisture, not the
    photo's colours. Outside farm projects the same words still screen the surface as environment."""
    from src.dependencies.sage_routing import SATELLITE_VIEW_TOOL, build_project_fast_tool_call

    text = "analyze crop stress in this uploaded raster"
    farm = build_project_fast_tool_call(text, "agriculture")
    assert farm is not None and farm.tool_name == SATELLITE_VIEW_TOOL == "show_plants_and_soil_from_satellite"
    now = {"months_back": None, "day": None}
    assert farm.arguments == {"show": "plants", **now} and farm.reason == "fast:plants_and_soil_from_satellite"
    masts = build_project_fast_tool_call(text, "telecom")
    assert masts is not None and masts.tool_name == "create_raster_h3_context_layer"
    wet = build_project_fast_tool_call("Is the soil wet enough under this orthophoto?", "agriculture")
    assert wet is not None and wet.tool_name == SATELLITE_VIEW_TOOL  # filed under water by the screening; still ours
    # one map shows at a time: the one the words ask for
    assert wet.arguments == {"show": "soil_moisture", **now}
    grew = build_project_fast_tool_call("how much did my crops grow on this drone photo", "agriculture")
    assert grew is not None and grew.arguments == {"show": "growth", **now}
    # an earlier December than the one it is asked in
    december = build_project_fast_tool_call("crop health on this drone photo last December", "agriculture", date(2026, 12, 24))
    assert december is not None and december.arguments == {"show": "plants", "months_back": None, "day": "2025-12-15"}
    since = build_project_fast_tool_call("where did the crops on this drone photo grow most since November?", "agriculture", date(2026, 12, 24))
    assert since is not None and since.arguments == {"show": "growth", **now}
    # growing at all is not growth over time: how the plants are is what these ask
    for how in ("Which crops grow badly on this drone photo?", "analyze the crop growth stage in this uploaded raster"):
        asked = build_project_fast_tool_call(how, "agriculture")
        assert asked is None or asked.arguments.get("show") != "growth", how
    # a question that is not about crops keeps the surface screening, in a farm project too
    mixed = build_project_fast_tool_call("what is happening on this orthophoto?", "agriculture")
    assert mixed is not None and mixed.tool_name == "create_raster_h3_context_layer"
    houses = build_project_fast_tool_call("where are most houses in Farm_A_Orthophoto?", "agriculture")
    assert houses is not None and houses.tool_name == RASTER_OBJECT_CANDIDATES_TOOL


@pytest.mark.parametrize("asked, show, months, day", [
    ("Show the crop health of last month on my drone photo", "plants", [1], None),
    ("How did the crop health on this orthophoto change over the last three months?", "plants", [3], None),
    ("Was the soil under this orthophoto wet last month and last year at this time?", "soil_moisture", [1, 12], None),
    ("Was the soil under this orthophoto wet a year ago?", "soil_moisture", [12], None),
    ("What was the crop health on this drone photo 6 months ago", "plants", [6], None),
    ("Show the crop health on this drone photo in October", "plants", None, "2026-10-15"),
    ("Show the crop health on this drone photo on 24 December 2025", "plants", None, "2025-12-24"),
    # the growth map reaches two months back; over longer the two ends are compared
    ("How much did my crops grow on this drone photo in the last month?", "growth", None, None),
    ("How much did my crops grow on this drone photo in the last 4 months?", "plants", [4], None),
])
def test_a_question_about_an_earlier_time_is_not_answered_with_todays_map(asked, show, months, day):
    """Roger, 2026-12-24: "want to know soil moisture of last year or last month , NDVI of last three month"."""
    fast = build_project_fast_tool_call(asked, "agriculture", date(2026, 12, 24))
    assert fast is not None and fast.tool_name == SATELLITE_VIEW_TOOL
    assert fast.arguments == {"show": show, "months_back": months, "day": day}


@pytest.mark.parametrize("asked", [
    "Show the crop health on this drone photo two years ago", "Crop health on this drone photo over time",
    "Show the crop health on this drone photo in October 2024", "Compare the crop health on this drone photo in August and October",
    "Was the crop health on this drone photo better last season?", "Show the crop health on this drone photo on 31 June",
    # a date the words give in a way that is not read here, or two that belong together
    "Crop health on this drone photo on October 23", "Crop health on this drone photo in October last year",
    "Crop health on this drone photo in December last year", "Crop health on this drone photo half a year ago",
    "Crop health on this drone photo in early October", "Crop health on this drone photo for October",
    "Crop health on this drone photo at the end of October", "Crop health on this drone photo in the first week of November",
    "Crop health on this drone photo in mid-October", "Compare the crop health on this drone photo with October",
    "Crop health on this drone photo on 23/10", "Crop health on this drone photo in early May",
    # a stretch of time that is not in months
    "Crop health on this drone photo in the past week", "Crop health on this drone photo in the last two weeks",
    "Crop health on this drone photo in the last 30 days", "Crop health on this drone photo in the last few months",
    "Crop health on this drone photo a few weeks back", "Crop health on this drone photo before the rains",
    # months that are no time to look back to
    "The beans are 2 months old. Show the crop health on this drone photo",
    "Will the soil under this orthophoto stay wet in the next 2 months?"])
def test_a_time_the_words_do_not_settle_goes_to_the_model(asked):
    assert build_fast_tool_call(asked) is not None  # without the time it would be answered at once
    assert build_project_fast_tool_call(asked, "agriculture", date(2026, 12, 24)) is None


@pytest.mark.parametrize("asked, name, level, parents, months, day", [
    ("How green is Kivumu cell?", "Kivumu", "cell", {}, None, None),
    ("NDVI of Kivumu cell in Ruganda sector, Karongi last month", "Kivumu", "cell", {"sector": "Ruganda", "district": "Karongi"}, [1], None),
    ("How did the greenness of Remera sector in Gasabo district change over the last three months?", "Remera", "sector", {"district": "Gasabo"}, [3], None),
    ("Show me the NDVI of Karongi a year ago", "Karongi", "district", {}, [12], None),
    ("what is the NDVI in Nyagatare district?", "Nyagatare", "district", {}, None, None),
    ("Greenness in Murambi village on 23 October", "Murambi", "village", {}, None, "2026-10-23")])
def test_how_green_one_named_place_is_needs_no_model(asked, name, level, parents, months, day):
    """Roger, 2026-12-24: "this has to work to all over the country to any type of farm that we ask or cell or districts"."""
    fast = build_project_fast_tool_call(asked, "agriculture", date(2026, 12, 24))
    assert fast is not None and fast.tool_name == PLACE_PLANTS_TOOL
    assert fast.arguments == {"name": name, "level": level, "cell": None, "sector": None, "district": None, **parents, "show": "plants",
                              "months_back": months, "day": day}
    away = build_project_fast_tool_call(asked, "telecom", date(2026, 12, 24))
    assert away is None or away.tool_name != PLACE_PLANTS_TOOL


@pytest.mark.parametrize("asked, show, name, months, day", [
    ("How wet is the soil in Mugesera sector?", "soil_moisture", "Mugesera", None, None),
    ("Soil moisture of Karongi district last month", "soil_moisture", "Karongi", [1], None),
    ("Is the soil dry in Kivumu cell in Karongi?", "soil_moisture", "Kivumu", None, None),
    ("how dry was the soil in Kivumu cell in October", "soil_moisture", "Kivumu", None, "2026-10-15"),
    ("How much water is in the leaves of Rongi sector?", "leaf_water", "Rongi", None, None),
    ("leaf water Rugabano sector", "leaf_water", "Rugabano", None, None), ("NDMI of Huye district a year ago", "leaf_water", "Huye", [12], None)])
def test_how_wet_the_soil_or_the_leaves_of_one_place_are_needs_no_model_either(asked, show, name, months, day):
    fast = build_project_fast_tool_call(asked, "agriculture", date(2026, 12, 24))
    assert fast is not None and fast.tool_name == PLACE_PLANTS_TOOL
    assert (fast.arguments["show"], fast.arguments["name"], fast.arguments["months_back"], fast.arguments["day"]) == (show, name, months, day)


@pytest.mark.parametrize("asked", [
    # two measures, one crop's ground, another kind of soil question, or no soil named: "dry" alone may be the weather
    "How green and how wet is the soil in Rongi sector?", "How wet is the maize soil in Rongi sector", "Soil moisture in Rongi sector and the rain",
    "What is the soil type of Huye district?", "soil in Huye district", "Is Huye district dry?", "Is the soil in Kivumu cell wet enough for beans?",
    "How green is this cell?", "NDVI of the district", "How green is my cell?", "NDVI by sector in Huye",  # no place, or the parts of one
    "Compare the NDVI of Karongi and Huye", "Which cell in Ruganda sector is the greenest?", "NDVI of Kivumu cell and Nyarugenge cell",
    "NDVI of the maize in Kivumu cell", "How green is Kivumu cell and how much did it rain?", "Why is Kivumu cell less green?",
    "NDVI of Kivumu cell in October 2024", "NDVI of Kivumu cell last season", "Kivumu cell", "Is Kivumu cell wet?", "What is NDVI?",
    "estimate NDVI under the clouds for Musanze using SAR",
    # a change with no time to compare with, one crop's ground, and what grows there
    "How has the NDVI of Karongi changed?", "Did the soil dry in Rongi sector?", "Did the soil of Rongi sector get wet?", "What is the change in NDVI in Karongi?", "NDVI of the crops in Kivumu cell last month",
    "What vegetation is in Kivumu cell?"])
def test_a_question_that_asks_more_than_how_green_one_place_is_goes_to_the_model(asked):
    fast = build_project_fast_tool_call(asked, "agriculture", date(2026, 12, 24))
    assert fast is None or fast.tool_name != PLACE_PLANTS_TOOL


@pytest.mark.parametrize("asked, today, day", [
    ("NDVI of Karongi in December", date(2026, 12, 3), "2026-12-03"), ("NDVI of Karongi in December", date(2026, 12, 24), "2026-12-15"),
    ("NDVI of Karongi last December", date(2026, 12, 3), "2025-12-15"), ("NDVI of Karongi in November", date(2026, 12, 3), "2026-11-15"),
    ("NDVI of Karongi on 20 December", date(2026, 12, 3), "2025-12-20")])
def test_the_month_that_has_only_begun_is_this_years(asked, today, day):
    fast = build_project_fast_tool_call(asked, "agriculture", today)
    assert fast is not None and fast.arguments["day"] == day


@pytest.mark.parametrize("asked", ["Show the crop health on this drone photo this week", "May I see the crop health on this drone photo?",
                                   "Is the soil under this orthophoto wet these days?"])
def test_words_of_now_are_answered_with_the_newest_map_and_no_model(asked):
    fast = build_project_fast_tool_call(asked, "agriculture", date(2026, 12, 24))
    assert fast is not None and fast.arguments["months_back"] is None and fast.arguments["day"] is None


def test_the_satellite_view_is_a_farm_tool_only():
    from src.services import industry

    assert industry.available("show_plants_and_soil_from_satellite", "agriculture")
    assert not industry.available("show_plants_and_soil_from_satellite", "telecom")
    assert not industry.available("show_plants_and_soil_from_satellite", None)


@pytest.mark.parametrize("text, arguments", [
    ("How many plants came up?", {"card_id": "plant_count", "land": None}),
    ("how big is plot 5", {"card_id": "field_outlines", "land": "Plot 5"}),
    ("what is growing here?", {"card_id": "crop_types", "land": None}),
])
def test_a_question_a_card_answers_is_read_from_the_card(text, arguments):
    from src.dependencies.sage_routing import PHOTO_CARD, build_project_fast_tool_call

    call = build_project_fast_tool_call(text, "agriculture")
    assert call is not None and (call.tool_name, call.arguments) == (PHOTO_CARD, arguments)
    for other in ("telecom", None):  # towers have no plants, and an industry not found fails closed
        assert build_project_fast_tool_call(text, other) is None


def test_the_satellites_own_card_is_a_map_and_every_other_card_is_said():
    """Every wording of the cards' own questions is answered without a model, or by the quick reader that had it before."""
    from src.dependencies.sage_routing import PHOTO_CARD, SATELLITE_VIEW_TOOL, build_project_fast_tool_call
    from src.services import drone_cards

    for card_id, questions in drone_cards.wordings().items():
        for question in questions:
            call = build_project_fast_tool_call(question, "agriculture")
            assert call is not None, question
            if card_id == "satellite":
                assert call.tool_name == SATELLITE_VIEW_TOOL and call.arguments["show"] == ("growth" if "weeks ago" in question else "plants")
            else:
                assert call.tool_name != PHOTO_CARD or call.arguments == {"card_id": card_id, "land": None}


def test_a_photo_whose_name_stands_in_another_ones_is_not_taken_for_it():
    from src.dependencies.sage_routing import select_fast_raster_layer

    def chosen(question, *names):
        layer = select_fast_raster_layer(question, [{"layer_id": n, "name": name} for n, name in enumerate(names)])
        return layer and layer["layer_id"]

    ask = 'About the drone photo "{}": How many plants came up?'
    for names in (("Murambi", "Murambi June"), ("Farm May", "Farm May 2.tif")):
        assert [chosen(ask.format(name), *names) for name in names] == [0, 1]
        assert [chosen(ask.format(name), *reversed(names)) for name in names] == [1, 0]
    for names in (("Hill", "Drone photo"), ("Hill", "Plants"), ("Karongi", "The drone photo")):  # the page's own words name no photo
        assert chosen(ask.format(names[0]), *names) == 0 and chosen(ask.format(names[0]), *reversed(names)) == 1
    assert chosen("How green is Murambi June?", "Murambi", "Murambi June") == 1
    assert chosen("How many plants came up?", "Murambi", "Murambi June") is None
    assert chosen(ask.format("orthophoto.tif"), "orthophoto.tif", "orthophoto.tif") is None  # nobody can say which
    assert chosen(ask.format("orthophoto.tif"), "Murambi") == 0  # renamed since, and the only one
    assert chosen(ask.format("orthophoto.tif"), "Murambi", "Hill") is None
    assert chosen("how many plants came up on the farmland", "Farm", "Hill") is None  # "farm" is no word of it


@pytest.mark.parametrize("text", ["show me the plots", "show my fields", "show all plots"])
def test_the_plots_of_a_photo_are_no_place_called_plots(text):
    from src.dependencies.sage_routing import PHOTO_CARD, build_project_fast_tool_call

    call = build_project_fast_tool_call(text, "agriculture")
    assert call is not None and call.tool_name == PHOTO_CARD and call.arguments["card_id"] == "field_outlines"
    place = build_project_fast_tool_call("show me Kirehe", "agriculture")
    assert place is not None and place.tool_name == "show_admin_boundary"


@pytest.fixture
def parcels_on(monkeypatch):
    monkeypatch.setenv("REGISTERED_PARCELS", "1")


@pytest.mark.parametrize("asked", [
    "3/01/11/04/1554", "Where is parcel 3/01/11/04/1554?", "show me parcel 3/1/11/4/1554 on the map", "How big is the registered parcel UPI 3/01/11/04/1554?",
    "find UPI: 3/01/11/04/1554", "Parcel 3/01/11/04/1554: how large is it?"])
def test_a_parcel_asked_for_by_its_number_is_opened_without_a_model(parcels_on, asked):
    fast = build_project_fast_tool_call(asked, "agriculture", date(2026, 12, 28))
    assert fast is not None and (fast.tool_name, fast.arguments) == (PARCEL_TOOL, {"number": "3/01/11/04/1554"})
    away = build_project_fast_tool_call(asked, "telecom", date(2026, 12, 28))
    assert away is None or away.tool_name != PARCEL_TOOL


@pytest.mark.parametrize("asked, show, months", [
    ("How green is parcel 3/01/11/04/1554?", "plants", None), ("NDVI of 3/01/11/04/1554 last month", "plants", [1]),
    ("How wet is the soil of parcel 3/01/11/04/1554", "soil_moisture", None),
    ("Parcel 3/01/11/04/1554: How green is it?", "plants", None)])
def test_the_plants_of_one_parcel_are_asked_for_as_those_of_a_cell(parcels_on, asked, show, months):
    fast = build_project_fast_tool_call(asked, "agriculture", date(2026, 12, 28))
    assert fast is not None and fast.tool_name == PLACE_PLANTS_TOOL
    assert fast.arguments == {"name": "3/01/11/04/1554", "level": "parcel", "cell": None, "sector": None, "district": None, "show": show,
                              "months_back": months, "day": None}


@pytest.mark.parametrize("asked", [
    "Who owns parcel 3/01/11/04/1554?", "Which fields are on parcel 3/01/11/04/1554?", "Compare 3/01/11/04/1554 and 3/01/11/04/2",
    "How green is the maize on parcel 3/01/11/04/1554?", "How green is parcel 3/01/11/04/1554 beside Kivumu cell?"])
def test_a_question_that_asks_more_of_a_parcel_goes_to_the_model(parcels_on, asked):
    fast = build_project_fast_tool_call(asked, "agriculture", date(2026, 12, 28))
    assert fast is None or fast.tool_name not in (PARCEL_TOOL, PLACE_PLANTS_TOOL)


@pytest.mark.parametrize("asked, tool, name", [
    ("where is Gahondo cell?", "show_admin_boundary", "Gahondo"), ("show me Ruganda sector", "show_admin_boundary", "Ruganda"),
    ("How green is Bugesera?", "show_plants_of_a_place", "Bugesera"), ("How green is it?", "show_plants_of_a_place", "3/01/11/04/1554"),
])
def test_a_question_that_names_a_place_is_about_it_while_a_parcel_is_open(parcels_on, asked, tool, name):
    fast = build_project_fast_tool_call(f"Parcel 3/01/11/04/1554: {asked}", "agriculture", date(2026, 12, 28))
    assert fast and (fast.tool_name, fast.arguments["name"]) == (tool, name)


_OPENED = {
    "Parcel 3/01/11/04/1554:": {"name": "3/01/11/04/1554", "level": "parcel", "cell": None, "sector": None, "district": None},
    "Kivumu cell, Ruganda sector, Karongi district:": {"name": "Kivumu", "level": "cell", "cell": None, "sector": "Ruganda", "district": "Karongi"},
    "Mont Kigali II village, Kimisagara cell, Nyarugenge sector, Nyarugenge district:": {
        "name": "Mont Kigali II", "level": "village", "cell": "Kimisagara", "sector": "Nyarugenge", "district": "Nyarugenge"},
    "Karongi district:": {"name": "Karongi", "level": "district", "cell": None, "sector": None, "district": None}}


@pytest.mark.parametrize("asked, show, months, day", [
    ("How green is it?", "plants", None, None), ("how green is this land now", "plants", None, None), ("How green was it a month ago?", "plants", [1], None),
    ("Is it greener than a year ago?", "plants", [12], None), ("How did the greenness change since last month?", "plants", [1], None),
    ("How green was it in October?", "plants", None, "2026-10-15"),
    ("How much did it grow?", "growth", None, None), ("Has it grown in the last month?", "growth", None, None), ("Is it getting greener?", "growth", None, None),
    ("How much has it grown since October?", "plants", None, "2026-10-15"),  # longer than the growth map looks back: the two ends
    ("How much water is in its leaves?", "leaf_water", None, None), ("Is there more water in its leaves than a month ago?", "leaf_water", [1], None),
    ("How wet is the soil?", "soil_moisture", None, None), ("Is the soil drier than a year ago?", "soil_moisture", [12], None),
    ("How steep is it?", "slope", None, None), ("What is its slope?", "slope", None, None), ("Is this land flat?", "slope", None, None),
    # the time that was named, not the newest weeks (review of 2027-01-02)
    ("How much did it grow in November?", "growth", None, "2026-11-30"), ("How much did it grow in December?", "growth", None, "2026-12-31"),
    ("How much did it grow in June?", "growth", None, "2026-06-30"), ("How much did it grow since 5 November?", "plants", None, "2026-11-05"),
    ("Did it become greener in November?", "growth", None, "2026-11-30"), ("Has it become greener since November?", "plants", None, "2026-11-15"),
    # against itself at another time, however that is said
    ("Was it greener than it was last month?", "plants", [1], None), ("How green was it a year ago compared to now?", "plants", [12], None),
    # as its button is called
    ("Plants", "plants", None, None), ("Show me the plants", "plants", None, None), ("Open the leaf water map", "leaf_water", None, None)])
@pytest.mark.parametrize("opened", _OPENED)
def test_the_five_maps_of_the_land_over_the_question_box_are_asked_for_without_a_model(parcels_on, opened, asked, show, months, day):
    """Roger, 2027-01-02, on the buttons in Sage's panel: "continue talking with Sage in that regard". Growth and slope went to the model."""
    fast = build_project_fast_tool_call(f"{opened} {asked}", "agriculture", date(2027, 1, 2))
    assert fast is not None and fast.tool_name == PLACE_PLANTS_TOOL
    assert fast.arguments == {**_OPENED[opened], "show": show, "months_back": months, "day": day}


@pytest.mark.parametrize("name", ["Kivumu", "Mont Kigali II", "Kabuga ii", "Kagwa  A", "Rango b", "C. Rushaki", "Congo-nil", "Estate 2020", "Marche -commun",
                                  "Nyamata y' umujyi", "Site Mukura ya 1", "Village Dagaza"])
def test_every_way_a_village_is_written_is_known_before_a_question(parcels_on, name):
    """Of the 7,160 names of villages, cells, sectors and districts 27 have a part in small letters, and ten another sign than a letter (2027-01-02)."""
    fast = build_project_fast_tool_call(f"{name} village, Gihara cell, Runda sector, Kamonyi district: How steep is it?", "agriculture", date(2027, 1, 2))
    assert fast and fast.arguments["name"] == name and (fast.arguments["level"], fast.arguments["cell"]) == ("village", "Gihara")


@pytest.mark.parametrize("asked", ["Tell me about Kivumu cell: how green is it?", "Show Kivumu cell: how green is it?", "In Kivumu cell: how steep is it?",
                                   "about my land in Kivumu cell: how green is it?", "What a nice day in the district: how green is it?"])
def test_the_start_of_a_sentence_is_no_name_of_a_place(parcels_on, asked):
    fast = build_project_fast_tool_call(asked, "agriculture", date(2027, 1, 2))
    assert fast is None or fast.arguments.get("name") in (None, "Kivumu")


@pytest.mark.parametrize("asked", [
    "What do you see?", "What is growing there and how steep is it?", "How steep was it a year ago?", "Is the soil wetter?", "Is it greener than its neighbours?",
    "Why is it less green?", "How has it changed since last month?", "Who owns it?", "Is the soil wet enough for beans?", "How green and how steep is it?",
    "What has grown there?", "How is the growth stage of the maize?", "How green is the next one?", "Has it rained enough?", "Show me the houses",
    # other land than the open one: the answer told of the open land alone (review of 2027-01-02)
    "Was it greener than Gitesi sector last month?", "Was it greener than the village last month?", "Was it greener than its neighbours last month?",
    "How green is it compared to parcel 3/01/11/04/2 last month?", "How green is the sector?", "How wet is the soil in the district?",
    "How green was the sector last year?", "How big is the village?", "Where is the district?", "Show me the satellite map"])
@pytest.mark.parametrize("opened", ["Parcel 3/01/11/04/1554:", "Kivumu cell, Ruganda sector, Karongi district:"])
def test_what_the_five_maps_do_not_settle_goes_to_the_model(parcels_on, opened, asked):
    assert build_project_fast_tool_call(f"{opened} {asked}", "agriculture", date(2027, 1, 2)) is None


@pytest.mark.parametrize("asked", ["Was Kivumu cell greener than Ruganda sector last month?", "NDVI of Ruganda sector compared to Karongi district last year",
                                   "Was the soil of Kivumu cell wetter than that of Ruganda sector a year ago?"])
def test_two_places_beside_each_other_are_not_one_against_its_own_past(asked):
    assert build_project_fast_tool_call(asked, "agriculture", date(2027, 1, 2)) is None


@pytest.mark.parametrize("asked", ["show me the sector", "Show me the plants", "show me the map", "Where is the village?", "show the cell", "show me the parcel",
                                   "go to the district", "show me the soil", "where is this place?"])
def test_with_nothing_open_a_word_for_any_land_is_the_name_of_none(asked):
    """"plants" was looked up as the name of a place (2027-01-02)."""
    assert build_project_fast_tool_call(asked, "agriculture", date(2027, 1, 2)) is None


def test_what_plants_are_there_asks_for_the_crop(parcels_on):
    fast = build_project_fast_tool_call("Parcel 3/01/11/04/1554: What plants are there?", "agriculture", date(2027, 1, 2))
    assert fast is None or fast.tool_name != PLACE_PLANTS_TOOL


def test_a_document_in_the_question_box_is_read_by_the_model_and_holds_nobody_up():
    """120,000 characters of it held the whole app for 15 seconds: some patterns look at every two words together (review of 2027-01-02)."""
    import time

    assert build_project_fast_tool_call("How green is Kivumu cell?" + " " * 300, "agriculture", date(2027, 1, 2)) is not None
    begun = time.monotonic()
    for words in ("what is the green farm ", "did the green farm ", "what "):
        assert build_project_fast_tool_call(words * (120_000 // len(words)), "agriculture", date(2027, 1, 2)) is None
    assert time.monotonic() - begun < 1


@pytest.mark.parametrize("asked", ["Where is it?", "Show me where it is", "zoom to this cell"])
def test_where_the_open_place_is_shows_its_border(parcels_on, asked):
    """It looked for places called "it" and "where it is" (2027-01-02)."""
    fast = build_project_fast_tool_call(f"Kivumu cell, Ruganda sector, Karongi district: {asked}", "agriculture", date(2027, 1, 2))
    assert fast and (fast.tool_name, fast.arguments) == (
        "show_admin_boundary", {"admin_level": "cell", "name": "Kivumu", "sector": "Ruganda", "district": "Karongi"})


@pytest.mark.parametrize("asked", ["How many plants are there?", "Which crop is growing here?"])
def test_the_drone_photo_answers_for_the_parcel_on_it_but_not_for_the_cell_it_lies_in(parcels_on, asked):
    fast = build_project_fast_tool_call(f"Parcel 3/01/11/04/1554: {asked}", "agriculture", date(2027, 1, 2))
    assert fast and fast.tool_name == "drone_cards" and fast.arguments["land"] == "Parcel 3/01/11/04/1554"
    assert build_project_fast_tool_call(f"Kivumu cell, Ruganda sector, Karongi district: {asked}", "agriculture", date(2027, 1, 2)) is None


@pytest.mark.parametrize("asked, show, name", [
    ("How steep is Kivumu cell in Karongi?", "slope", "Kivumu"), ("slope of parcel 3/01/11/04/1554", "slope", "3/01/11/04/1554"),
    ("How much did the plants of Kivumu cell in Karongi grow?", "growth", "Kivumu"), ("growth of Ruganda sector", "growth", "Ruganda")])
def test_growth_and_slope_of_a_named_place_need_no_model_either(parcels_on, asked, show, name):
    fast = build_project_fast_tool_call(asked, "agriculture", date(2027, 1, 2))
    assert fast and (fast.tool_name, fast.arguments["show"], fast.arguments["name"]) == (PLACE_PLANTS_TOOL, show, name)


@pytest.mark.parametrize("asked, show, months", [
    ("How green is my farm?", "plants", None), ("Is my farm greener than a month ago?", "plants", [1]), ("How much did my crops grow?", "growth", None),
    ("How steep is this farm?", "slope", None), ("How wet is the soil on my farm?", "soil_moisture", None),
    ("How much water is in the leaves on this photo?", "leaf_water", None), ("How green was this farm a year ago?", "plants", [12])])
def test_the_five_maps_of_the_farm_are_asked_for_without_a_model(asked, show, months):
    fast = build_project_fast_tool_call(asked, "agriculture", date(2027, 1, 2))
    assert fast and (fast.tool_name, fast.arguments) == (SATELLITE_VIEW_TOOL, {"show": show, "months_back": months, "day": None})
    away = build_project_fast_tool_call(asked, "telecom", date(2027, 1, 2))
    assert away is None or away.tool_name != SATELLITE_VIEW_TOOL


@pytest.mark.parametrize("asked", ["How green is my field?", "Which part of my farm is the greenest?", "How steep is my farm and has it rained?", "Is my farm doing well?",
                                   "How green is the maize on my farm?", "how green is this drone image? use GRVI", "Was my farm greener last season?"])
def test_a_question_that_asks_more_of_the_farm_goes_to_the_model(asked):
    assert build_project_fast_tool_call(asked, "agriculture", date(2027, 1, 2)) is None


@pytest.mark.parametrize("asked", ["Where is it?", "How large is it?"])
def test_a_question_about_the_open_parcel_is_answered_from_the_register(parcels_on, asked):
    fast = build_project_fast_tool_call(f"Parcel 3/01/11/04/1554: {asked}", "agriculture", date(2026, 12, 28))
    assert fast and (fast.tool_name, fast.arguments) == ("show_registered_parcel", {"number": "3/01/11/04/1554"})


@pytest.mark.parametrize("asked", ["Which village is it in?", "How much rain fell in Bugesera?", "Who owns it?"])
def test_the_model_gets_what_the_open_parcel_does_not_settle(parcels_on, asked):
    assert build_project_fast_tool_call(f"Parcel 3/01/11/04/1554: {asked}", "agriculture", date(2026, 12, 28)) is None


def test_without_the_land_register_no_parcel_is_opened(monkeypatch):
    monkeypatch.delenv("REGISTERED_PARCELS", raising=False)
    fast = build_project_fast_tool_call("Where is parcel 3/01/11/04/1554?", "agriculture", date(2026, 12, 28))
    assert fast is None or fast.tool_name != PARCEL_TOOL


# --- What a photo is called says nothing of what is asked ----------------------------------------------------------------

_NAMES_OF_PHOTOS = ("Hill 1", "East field map", "Farm_A_Orthophoto", "Houses and roads count map", "NDVI greenness June", "Field 3 weeds",
                    "Plot count", "Tower photo", "Water and buildings", "Hectares area map", "Show me Karongi district")


@pytest.mark.parametrize("asked", [
    "from the soil here, which fertilizer and how much would suit beans, and when should it go on?",
    "how much rain fell here in the last 30 days compared with normal for this season, and is beans short of water?",
    "when and how should maize be weeded at this stage, and which herbicide, if any, is safe for it?",
    "which pests or diseases are a risk for beans in this district at this time of the season?",
    "what is the rain forecast here for the next 10 days?",
])
@pytest.mark.parametrize("name", _NAMES_OF_PHOTOS)
def test_no_picture_answers_a_question_about_rain_fertilizer_or_pests(asked, name):
    """Asked from a photo's answer, "which fertilizer?" marked crops on "... field map", and showed greenness on any other photo;
    "how much rain fell?" drew cells (2026-12-28). Sage has the rain, the soil and the season; the photo has not."""
    from src.dependencies.sage_routing import build_project_fast_tool_call

    prompt = f'On my drone photo "{name}" (Kivumu cell, Ruganda sector, Karongi district): {asked}'
    assert build_project_fast_tool_call(prompt, "agriculture") is None


@pytest.mark.parametrize("name", _NAMES_OF_PHOTOS)
def test_the_page_names_a_photo_and_the_quick_answer_stays_the_same(name):
    from src.dependencies.sage_routing import SATELLITE_VIEW_TOOL, build_project_fast_tool_call

    asked = build_project_fast_tool_call(
        f'On my drone photo "{name}" (Kivumu cell, Ruganda sector, Karongi district): show crop health and soil moisture on this photo.', "agriculture")
    assert asked is not None and asked.tool_name == SATELLITE_VIEW_TOOL
    card = build_project_fast_tool_call(f'About the drone photo "{name}": How many plants came up?', "agriculture")
    assert card is not None and (card.tool_name, card.arguments) == ("drone_cards", {"card_id": "plant_count", "land": None})


@pytest.mark.parametrize("asked, tool", [
    ("How healthy are the crops on East field map?", "show_plants_and_soil_from_satellite"),
    ("how healthy are the crops in this photo, east_field_map?", "show_plants_and_soil_from_satellite"),
    ("When should beans be planted on East field map?", None),
    ("Is there enough shade for coffee on East field map?", None),
    ("How big is East field map?", "describe_user_raster"),
    ("Show the houses on East field map", RASTER_OBJECT_CANDIDATES_TOOL),
])
def test_a_photo_a_person_names_is_this_photo_and_its_name_asks_nothing(asked, tool):
    """"field" and "map" in the name made each of these "mark the crops on this photo"."""
    from src.dependencies.sage_routing import build_project_fast_tool_call

    fast = build_project_fast_tool_call(asked, "agriculture", photos=["East", "East field map"])
    assert (fast.tool_name if fast else None) == tool


def test_a_place_or_a_word_that_is_also_a_photos_name_is_still_asked_for():
    from src.dependencies.sage_routing import ADMIN_BOUNDARY_TOOL, build_project_fast_tool_call

    place = build_project_fast_tool_call("Show Ruganda sector", "agriculture", photos=["Ruganda sector"])
    assert place is not None and place.tool_name == ADMIN_BOUNDARY_TOOL
    houses = build_project_fast_tool_call("where are most houses in this orthophoto?", "agriculture", photos=["Houses"])
    assert houses is not None and houses.tool_name == RASTER_OBJECT_CANDIDATES_TOOL


@pytest.mark.parametrize("asked, photo, tool, arguments", [
    # the field is asked about, though the photo has its name
    ("how many plants in field 1?", "Field 1", "drone_cards", {"card_id": "plant_count", "land": "Field 1"}),
    ("what is growing in plot 5?", "plot_5", "drone_cards", {"card_id": "crop_types", "land": "Plot 5"}),
    # the thing is asked for, though the photo is called after it
    ("where are the village houses on this photo?", "Village houses", RASTER_OBJECT_CANDIDATES_TOOL, None),
    ("where are the houses and roads on this photo?", "Houses and roads", RASTER_OBJECT_CANDIDATES_TOOL, None),
    # a name is found with the letters it is written with
    ("When should beans be planted on Forêt field map?", "Forêt field map", None, None),
])
def test_a_name_is_the_photos_only_where_a_photo_can_stand(asked, photo, tool, arguments):
    from src.dependencies.sage_routing import build_project_fast_tool_call

    fast = build_project_fast_tool_call(asked, "agriculture", photos=[photo])
    assert (fast.tool_name if fast else None) == tool
    assert arguments is None or (fast is not None and fast.arguments == arguments)


@pytest.mark.parametrize("asked, tool", [
    ("are insects eating the crops on this photo?", None),
    ("is there blight on the crops on this drone photo?", None),
    ("what will the weather do to the crops on this drone photo?", None),
    ("a close look at it lists things to check on the ground. Which of them matter most here at this time of the season, and what should "
     "someone look for at each?", None),
    ("how big is this drone photo? I want to spray it", "describe_user_raster"),
])
def test_what_a_picture_cannot_say_and_what_it_still_can(asked, tool):
    from src.dependencies.sage_routing import build_project_fast_tool_call

    fast = build_project_fast_tool_call(f'On my drone photo "Hill 1" (Kivumu cell): {asked}', "agriculture")
    assert (fast.tool_name if fast else None) == tool


def test_a_photo_called_after_a_count_asks_for_none():
    from src.dependencies.sage_routing import detect_raster_building_count_question

    assert not detect_raster_building_count_question('On my drone photo "Houses count map" (Kivumu cell): describe this photo')
    assert detect_raster_building_count_question('On my drone photo "Hill 1" (Kivumu cell): count the houses')

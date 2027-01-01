from src.services.life_harness import (
    NEMOTRON_SUPER3_MODEL,
    ToolRounds,
    apply_life_harness_system_prompt,
    apply_life_harness_tool_contracts,
    life_harness_tool_signature,
    repeated_life_harness_tool_error,
    retrieve_life_harness_skills,
    validate_life_harness_tool_args,
)


def _tool_schema():
    return [
        {
            "type": "function",
            "function": {
                "name": "report_field_status",
                "description": "Report field risk status.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "field_name": {"type": "string"},
                        "risk": {"type": "string"},
                        "action": {"type": "string"},
                    },
                    "required": ["field_name", "risk", "action"],
                    "additionalProperties": False,
                },
            },
        }
    ]


def test_nemotron_super3_model_string_matches_hosted_provider():
    assert NEMOTRON_SUPER3_MODEL == "nvidia/nemotron-3-super-120b-a12b:free"


def test_h3_appends_required_argument_contract():
    tools = apply_life_harness_tool_contracts(_tool_schema())

    description = tools[0]["function"]["description"]

    assert "Runtime harness contract:" in description
    assert "field_name, risk, action" in description
    assert "ask the user instead of guessing" in description


def test_h2_blocks_missing_required_arguments():
    error = validate_life_harness_tool_args(
        "report_field_status",
        {"action": "scout drainage today"},
        _tool_schema(),
    )

    assert error is not None
    assert error["status"] == "error"
    assert error["harness_layer"] == "H2"
    assert error["missing_required_args"] == ["field_name", "risk"]


def test_h2_takes_null_for_an_input_that_may_be_null_and_for_no_other():
    """2026-12-24, live: Sage asked for the map of a whole farm (plot_number null) and was told an input was missing."""
    from src.dependencies.pydantic_tools import get_pydantic_tool_calls
    from src.dependencies.sage_turn_request import build_sage_tools_payload

    tools = build_sage_tools_payload(get_pydantic_tool_calls(), {})
    name = "show_plants_and_soil_from_satellite"
    whole_farm = {"layer_id": "L1", "show": "growth", "plot_number": None, "outlined_field": False, "months_back": None, "day": None}
    assert validate_life_harness_tool_args(name, whole_farm, tools) is None
    refused = validate_life_harness_tool_args(name, {**whole_farm, "layer_id": None}, tools)
    assert refused is not None and refused["missing_required_args"] == ["layer_id"]
    left_out = validate_life_harness_tool_args(name, {k: v for k, v in whole_farm.items() if k != "plot_number"}, tools)
    assert left_out is not None and left_out["missing_required_args"] == ["plot_number"]


def test_h2_allows_empty_string_when_schema_requires_key_presence():
    error = validate_life_harness_tool_args(
        "report_field_status",
        {"field_name": "", "risk": "", "action": ""},
        _tool_schema(),
    )

    assert error is None


def test_h2_blocks_unexpected_arguments_when_schema_is_strict():
    error = validate_life_harness_tool_args(
        "report_field_status",
        {
            "field_name": "Kabarama",
            "risk": "rain risk high",
            "action": "scout drainage today",
            "extra": "do not pass this",
        },
        _tool_schema(),
    )

    assert error is not None
    assert error["harness_layer"] == "H2"
    assert error["unexpected_args"] == ["extra"]


def test_h4_blocks_third_identical_tool_call():
    signature = life_harness_tool_signature(
        "report_field_status",
        {
            "field_name": "Kabarama",
            "risk": "rain risk high",
            "action": "scout drainage today",
        },
    )

    assert repeated_life_harness_tool_error([signature, signature]) is None
    error = repeated_life_harness_tool_error([signature, signature, signature])

    assert error is not None
    assert error["harness_layer"] == "H4"
    assert "same tool call" in error["error"]


def test_system_prompt_gets_harness_rules_once():
    prompt = apply_life_harness_system_prompt(
        "Base prompt",
        "What damage should heavy rain cause near this field?",
    )
    prompt_again = apply_life_harness_system_prompt(prompt)

    assert "<RuntimeHarness>" in prompt
    assert "H2:" in prompt
    assert "Rain impact workflow" in prompt
    assert prompt_again == prompt


def test_h5_retrieves_task_relevant_skills():
    skills = retrieve_life_harness_skills(
        "Use the drone TIFF and admin cells to show crop stress by village",
        top_k=2,
    )

    titles = {skill["title"] for skill in skills}
    assert "Drone raster workflow" in titles
    assert "Admin plus H3 workflow" in titles

    drone = next(skill for skill in skills if skill["title"] == "Drone raster workflow")
    assert "inspect its CRS" in drone["tip"]
    assert "verify the browser can read it" in drone["tip"]


def test_h5_retrieves_spatial_evidence_workflow():
    skills = retrieve_life_harness_skills(
        "Show housing infrastructure risk from roads, drainage, satellite, and H3 zones",
        top_k=2,
    )

    titles = {skill["title"] for skill in skills}
    assert "Evidence-first spatial insight workflow" in titles


def test_h5_retrieves_pipeline_proof_workflow():
    skills = retrieve_life_harness_skills(
        "Check Dagster pipeline freshness with PostHog telemetry for satellite raster H3 cache",
        top_k=2,
    )

    titles = {skill["title"] for skill in skills}
    assert "Pipeline proof workflow" in titles


FAILED = '{"status": "error", "error": "The satellite archive did not answer"}'
FOUND = '{"status": "success", "soil_moisture_pct": 41}'


def _rounds(*rounds: tuple[str, ...]) -> ToolRounds:
    seen = ToolRounds(steps=25)
    for results in rounds:
        for content in results:
            seen.returned(content)
        seen.finish()
    return seen


def test_three_rounds_in_which_every_tool_failed_are_enough():
    assert not _rounds((FAILED,), (FAILED,)).must_answer(2)
    assert _rounds((FAILED,), (FAILED, FAILED), (FAILED,)).must_answer(3)


def test_a_round_in_which_one_tool_answered_did_not_fail():
    """2026-12-24: a question got soil moisture and a field's figures, each beside a failed call that came last."""
    assert not _rounds((FAILED,), (FOUND, FAILED), (FOUND, FAILED), (FAILED,)).must_answer(4)
    assert not _rounds((FAILED,), (FAILED,), ("Plain words, not an object",), (FAILED,)).must_answer(4)


def test_the_last_step_of_a_turn_is_for_the_answer():
    seen = _rounds((FOUND,))
    assert [step for step in range(25) if seen.must_answer(step)] == [24] and not seen.keep_failing


def test_an_input_no_tool_knows_is_refused_by_every_tool():
    """29 of 59 tools ignored it without a word (2027-01-01): the answer was to another question than the one asked."""
    from src.dependencies.pydantic_tools import get_pydantic_tool_calls
    from src.dependencies.sage_turn_request import build_sage_tools_payload

    tools = build_sage_tools_payload(get_pydantic_tool_calls(), {})
    assert len(tools) >= 55
    for tool in tools:
        name, schema = tool["function"]["name"], tool["function"]["parameters"]
        given = {needed: "x" for needed in schema.get("required", [])}
        assert validate_life_harness_tool_args(name, given, tools) is None, name
        refused = validate_life_harness_tool_args(name, {**given, "provinces": "Kigali"}, tools)
        assert refused is not None and refused["unexpected_args"] == ["provinces"], name
        assert all(known in refused["error"] for known in schema.get("properties", {})), name


def test_a_tool_takes_what_sage_was_told_it_takes():
    """Seven tools are described in tools.json and run from a model of their own. Sage was told that a day may be left out, and the tool refused the
    call without one (found 2027-01-01)."""
    from src.dependencies.pydantic_tools import get_pydantic_tool_calls
    from src.dependencies.sage_turn_request import build_sage_tools_payload

    ours = get_pydantic_tool_calls()
    told = {t["function"]["name"]: t["function"]["parameters"] for t in build_sage_tools_payload(ours, {})}
    for name, (_, model, _) in ours.items():
        needed = {field for field, about in model.model_fields.items() if about.is_required()}
        assert set(told[name]["properties"]) == set(model.model_fields), name
        assert needed <= set(told[name].get("required", [])), name

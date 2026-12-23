"""Kept model answers and spending counts, with storage replaced by a dict (no paid calls)."""

from __future__ import annotations

import asyncio

import pytest

from src._test_anthropic_api import BASE_URL, OPUS_5_6, AnthropicApi
from src.llm_defaults import resolve_chat_endpoint
from src.services import llm_cache


@pytest.fixture
def store(monkeypatch):
    kept: dict[tuple[str, str], dict] = {}

    async def load(kind, key):
        return kept.get((kind, key))

    async def save(kind, key, value):
        kept[(kind, key)] = value

    monkeypatch.setattr(llm_cache, "_load", load)
    monkeypatch.setattr(llm_cache, "_save", save)
    monkeypatch.setattr(llm_cache, "_spent", {})
    return kept


def test_the_same_input_is_paid_for_once(store):
    calls = []

    async def ask():
        calls.append(1)
        return {"text": "Maize"}

    key = llm_cache.key_of("openai/gpt-6-luna", "system", b"picture bytes")
    first = asyncio.run(llm_cache.answer("vision", key, ask))
    again = asyncio.run(llm_cache.answer("vision", key, ask))
    other = asyncio.run(llm_cache.answer("vision", llm_cache.key_of("openai/gpt-6-luna", "system", b"other"), ask))
    assert first == ({"text": "Maize"}, False) and again == ({"text": "Maize"}, True) and other[1] is False
    assert len(calls) == 2 and llm_cache.spent()["vision"]["kept"] == 1


def test_storage_trouble_never_blocks_the_call(monkeypatch):
    async def broken(*args):
        raise ConnectionError("storage down")

    monkeypatch.setattr(llm_cache, "_load", broken)
    monkeypatch.setattr(llm_cache, "_save", broken)

    async def ask():
        return {"text": "title"}

    assert asyncio.run(llm_cache.answer("chat_title", "k", ask)) == ({"text": "title"}, False)


def test_usage_is_counted_with_the_share_served_from_the_provider_cache(store):
    usage = {"prompt_tokens": 3235, "completion_tokens": 12, "cost": 0.0000356,
             "prompt_tokens_details": {"cached_tokens": 3232}}
    assert llm_cache.record("sage", usage) == pytest.approx(0.0000356)
    llm_cache.record("sage", {"prompt_tokens": 1000, "completion_tokens": 5, "cost": 0.0001})
    sage = llm_cache.spent()["sage"]
    assert sage["calls"] == 2 and sage["prompt_tokens"] == 4235 and sage["cached_share"] == pytest.approx(0.763, abs=0.001)


def test_a_claude_call_without_a_provider_cost_is_priced_from_its_tokens(store):
    # The real usage object the openai SDK builds from Anthropic's OpenAI-compatible endpoint: tokens, no cost.
    from openai.types import CompletionUsage

    usage = CompletionUsage(prompt_tokens=2327, completion_tokens=808, total_tokens=3135)
    assert llm_cache.record("vision_plot_look", usage, "claude-haiku-5-5") == pytest.approx(0.0006367)
    assert llm_cache.spent()["vision_plot_look"]["cost_usd"] == pytest.approx(0.00064, abs=0.00001)


def test_a_prompt_over_100k_tokens_is_priced_at_the_long_prompt_rate():
    assert llm_cache.price("claude-haiku-5-5", 120_000, 1_000) == pytest.approx(0.0625)  # 0.06 + 0.0025
    assert llm_cache.price("claude-haiku-5-5", 100_000, 1_000) == pytest.approx(0.0105)  # at the limit: short rate


def test_a_dated_or_routed_model_id_is_priced_as_its_base_model():
    assert llm_cache.price("claude-haiku-5-5-20261001", 50_000, 0) == pytest.approx(0.005)
    assert llm_cache.price("anthropic/claude-haiku-5-5", 0, 1_000_000) == pytest.approx(0.50)
    assert llm_cache.price("claude-haiku-5", 1_000, 1_000) is None  # a different model, not a prefix match


def test_every_claude_model_we_can_choose_has_a_price():
    # A model with no price counts as $0, and a spending limit then never stops it (Opus 5.6, found 2026-12-22).
    claude = ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-sonnet-5-6", "claude-opus-5-5", "claude-opus-5-6"]
    assert [m for m in claude if llm_cache.price(m, 1, 1) is None] == []
    assert llm_cache.price("claude-opus-5-6", 1_000_000, 0) == 4.0
    assert llm_cache.price("claude-sonnet-5-6", 1_000_000, 1_000_000) == 12.0  # Sage since 2026-12-23
    assert llm_cache.price("claude-opus-5-6", 0, 1_000_000) == 20.0


def test_text_read_from_claudes_cache_costs_a_twentieth_and_writing_it_a_quarter_more():
    usage = {"prompt_tokens": 1_000_000, "completion_tokens": 0,
             "prompt_tokens_details": {"cached_tokens": 900_000, "cache_write_tokens": 100_000}}
    assert llm_cache.record("test_cache", usage, "claude-sonnet-5-6") == pytest.approx(0.9 * 0.10 + 0.1 * 2.50)
    assert llm_cache.price("claude-haiku-5-5", 50_000, 0, cached=50_000) == pytest.approx(0.05 * 0.01)  # a tenth on Haiku


@pytest.mark.parametrize("model, base_url, known", [
    ("claude-opus-5-6", BASE_URL, True),
    ("claude-opus-9", BASE_URL, False),
    ("some-lab/new-vision-1", "https://openrouter.ai/api/v1", True),  # OpenRouter sends each call's cost
    ("ollama:gemma4:12b-it-qat", BASE_URL, True),  # our own machine: free
])
def test_whether_a_models_cost_can_be_told(model, base_url, known):
    assert llm_cache.cost_known(resolve_chat_endpoint(model, base_url=base_url)) is known


@pytest.mark.parametrize("text, finish_reason", [
    ('{"crops": []}', "length"),  # reads as whole, but Claude 5.6 ends an answer that never fitted the schema so
    ('{"crops": ["mai', "length"),  # cut at max_tokens
    ("I can't help with that.", "content_filter"),
    ("", "stop"),
])
def test_an_answer_the_model_did_not_finish_is_not_kept(store, text, finish_reason):
    api = AnthropicApi(text, finish_reason)

    async def ask():
        response = await api.client().chat.completions.create(model=OPUS_5_6, messages=[{"role": "user", "content": "q"}])
        return {"text": llm_cache.finished_text(response)}

    with pytest.raises(llm_cache.Unfinished):
        asyncio.run(llm_cache.answer("vision", "k", ask))
    assert store == {}

    api.text, api.finish_reason = "Maize", "stop"
    assert asyncio.run(llm_cache.answer("vision", "k", ask)) == ({"text": "Maize"}, False)  # asked again, then kept
    assert asyncio.run(llm_cache.answer("vision", "k", ask)) == ({"text": "Maize"}, True)
    assert len(api.sent) == 2


@pytest.mark.parametrize("nothing", [{}, {"text": ""}, {"title": ""}, {"answer": {}, "cost": 0.03}, ["maize"]])
def test_an_answer_that_was_kept_empty_is_asked_for_again(store, nothing):
    store["vision", "k"] = nothing  # as main kept them until 2026-12-22, and gave them back for good

    async def ask():
        return {"text": "Maize"}

    assert asyncio.run(llm_cache.answer("vision", "k", ask)) == ({"text": "Maize"}, False)
    assert store["vision", "k"] == {"text": "Maize"}
    store["vision", "k"] = whole = {"kind": "soil_report", "title": "", "answer": None}  # a reading with an empty title is one
    assert asyncio.run(llm_cache.answer("vision", "k", ask)) == (whole, True)


def _said(text, finish_reason="stop", calls=()):
    client = AnthropicApi(text, finish_reason, calls).client()
    return asyncio.run(client.chat.completions.create(model=OPUS_5_6, messages=[{"role": "user", "content": "q"}]))


def test_json_that_is_no_object_is_not_the_answer_asked_for():
    assert llm_cache.finished_json(_said('{"crops": []}')) == {"crops": []}
    with pytest.raises(llm_cache.Unfinished, match="list"):
        llm_cache.finished_json(_said('["maize"]'))


def test_tool_calls_are_read_from_a_finished_answer_only():
    (call,) = llm_cache.finished_calls(_said("", calls=(("get_forecast", '{"district": "Musanze"}'),)))
    assert call.function.name == "get_forecast"
    assert llm_cache.finished_calls(_said("It will rain.")) == []
    with pytest.raises(llm_cache.Unfinished):
        llm_cache.finished_calls(_said("", "length", (("get_forecast", '{"district": "Mus'),)))


def test_a_call_nobody_can_price_is_counted_as_unpriced_not_as_free(store):
    assert llm_cache.record("sage", {"prompt_tokens": 500, "completion_tokens": 20}, "some-new-model") == 0.0
    assert llm_cache.record("sage", {"prompt_tokens": 500, "completion_tokens": 20}) == 0.0
    sage = llm_cache.spent()["sage"]
    assert sage["unpriced"] == 2 and sage["cost_usd"] == 0.0


def test_a_provider_cost_of_zero_is_a_real_zero_and_wins_over_the_price_table(store):
    usage = {"prompt_tokens": 1000, "completion_tokens": 100, "cost": 0}
    assert llm_cache.record("sage", usage, "claude-haiku-5-5") == 0.0
    assert llm_cache.spent()["sage"]["unpriced"] == 0

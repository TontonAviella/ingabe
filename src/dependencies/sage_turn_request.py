"""The tool list and per-turn request plan for Sage's hand-rolled chat loop.

Moved out of ``src/routes/message_routes.py`` (behaviour-preserving) so the
live loop and the routing eval (``scripts/eval_sage_routing.py``) build the
model request with the same code instead of a copy that drifts (H2).
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import time
from dataclasses import dataclass, replace
from typing import Any, Callable, Mapping

from src.database.pool import get_request_industry
from src.dependencies.sage_routing import (
    BRAIN,
    SMALL_TALK_SYSTEM_PROMPT,
    RoutingDecision,
    asks_about_farming,
    asks_about_weather_or_hazards,
    categories_answering,
    categories_with_tools,
    filter_tools_by_categories,
    offered_categories,
    route_chat,
)
from src.geoprocessing.dispatch import get_tools
from src.llm_defaults import accepts_forced_tool_call, context_window, supports_strict_tool_schema
from src.services.brain_embeddings import embed_texts
from src.services.industry import DEFAULT_INDUSTRY
from src.services.life_harness import (
    apply_life_harness_system_prompt,
    apply_life_harness_tool_contracts,
)
from src.services.llm_cache import dearer_when_long
from src.services.sage_tool_shortlist import Embedder, ToolEmbeddingCache, hybrid_shortlist
from src.tools.pyd import tool_from as tool_from_pyd

logger = logging.getLogger(__name__)


def _small_talk_prompt() -> str:
    from src.database.pool import get_request_industry
    from src.services.industry import small_talk_prompt

    return small_talk_prompt(get_request_industry()) or SMALL_TALK_SYSTEM_PROMPT


def build_sage_tools_payload(
    pydantic_tool_calls: Mapping[str, Any],
    layer_enum: Mapping[str, str],
) -> list[dict]:
    """Every tool schema Sage's loop offers, before per-turn routing.

    ``layer_enum`` maps unattached layer ids to labels; it fills the
    ``add_layer_to_map`` enum (dropped when empty).
    """
    tools_payload = [
        {
            "type": "function",
            "function": {
                "name": "new_layer_from_postgis",
                "strict": True,
                "description": "Creates a new layer, given a PostGIS connection and query, and adds it to the map so the user can see it. Layer will automatically pull data from PostGIS. Modify style using the set_layer_style tool.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "postgis_connection_id": {
                            "type": "string",
                            "description": "Unique PostGIS connection ID used as source",
                        },
                        "query": {
                            "type": "string",
                            "description": "SQL query to execute against PostGIS database for this layer, should list fetched columns for attributes that might be used for symbology (+ shape geometry). This query MUST alias the geometry column as 'geom' AND have a unique numeric id aliased as 'id'. Include newlines+spaces at ~55 column wrap",
                        },
                        "layer_name": {
                            "type": "string",
                            "description": "Sets a human-readable name for this layer. This name will appear in the layer list/legend for the user.",
                        },
                    },
                    "required": [
                        "postgis_connection_id",
                        "query",
                        "layer_name",
                    ],
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "add_layer_to_map",
                "strict": True,
                "description": "Shows a newly created or existing unattached layer on the user's current map and layer list. Use this after a geoprocessing step that creates a layer, or if the user asks to see an existing layer that isn't currently on their map.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "layer_id": {
                            "type": "string",
                            "description": "The ID of the layer to add to the map. Choose from available unattached layers.",
                            "enum": list(layer_enum.keys())
                            if layer_enum
                            else ["NO_UNATTACHED_LAYERS"],
                        },
                        "new_name": {
                            "type": "string",
                            "description": "Sets a new human-readable name for this layer. This name will appear in the layer list/legend for the user.",
                        },
                    },
                    "required": ["layer_id", "new_name"],
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "set_layer_style",
                "strict": True,
                "description": "Creates a new style for a layer with MapLibre JSON layers and immediately applies it as the active style",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "layer_id": {
                            "type": "string",
                            "description": "The ID of the layer to create and apply a style for",
                        },
                        "maplibre_json_layers_str": {
                            "type": "string",
                            "description": 'JSON string of MapLibre layer objects. Example: [{"id": "LZJ5RmuZr6qN-line", "type": "line", "source": "LZJ5RmuZr6qN", "paint": {"line-color": "#1E90FF"}}]',
                        },
                    },
                    "required": ["layer_id", "maplibre_json_layers_str"],
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "reverse_geocode_coordinates",
                "strict": True,
                "description": "Given latitude and longitude, returns the Rwanda administrative divisions (province, district, sector, cell, village) that contain that point. Use this whenever the user provides coordinates and asks what location they correspond to.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "lat": {
                            "type": "number",
                            "description": "Latitude (e.g. -1.9403)",
                        },
                        "lon": {
                            "type": "number",
                            "description": "Longitude (e.g. 29.8739)",
                        },
                    },
                    "required": ["lat", "lon"],
                    "additionalProperties": False,
                },
            },
        },
    ]

    all_tools = get_tools()
    geoprocessing_names = {
        tool["function"]["name"] for tool in all_tools
    }
    # Generate schemas from Pydantic models only for tools NOT already
    # defined in tools.json (avoids duplicates and allows tools.json
    # tools to use Optional fields that strict schema generation rejects).
    for name, (fn, arg_model, _mundi_model) in pydantic_tool_calls.items():
        if name not in geoprocessing_names:
            tools_payload.append(tool_from_pyd(fn, arg_model))

    tools_payload.extend(all_tools)

    if not layer_enum:
        add_layer_tool = next(
            tool
            for tool in tools_payload
            if tool["function"]["name"] == "add_layer_to_map"
        )
        add_layer_tool["function"]["parameters"]["properties"][
            "layer_id"
        ].pop("enum", None)

    return apply_life_harness_tool_contracts(tools_payload)


@dataclass(frozen=True)
class SageTurnPlan:
    """What one turn sends to the model: prompt, tools and model override."""

    routing: RoutingDecision
    system_prompt: str
    tools: list[dict]
    model_override: str | None
    # How the tool list was shortlisted ("hybrid" / "bm25"), None if it wasn't.
    shortlist: str | None = None

    @property
    def tool_choice(self) -> str | None:
        return "auto" if self.tools else None


def plan_sage_turn(
    last_user_text: str,
    history: list[dict],
    tools_payload: list[dict],
    full_system_prompt: Callable[[], str],
) -> SageTurnPlan:
    """Apply Sage routing to one turn.

    Small talk drops the tools and swaps in a one-line prompt (optionally a
    smaller model). A confident intent filters the tools to its categories;
    an evidence decision can exclude tools; otherwise the full list is sent.
    ``full_system_prompt`` is only called when the turn is not small talk.
    """
    routing = route_chat(last_user_text, history=history, offered=offered_categories(tools_payload))

    if routing.is_small_talk:
        return SageTurnPlan(
            routing=routing,
            system_prompt=_small_talk_prompt(),
            tools=[],
            model_override=routing.primary_model_override or None,
        )

    system_prompt = apply_life_harness_system_prompt(full_system_prompt(), last_user_text)
    tools = tools_payload
    if routing.selected_categories:
        before = len(tools)
        tools = filter_tools_by_categories(
            tools,
            routing.selected_categories,
            excluded_tool_names=routing.excluded_tool_names,
        )
        logger.info(
            "sage_routing: filtered tools by %s (%d -> %d, excluded=%s)",
            routing.reason,
            before,
            len(tools),
            ",".join(sorted(routing.excluded_tool_names)) or "-",
        )
    elif routing.excluded_tool_names:
        before = len(tools)
        excluded = set(routing.excluded_tool_names)
        tools = [
            tool
            for tool in tools
            if tool.get("function", {}).get("name", "") not in excluded
        ]
        logger.info(
            "sage_routing: excluded tools by evidence decision (%d -> %d, excluded=%s)",
            before,
            len(tools),
            ",".join(sorted(routing.excluded_tool_names)),
        )
    else:
        # Always log the default-path decision so we can spot small-talk that's
        # slipping through the regex. Truncate to 60 chars to avoid leaking
        # long user input to logs.
        preview = last_user_text[:60].replace("\n", " ")
        logger.info(
            "sage_routing: default path (reason=%s, msg_len=%d, preview=%r)",
            routing.reason, len(last_user_text), preview,
        )
    return SageTurnPlan(
        routing=routing,
        system_prompt=system_prompt,
        tools=tools,
        model_override=None,
    )


# ── What one request holds ──────────────────────────────────────────

ANSWER_TOKENS = 4096
SHORTEST_RESULT_CHARS = 1_500  # a tool result is never cut shorter than this
_CUT_NOTE = " … [cut here: the first {shown:,} of {whole:,} characters]"
_ASK_LESS = " Ask the tool about a smaller area, or one thing, for the rest."
# Three characters a token is up to 1.7 times too few tokens for JSON (measured 1.50 and 1.62): twice as many always hold it.
_TOKENS_AT_MOST = 2.0
# What we send at most to a model that reads far more: every token is paid for.
_LARGEST_REQUEST = 262_144


@dataclass(frozen=True)
class FittedRequest:
    messages: list[dict]
    max_tokens: int
    input_tokens_estimate: int


def _tokens(value: Any) -> int:
    return len(json.dumps(value)) // 3


def _cut_longest(messages: list[dict], role: str, over: int) -> bool:
    """Cuts the longest message of `role` that is still whole by about `over` tokens; False when none can be made shorter."""
    lengths = {i: len(m["content"]) for i, m in enumerate(messages)
               if i and m.get("role") == role and isinstance(m.get("content"), str) and _CUT_NOTE[:12] not in m["content"]}
    at = max(lengths, key=lengths.__getitem__, default=0)
    note = _CUT_NOTE + (_ASK_LESS if role == "tool" else "")
    if not at or lengths[at] <= SHORTEST_RESULT_CHARS + 2 * len(note):
        return False
    whole = messages[at]["content"]
    shown = max(SHORTEST_RESULT_CHARS, len(whole) - 3 * over - 2 * len(note))
    messages[at] = {**messages[at], "content": whole[:shown] + note.format(shown=shown, whole=len(whole))}
    return True


def _without_first_calls(messages: list[dict]) -> list[dict]:
    """The messages without the first tool calls and their results; what Sage said beside them stays."""
    at = next((i for i, m in enumerate(messages) if m.get("tool_calls")), None)
    if at is None:
        return messages
    ids = {call.get("id") for call in messages[at]["tool_calls"]}
    said = [{"role": "assistant", "content": messages[at]["content"]}] if messages[at].get("content") else []
    return messages[:at] + said + [m for m in messages[at + 1:] if m.get("role") != "tool" or m.get("tool_call_id") not in ids]


def fit_request(system_prompt: str, chat: list[dict], tools: list[dict], model: str | None) -> FittedRequest:
    """The request, made to fit. What the person and Sage said is not left out to make room: the longest tool results are cut
    first, then the calls of earlier questions go. Only a request the model could not read at all has the description of the map
    cut, then loses this question's calls, then the oldest words. On 2026-12-27 a list of 420 villages pushed the first question
    and Sage's own answer out of a chat, and she said "I can't see an earlier answer in this chat"."""
    limit_when_unknown = int(os.environ.get("LLM_CONTEXT_LIMIT", "131072"))
    window = context_window(model, limit_when_unknown)
    tools_tokens = _tokens(tools) if tools else 0
    messages = [{"role": "system", "content": system_prompt}, *chat]

    def too_many(limit: int) -> int:
        """How many tokens, by our count, are over what surely fits in `limit`."""
        return sum(map(_tokens, messages)) + tools_tokens - int((limit - ANSWER_TOKENS) / _TOKENS_AT_MOST)

    wanted = min(window, limit_when_unknown if dearer_when_long(model) else _LARGEST_REQUEST)
    before = too_many(wanted)
    while (over := too_many(wanted)) > 0 and _cut_longest(messages, "tool", over):
        pass
    since_question = len(messages) - max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=0)
    while too_many(wanted) > 0 and any(m.get("tool_calls") for m in messages[:-since_question]):
        messages = _without_first_calls(messages)
    while (over := too_many(window)) > 0 and _cut_longest(messages, "system", over):
        pass
    while too_many(window) > 0 and any(m.get("tool_calls") for m in messages):
        messages = _without_first_calls(messages)
    while too_many(window) > 0 and len(messages) > 2:
        del messages[1]
    if before > 0:
        logger.warning("Sage request made to fit: about %d tokens over, %d after; %d of %d messages kept (limit %d)",
                       before, max(0, too_many(wanted)), len(messages) - 1, len(chat), wanted)
    estimate = sum(map(_tokens, messages)) + tools_tokens
    return FittedRequest(messages, max(512, min(ANSWER_TOKENS, window - int(estimate * _TOKENS_AT_MOST))), estimate)


# Tool-description embeddings, shared across turns in this process.
_TOOL_EMBEDDINGS = ToolEmbeddingCache()


def tool_shortlist_k() -> int:
    """SAGE_TOOL_SHORTLIST_K: tools kept per turn; 0 (default) keeps routing as-is."""
    raw = os.environ.get("SAGE_TOOL_SHORTLIST_K", "0").strip() or "0"
    try:
        k = int(raw)
    except ValueError as exc:
        raise ValueError(f"SAGE_TOOL_SHORTLIST_K must be an integer, got {raw!r}") from exc
    if k < 0:
        raise ValueError("SAGE_TOOL_SHORTLIST_K must be >= 0")
    return k


async def warm_tool_shortlist(full_tools: list[dict], *, embed: Embedder = embed_texts) -> None:
    """Embed the tool catalog now and wait for it. Live turns warm it in the
    background instead; batch jobs (the routing eval) call this first so
    their early cases are not scored on BM25 alone."""
    await _TOOL_EMBEDDINGS.vectors(full_tools, embed)


async def apply_tool_shortlist(
    plan: SageTurnPlan,
    last_user_text: str,
    history: list[dict],
    full_tools: list[dict],
    *,
    k: int,
    embed: Embedder | None = embed_texts,
) -> SageTurnPlan:
    """Replace the plan's tools with the ``k`` most relevant from the FULL
    catalog (the category filter can drop the right tool). Small-talk plans,
    which carry no tools, are returned unchanged."""
    if not plan.tools or k <= 0:
        return plan
    shortlist = await hybrid_shortlist(
        last_user_text, history, full_tools, k=k, embed=embed, cache=_TOOL_EMBEDDINGS,
    )
    logger.info(
        "sage_routing: tool shortlist %s (%d -> %d): %s",
        shortlist.method, len(full_tools), len(shortlist.tools),
        ",".join(t["function"]["name"] for t in shortlist.tools),
    )
    return replace(plan, tools=shortlist.tools, shortlist=shortlist.method)


# --- Abdication guard ---------------------------------------------------------
# On the first model call of a turn, a prose-only answer when tools were sent
# is often "abdication": the model describes what it would do instead of
# calling the tool. The guard retries once with a forced tool call over a
# narrowed list. It never fires on small talk, clarifying questions or
# explanation requests, where prose is the right answer.

# Per-minute provider rate limits (OpenRouter free models: 20 requests a
# minute) are worth waiting out; a daily cap is not.
RATE_LIMIT_RETRIES = 2
_RATE_LIMIT_DEFAULT_WAIT_S = 5.0
_RATE_LIMIT_MAX_WAIT_S = 15.0
# Google's free tier counts requests per model per minute (5 for Gemini 3.8 Flash, 15 for 3.5 Flash-Lite,
# AI Studio 2026-10-10) and documents no wait in its 429, only "retry with backoff": wait into the next minute.
_GOOGLE_DEFAULT_WAIT_S = 20.0
_GOOGLE_MAX_WAIT_S = 60.0
# How each provider names a daily cap in its 429 (OpenRouter "free-models-per-day", Google quota ids
# "...PerDayPerProjectPerModel-FreeTier").
_DAILY_MARKERS = ("per-day", "per_day", "perday", "daily")


def _is_google(base_url: Any) -> bool:
    return "generativelanguage.googleapis.com" in str(base_url or "")


def _is_daily_cap(error: Exception) -> bool:
    text = str(error).lower()
    return any(marker in text for marker in _DAILY_MARKERS)


def _header(headers: Any, name: str) -> str | None:
    if not headers:
        return None
    for key, value in dict(headers).items():
        if str(key).lower() == name:
            return str(value)
    return None


def rate_limit_retry_after(error: Exception, base_url: Any = None) -> float | None:
    """Seconds to wait before retrying a call that hit a per-minute rate
    limit, or None when the error is not one (other errors, daily caps).
    `base_url` is the provider's: Google's per-minute windows need longer waits."""
    if getattr(error, "status_code", None) != 429:
        return None
    if _is_daily_cap(error):
        return None
    body = getattr(error, "body", None)
    body_headers = None
    if isinstance(body, Mapping):
        meta = body.get("metadata") or (body.get("error") or {}).get("metadata") or {}
        body_headers = meta.get("headers") if isinstance(meta, Mapping) else None
    response_headers = getattr(getattr(error, "response", None), "headers", None)
    wait: float | None = None
    for headers in (response_headers, body_headers):
        retry_after = _header(headers, "retry-after")
        reset_ms = _header(headers, "x-ratelimit-reset")
        try:
            if retry_after:
                wait = float(retry_after)
            elif reset_ms:
                wait = float(reset_ms) / 1000 - time.time()
        except ValueError:
            wait = None
        if wait is not None:
            break
    google = _is_google(base_url)
    if wait is None:
        wait = _GOOGLE_DEFAULT_WAIT_S if google else _RATE_LIMIT_DEFAULT_WAIT_S
    return max(1.0, min(wait, _GOOGLE_MAX_WAIT_S if google else _RATE_LIMIT_MAX_WAIT_S))


def _daily_reset_text(base_url: Any) -> str:
    """When today's quota comes back, in Kigali time: Google resets at midnight Pacific time (its rate-limit
    docs), OpenRouter at 00:00 UTC."""
    if not _is_google(base_url):
        return "02:00 Kigali time (00:00 UTC)"
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    pacific = datetime.now(ZoneInfo("America/Los_Angeles"))
    midnight = (pacific + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return f"{midnight.astimezone(ZoneInfo('Africa/Kigali')):%H:%M} Kigali time (midnight Pacific time)"


def rate_limit_user_message(error: Exception, base_url: Any = None) -> str | None:
    """What to tell the user when a rate limit ends the turn, or None.

    A daily cap does not clear by retrying or by starting a new chat, so
    the generic connection-error advice would mislead."""
    if getattr(error, "status_code", None) != 429:
        return None
    if _is_daily_cap(error):
        return (
            f"Sage has used today's AI quota. It resets at {_daily_reset_text(base_url)}; "
            "please try again after that."
        )
    return "Sage is receiving too many requests right now. Please try again in a minute."


GUARD_TOOL_COUNT = 5
# The forced retry may also choose this: no tool can do what was asked (thanks, "what can you do",
# a request Ingabe has no tool for), so the prose answer stands. Without it the retry forced a tool
# onto 34 of 278 eval cases whose right answer was prose (GPT-6 Luna, 2026-10-07).
KEEP_ANSWER_TOOL = "keep_answer_in_words"
_KEEP_ANSWER = {
    "type": "function",
    "function": {
        "name": KEEP_ANSWER_TOOL,
        "description": (
            "Call this only when none of the other tools can do what the user asked: they thanked you or "
            "chatted, asked what you can do, or asked for something these tools cannot do. Your written "
            "answer is then kept. If any other tool can answer the request, call that tool instead."
        ),
        "parameters": {
            "type": "object",
            "properties": {"reason": {"type": "string", "description": "Why no tool fits, in a few words."}},
            "required": ["reason"],
            "additionalProperties": False,
        },
        "strict": True,
    },
}
_ACKNOWLEDGEMENT_RE = re.compile(
    r"(?i)^\s*(?:thanks?|thank\s+you|ok(?:ay)?|great|cool|nice|perfect|good|got\s+it|merci|murakoze)\b[\s!.,]*\w{0,12}[\s!.]*$"
)
# A clarifying question asks the user for missing input; keep it.
_CLARIFY_MAX_CHARS = 400
_EXPLAIN_REQUEST_RE = re.compile(
    r"(?i)^\s*(?:what\s+(?:is|are|does|do)\b|what'?s\s+(?:a|an|the)\b|explain\b|define\b|why\b|"
    r"how\s+does\b|meaning\s+of\b|difference\s+between\b|tell\s+me\s+about\s+(?:your|you)\b)"
)


def abdication_guard_enabled() -> bool:
    """SAGE_ABDICATION_GUARD: 1/true/yes turns the guard on (default off)."""
    return os.environ.get("SAGE_ABDICATION_GUARD", "0").strip().lower() in {"1", "true", "yes"}


def _no_tool_here_answers(routing: RoutingDecision, last_user_text: str) -> bool:
    """Whether the project has no tool for what the question asks, so prose that says plainly what Ingabe cannot do
    yet is the right answer, not abdication (audit R1-20). Two cases:
    - no category the question names has a tool here that answers it: masts, antennas and dishes, whose category
      (towers) has tools only for Telecom projects with the TOWERS switch on, and only for a count, the equipment or
      photos to check (categories_answering); there those questions are guarded, while damage on a mast is not;
    - outside agriculture, a farm question (crops, farms, soil, vegetation, drought, crop insurance), whose tools are
      agriculture-only. Not when it also asks about weather or floods, or to log, remember or search notes: those tools
      serve every industry. Words every industry says ("field team", "yield", "trigger") do not make a farm question.
    """
    project_industry = get_request_industry() or DEFAULT_INDUSTRY
    named = routing.named_categories
    if named and not categories_answering(last_user_text, named) & categories_with_tools(project_industry):
        return True
    return (project_industry != "agriculture" and asks_about_farming(last_user_text)
            and not asks_about_weather_or_hazards(last_user_text) and BRAIN not in named)


def is_abdication(plan: SageTurnPlan, last_user_text: str, content: str | None, has_tool_calls: bool) -> bool:
    """True when a first-step answer is prose although the turn needs a tool."""
    if has_tool_calls or not plan.tools or plan.routing.is_small_talk:
        return False
    if _no_tool_here_answers(plan.routing, last_user_text):
        return False
    if _EXPLAIN_REQUEST_RE.search(last_user_text or "") or _ACKNOWLEDGEMENT_RE.search(last_user_text or ""):
        return False
    text = (content or "").strip()
    if text.endswith("?") and len(text) <= _CLARIFY_MAX_CHARS:
        return False
    return True


async def guard_tools(
    last_user_text: str,
    history: list[dict],
    full_tools: list[dict],
    *,
    k: int = GUARD_TOOL_COUNT,
    embed: Embedder | None = embed_texts,
) -> list[dict]:
    """The ``k`` best-ranked tools from the full catalog for the forced retry."""
    shortlist = await hybrid_shortlist(
        last_user_text, history, full_tools, k=k, embed=embed, cache=_TOOL_EMBEDDINGS,
    )
    return shortlist.tools + [_KEEP_ANSWER]


_ASK_FOR_A_CALL = {"role": "user", "content": (
    "Answer my last message by calling exactly one of your tools now, and write nothing before the call. "
    f"If none of them can do what I asked, call {KEEP_ANSWER_TOOL}.")}


def guard_request(turn: Mapping[str, Any], tools: list[dict]) -> dict[str, Any]:
    """The guard's one retry, not streamed: the turn's own request (``turn``) over ``tools`` (guard_tools), with a call
    forced, or asked for in words where the model refuses a forced one."""
    model = str(turn.get("model") or "")
    tools = copy.deepcopy(tools)
    if not supports_strict_tool_schema(model):
        for tool in tools:
            tool.get("function", {}).pop("strict", None)
    # A request that is not streamed may not carry stream options: Anthropic refuses it (HTTP 400).
    request = {**{k: v for k, v in turn.items() if k != "stream_options"}, "tools": tools, "stream": False}
    if accepts_forced_tool_call(model):
        return {**request, "tool_choice": "required"}
    return {**request, "tool_choice": "auto", "messages": [*turn["messages"], _ASK_FOR_A_CALL]}


def add_tool_call_delta(acc: dict[int, dict], delta: Any) -> None:
    """Merge one streamed tool-call delta into the turn's accumulator ({position: call}).

    OpenAI-style providers stream a call in pieces under one `index`. Gemini sends every call whole with
    `index` None and its own id, so each new id is a new call; it also attaches `extra_content` (the Gemini 3
    thought signature), which must go back with the call or the next request is refused (400 'Function call
    is missing a thought_signature', recorded 2026-10-10)."""
    position = delta.index
    if position is None:
        position = next((k for k, call in acc.items() if delta.id and call["id"] == delta.id), len(acc))
    call = acc.setdefault(position, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
    if delta.id:
        call["id"] = delta.id
    if delta.function:
        if delta.function.name:
            call["function"]["name"] += delta.function.name
        if delta.function.arguments:
            call["function"]["arguments"] += delta.function.arguments
    extra = (getattr(delta, "model_extra", None) or {}).get("extra_content")
    if extra:
        call["extra_content"] = extra


def tool_call_for_provider(call: dict, base_url: Any) -> dict:
    """A stored tool call as it is sent back: Gemini's signature (`extra_content`) only to Google, whose
    endpoint needs it; other providers never asked for it."""
    if "extra_content" in call and "generativelanguage.googleapis.com" not in str(base_url or ""):
        return {k: v for k, v in call.items() if k != "extra_content"}
    return call


def guard_tool_calls(calls: list[Any]) -> list[Any]:
    """The retry's tool calls, or none when it chose to keep the written answer."""
    if any(getattr(getattr(call, "function", None), "name", None) == KEEP_ANSWER_TOOL for call in calls):
        return []
    return calls

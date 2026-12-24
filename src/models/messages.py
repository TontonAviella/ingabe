"""Pydantic models and conversion helpers for chat messages and tool calls.

These models are used to transform internal database records into
API-safe response objects displayed in the chat UI.
"""

from __future__ import annotations

import datetime
import json
import logging
from typing import Literal, Optional

from pydantic import BaseModel

from src.database.models import MundiChatCompletionMessage

logger = logging.getLogger(__name__)


def read_tool_args(raw: str) -> Optional[dict]:
    """The arguments of a tool call; None when they cannot be read as a JSON object (a call cut off half-written)."""
    # gemma4:31b occasionally emits arguments with trailing tokens or two
    # concatenated JSON objects. Strict json.loads crashes the WS handler
    # ("Error connecting to LLM"). Fall back to raw_decode to extract the
    # first valid object.
    # Also enforce dict output: downstream args.get(...) breaks on lists/scalars.
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
        if parsed is None:
            return {}  # "null" is how some models write "no arguments": nothing is missing
    except json.JSONDecodeError:
        pass
    try:
        obj, end = json.JSONDecoder().raw_decode(raw.lstrip())
        if isinstance(obj, dict):
            if end < len(raw.lstrip()):
                logger.warning(
                    "tool_call arguments had trailing data after %d chars; discarded: %r",
                    end,
                    raw[end : end + 64],
                )
            return obj
    except json.JSONDecodeError:
        pass
    logger.error("tool_call arguments unparseable: %r", raw[:200])
    return None


def _parse_tool_args(raw: str) -> dict:
    """`read_tool_args`, with {} for arguments that cannot be read: for showing or replaying a past call. A call about
    to run asks `read_tool_args`, so that a broken one is sent back and not run on nothing."""
    return read_tool_args(raw) or {}


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class SanitizedToolResponse(BaseModel):
    id: str
    status: Literal["success", "error"]


class AnswerCard(BaseModel):
    """The question card a reply was read from: the page brings it up, with its plots on the photo."""

    layer_id: str
    card_id: str
    plot: Optional[int] = None  # the number of the plot it was asked of, as it stands on the photo


class SanitizedMessage(BaseModel):
    """A message as the browser gets it. That Sage took steps on the way is said (`has_tool_calls`); which tools, with what
    inputs, stays on the server: people are not shown them (Roger, 2026-12-24)."""

    id: Optional[int] = None  # chat_completion_messages.id: what a 👍/👎 on an answer points at
    role: str
    content: Optional[str] = None
    has_tool_calls: bool
    map_id: str
    created_at: datetime.datetime
    conversation_id: int
    tool_response: Optional[SanitizedToolResponse] = None
    card: Optional[AnswerCard] = None


# ---------------------------------------------------------------------------
# Conversion helpers
# ---------------------------------------------------------------------------

ANSWER_CARD = "card"  # the key of a stored reply that holds its AnswerCard; for the page only, no model is sent it


def convert_mundi_message_to_sanitized(
    cc_message: MundiChatCompletionMessage,
) -> SanitizedMessage:
    role = cc_message.message_json["role"]
    assert role in ["user", "assistant", "tool"]

    tool_response = None
    if role == "tool":
        try:
            content = json.loads(cc_message.message_json.get("content"))
            tool_response = SanitizedToolResponse(
                id=cc_message.message_json["tool_call_id"],
                status="error" if content["status"] == "error" else "success",
            )
        except (json.JSONDecodeError, KeyError):
            pass

    return SanitizedMessage(
        id=getattr(cc_message, "id", None),
        role=role,
        content=cc_message.message_json["content"] if role != "tool" else None,
        has_tool_calls=bool(cc_message.message_json.get("tool_calls")),
        map_id=cc_message.map_id,
        created_at=cc_message.created_at,
        conversation_id=cc_message.conversation_id,
        tool_response=tool_response,
        card=cc_message.message_json.get(ANSWER_CARD),
    )

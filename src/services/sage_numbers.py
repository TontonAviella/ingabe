"""Whether the numbers in Sage's answer stand in what she was given: her tools' results, the map's facts, the chat.

Counted after each answer, for the alarm SageNumbersWithoutSource; nothing here changes an answer or is shown to anybody. In sixty days of real
chats 445 of 462 numbers were found in a source (2027-01-01); most of the others she had worked out from two that were.
"""

from __future__ import annotations

import bisect
import re
from typing import Any, Iterable, Mapping, Sequence

_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
# Not figures: links, dates, times, parcel numbers, codes with letters in them, and the numbers of a list.
_NOT_FIGURES = re.compile(
    rf"https?://\S+|\b\d{{4}}-\d{{2}}(?:-\d{{2}})?\b|\b\d{{1,2}}(?:\s*(?:-|–|to|and)\s*\d{{1,2}})?\s+{_MONTH}\b(?:\s+\d{{4}})?|\b{_MONTH}\s+\d{{1,2}}(?:,?\s+\d{{4}})?\b"
    r"|\b\d{1,2}:\d{2}\b|\b\d+(?:/\d+){2,}\b|\b(?=\w*[A-Za-z_])(?=\w*\d)\w+\b|^\s*(?:#+\s*)?\d+[.)]\s|\b(?:19|20)\d{2}\b",
    re.IGNORECASE | re.MULTILINE)
_FIGURE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
_ABOUT = re.compile(r"(?:about|around|roughly|nearly|almost|over|under|more than|less than|some|~|≈)\s*$", re.IGNORECASE)
_UNITS = (1, 100, 0.01, 1000, 0.001, 10_000, 0.0001)  # a share told in per cent, metres in kilometres, square metres in hectares
_SMALL = 12  # a whole number up to this may be her own count of what she lists


def _figures(text: str) -> list[tuple[float, float]]:
    """(value, how far off a source may lie): half of the last place told, or of the last place that is no zero after "about"."""
    text = _NOT_FIGURES.sub(" ; ", text)
    found = []
    for match in _FIGURE.finditer(text):
        said = match.group().replace(",", "")
        _, _, decimals = said.partition(".")
        place = 10.0 ** -len(decimals)
        if not decimals and _ABOUT.search(text[max(0, match.start() - 12):match.start()]):
            place = 10.0 ** (len(said) - len(said.rstrip("0")) if said.strip("0") else 0)
        found.append((float(said), place / 2))
    return found


def without_source(answer: str, sources: Iterable[str]) -> tuple[int, int]:
    """(how many figures the answer tells, how many of them stand in no source, whichever unit it is told in)."""
    told = [(value, near) for value, near in _figures(answer) if value != int(value) or value > _SMALL]
    if not told:
        return 0, 0
    given = sorted({float(said.replace(",", "")) for text in sources for said in _FIGURE.findall(text)})
    return len(told), sum(1 for value, near in told if not _stands_in(given, value, near))


def given_to_her(messages: Iterable[Mapping[str, Any]], *more: str) -> list[str]:
    """The texts of a request: what people asked, what the tools answered, the map's facts. Her own earlier answers are no source."""
    texts = [text for text in more if text]
    for message in messages:
        if message.get("role") == "assistant":
            continue
        content = message.get("content")
        parts = content if isinstance(content, list) else [{"text": content}]
        for part in parts:
            text = part.get("text") if isinstance(part, Mapping) else None
            if isinstance(text, str):
                texts.append(text)
    return texts


def _stands_in(given: Sequence[float], value: float, near: float) -> bool:
    for unit in _UNITS:
        low, high = (value - near) / unit, (value + near) / unit
        at = bisect.bisect_left(given, low - 1e-9 * max(1.0, abs(low)))
        if at < len(given) and given[at] <= high + 1e-9 * max(1.0, abs(high)):
            return True
    return False

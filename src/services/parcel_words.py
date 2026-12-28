"""An answer said of registered parcels where it was written of plots.

The cards (drone_cards) say "plot" for the land they go by. On a photo whose land is its registered parcels (photo_parcels) that land is a
parcel, and one answer must never call the same land by two words. So the word is put right in one place, as the answer leaves the
cards; what is true only of parcels is written where the answer is made.
"""

from __future__ import annotations

import re
from typing import Any

_SAID = re.compile(r'"[^"]*"|\b(?P<first>[Pp])lot(?P<more>s?)\b')  # in quotes: a document's own "Plot 3", or a photo's name
# Not words for a reader (kinds, links, numbers), or names people gave (a photo, a piece of land).
_NOT_OURS = frozenset({"id", "kind", "href", "picture", "layer_id", "geometry", "photo", "name", "own_name", "title", "field_name", "tag", "group"})


def _word(found: re.Match[str]) -> str:
    return found[0] if found["first"] is None else f"{'P' if found['first'] == 'P' else 'p'}arcel{found['more']}"


def of_parcels(said: Any) -> Any:
    """The same answer with "parcel" for "plot" in every sentence of it."""
    if isinstance(said, str):
        return _SAID.sub(_word, said)
    if isinstance(said, dict):
        return {key: value if key in _NOT_OURS else of_parcels(value) for key, value in said.items()}
    return [of_parcels(one) for one in said] if isinstance(said, (list, tuple)) else said

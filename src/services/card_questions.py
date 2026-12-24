"""The question cards, asked in the chat: which card a typed question asks for, and that card's answer as Sage says it.

Roger, 2026-12-24: "Sage Chat has to be connected to the Card as well so that it will bring it up quickly when asked in Chat
instead of burning tokens looking for the same things". Until then every wording of the cards' own questions, typed in the
chat, went to the model, which read the same cards and was paid to say them again.

`asked` reads the words alone and takes only a question that one card answers whole: its subject, and beside it nothing but
plain words. One word more can change what is asked ("which plot has the most plants", "how many plants last month"), and
then the model reads it. `told` and `told_of_land` say what the card and the field's own card say (drone_cards,
field_facts), shorter; a card that has no answer on this photo is left to the model, which can look elsewhere.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional, Sequence

from src.services import drone_cards
from src.services.card_status import LEARN, PARTLY, READY, WORKING
from src.services.field_facts import FieldFacts

SATELLITE = "satellite"  # the card whose answer is a map of its own (satellite_view): sage_routing shows that instead
LAND = "field_outlines"  # the card where every plot stands with its size


@dataclass(frozen=True)
class CardAsked:
    card_id: str
    land: Optional[str] = None  # "Plot 5" or "Field 1", when it is asked of one of them only


_LONGEST = 200  # letters: a longer question asks more than one thing
_POLITE = re.compile(
    r"^\W*(?:(?:hi|hello|hey|please|sage|ingabe|ok|okay)\b\W*)*(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?)?"
    r"(?:(?:i|we)\s+(?:want|need|would\s+like|'?d\s+like)\s+to\s+(?:know|see)\s+)?", re.IGNORECASE)
# What the page writes before a question about the photo, or about the piece of land whose card is open (DroneCards, FieldTaps).
_ABOUT = re.compile(r'^About (?:the drone photo "[^"]*"|(?P<land>(?:Plot|Field) \d+), a (?:plot|field) [^"]*"[^"]*" \([^()]*\)):\s*')
_LAND = re.compile(r"\b(?P<kind>plot|field)\s*(?:no\.?|nr\.?|number|#)?\s*(?P<number>\d{1,5})\b", re.IGNORECASE)
_THIS_LAND = re.compile(r"\b(?:this|that|the\s+same)\s+(?:plot|field)\b", re.IGNORECASE)
_WORD = re.compile(r"[^\W_]+(?:'[a-z]+)?|\S")

# All a question may hold beside its card's subject. None of them says of what time, which part or how much more is asked.
_PLAIN = frozenset("""show me us give tell see find get i we do does did have has had there here it its it's my our this these those all every each
    whole entire total a an the of in on at for from about what whats what's which where is are was were photo photos picture image drone map
    farm farmland land field fields plot plots crop crops plant plants now right currently current today
    . , ? ! :""".split())
_WHOSE = r"(?:(?:the|all|my|our|each|every|these|those|of|crop)\s+)*"
_PIECES = r"(?:plots|fields)"  # no parcels: those are the land register's
_PER = r"\s+(?:per|in\s+each|a|on\s+each)\s+(?:square\s+met(?:er|re)|plot|field)"
# card id -> (its subject, the words that may stand beside that subject only)
_SUBJECTS: dict[str, tuple[re.Pattern[str], frozenset[str]]] = {
    card_id: (re.compile(rf"\b(?:{subject})\b", re.IGNORECASE), frozenset(beside.split())) for card_id, subject, beside in (
        ("plant_count", rf"(?:how\s+many|number\s+of|count(?:\s+of)?)\s+{_WHOSE}plants(?:{_PER})?|(?:plants?|stand)\s+(?:counts?|numbers?|density)|plants{_PER}",
         "came come up emerged hold holds contain contains growing standing counted"),
        (LAND, rf"how\s+many\s+(?:{_WHOSE}|separate\s+|different\s+){_PIECES}(?:\s+are\s+there)?(?:\W+and\s+how\s+big(?:\s+are\s+they|\s+is\s+each)?)?|"
               rf"how\s+(?:big|large)\s+(?:are|is)\s+(?:{_WHOSE}{_PIECES}|(?:each|every)\s+(?:plot|field))|"
               rf"(?:plot|field)\s+sizes|sizes?\s+of\s+{_WHOSE}{_PIECES}|(?:show|list)\s+(?:me\s+)?{_WHOSE}{_PIECES}|where\s+are\s+{_WHOSE}{_PIECES}", ""),
        ("crop_types", r"what(?:'s|\s+is|\s+are)?\s+(?:growing|grown|planted)|(?:what|which)\s+(?:(?:kinds?|types?)\s+of\s+)?crops?|crop\s+types?",
         "growing grown planted"),
        ("plots_green", r"(?:least|less)\s+green|pale(?:r|st)?|thinnest", "look looks looking"),
        ("weak_spots", r"weak(?:est)?(?:\s+(?:spots?|parts?|areas?|places?))?", "look looks looking part parts any"),
        ("bare_ground", r"(?:bare|empty|not\s+planted(?:\s+yet)?|not\s+yet\s+planted)(?:\s+(?:soil|ground|land|spots?|areas?))?", "how much many"),
        ("close_look", r"(?:should|to)\s+(?:(?:someone|somebody|i|we)\s+)?check(?:\s+on\s+the\s+ground)?|stands\s+out", "up close"),
        ("water", r"how\s+much\s+water\s+(?:is|are|does|do|did)\s+(?:this|the|my|our)\s+(?:land|farm|fields?|crops?|plants)\s+(?:using|use)|"
                  r"water\s+(?:use|used|usage|consumption)", "how much"),
        ("soil", r"(?:soil\s+)?(?:acid(?:ic|ity)?|ph)(?:\s+(?:level\s+)?of\s+(?:the\s+)?soil)?|soil\s+like|(?:soil|lab)\s+(?:test|report)",
         "soil how like say says level"),
    )}
# The same of one plot or field, once its name is taken out: "how big is", "what is growing in".
_OF_LAND: dict[str, re.Pattern[str]] = {
    "plant_count": _SUBJECTS["plant_count"][0],
    "crop_types": _SUBJECTS["crop_types"][0],
    LAND: re.compile(r"\b(?:how\s+(?:big|large)|size|area)\b|^(?:\s|\W|tell|show|me|about)*$", re.IGNORECASE),
}


def _words(text: str) -> list[str]:
    return [word.lower() for word in _WORD.findall(text)]


def _spoken(text: str) -> tuple[str, ...]:
    """The words alone: people leave the question mark out."""
    return tuple(word for word in _words(text) if word[0].isalnum())


_OWN_WORDING = {_spoken(question): card_id for card_id, questions in drone_cards.wordings().items() for question in questions}


def _only(text: str, subject: re.Pattern[str], beside: frozenset[str] = frozenset()) -> bool:
    """Whether a question holds this subject, and nothing else that says what it asks."""
    return bool(subject.search(text)) and all(word in _PLAIN or word in beside for word in _words(subject.sub(" ", text)))


def asked(text: str) -> Optional[CardAsked]:
    """The card that answers this question whole; None when none does, or more than one could."""
    text = text.replace("’", "'")  # a phone's own apostrophe
    about = _ABOUT.match(text)
    question = _POLITE.sub("", text[about.end():] if about else text, count=1).strip()
    if not question or len(question) > _LONGEST:
        return None
    of_one = about is not None and about["land"] is not None
    if not of_one and (own := _OWN_WORDING.get(_spoken(question))) is not None:
        return CardAsked(own)
    named = {f"{'Field' if found['kind'].lower() == 'field' else 'Plot'} {int(found['number'])}" for found in _LAND.finditer(question)}
    if about is not None and of_one:
        named.add(about["land"])
        question = _THIS_LAND.sub(" ", question)
    if len(named) > 1 or _THIS_LAND.search(question):
        return None  # two pieces of land, or one that nobody named
    if named:
        question = _LAND.sub(" ", question)
        cards = [card_id for card_id, subject in _OF_LAND.items() if _only(question, subject, _SUBJECTS[card_id][1])]
        return CardAsked(cards[0], named.pop()) if len(cards) == 1 else None
    cards = [card_id for card_id, (subject, beside) in _SUBJECTS.items() if _only(question, subject, beside)]
    return CardAsked(cards[0]) if len(cards) == 1 else None


def may_mean_the_land_before(text: str, before: str) -> bool:
    """"How many plants are there?", asked right after a question about Plot 5 (`before`), may be about Plot 5: the model has read
    the conversation, these words alone have not."""
    card = asked(text)
    return card is not None and card.land is None and card.card_id in _OF_LAND and card.card_id != LAND and not _ABOUT.match(text) \
        and bool(_LAND.search(before))


# --- The answer, said in the chat ----------------------------------------------------------------------------------------

_TOLD = (READY, PARTLY, WORKING, LEARN)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[^\W\d_a-z]|\d)")
# How many sentences of a card's next step are said in the chat. The rest, and all of the crops' step, says what to do on the card.
_STEP = {"crop_types": 0}
_REASON_LETTERS = 130  # why it is that sure, in a line: the card has the others
_SOURCE = {"water": "WaPOR (FAO)", "soil": "iSDAsoil"}


def told(answer: dict[str, Any], from_the_lab: bool = False) -> Optional[str]:
    """A card's answer (drone_cards.answer_card) in the shape of Sage's other answers (AnswerStyle in system_prompt.py), every figure and
    word the card's own. None where the card has none for this photo, or waits for a person to ask for a close look."""
    if answer["status"] not in _TOLD or answer["must_ask"]:
        return None
    head, *rest = _SENTENCE.split(answer["what"].strip())
    points = [f"- {check}" for check in (answer["look"] or {}).get("checks", [])] or [
        f"- **{item['title']}:** {item['detail']}" for item in answer["items"][:3]]
    step = " ".join(_SENTENCE.split(answer["todo"].strip())[:_STEP.get(answer["id"], 1)])
    sure = answer["how_sure"]
    because = next((why.rstrip(".") + "." for why in sure["because"] if len(why) <= _REASON_LETTERS), "")
    parts = [f"**{head}**", " ".join(rest), "\n".join(points), f"**Next:** {step}" if step else "",
             f"**How sure:** {sure['label'].lower()}. {because}".rstrip(),
             f"Sources: {'your lab report' if from_the_lab else _SOURCE.get(answer['id'], 'drone photo')}"]
    return "\n\n".join(part for part in parts if part)


def land_of(fields: Sequence[FieldFacts], name: str) -> Optional[FieldFacts]:
    """The plot or field a person means by "Plot 5" or "Field 1", also when it has a name of its own beside its number."""
    return next((facts for facts in fields if facts.name.split(" · ")[-1].lower() == name.lower()), None)


def told_of_land(facts: FieldFacts, card_id: str) -> Optional[str]:
    """What is known of one plot or field, what was asked first. None while that is not known: a count can still be made."""
    known = {"plant_count": ("Plants", facts.plants_said), "crop_types": ("Crop", facts.crops_said), LAND: ("Size", facts.area_said),
             "satellite": ("From the satellite", facts.satellite_said), "checked": ("Counted by a person", facts.checked_said)}
    first = known.pop(card_id)[1]
    if not first:
        return None
    if card_id == "plant_count" and not facts.no_number:
        first += ", counted from the photo"
    points = [f"- **{label}:** {said}" for label, said in known.values() if said]
    sources = "Sources: drone photo" + (" · Sentinel-2" if facts.satellite_said else "")
    return "\n\n".join(part for part in (f"**{facts.name}: {first}.**", "\n".join(points), sources) if part)

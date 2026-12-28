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

from src.services import drone_cards, parcel_words
from src.services.field_facts import FieldFacts

SATELLITE = "satellite"  # the card whose answer is a map of its own (satellite_view): sage_routing shows that instead
LAND = "field_outlines"  # the card where every plot stands with its size


@dataclass(frozen=True)
class CardAsked:
    card_id: str
    # "Plot 5", "Field 1", "Parcel 1554" or, as it was asked, "Parcel 3/01/11/04/1554", when it is asked of one of them only
    land: Optional[str] = None


_LONGEST = 200  # letters: a longer question asks more than one thing
_LONGEST_ABOUT = 1000  # with what the page writes before it
_POLITE = re.compile(
    r"^\W*(?:(?:hi|hello|hey|please|sage|ingabe|ok|okay)\b\W*)*(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?)?"
    r"(?:(?:i|we)\s+(?:want|need|would\s+like|'?d\s+like)\s+to\s+(?:know|see)\s+)?", re.IGNORECASE)
# What the page writes before a question about the photo, or about the piece of land whose card is open (DroneCards, FieldTaps).
_ABOUT = re.compile(r'^About (?:the drone photo "(?P<photo>[^"]*)"|(?P<land>(?:Plot|Field|Parcel) \d+), a (?:plot|field|registered parcel) [^"]*"(?P<on>[^"]*)" \([^()]*\)):\s*')
_LAND = re.compile(r"\b(?P<kind>plot|field|parcel)\s{0,3}(?:no\.?|nr\.?|number|#)?\s{0,3}(?P<number>\d{1,6})\b(?!/)", re.IGNORECASE)
# A parcel by its whole number: on a photo it goes by the last part of it.
_WHOLE_NUMBER = re.compile(r"(?:\bparcel\s{0,3})?\b(?P<upi>[1-5](?:/\d{1,2}){3}/(?P<own>\d{1,6}))\b", re.IGNORECASE)
_OPEN_PARCEL = re.compile(r"^Parcel (?P<number>\d{1,6}):\s*(?=\S)")  # as the page writes it, once _WHOLE_NUMBER is read
_AT_LAND = re.compile(rf"(?:\b(?:in|on|for|of)\s+)?(?:\b(?:the|my)\s+)?{_LAND.pattern}(?:\s{{0,3}},)?", re.IGNORECASE)
_OF_ALL = re.compile(r"\b(?:farm|photo|picture|image)\b", re.IGNORECASE)  # says itself that it is of the whole
_NAMES_PLOTS = ("plots_green", "weak_spots", "bare_ground", "close_look", "plot_problems", "plot_stage", "weeds", "history")
_POINTS_BACK = re.compile(r"\b(?:there|it|its|it's|that|those|these|them|they)\b", re.IGNORECASE)
_THANKS = re.compile(r"[\s,.!?]*(?:\b(?:please|thanks|thank\s+you|sage)\b[\s,.!?]*)*$", re.IGNORECASE)
_RIGHT_NOW = re.compile(r"\bright\s+now\b", re.IGNORECASE)
# A remedy, what to plant ("which crop for my field"), or what a word means ("what is pH"): no card says that.
_NOT_OF_THIS_LAND = re.compile(
    r"\bwhat\s+(?:do|should|can)\s+(?:i|we)\s+do\b|\b(?:what|which)\s+(?:(?:kinds?|types?)\s+of\s+)?crops?\s+for\b|"
    r"^what(?:'?s|\s+is|\s+are)\s+(?!(?:the|my|our|this|these|growing|grown|planted|here)\b)", re.IGNORECASE)
_WHICH_CROP = re.compile(r"\b(?:what|which)\s+(?:crops?|plants?)\b", re.IGNORECASE)
_WHICH_PLOT = re.compile(r"\b(?:what|which|weakest)\s+(?:plots?|fields?|parcels?)\b", re.IGNORECASE)
_BY_CROP = re.compile(r"\b(?:each|every|per|by)\s+crops?\b", re.IGNORECASE)
# What each card names. "Which crop is weak?" wants a crop and "which plot is bare?" a plot, and the cards of the weak and the
# bare places name neither.
_NAMES = {"crop_types": (_WHICH_PLOT,), "plots_green": (_WHICH_CROP,), LAND: (_WHICH_CROP,), "plant_count": (_WHICH_CROP, _WHICH_PLOT, _BY_CROP)}
_NAMES_NEITHER = (_WHICH_CROP, _WHICH_PLOT)
_THIS_LAND = re.compile(r"\b(?:this|that|the\s+same)\s+(?:plot|field|parcel)\b", re.IGNORECASE)
_WORD = re.compile(r"[^\W_]+(?:'[a-z]+)?|\S")

# All a question may hold beside its card's subject. None of them says of what time, which part, which crop or how much more is
# asked, and none begins a second question: a comma inside it is one sign of that, so no punctuation is here.
_PLAIN = frozenset("""show me us give tell see find get i we do does have has there here my our this these those all every each whole entire total
    a an the of in on at from what whats what's which where is are photo photos picture image drone map
    farm farmland land field fields plot plots parcel parcels now currently current today""".split())
_OF_IT = frozenset("it it's its".split())  # plain too once the question names its plot
_WHOSE = r"(?:(?:the|all|my|our|each|every|these|those|of|crop)\s+)*"
_PIECES = r"(?:plots|fields|parcels)"
_PER = r"\s+(?:per|in\s+each|a|on\s+each)\s+(?:square\s+met(?:er|re)|plot|field|parcel)"
# card id -> (its subject, the words that may stand beside that subject only)
_SUBJECTS: dict[str, tuple[re.Pattern[str], frozenset[str]]] = {
    card_id: (re.compile(rf"\b(?:{subject})\b", re.IGNORECASE), frozenset(beside.split())) for card_id, subject, beside in (
        ("plant_count", rf"(?:how\s+many|number\s+of|count(?:\s+of)?)\s+{_WHOSE}plants?(?:{_PER})?|(?:plants?|stand)\s+(?:counts?|numbers?|density)|plants{_PER}",
         "crop crops came come up emerged hold holds contain contains growing standing counted"),
        (LAND, rf"how\s+many\s+(?:{_WHOSE}|separate\s+|different\s+){_PIECES}(?:\s+are\s+there)?(?:\W+and\s+how\s+big(?:\s+are\s+they|\s+is\s+each)?)?|"
               rf"how\s+(?:big|large)\s+(?:are|is)\s+(?:{_WHOSE}{_PIECES}|(?:each|every)\s+(?:plot|field|parcel))|"
               rf"(?:plot|field|parcel)\s+sizes|sizes?\s+of\s+{_WHOSE}{_PIECES}|(?:show|list)\s+(?:me\s+)?{_WHOSE}{_PIECES}|where\s+are\s+{_WHOSE}{_PIECES}", ""),
        ("crop_types", r"what(?:'s|\s+is|\s+are)?\s+(?:growing|grown|planted)|(?:what|which)\s+(?:(?:kinds?|types?)\s+of\s+)?crops?|crop\s+types?|"
                       r"(?:show|list)\s+(?:me\s+)?(?:(?:the|all|my|our)\s+)*crops",
         "growing grown planted"),
        ("plots_green", r"(?:least|less)\s+green|pale(?:r|st)?|thinnest|(?:what|which)\s+(?:plots?|fields?|parcels?)\s+(?:is|are|looks?)\s+(?:the\s+)?weak(?:er|est)?|weakest\s+(?:plots?|fields?|parcels?)", "look looks looking crop crops plants"),
        ("weak_spots", r"weak(?:est)?(?:\s+(?:spots?|parts?|areas?|places?))?", "look looks looking part parts any crop crops plants"),
        ("bare_ground", r"(?:bare|empty|not\s+planted(?:\s+yet)?|not\s+yet\s+planted)(?:\s+(?:soil|ground|land|spots?|areas?))?", "how much"),
        ("close_look", r"(?:should|to)\s+(?:(?:someone|somebody|i|we)\s+)?check(?:\s+on\s+the\s+ground)?|stands\s+out", "up close"),
        ("water", r"how\s+much\s+water\s+(?:is|are|does|do)\s+(?:this|the|my|our)\s+(?:land|farm|fields?|crops?|plants)\s+(?:using|use)|"
                  r"water\s+(?:use|used|usage|consumption)", "how much crop crops"),
        ("soil", r"(?:soil\s+)?(?:acid(?:ic|ity)?|ph)(?:\s+(?:level\s+)?of\s+(?:the\s+)?soil)?|soil\s+like",
         "soil how like level"),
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


_OWN_WORDING = {_spoken(_RIGHT_NOW.sub("now", said)): card_id for card_id, questions in drone_cards.wordings().items() for question in questions
                for said in (question, parcel_words.of_parcels(question))}


def _only(text: str, subject: re.Pattern[str], beside: frozenset[str] = frozenset()) -> bool:
    """Whether a question holds this subject, and nothing else that says what it asks."""
    return bool(subject.search(text)) and all(word in _PLAIN or word in beside for word in _words(subject.sub(" ", text)))


def asked(text: str) -> Optional[CardAsked]:
    """The card that answers this question whole; None when none does, or more than one could."""
    if len(text) > _LONGEST_ABOUT:
        return None
    whole = _WHOLE_NUMBER.search(text, about.end() if (about := _ABOUT.match(text)) else 0)  # not the open land's own, which stands before it
    text = _WHOLE_NUMBER.sub(r"Parcel \g<own>", text.replace("’", "'"))  # a phone's own apostrophe
    about = _ABOUT.match(text)
    if about is None and whole and (opened := _OPEN_PARCEL.match(text)):  # the page's: the parcel whose card is open
        text = f"In parcel {opened['number']}, {text[opened.end():]}"
    question = _POLITE.sub("", text[about.end():] if about else text, count=1).strip()
    if len(question) > _LONGEST:
        return None
    question = _RIGHT_NOW.sub("now", _THANKS.sub("", question))
    of_one = about is not None and about["land"] is not None
    if not of_one and (own := _OWN_WORDING.get(_spoken(question))) is not None:
        return CardAsked(own)
    if not question or _NOT_OF_THIS_LAND.search(question):
        return None
    named = {f"{found['kind'].capitalize()} {int(found['number'])}" for found in _LAND.finditer(question)}
    if about is not None and of_one:
        named.add(about["land"])
        question = _THIS_LAND.sub(" ", question)
    if len(named) > 1 or _THIS_LAND.search(question):
        return None  # two pieces of land, or one that nobody named
    if named:
        question = _AT_LAND.sub(" ", question)
        cards = [card_id for card_id, subject in _OF_LAND.items() if _only(question, subject, _SUBJECTS[card_id][1] | _OF_IT)]
        if whole and cards == [LAND]:
            return None  # a parcel by its whole number is found and opened anywhere in the country (registered_parcel.py)
        land = f"Parcel {whole['upi']}" if whole else named.pop()  # the parcel 1554 of another cell is other land
        return CardAsked(cards[0], land) if len(cards) == 1 else None
    cards = [card_id for card_id, (subject, beside) in _SUBJECTS.items() if _only(question, subject, beside)
             and not any(other.search(question) for other in _NAMES.get(card_id, _NAMES_NEITHER))]
    return CardAsked(cards[0]) if len(cards) == 1 else None


def may_mean_what_came_before(text: str, before: Optional[dict[str, Any]]) -> bool:
    """"How many plants are there?" is of the whole photo, but after an answer about Plot 5 or Kivumu cell it may be of that: the
    model has read the conversation, these words alone have not. What Sage last answered decides, not how it was asked:
    `before` is the card of her last reply, empty when it was read from none, None when nothing was asked before."""
    card = asked(text)
    if before is None or card is None or card.land is not None or _ABOUT.match(text) or _OF_ALL.search(text):
        return False
    if not before or before.get("plot") is not None:
        return True
    return before.get("card_id") in _NAMES_PLOTS and bool(_POINTS_BACK.search(text))


def photo_named(text: str) -> Optional[str]:
    """The drone photo a question from the page names, as the page wrote it."""
    about = _ABOUT.match(text)
    return about["photo"] or about["on"] if about else None


def own_words(text: str) -> str:
    """A question as the person asked it, without what the page wrote before it: "Plot 5: how many plants are here?"."""
    about = _ABOUT.match(text)
    if about is None:
        return text
    return (f"{about['land']}: " if about["land"] else "") + text[about.end():]


# --- The answer, said in the chat ----------------------------------------------------------------------------------------

_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[^\W\d_a-z]|\d)")
# How many sentences of a card's next step are said in the chat. The rest, and all of the crops' step, says what to do on the card.
_STEP = {"crop_types": 0}
_REASON_LETTERS = 130  # why it is that sure, in a line: the card has the others
_SOURCE = {"water": "WaPOR (FAO)", "soil": "iSDAsoil", "history": "your harvest records"}


def told(answer: dict[str, Any], from_the_lab: bool = False) -> Optional[str]:
    """A card's answer (drone_cards.answer_card) in the shape of Sage's other answers (AnswerStyle in system_prompt.py), every figure and
    word the card's own. None where the card has none for this photo, or waits for a person to ask for a close look."""
    if answer["must_ask"] or not drone_cards.has_result(answer):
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


def names_land(name: str) -> bool:
    """Whether a name is only what a plot or a field is called by its number: "Field 1", "plot no 5"."""
    return _LAND.fullmatch(name.strip()) is not None


def land_of(fields: Sequence[FieldFacts], name: str) -> Optional[FieldFacts]:
    """The plot, field or parcel a person means by "Plot 5", "Field 1" or "Parcel 1554", also when it has a name of its own beside its
    number; a parcel by its whole number too ("Parcel 3/01/11/04/1554")."""
    return next((facts for facts in fields if name.lower() in (facts.called.lower(), f"parcel {facts.parcel}")), None)


def told_of_land(facts: FieldFacts, card_id: str) -> Optional[str]:
    """What is known of one plot or field, what was asked first. None while that is not known: a count can still be made."""
    known = {"plant_count": ("Plants", facts.plants_said), "crop_types": ("Crop", facts.crops_said), LAND: ("Size", facts.area_said),
             "satellite": ("From the satellite", facts.satellite_said), "checked": ("Counted by a person", facts.checked_said)}
    first = known.pop(card_id)[1]
    if not first:
        return None
    if card_id == "plant_count" and not facts.no_number:
        first += ", counted from the photo"
    if facts.part_said and known.get(LAND):
        known[LAND] = ("Size", f"{facts.area_said}, {facts.part_said}")
    if facts.part_said and card_id == LAND:
        first += f", {facts.part_said}"
    points = [f"- **{label}:** {said}" for label, said in known.values() if said]
    sources = "Sources: drone photo" + (" · Sentinel-2" if facts.satellite_said else "")
    return "\n\n".join(part for part in (f"**{facts.name}: {first}.**", "\n".join(points), sources) if part)

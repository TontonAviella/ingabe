"""Which question card a question typed in the chat asks for, and that card's answer as Sage says it (card_questions)."""

from __future__ import annotations

import time
from typing import Any

import pytest

from src.services import card_questions as cq
from src.services import drone_cards
from src.services.field_facts import FieldFacts


def test_every_wording_of_the_cards_own_questions_is_known():
    """All 50 of them went to the model until 2026-12-24."""
    for card_id, questions in drone_cards.wordings().items():
        for question in questions:
            assert cq.asked(question) == cq.CardAsked(card_id), question
            assert cq.asked(f"Hi Sage, {question.lower().rstrip('?')}") == cq.CardAsked(card_id), question


@pytest.mark.parametrize("text, card_id, land", [
    ("how many plants are there?", "plant_count", None),
    ("count the plants", "plant_count", None),
    ("how many plants per square metre", "plant_count", None),
    ("Can you tell me how many plants do we have on this farm", "plant_count", None),
    ("how many plants in plot 5", "plant_count", "Plot 5"),
    ("How many plants does Field 1 have?", "plant_count", "Field 1"),
    ("how many plots are there", "field_outlines", None),
    ("How big are my plots?", "field_outlines", None),
    ("how big is plot 12?", "field_outlines", "Plot 12"),
    ("tell me about plot 7", "field_outlines", "Plot 7"),
    # a photo's answers go by its registered parcels (photo_parcels): their numbers are the land register's
    ("how many parcels are there", "field_outlines", None),
    ("How big are my parcels?", "field_outlines", None),
    ("which parcels are the least green", "plots_green", None),
    ("How many plants does each parcel hold?", "plant_count", None),
    ("what crop is growing on parcel 1554?", "crop_types", "Parcel 1554"),
    ("how big is parcel no. 1554", "field_outlines", "Parcel 1554"),
    ("how many plants are in parcel 3/01/11/04/1554?", "plant_count", "Parcel 3/01/11/04/1554"),  # that one, and no other cell's 1554
    ("Parcel 3/01/11/04/1554: how many plants are here?", "plant_count", "Parcel 3/01/11/04/1554"),  # as the page writes the open one
    ('About Parcel 1554, a registered parcel on the drone photo "Hill" (land register number 3/01/11/04/1554; 0.27 ha, centred at '
     "latitude -2.2, longitude 29.5): how many plants are in this parcel?", "plant_count", "Parcel 1554"),
    ("what is growing here", "crop_types", None),
    ("what’s planted in field 1", "crop_types", "Field 1"),
    ("which plots are the least green", "plots_green", None),
    ("where is the crop weak", "weak_spots", None),
    ("where is the land bare", "bare_ground", None),
    ("which plot is the weakest", "plots_green", None),
    ("which is the weakest plot", "plots_green", None),
    ("where is the weakest field", "plots_green", None),
    ("which plots are weak", "plots_green", None),
    ("show me the crops", "crop_types", None),
    ("what should I check on the ground", "close_look", None),
    ("how much water is the farm using", "water", None),
    ("what is the pH of the soil", "soil", None),
    ("what crops are growing right now?", "crop_types", None),
    ("How many plants came up, please? Thanks Sage.", "plant_count", None),
    ("in plot 5, how many plants are there", "plant_count", "Plot 5"),
    ('About the drone photo "Hill (May)": How many plants came up?', "plant_count", None),
    ('About Plot 5, a plot Ingabe found on the drone photo "Hill" (not a field I outlined; 640 m², centred at latitude -1.9, longitude 29.4): '
     "how many plants are in this plot?", "plant_count", "Plot 5"),
    ('About Field 2, a field I outlined myself on the drone photo "Hill" (not a plot Ingabe found; Field 2 of my outlined fields: 0.18 ha, '
     "green cover 62%, centred at latitude -1.69, longitude 30.42): how big is it", "field_outlines", "Field 2"),
])
def test_a_plain_question_finds_its_card(text, card_id, land):
    assert cq.asked(text) == cq.CardAsked(card_id, land)


@pytest.mark.parametrize("text", [
    "how many maize plants are there",  # the card counts every crop plant
    "count the maize in my field 3",
    "which plot has the most plants",
    "how many plants last month",
    "how many plants will die",
    "how many plants and how many plots",
    "how many plants in plot 5 and plot 6",
    "how many plants are in this plot",  # nobody said which
    "what crops can I grow here",
    "which crops should I plant",
    "how much water do my crops need",
    "is the soil good for maize",
    "is the soil wet",
    "how many plots are in Kivumu cell",
    "where are the weeds in plot 5",
    "How big is parcel 3/01/11/04/1554?", "where is parcel 3/01/11/04/1554",  # any parcel of the country is found and opened by its number
    "how many plants are in parcel 1554 and parcel 1555",
    "delete plot 5",
    # what to plant, what is right, and what was: the card says what stands there on the day of the photo
    "what crop do I plant now", "which crop do I plant in plot 5", "what soil pH is right for these crops", "is the plant density right",
    "which crops were grown here", "what crops did we have here", "how many plants did we have here", "how many plants were there",
    # another count, another thing
    "how many plots have crops", "how many plots have plants", "how many plants are not planted", "how many plots are bare",
    "which crop is weak", "which crop is the least green", "do we have a lab report",
    # a cause or a remedy, or a second question
    "the plants look pale, what is it", "what do we do about weak crops", "what do I do, the crop is weak", "how many plants came up, and is that good",
    "is it weak?", "is it bare?", "how big is it?",
    # which plot, which crop for it, by crop, or what a word means
    "which plot is bare", "which plots are bare", "which plot is acid", "which plots have acid soil", "which crop for my field",
    "what crop for this land", "which crop for plot 5", "how many plants of each crop", "what is ph", "what is acid soil", "what is a weak spot",
    pytest.param("x" * 3000, id="3,000 letters"), pytest.param("plot" + " " * 900 + "5", id="a plot 900 blanks from its number"),
    "about plot 5: how many plants are in plot 6",
    'About Plot 5, a plot Ingabe found on the drone photo "Hill" (640 m²): why is it pale?',
    "how many plants came up? " + "Tell me more about them. " * 9,
    "", "   ", "hello",
])
def test_a_question_that_asks_more_or_something_else_is_left_to_the_model(text):
    assert cq.asked(text) is None


_WHOLE, _ONE = {"card_id": "water", "plot": None}, {"card_id": "plant_count", "plot": 5}
_PALE = {"card_id": "plots_green", "plot": None}


@pytest.mark.parametrize("before, text, leans", [
    (None, "how many plants are there?", False),
    (_ONE, "how many plants are there?", True),
    (_ONE, "what is growing there", True),
    (_ONE, "How many plants came up?", True),
    ({}, "what crops are growing?", True),  # her last reply was the model's: of a plot, a place, or anything
    ({}, "how many plots are there", True),
    (_WHOLE, "how many plants are there?", False),
    (_WHOLE, "what is growing here", False),
    (_PALE, "how many plants are there?", True),  # in the pale plots?
    (_PALE, "how many plants came up", False),
    ({}, "what is growing on my farm", False),  # says itself what it is of
    (_ONE, "how many plants are in the photo", False),
    (_ONE, "how many plants in plot 6?", False),
    (_ONE, 'About the drone photo "Hill": How many plants came up?', False),
])
def test_a_question_after_an_answer_about_something_else_may_be_of_that(before, text, leans):
    assert cq.asked(text) is not None and cq.may_mean_what_came_before(text, before) is leans


def test_the_page_names_the_photo():
    assert cq.photo_named('About the drone photo "Hill": How many plants came up?') == "Hill"
    assert cq.photo_named('About Plot 5, a plot Ingabe found on the drone photo "Hill" (640 m²): how big is it') == "Hill"
    assert cq.photo_named("How many plants came up on Hill?") is None


def test_no_text_makes_the_reading_slow():
    started = time.perf_counter()
    for hostile in ("plot" + " " * 200_000, "," * 200 + "x", "please " * 28 + "x", 'About the drone photo "' + "a" * 900, "hi " * 300, "\n" * 990 + "x"):
        cq.asked(hostile)
    assert time.perf_counter() - started < 0.5


def test_a_chat_is_called_by_the_persons_own_words():
    assert cq.own_words("How many plants?") == "How many plants?"
    assert cq.own_words('About the drone photo "Hill": How many plants came up?') == "How many plants came up?"
    assert cq.own_words('About Plot 5, a plot Ingabe found on the drone photo "Hill" (640 m²): how big is it') == "Plot 5: how big is it"


def _answer(**over: Any) -> dict[str, Any]:
    return {"id": "plant_count", "status": "ready", "must_ask": False, "items": [], "look": None, "facts": [],
            "what": "The 13 plots counted hold about 1,400 to 6,900 plants each: 7 to 9 a square metre in most of them. 7 other plots have no number yet.",
            "todo": "Compare this with the seeds you sowed. Plot 5 has the fewest: look there first. It can be gaps. Tap a row to go there.",
            "how_sure": {"label": "Medium", "because": ["A reason so long that it does not fit in a line of the chat, " * 4,
                                                        "Counted from the photo. Nine plots came within 25% of counting by eye"]}, **over}


def test_a_card_is_told_in_its_own_words():
    assert cq.told(_answer()) == (
        "**The 13 plots counted hold about 1,400 to 6,900 plants each: 7 to 9 a square metre in most of them.**\n\n"
        "7 other plots have no number yet.\n\n"
        "**Next:** Compare this with the seeds you sowed.\n\n"
        "**How sure:** medium. Counted from the photo. Nine plots came within 25% of counting by eye.\n\n"
        "Sources: drone photo")


def test_a_number_with_a_point_ends_no_sentence_and_the_source_is_the_cards():
    said = cq.told(_answer(id="soil", what="The soil here is probably acid: pH about 5.3. This is a first estimate.", todo="Take samples. Add the report here."))
    assert said is not None and said.startswith("**The soil here is probably acid: pH about 5.3.**\n\nThis is a first estimate.")
    assert "**Next:** Take samples.\n" in said and said.endswith("Sources: iSDAsoil")
    lab = cq.told(_answer(id="soil"), from_the_lab=True)
    assert lab is not None and lab.endswith("Sources: your lab report")


def test_what_to_check_on_the_ground_and_the_places_to_go_are_listed():
    said = cq.told(_answer(id="close_look", look={"checks": ["The track is worn.", "A roof is gone."]}))
    assert said is not None and "- The track is worn.\n- A roof is gone." in said
    places = [{"title": f"Plot {n}", "detail": "62% green"} for n in range(1, 6)]
    said = cq.told(_answer(id="plots_green", items=places))
    assert said is not None and said.count("- **Plot ") == 3


def test_the_water_and_the_soil_are_told_when_they_were_read():
    water = _answer(id="water", status="partly", facts=[{"label": "Water used", "value": "1.2 mm a day"}])
    soil = _answer(id="soil", status="working", how_sure={"label": "Low", "because": ["A computer model", "Acidity (pH): 5.3"]})
    history = _answer(id="history")
    assert [(cq.told(card) or "").split("Sources: ")[-1] for card in (water, soil, history)] == ["WaPOR (FAO)", "iSDAsoil", "your harvest records"]


@pytest.mark.parametrize("over", [{"status": "cant_tell"}, {"status": "needs_flight"}, {"status": "needs_camera"}, {"status": "to_build"}, {"must_ask": True},
                                  {"status": "partly"}, {"status": "working"}, {"id": "water", "status": "partly"},
                                  {"id": "soil", "status": "partly", "how_sure": {"label": "Low", "because": ["A computer model"]}}])
def test_a_card_without_an_answer_is_left_to_the_model(over):
    assert cq.told(_answer(**over)) is None


FIELDS = [FieldFacts(5, "Plot 5", 0.062, "620 m²", plants_said="about 3,400 plants", satellite_said="thick plants on 22 Dec (satellite NDVI 0.69)"),
          FieldFacts(1, "Upper · plot 1", 0.048, "480 m²", plants_said="plants too small to count yet", no_number="too_small"),
          FieldFacts(10001, "Field 1", 0.021, "210 m²", crops_said="beans")]


def test_one_plot_is_told_with_what_was_asked_first():
    plot = cq.land_of(FIELDS, "Plot 5")
    assert plot is not None and cq.told_of_land(plot, "plant_count") == (
        "**Plot 5: about 3,400 plants, counted from the photo.**\n\n"
        "- **Size:** 620 m²\n- **From the satellite:** thick plants on 22 Dec (satellite NDVI 0.69)\n\n"
        "Sources: drone photo · Sentinel-2")
    size = cq.told_of_land(plot, cq.LAND)
    assert size is not None and size.startswith("**Plot 5: 620 m².**") and "- **Plants:** about 3,400 plants" in size


def test_plot_1_and_field_1_are_two_pieces_of_land_and_a_name_of_its_own_hides_neither():
    plot, field = cq.land_of(FIELDS, "Plot 1"), cq.land_of(FIELDS, "Field 1")
    assert plot is not None and field is not None and (plot.number, field.number) == (1, 10001)
    assert cq.told_of_land(plot, "plant_count") == "**Upper · plot 1: plants too small to count yet.**\n\n- **Size:** 480 m²\n\nSources: drone photo"
    assert cq.told_of_land(field, "plant_count") is None  # not counted yet: the model can have it counted
    assert cq.land_of(FIELDS, "Plot 11") is None

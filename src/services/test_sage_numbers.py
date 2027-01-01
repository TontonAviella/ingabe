"""The quiet check on Sage's numbers: what counts as a figure, and when it stands in a source."""

from __future__ import annotations

import random

import pytest

from src.services.sage_numbers import without_source

TOOL = '{"ndvi_mean": 0.6234, "area_ha": 14.872, "plants": 24150, "rain_mm": 83.4, "share": 0.412, "metres": 1250}'


@pytest.mark.parametrize("answer, told, missing", [
    ("The field is 14.9 ha and its greenness is 0.62.", 2, 0),
    ("About 24,000 plants stand there.", 1, 0),
    ("41% of it is green, and the road is 1.25 km long.", 2, 0),
    ("The field is 15.9 ha.", 1, 1),
    ("About 30,000 plants stand there.", 1, 1),
    ("Rain: 83 mm, and next week 97 mm.", 2, 1),
    ("I looked at 3 fields on 12 December 2026 at 14:30.", 0, 0),
    ("Parcel 9/01/01/01/1234 was seen on 2026-12-22, see https://example.org/4567", 0, 0),
    ("1. Look at the east side.\n2. Ask again on 24 Dec.", 0, 0),
    ("", 0, 0),
])
def test_a_figure_is_found_in_its_source_or_counted(answer, told, missing):
    assert without_source(answer, [TOOL]) == (told, missing)


def test_a_figure_from_the_question_is_no_invention():
    assert without_source("Yes, 750 kg is a lot for that field.", ["Is 750 kg of lime too much?"]) == (1, 0)


def test_rounded_figures_are_found_and_moved_ones_are_not():
    chance = random.Random(20270101)
    for _ in range(2000):
        real = chance.uniform(13, 9000)
        places = chance.choice((0, 1, 2))
        said = f"{real:,.{places}f}"
        assert without_source(f"It is {said} ha.", [f'{{"ha": {real!r}}}']) == (1, 0), (said, real)
        moved = f"{real * chance.uniform(1.2, 3):,.{places}f}"
        assert without_source(f"It is {moved} ha.", [f'{{"ha": {real!r}}}']) == (1, 1), (moved, real)

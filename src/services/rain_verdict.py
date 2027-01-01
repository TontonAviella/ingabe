"""What a record of rain with missing days can decide, and what it cannot.

A missing day is unknown. Until 2027-01-01 the rain of the known days was scaled up from 30% of them and held against
the minimum: with one gap of a tenth of the season "too little" or "enough" was wrong in 5 of 100 made-up seasons of
real rain. Now a figure is held against a limit by its least and its most: the missing days dry, and the missing days
as wet as a day gets. Only when both say the same is it said; otherwise it is not certain yet. The rule is proved in
Lean 4 for every rain and every limit.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

# More than any day on record: the wettest of 14,670 days of CHIRPS in the 30 districts (Aug 2025 to Dec 2026) had 150 mm.
WETTEST_DAY_MM = 250.0
DRY_DAY_MM = 2.0  # a day under 2 mm counts as dry

Daily = Mapping[str, Optional[float]]


@dataclass(frozen=True)
class Between:
    """A figure known to lie from `least` to `most`; they are one when no day is missing."""

    least: float
    most: float

    def against(self, limit: float, direction: str) -> Optional[float]:
        """The least, when `least` and `most` are on one side of the limit; None: not certain yet."""
        sides = {value < limit if direction == "below" else value > limit for value in (self.least, self.most)}
        return self.least if len(sides) == 1 else None


def _days(daily: Daily, start: date, end: date) -> list[Optional[float]]:
    return [daily.get((start + timedelta(days=i)).isoformat()) for i in range((end - start).days + 1)]


def rain(daily: Daily, start: date, end: date) -> Optional[Between]:
    """Rain from `start` to `end`, both included. None when the end comes first: no day of it is on record yet, which is not 0 mm."""
    if end < start:
        return None
    days = _days(daily, start, end)
    known = sum(mm for mm in days if mm is not None)
    return Between(known, known + WETTEST_DAY_MM * sum(mm is None for mm in days))


def _longest(dry: list[bool]) -> int:
    longest = run = 0
    for is_dry in dry:
        run = run + 1 if is_dry else 0
        longest = max(longest, run)
    return longest


def dry_spell(daily: Daily, start: date, end: date) -> Optional[Between]:
    """The longest run of dry days from `start` to `end`: with the missing days wet, and with them dry. None as for `rain`."""
    if end < start:
        return None
    days = _days(daily, start, end)
    return Between(float(_longest([mm is not None and mm < DRY_DAY_MM for mm in days])),
                   float(_longest([mm is None or mm < DRY_DAY_MM for mm in days])))


def covered_until(daily: Daily, planting: date, season_days: int, today: date) -> date:
    """The first day the season's rain is not counted for.

    While the season runs it is the day after the last one the satellite record has: the days since then are published
    about nine days late, and the minimum is scaled to the same days. A season that is over counts to its end.
    """
    over = planting + timedelta(days=season_days)
    if today >= over:
        return over
    seen = [day for day, mm in daily.items() if mm is not None]
    return min(today, date.fromisoformat(max(seen)) + timedelta(days=1)) if seen else today

"""The alarm guide (.claude/skills/investigate-alarm) must cover every area an alarm in monitoring/alerts.yml can have.

Runs in lint.yml's `standards` job; the app image leaves .claude out (.dockerignore), so it is skipped there.
"""

from __future__ import annotations

import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent


@pytest.mark.skipif(
    not (ROOT / ".claude").exists(), reason="agent guides are not in the app image"
)
def test_the_guide_has_a_row_for_every_alarm_area():
    areas = set(
        re.findall(
            r"^\s+area: ([\w-]+)\s*$",
            (ROOT / "monitoring/alerts.yml").read_text(),
            re.MULTILINE,
        )
    )
    guide = (ROOT / ".claude/skills/investigate-alarm/SKILL.md").read_text()
    table = guide.split("## Where to look, by area")[1].split("\n## ")[0]
    rows = {
        a
        for row in re.findall(r"^\| (`[^|]+) \|", table, re.MULTILINE)
        for a in re.findall(r"`([\w-]+)`", row)
    }
    assert areas, "no areas read from monitoring/alerts.yml"
    assert rows == areas, (
        f"missing from the guide: {sorted(areas - rows)}; no such area: {sorted(rows - areas)}"
    )

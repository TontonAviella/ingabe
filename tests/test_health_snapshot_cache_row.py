"""The Health page's late-caches row uses the same limits as the DataPipelineStale alarm (2026-12-02).

Before, the row showed the oldest cache in days against a weekly limit, so the monthly land-cover cache turned it red
every month (30.6 days on 2026-12-01, inside its own 35) while the daily cache that really was late went unnamed.
"""

from __future__ import annotations

import importlib.util
import pathlib
import re

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _snapshot_module():
    spec = importlib.util.spec_from_file_location("health_snapshot", ROOT / "scripts" / "health_snapshot.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _limits(expr: str) -> list[str]:
    return sorted(re.sub(r"\s+", "", m) for m in re.findall(r"\(pipeline_cache_age_seconds[^)]*\)", expr))


def test_late_caches_row_uses_the_alarm_limits():
    rules = yaml.safe_load((ROOT / "monitoring" / "alerts.yml").read_text())
    alarm = next(r for g in rules["groups"] for r in g["rules"] if r.get("alert") == "DataPipelineStale")
    row = _snapshot_module().STALE_CACHES
    assert _limits(row) == _limits(alarm["expr"])
    assert len(_limits(row)) == 3  # daily, weekly, monthly


def test_late_caches_row_counts_caches_and_is_red_at_one():
    module = _snapshot_module()
    row = next(c for c in module.CHECKS if c[2] == module.STALE_CACHES)
    _, _, _, unit, warn, bad, higher_worse, _ = row
    assert (unit, warn, bad, higher_worse) == ("count", None, 1, True)
    assert module._status(0, unit, warn, bad, higher_worse) == "ok"
    assert module._status(1, unit, warn, bad, higher_worse) == "bad"

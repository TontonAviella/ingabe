"""Score what Ingabe shows of the cause Claude thinks of (`close_look.likely_cause`) against experts' labels.

    python scripts/ground_look_eval/score_cause.py results.jsonl     # the answers `run.py` kept
    python scripts/ground_look_eval/score_cause.py --decoys          # made-up answers with a known score

A cause counts for the disease it names first ("Bean rust; angular leaf spot is also possible" is bean rust), and only
when Ingabe would show it: Claude has to be at least fairly sure. The bars were written down before the photos of
docs/evidence/ground_look_cause_2026_12_22/ were asked about.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.ground_look_eval.score import ANGULAR, NEGATION, RUST, wilson
from src.services.close_look import likely_cause

LEAST_RIGHT = 0.80  # of the sick leaves whose cause is shown
MOST_ALARMS = 0.10  # of the healthy leaves


def named_first(shown: Optional[str]) -> str:
    """The disease a shown cause names first; "other" for another cause, "nothing" when none is shown."""
    if shown is None:
        return "nothing"
    at = {name: [m.start() for m in pattern.finditer(shown) if not NEGATION.search(shown[:m.start()])]
          for name, pattern in (("bean_rust", RUST), ("angular_leaf_spot", ANGULAR))}
    named = {name: min(places) for name, places in at.items() if places}
    return min(named, key=lambda name: named[name]) if named else "other"


def score(rows: list[dict[str, Any]]) -> dict[str, Any]:
    seen = [(row["label"], named_first(likely_cause(row["answer"]))) for row in rows]
    sick = [(label, said) for label, said in seen if label != "healthy"]
    shown = [(label, said) for label, said in sick if said != "nothing"]
    right = sum(label == said for label, said in shown)
    healthy = [said for label, said in seen if label == "healthy"]
    alarms = sum(said != "nothing" for said in healthy)
    table: dict[str, dict[str, int]] = {}
    for label, said in seen:
        table.setdefault(label, {}).setdefault(said, 0)
        table[label][said] += 1
    return {"photos": len(seen), "sick": len(sick), "cause shown on sick": len(shown), "right": right,
            "right of shown": round(right / len(shown), 3) if shown else None,
            "right 95%": [round(x, 3) for x in wilson(right, len(shown))],
            "healthy": len(healthy), "cause shown on healthy": alarms, "alarms": round(alarms / len(healthy), 3) if healthy else None,
            "alarms 95%": [round(x, 3) for x in wilson(alarms, len(healthy))], "table": table,
            "passes": bool(shown and healthy and right / len(shown) >= LEAST_RIGHT and alarms / len(healthy) <= MOST_ALARMS)}


def _answer(*causes: tuple[str, str]) -> dict[str, Any]:
    return {"problems": [{"sign": "spots", "where": "leaf", "likely_cause": cause, "confidence": sure} for cause, sure in causes]}


DECOYS = [
    (_answer(), "nothing"),
    (_answer(("Bean rust (Uromyces appendiculatus); angular leaf spot is also possible", "medium")), "bean_rust"),
    (_answer(("angular leaf spot (Pseudocercospora griseola). Bean rust is less likely", "medium")), "angular_leaf_spot"),
    (_answer(("bean rust", "low")), "nothing"),
    (_answer(("cannot tell", "medium"), ("angular leaf spot", "low")), "nothing"),
    (_answer(("angular leaf spot", "medium"), ("bean rust", "high")), "bean_rust"),
    (_answer(("not rust; angular leaf spot", "medium")), "angular_leaf_spot"),
    (_answer(("Common bacterial blight", "medium")), "other"),
    (_answer(("rust-coloured spots of anthracnose", "medium")), "other"),
]


def main() -> int:
    if sys.argv[1:] == ["--decoys"]:
        wrong = [(answer, want, got) for answer, want in DECOYS if (got := named_first(likely_cause(answer))) != want]
        print(f"DECOYS: {len(DECOYS) - len(wrong)} of {len(DECOYS)} as they should be", *wrong, sep="\n")
        return 1 if wrong else 0
    rows = [json.loads(line) for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines() if line.strip()]
    failed = [row["file"] for row in rows if "answer" not in row]
    if failed:
        print(f"{len(failed)} photos have no answer: {failed[:3]}")
        return 1
    print(json.dumps(score(rows), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

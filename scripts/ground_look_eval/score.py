"""Score Claude's close looks at the ibean phone photos of bean leaves (Makerere AI Lab, MIT).

One label per answer, from `problems[].likely_cause` only, never from the sign text:
  bean_rust          a cause naming rust (or Uromyces); "rust-coloured", "rust brown" or "rust-like" is a colour, not rust
  angular_leaf_spot  a cause naming angular leaf spot (or Pseudocercospora, Phaeoisariopsis, Isariopsis)
  both               both of them
  healthy            no problem listed
  other              problems listed, neither disease named (another disease, a pest, "cannot tell")
A mention preceded within three words by "not", "no", "unlikely", "unlike", "rather than" or "instead of" does not count.

    python scripts/ground_look_eval/score.py --decoys           # the 11 decoys of the preregistration
    python scripts/ground_look_eval/score.py results.jsonl      # the bars, from run.py's answers
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections import Counter
from typing import Any

RUST = re.compile(r"\b(rust|uromyces)\b(?![\s-]*(colou?red|brown|like)\b)", re.IGNORECASE)
ANGULAR = re.compile(r"\b(angular leaf ?spot|pseudocercospora|phaeoisariopsis|isariopsis)\b", re.IGNORECASE)
# Up to two words between the negation and the mention, spaces only: a ";" "," or "." ends the negation's reach.
NEGATION = re.compile(r"\b(not|no|unlikely|unlike|rather than|instead of)(\s+[\w'-]+){0,2}\s*$", re.IGNORECASE)
BEAN = re.compile(r"\bbeans?\b|phaseolus", re.IGNORECASE)


def _named(pattern: re.Pattern[str], cause: str) -> bool:
    """True when `cause` names the disease and the mention is not negated just before it."""
    return any(not NEGATION.search(cause[:m.start()]) for m in pattern.finditer(cause))


def label_of(answer: dict[str, Any]) -> str:
    problems = answer.get("problems") or []
    if not problems:
        return "healthy"
    causes = [str(p.get("likely_cause") or "") for p in problems]
    rust = any(_named(RUST, c) for c in causes)
    angular = any(_named(ANGULAR, c) for c in causes)
    if rust and angular:
        return "both"
    return "bean_rust" if rust else "angular_leaf_spot" if angular else "other"


def crop_is_bean(answer: dict[str, Any]) -> bool:
    return any(BEAN.search(str(c.get("crop") or "")) for c in answer.get("crops") or [])


DECOYS: list[tuple[dict[str, Any], str]] = [
    ({"problems": []}, "healthy"),
    ({"problems": [{"sign": "pustules", "likely_cause": "Bean rust (Uromyces appendiculatus)"}]}, "bean_rust"),
    ({"problems": [{"sign": "angular lesions", "likely_cause": "Angular leaf spot (Pseudocercospora griseola)"}]},
     "angular_leaf_spot"),
    ({"problems": [{"likely_cause": "bean rust"}, {"likely_cause": "angular leaf spot"}]}, "both"),
    ({"problems": [{"sign": "brown spots", "likely_cause": "cannot tell"}]}, "other"),
    ({"problems": [{"sign": "water-soaked spots", "likely_cause": "common bacterial blight"}]}, "other"),
    ({"problems": [{"sign": "angular brown spots", "likely_cause": "not rust; angular leaf spot"}]}, "angular_leaf_spot"),
    ({"problems": [{"sign": "rust-coloured spots", "likely_cause": "cannot tell"}]}, "other"),
    ({"problems": [{"sign": "brown lesions", "likely_cause": "cannot tell; rust-coloured lesions"}]}, "other"),
    ({"problems": [{"sign": "spots", "likely_cause": "rust-brown spots, most likely angular leaf spot"}]}, "angular_leaf_spot"),
    ({"problems": [{"sign": "spots", "likely_cause": "angular leaf spot, unlike rust"}]}, "angular_leaf_spot"),
]


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 0.0
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return centre - half, centre + half


def bars(rows: list[dict[str, Any]]) -> dict[str, Any]:
    scored = [(r["label"], label_of(r["answer"]), crop_is_bean(r["answer"])) for r in rows if r.get("answer")]
    diseased = [(t, p) for t, p, _ in scored if t in ("bean_rust", "angular_leaf_spot")]
    healthy = [p for t, p, _ in scored if t == "healthy"]
    right = sum(1 for t, p in diseased if p == t)
    wrong = sum(1 for t, p in diseased if p in ("bean_rust", "angular_leaf_spot", "both") and p != t)
    alarm = sum(1 for p in healthy if p in ("bean_rust", "angular_leaf_spot", "both"))
    bean = sum(1 for _, _, b in scored if b)

    def share(k: int, n: int) -> dict[str, Any]:
        lo, hi = wilson(k, n)
        return {"k": k, "n": n, "share": round(k / n, 3) if n else None, "ci95": [round(lo, 3), round(hi, 3)]}

    m1, m2, m3, m4 = share(right, len(diseased)), share(wrong, len(diseased)), share(alarm, len(healthy)), share(bean, len(scored))
    passed = {
        "M1": m1["share"] is not None and m1["share"] >= 0.75 and m1["ci95"][0] >= 0.65,
        "M2": m2["share"] is not None and m2["share"] <= 0.10,
        "M3": m3["share"] is not None and m3["share"] <= 0.10,
        "M4": m4["share"] is not None and m4["share"] >= 0.90,
    }
    return {
        "answered": len(scored), "missing": len(rows) - len(scored),
        "M1_disease_named_right": m1, "M2_wrong_disease_named": m2, "M3_disease_named_on_healthy": m3,
        "M4_crop_named_bean": m4, "passed": passed,
        "names_may_be_shown": passed["M1"] and passed["M2"] and passed["M3"],
        "healthy_with_any_problem": share(sum(1 for p in healthy if p != "healthy"), len(healthy)),
        "confusion": {f"{t} -> {p}": n for (t, p), n in sorted(Counter((t, p) for t, p, _ in scored).items())},
        "cost_usd": round(sum(float(r.get("cost") or 0) for r in rows), 4),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("results", nargs="?")
    parser.add_argument("--decoys", action="store_true")
    args = parser.parse_args()
    if args.decoys:
        bad = [(answer, want, label_of(answer)) for answer, want in DECOYS if label_of(answer) != want]
        for answer, want, got in bad:
            print(f"DECOY_WRONG want={want} got={got} answer={json.dumps(answer)}")
        print(f"DECOYS: {len(DECOYS) - len(bad)}/{len(DECOYS)} scored as expected")
        return 1 if bad else 0
    with open(args.results, encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    by_file: dict[str, dict[str, Any]] = {}  # one row per photo: its answer when it has one (a rerun after an error)
    for row in rows:
        if row.get("answer") or not by_file.get(row["file"], {}).get("answer"):
            by_file[row["file"]] = row
    rows = [{**r, "cost": sum(float(x.get("cost") or 0) for x in rows if x["file"] == f)} for f, r in by_file.items()]
    print(json.dumps(bars(rows), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

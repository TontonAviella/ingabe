"""Ask Claude's close look (`close_look.look_at_ground_photo`, exactly as Ingabe calls it) about labelled photos.

The photos sit in one folder per label (the ibean layout: healthy/, angular_leaf_spot/, bean_rust/). Each answer is
kept in --cache by the same key Ingabe uses, so a photo is never paid for twice; a day's spending is counted here,
not against the server's close-look budget. Reads OPENAI_API_KEY and OPENAI_BASE_URL from --env without printing them.

    python scripts/ground_look_eval/run.py --photos .../photos --out results.jsonl --cache .../cache [--per-label 1]

Stops at the first 400, 401, 403 or credit error; a 429 or 5xx is tried once more after 30 s (the preregistration).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def load_env(path: str) -> None:
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            if key.strip() in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OLLAMA_BASE_URL"):
                os.environ[key.strip()] = value.strip().strip('"').strip("'")


class CountingRedis:
    """What close_look needs from Redis: the day's spending."""

    def __init__(self) -> None:
        self.values: dict[str, float] = {}

    async def get(self, key: str) -> float | None:
        return self.values.get(key)

    async def incrbyfloat(self, key: str, amount: float) -> float:
        self.values[key] = self.values.get(key, 0.0) + amount
        return self.values[key]

    async def expire(self, _key: str, _seconds: int) -> None:
        return None


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--photos", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--cache", required=True)
    parser.add_argument("--env", default="/Users/macbook/Ingabe/mundi.ai/.env")
    parser.add_argument("--place", default="Uganda")
    parser.add_argument("--per-label", type=int, default=0, help="only the first N photos of each label (0: all)")
    parser.add_argument("--at-once", type=int, default=4)
    parser.add_argument("--cap-usd", type=float, required=True, help="stop starting new photos past this spend")
    args = parser.parse_args()

    load_env(args.env)
    os.environ["CLOSE_LOOK_DAILY_USD"] = str(args.cap_usd)
    from openai import APIStatusError
    from PIL import Image, ImageOps

    from src.services import close_look, llm_cache

    cache = Path(args.cache)
    cache.mkdir(parents=True, exist_ok=True)

    # Per running photo (its task): what its own paid calls cost and used, counted when the call is priced, so a call
    # whose answer then fails to parse is still counted. A kept answer costs nothing.
    calls: dict[Any, dict[str, float]] = {}
    price_call = llm_cache.record

    def record(kind: str, usage: Any, model: Any = None) -> float:
        cost = price_call(kind, usage, model)
        used = calls.setdefault(asyncio.current_task(), {"cost": 0.0, "prompt_tokens": 0, "output_tokens": 0})
        used["cost"] += cost
        used["prompt_tokens"] += int(getattr(usage, "prompt_tokens", 0) or 0)
        used["output_tokens"] += int(getattr(usage, "completion_tokens", 0) or 0)
        return cost

    async def answer(kind: str, key: str, compute: Any) -> tuple[dict[str, Any], bool]:
        kept = cache / f"{kind}-{key}.json"
        if kept.exists():
            return json.loads(kept.read_text()), True
        value = await compute()
        kept.write_text(json.dumps(value))
        return value, False

    llm_cache.record = record  # type: ignore[assignment]
    llm_cache.answer = answer  # type: ignore[assignment]  # a local file per answer instead of object storage
    print(f"MODEL: {close_look._endpoint().model} effort {close_look.EFFORT}, cap ${close_look.daily_usd():.2f}")
    redis = CountingRedis()
    photos = []
    for label_dir in sorted(p for p in Path(args.photos).iterdir() if p.is_dir()):
        files = sorted(label_dir.iterdir(), key=lambda p: (len(p.name), p.name))
        photos += [(label_dir.name, f) for f in (files[: args.per_label] if args.per_label else files)]
    done = set()
    out = Path(args.out)
    if out.exists():
        done = {row["file"] for row in map(json.loads, filter(str.strip, out.read_text().splitlines())) if "answer" in row}
    gate = asyncio.Semaphore(args.at_once)
    stop: list[str] = []

    async def one(label: str, path: Path) -> None:
        name = f"{label}/{path.name}"
        if name in done or stop:
            return
        async with gate:
            if stop:
                return
            row: dict[str, Any] = {"file": name, "label": label}
            for attempt in (1, 2):
                try:
                    picture = ImageOps.exif_transpose(Image.open(path))
                    look = await close_look.look_at_ground_photo(redis, picture, "no date recorded", args.place)
                    missing = [k for k in close_look.GROUND_SCHEMA["required"] if k not in look]
                    if missing:  # an empty or partial answer is not "healthy": it stops the run
                        raise ValueError(f"answer without {', '.join(missing)}")
                    row["answer"] = {k: v for k, v in look.items() if k not in ("method", "place")}
                    break
                except APIStatusError as e:
                    if e.status_code in (429, 500, 502, 503, 504, 529) and attempt == 1:
                        await asyncio.sleep(30)
                        continue
                    row["error"] = f"{e.status_code}: {str(e)[:200]}"
                    stop.append(row["error"])
                    break
                except Exception as e:  # OverBudget, an answer that does not parse, the network: all stop the run
                    row["error"] = f"{type(e).__name__}: {str(e)[:200]}"
                    stop.append(row["error"])
                    break
            used = calls.pop(asyncio.current_task(), {"cost": 0.0, "prompt_tokens": 0, "output_tokens": 0})
            row.update(cost=round(used["cost"], 5), prompt_tokens=int(used["prompt_tokens"]),
                       output_tokens=int(used["output_tokens"]))
            with out.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")

    await asyncio.gather(*(one(label, path) for label, path in photos))
    spent = sum(v.get("cost_usd", 0.0) for v in llm_cache.spent().values())
    print(f"RUN: photos {len(photos)}, skipped as done {len(done)}, spent this run ${spent:.4f}, "
          f"stopped: {stop[0] if stop else 'no'}")
    return 1 if stop else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

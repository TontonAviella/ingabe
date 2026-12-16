"""The heavy half of field outlines, made for every farm photo by itself.

    photo optimised (COG ready), or the Fields tool opened on a photo without it
        -> ensure(): one photo at a time, in a process of its own at low priority, so the app keeps answering
             -> per window of the photo's grid (field_taps.candidate_windows): read, encode, store
             -> the manifest last: a photo counts as prepared only when every window is there
        stopped half-way (a restart)  -> the next ensure() carries on: stored windows are not made again
        failed                        -> tried again after RETRY_S, MAX_TRIES times, then said plainly
        photo file made anew, or other settings (plan.json differs) -> nothing stored before is used

The encoder is Segment Anything ViT-H's, the one every number in field_taps was measured with, run by the copy of it in
ultralytics (already in the image). Its weights are kept at half precision: on a photo its output matched the original's
to 0.9999999 (cosine, 2026-12-16), and the windows themselves are stored at half precision. `scripts/prepare_field_taps.py`
makes the same windows on another machine.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import re
import sys
import time
from functools import partial
from typing import Any, Optional

import numpy as np

from src.services import background_jobs, field_taps, photo_bands, stored_files

logger = logging.getLogger(__name__)

ENCODER_KEY = "models/sam-vit-h-encoder-fp16-e708fb9bfe047020.pt"
ENCODER_SHA256 = "e708fb9bfe047020b3bfb236506bb565bacfb8a46fbfed1346b375b4e0d6b0c4"
_ENCODER_PATH = "/tmp/ingabe_cache/models/sam-vit-h-encoder-fp16-e708fb9bfe047020.pt"
THREADS = 4  # of the server's 8 cores, the app and the map tiles need the rest; 70 s a window (2026-12-16)
MIN_READABLE = 0.05  # a window with less of the photo than this is left out
MAX_WINDOWS = 600  # about 2 km2, 12 hours: one photo may not keep everyone else's waiting for a day
STALL_S = 900  # no window finished for this long: the process is stopped and the photo counts as failed
RETRY_S = 600
MAX_TRIES = 3
_MEAN = np.array([123.675, 116.28, 103.53], np.float32)
_STD = np.array([58.395, 57.12, 57.375], np.float32)

_one_photo = asyncio.Semaphore(1)  # the encoder takes up to 6.6 GB
_tries: dict[str, int] = {}
_failed_at: dict[str, float] = {}
_seconds_left: dict[str, Optional[int]] = {}  # photos whose process runs now; the others with a job wait for their turn


def _job_key(photo_key: str) -> str:
    return f"field-prepare|{photo_key}"


def ensure(photo_key: str, cog_key: str) -> dict[str, Any]:
    """Prepare the photo in the background unless that is under way; how it stands, for the screen: {"state":
    "waiting" | "running" | "failed" (tried again later) | "gave_up", "parts_done", "parts", "minutes_left"}. Call it
    only for a photo that is not prepared yet, on the app's event loop."""
    key = _job_key(photo_key)
    job = background_jobs.status(key)
    tries_left = _tries.get(photo_key, 0) < MAX_TRIES
    again = (job is not None and job.state == "failed" and tries_left
             and time.time() - _failed_at.get(photo_key, 0) > RETRY_S)
    if job is None or again:
        _tries[photo_key] = _tries.get(photo_key, 0) + 1
        job = background_jobs.start(key, partial(_run, photo_key, cog_key))
    state = job.state
    if state == "running" and photo_key not in _seconds_left:
        state = "waiting"
    elif state == "failed" and not tries_left:
        state = "gave_up"
    seconds = _seconds_left.get(photo_key)  # the job's own estimate would count the wait in line and stored windows
    return {"state": state, "parts_done": job.parts_done, "parts": job.parts,
            "minutes_left": None if seconds is None else max(1, round(seconds / 60))}


async def _run(photo_key: str, cog_key: str, progress: background_jobs.Progress) -> None:
    async with _one_photo:
        _seconds_left[photo_key] = None
        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                "nice", "-n", "15", sys.executable, "-m", "src.services.field_prepare", photo_key,
                cog_key, stdout=asyncio.subprocess.PIPE)
            assert process.stdout is not None
            while line := await asyncio.wait_for(process.stdout.readline(), STALL_S):
                if found := re.fullmatch(rb"window (\d+) of (\d+), (\d+|\?) s left\n?", line):
                    _seconds_left[photo_key] = None if found[3] == b"?" else int(found[3])
                    progress(int(found[1]), int(found[2]))
            if code := await process.wait():
                raise RuntimeError(f"preparing the photo ended with code {code}")
            _tries.pop(photo_key, None)
        except Exception:
            _failed_at[photo_key] = time.time()
            raise
        finally:
            _seconds_left.pop(photo_key, None)
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()


# --- In the process of its own -----------------------------------------------------------------------------------


def load_encoder(path: str) -> Any:
    """Segment Anything ViT-H's image encoder: (1024, 1024, 3) uint8 RGB -> (1, 256, 64, 64) float16."""
    import torch  # lazy: heavy, only in the preparing process
    from ultralytics.models.sam.modules.encoders import ImageEncoderViT  # lazy: as above

    torch.set_num_threads(THREADS)
    model = ImageEncoderViT(depth=32, embed_dim=1280, img_size=field_taps.WINDOW_PX, mlp_ratio=4,
                            norm_layer=partial(torch.nn.LayerNorm, eps=1e-6), num_heads=16, patch_size=16,
                            qkv_bias=True, use_rel_pos=True, global_attn_indexes=[7, 15, 23, 31], window_size=14,
                            out_chans=256)
    weights = torch.load(path, map_location="cpu", weights_only=True)
    model.load_state_dict(weights)  # into the model's full-precision numbers; a converted copy would cost 2.5 GB more
    del weights
    model.eval()

    def encode(picture: np.ndarray) -> np.ndarray:
        scaled = ((picture.astype(np.float32) - _MEAN) / _STD).transpose(2, 0, 1)[None]
        with torch.inference_mode():
            return model(torch.from_numpy(np.ascontiguousarray(scaled))).numpy().astype(np.float16)

    return encode


def read_window(ds: Any, grid: field_taps.Grid, window: tuple[int, int]) -> np.ndarray:
    """The window's picture as the tests read it: RGB, WINDOW_PX square, averaged, empty outside the photo."""
    from rasterio.enums import Resampling
    from rasterio.windows import from_bounds

    cx, cy = grid.centre(window)
    half = field_taps.WINDOW_M / 2
    size = field_taps.WINDOW_PX
    pixels = ds.read(photo_bands.of(ds).rgb, window=from_bounds(cx - half, cy - half, cx + half, cy + half, ds.transform),
                     out_shape=(3, size, size), resampling=Resampling.average, boundless=True, fill_value=0)
    return np.ascontiguousarray(pixels.transpose(1, 2, 0))


def _stored_windows(s3: Any, bucket: str, photo_key: str, plan: dict[str, Any]) -> set[str]:
    """The keys of the windows an earlier, stopped run of this same plan left; none when the photo's file or the
    settings are others, since a window made from them would be taken for this photo's."""
    folder = os.path.dirname(field_taps.manifest_key(photo_key))
    plan_key = f"{folder}/plan.json"
    try:
        same = json.loads(s3.get_object(Bucket=bucket, Key=plan_key)["Body"].read()) == plan
    except s3.exceptions.NoSuchKey:
        same = False
    if same:
        return {item["Key"] for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"{folder}/w_")
                for item in page.get("Contents", [])}
    # Old windows go before the new plan is written: stopped in between, the next run still finds no matching plan.
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"{folder}/w_"):
        for item in page.get("Contents", []):
            s3.delete_object(Bucket=bucket, Key=item["Key"])
    s3.put_object(Bucket=bucket, Key=plan_key, Body=json.dumps(plan).encode(), ContentType="application/json")
    return set()


def prepare(s3: Any, bucket: str, photo_key: str, cog: str, version: str, encoder: Any = None) -> int:
    """Make and store every window of the photo that is not stored yet, then the manifest; how many it now has.
    Blocking (minutes to hours). `s3` is a synchronous client; `version` names the photo file's content (its ETag)."""
    import rasterio

    with rasterio.open(cog) as ds:
        if ds.crs is None or not ds.crs.is_projected:
            raise ValueError(f"the photo's coordinates must be in metres, not {ds.crs}")
        left, _bottom, _right, top = ds.bounds
        grid = field_taps.Grid(crs=ds.crs.to_string(), origin_x=left, origin_y=top, windows=frozenset())
        candidates = field_taps.candidate_windows(*ds.bounds)
        if len(candidates) > MAX_WINDOWS:
            raise ValueError(f"the photo has {len(candidates)} windows; at most {MAX_WINDOWS} are prepared")
        settings = field_taps.manifest(grid.crs, left, top, [])
        plan = {name: value for name, value in settings.items() if name not in ("windows", "prepared_at")}
        stored = _stored_windows(s3, bucket, photo_key, plan | {"photo": version})
        done: list[tuple[int, int]] = []
        made, spent = 0, 0.0

        def say(n: int) -> None:
            left_s = round(spent / made * (len(candidates) - n)) if made else "?"
            print(f"window {n} of {len(candidates)}, {left_s} s left", flush=True)

        for n, window in enumerate(candidates, start=1):
            key = field_taps.window_key(photo_key, window)
            if key not in stored:
                started = time.time()
                picture = read_window(ds, grid, window)
                if (picture.max(axis=2) > 0).mean() < MIN_READABLE:
                    say(n)
                    continue
                if encoder is None:
                    encoder = load_encoder(stored_files.ensure_local_copy(s3, bucket, ENCODER_KEY, ENCODER_SHA256,
                                                                          _ENCODER_PATH, "field encoder"))
                    started = time.time()  # fetching and loading the model happens once
                raw = io.BytesIO()
                np.save(raw, encoder(picture))
                s3.put_object(Bucket=bucket, Key=key, Body=raw.getvalue())
                made, spent = made + 1, spent + time.time() - started
            done.append(window)
            say(n)
    if not done:
        raise ValueError("the photo has no readable part")
    record = field_taps.manifest(grid.crs, grid.origin_x, grid.origin_y, sorted(done))
    s3.put_object(Bucket=bucket, Key=field_taps.manifest_key(photo_key), Body=json.dumps(record).encode(),
                  ContentType="application/json")
    return len(done)


if __name__ == "__main__":
    from src.utils import get_bucket_name, get_s3_client

    logging.basicConfig(level=logging.INFO)
    if os.path.exists("/proc/self/oom_score_adj"):  # short of memory, the system stops this process, not the app
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
    client, store = get_s3_client(), get_bucket_name()
    # made here, not by the app: a photo may wait in line longer than a link lasts
    link = client.generate_presigned_url("get_object", Params={"Bucket": store, "Key": sys.argv[2]}, ExpiresIn=86_400)
    prepare(client, store, sys.argv[1], link, client.head_object(Bucket=store, Key=sys.argv[2])["ETag"])

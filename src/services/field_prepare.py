"""The heavy half of field outlines, made for every farm photo by itself.

    photo optimised (COG ready), or the Fields tool opened on a photo without it
        -> ensure(): one photo at a time, in a process of its own at low priority, so the app keeps answering
             -> per window of the photo's grid (field_taps.candidate_windows): read, encode, store
             -> the manifest last: a photo counts as prepared only when every window is there
        stopped half-way (a restart)  -> the next ensure() carries on: stored windows are not made again
        failed                        -> tried again after RETRY_S, MAX_TRIES times, then said plainly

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
THREADS = 4  # of the server's 8 cores: the app, the database and the map tiles need the rest
MIN_READABLE = 0.05  # a window with less of the photo than this is left out
MAX_WINDOWS = 2_000  # about 7 km2: a larger photo would keep the line busy for most of a day
STALL_S = 900  # no window finished for this long: the process is stopped and the photo counts as failed
RETRY_S = 600
MAX_TRIES = 3
_MEAN = np.array([123.675, 116.28, 103.53], np.float32)
_STD = np.array([58.395, 57.12, 57.375], np.float32)

_one_photo = asyncio.Semaphore(1)  # the encoder holds about 4 GB
_tries: dict[str, int] = {}
_started: set[str] = set()  # photos whose process runs now; the others with a job wait for their turn


def _job_key(photo_key: str) -> str:
    return f"field-prepare|{photo_key}"


def ensure(photo_key: str, cog_key: str) -> dict[str, Any]:
    """Prepare the photo in the background unless that is under way; how it stands, for the screen: {"state":
    "waiting" | "running" | "failed", "parts_done", "parts", "minutes_left"}. Call it only for a photo that is not
    prepared yet, on the app's event loop."""
    key = _job_key(photo_key)
    job = background_jobs.status(key)
    again = (job is not None and job.state == "failed" and _tries.get(photo_key, 0) < MAX_TRIES
             and time.time() - job.started > RETRY_S)
    if job is None or again:
        _tries[photo_key] = _tries.get(photo_key, 0) + 1
        job = background_jobs.start(key, partial(_run, photo_key, cog_key))
    waiting = job.state == "running" and photo_key not in _started
    return {"state": "waiting" if waiting else job.state, "parts_done": job.parts_done, "parts": job.parts,
            "minutes_left": job.minutes_left}


async def _run(photo_key: str, cog_key: str, progress: background_jobs.Progress) -> None:
    async with _one_photo:
        _started.add(photo_key)
        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                "nice", "-n", "15", sys.executable, "-m", "src.services.field_prepare", photo_key,
                cog_key, stdout=asyncio.subprocess.PIPE)
            assert process.stdout is not None
            while line := await asyncio.wait_for(process.stdout.readline(), STALL_S):
                if found := re.fullmatch(rb"window (\d+) of (\d+)\n?", line):
                    progress(int(found[1]), int(found[2]))
            if code := await process.wait():
                raise RuntimeError(f"preparing the photo ended with code {code}")
            _tries.pop(photo_key, None)
        finally:
            _started.discard(photo_key)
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
    model.load_state_dict({name: value.float() for name, value in weights.items()})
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


def prepare(s3: Any, bucket: str, photo_key: str, cog: str, encoder: Any = None) -> int:
    """Make and store every window of the photo that is not stored yet, then the manifest; how many it now has.
    Blocking (minutes to hours). `s3` is a synchronous client."""
    import rasterio

    with rasterio.open(cog) as ds:
        if ds.crs is None or not ds.crs.is_projected:
            raise ValueError(f"the photo's coordinates must be in metres, not {ds.crs}")
        left, _bottom, _right, top = ds.bounds
        grid = field_taps.Grid(crs=ds.crs.to_string(), origin_x=left, origin_y=top, windows=frozenset())
        candidates = field_taps.candidate_windows(*ds.bounds)
        if len(candidates) > MAX_WINDOWS:
            raise ValueError(f"the photo has {len(candidates)} windows; at most {MAX_WINDOWS} are prepared")
        folder = os.path.dirname(field_taps.manifest_key(photo_key))
        stored = {item["Key"] for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"{folder}/w_")
                  for item in page.get("Contents", [])}
        done = []
        for n, window in enumerate(candidates, start=1):
            key = field_taps.window_key(photo_key, window)
            if key not in stored:
                picture = read_window(ds, grid, window)
                if (picture.max(axis=2) > 0).mean() < MIN_READABLE:
                    print(f"window {n} of {len(candidates)}", flush=True)
                    continue
                if encoder is None:
                    encoder = load_encoder(stored_files.ensure_local_copy(s3, bucket, ENCODER_KEY, ENCODER_SHA256,
                                                                          _ENCODER_PATH, "field encoder"))
                raw = io.BytesIO()
                np.save(raw, encoder(picture))
                s3.put_object(Bucket=bucket, Key=key, Body=raw.getvalue())
            done.append(window)
            print(f"window {n} of {len(candidates)}", flush=True)
    if not done:
        raise ValueError("the photo has no readable part")
    record = field_taps.manifest(grid.crs, grid.origin_x, grid.origin_y, sorted(done))
    s3.put_object(Bucket=bucket, Key=field_taps.manifest_key(photo_key), Body=json.dumps(record).encode(),
                  ContentType="application/json")
    return len(done)


if __name__ == "__main__":
    from src.utils import get_bucket_name, get_s3_client

    logging.basicConfig(level=logging.INFO)
    client, store = get_s3_client(), get_bucket_name()
    # made here, not by the app: a photo may wait in line longer than a link lasts
    link = client.generate_presigned_url("get_object", Params={"Bucket": store, "Key": sys.argv[2]}, ExpiresIn=86_400)
    prepare(client, store, sys.argv[1], link)

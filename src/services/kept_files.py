"""Small results kept as files on the cache volume that the app and the pipelines share: written whole or not at all, and
cleared once nobody has written them for a while. One folder per kind of result."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Optional

import numpy as np

logger = logging.getLogger(__name__)

ROOT = Path(os.environ.get("LAND_CACHE_DIR", "/tmp/ingabe_cache/land"))


def _path(kind: str, name: str) -> Path:
    return ROOT / kind / (hashlib.sha256(name.encode()).hexdigest()[:24] + ".npz")


def keep(kind: str, name: str, facts: dict[str, Any], keep_days: int, **arrays: np.ndarray) -> bool:
    """Write one result and say whether it is on disk. A disk that cannot be written is logged: it is made again."""
    path = _path(kind, name)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        for old in (*path.parent.glob("*.npz"), *path.parent.glob("*.part")):  # a .part is a write that never finished
            try:
                if time.time() - old.stat().st_mtime > keep_days * 86400:
                    old.unlink(missing_ok=True)
            except OSError:  # the other process finished or cleared it meanwhile
                continue
        part = path.with_suffix(f".{os.getpid()}-{threading.get_ident()}.part")
        with open(part, "wb") as out:
            np.savez_compressed(out, facts=np.array(json.dumps(facts)), **arrays)  # type: ignore[arg-type]
        part.replace(path)
        return True
    except OSError:
        logger.warning("kept files: %s could not be kept on disk; it will be made again", kind, exc_info=True)
        return False


def written(kind: str, name: str) -> Optional[float]:
    """When this result was written, or None when there is none."""
    try:
        return _path(kind, name).stat().st_mtime
    except OSError:
        return None


def read(kind: str, name: str) -> Optional[tuple[dict[str, Any], dict[str, np.ndarray]]]:
    """(its facts, its arrays), or None when there is none or it cannot be read."""
    try:
        with np.load(_path(kind, name)) as kept:
            return json.loads(str(kept["facts"])), {key: kept[key] for key in kept.files if key != "facts"}
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile):
        logger.warning("kept files: a kept %s could not be read; making it again", kind, exc_info=True)
        return None

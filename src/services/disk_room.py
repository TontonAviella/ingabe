"""Whether the server's disk has room for a file and the work on it. The database, the stored files and the app's own work share one
disk: when it is full, everything stops. So a file that would fill it is refused before it is taken.
"""

from __future__ import annotations

import shutil
import tempfile
from typing import Optional

KEEP_FREE = 20_000_000_000  # bytes that no file may take: the database is on the same disk
KEEP_FREE_SHARE = 0.07  # of a small disk, this much of it
NO_ROOM = "Ingabe's server has no room for this file just now. Please try again later, or ask Ingabe."


def fits(size: int, *, copies: int = 3, folder: Optional[str] = None) -> bool:
    """Whether `copies` of a file of `size` bytes leave the disk of `folder` enough room. Three: the file as it came, a working
    copy of it, and the map made from it."""
    disk = shutil.disk_usage(folder or tempfile.gettempdir())
    return disk.free - copies * max(size, 0) >= min(KEEP_FREE, KEEP_FREE_SHARE * disk.total)

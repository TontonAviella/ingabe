"""A HEIC photo (how iPhones, and some Android phones, save their pictures) as the JPEG that Ingabe keeps and shows: most
browsers cannot show a HEIC. The day, the place, the camera and the colours written in the photo go with it.

The file is opened in a process of its own, as a document is (document_pages): it comes from outside, and libheif, which
reads it, is C++ that has had holes made for harmful files (CVE-2026-84383, CVE-2026-120208). That process is given none of
the app's settings, so no key or password either, is stopped after LIMIT_S, and is the first to go when memory is short.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys

from src.services import background_jobs
from src.time_limit import within

logger = logging.getLogger(__name__)

EXTENSIONS = frozenset({".heic", ".heif"})
LIMIT_S = 30.0  # for one photo: 12 million pixels take 0.5-0.9 s on a laptop, 48 million 3 s (2026-12-22)
_AT_ONCE = asyncio.Semaphore(2)  # in one worker of the app, whoever they belong to: each holds a whole picture in memory
MAX_PIXELS = 89_478_485  # what the photo reader takes of a JPEG (PIL.Image.MAX_IMAGE_PIXELS); phones make up to 50 million
_QUALITY = 95
_MOST_XMP = 65_000  # bytes; a JPEG has no room for more in one piece, and nothing here reads what a phone puts there
# The first bytes of the file: a box "ftyp", then the brand of what is inside (ISO/IEC 23008-12, 10.2).
_BRANDS = frozenset({b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1"})
_PATHS = ("PATH", "PYTHONPATH", "LD_LIBRARY_PATH", "TMPDIR")  # all that the process is told


class CannotOpen(ValueError):
    """This HEIC could not be opened."""


def is_heic(path: str) -> bool:
    """Whether the file holds a HEIC, whatever it is called: one saved from a chat or a cloud is often named .jpg."""
    with open(path, "rb") as f:
        head = f.read(12)
    return head[4:8] == b"ftyp" and head[8:12] in _BRANDS


async def as_jpeg(path: str, jpeg_path: str) -> None:
    """Write the HEIC at `path` as a JPEG to `jpeg_path`. Raises CannotOpen."""
    told = {name: os.environ[name] for name in _PATHS if name in os.environ}
    async with _AT_ONCE:
        process = await asyncio.create_subprocess_exec(sys.executable, "-m", __name__, path, jpeg_path, env=told,
                                                       stdin=asyncio.subprocess.DEVNULL)
        try:
            code = await within(process.wait(), LIMIT_S)
        except TimeoutError:
            logger.warning("a HEIC of %d bytes was not open after %.0f s; stopped", os.path.getsize(path), LIMIT_S)
            raise CannotOpen("it takes too long to open") from None
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
    if code:  # its own words are in the log already
        logger.warning("a HEIC of %d bytes could not be opened: code %d", os.path.getsize(path), code)
        raise CannotOpen("it could not be opened")


def _write_jpeg(path: str, jpeg_path: str) -> None:
    import pillow_heif  # lazy: only the process that opens the file loads the library
    from PIL import Image

    pillow_heif.register_heif_opener(thumbnails=False)
    with Image.open(path, formats=("HEIF",)) as photo:
        if photo.width * photo.height > MAX_PIXELS:
            raise SystemExit(f"{photo.width} x {photo.height} pixels are more than the photo reader accepts")
        # libheif turns the picture upright, and its EXIF then says so
        kept = {name: value for name in ("exif", "icc_profile", "xmp") if (value := photo.info.get(name))}
        if len(kept.get("xmp", b"")) > _MOST_XMP:
            del kept["xmp"]
        photo.convert("RGB").save(jpeg_path, "JPEG", quality=_QUALITY, **kept)


if __name__ == "__main__":
    background_jobs.stop_me_first()
    _write_jpeg(sys.argv[1], sys.argv[2])

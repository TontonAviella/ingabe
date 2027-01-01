"""What a model is shown of a document that a person adds: the rows of a spreadsheet, a photo, or the pages of a PDF.

The file is opened in a process of its own. It comes from outside, so it can be damaged, enormous or made to do harm: a
page with a million lines on it draws for minutes, a PNG of 0.6 MB took 1.5 GB of memory (measured 2026-12-22), and a
crash in PDFium, which is C++, ends the process it runs in. That process is stopped after LIMIT_S and is the first to go
when memory is short, and each worker of the app opens one file at a time. In a thread it could not be stopped, and each
such file would hold one of the threads that sign-in needs.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import sys
from typing import Any, Callable

from PIL import Image, ImageOps

from src.services import background_jobs
from src.time_limit import within

logger = logging.getLogger(__name__)

LIMIT_S = 45.0  # 20 scanned pages take about 3 s on a laptop; whoever adds a document waits 120 s, its reading included
WAIT_S = 15.0  # for the documents before it in this worker, one at a time
MAX_LETTERS = 400_000  # a hundred pages of small print
MAX_SHEET_ROWS = 400  # rows of a spreadsheet sent to the model
MAX_PDF_PAGES = 20  # a grainy scan of 20 pages, 11.6 MB, goes as 43 MB of pictures: Claude read it in 52 s (2026-12-22)
PAGE_PX = 2000  # long side of the picture of a page we make: small print on an A4 sheet stays readable
# The largest photo Claude takes: 10 MB as sent, which is a third more than the file, and 8,000 px a side.
MAX_PHOTO_BYTES = 10 * 1024 * 1024 * 3 // 4
MAX_PHOTO_PX = 8000
# What a photo is to be called, by what is in it (MPO: a JPEG with a second picture behind it, as some phones write).
# Claude refuses one that goes by another name, and saved photos often do: a WebP called .jpg.
_CALLED = {"JPEG": "image/jpeg", "MPO": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}

Parts = list[dict[str, Any]]  # of a message to the model


class CannotOpen(ValueError):
    """Why a document cannot be read, in words for the person who added it."""


def _text(words: str) -> dict[str, Any]:
    return {"type": "text", "text": words}


def _picture(content: bytes, called: str) -> dict[str, Any]:
    return {"type": "image_url", "image_url": {"url": f"data:{called};base64,{base64.b64encode(content).decode()}"}}


def _as_jpeg(picture: Image.Image) -> dict[str, Any]:
    out = io.BytesIO()
    picture.convert("RGB").save(out, "JPEG", quality=88)
    return _picture(out.getvalue(), "image/jpeg")


def _csv(content: bytes) -> Parts:
    # as text: a lab's file often opens with title lines of one cell, which a table reader refuses
    return [_rows(content.decode("utf-8-sig", errors="replace").splitlines()[:MAX_SHEET_ROWS])]


def _sheet(content: bytes) -> Parts:
    """A spreadsheet as plain rows of text (the model reads text, not .xlsx)."""
    import pandas as pd

    frame = pd.read_excel(io.BytesIO(content), header=None, dtype=str).head(MAX_SHEET_ROWS)
    return [_rows([" | ".join("" if pd.isna(v) else str(v) for v in row) for row in frame.itertuples(index=False)])]


def _rows(rows: list[str]) -> dict[str, Any]:
    return _text("Spreadsheet rows:\n" + "\n".join(rows))


def _photo(content: bytes) -> Parts:
    """A photo of a page as the person took it, or a smaller copy where Claude would refuse it (HTTP 400, 2026-12-22)."""
    try:
        with Image.open(io.BytesIO(content), formats=("JPEG", "PNG", "WEBP")) as photo:
            if len(content) <= MAX_PHOTO_BYTES and max(photo.size) <= MAX_PHOTO_PX:
                return [_picture(content, _CALLED[str(photo.format)])]
            photo.thumbnail((PAGE_PX, PAGE_PX), Image.Resampling.LANCZOS)
            # the copy keeps no note of how the phone was held, so it is turned upright here
            return [_as_jpeg(ImageOps.exif_transpose(photo))]
    except (OSError, Image.DecompressionBombError) as e:
        raise CannotOpen("This photo could not be opened; it may be damaged. Add it again, or take a new one.") from e


def _is_scan(page: Any) -> bool:
    """Whether a page of a PDF is a picture of a page: it holds text that is not drawn, which is how a scanner's app adds
    what it read, or pictures cover more than half of it."""
    from pypdfium2 import raw

    covered, (width, height) = 0.0, page.get_size()
    for held in page.get_objects(filter=[raw.FPDF_PAGEOBJ_TEXT, raw.FPDF_PAGEOBJ_IMAGE]):
        if held.type == raw.FPDF_PAGEOBJ_IMAGE:
            left, bottom, right, top = held.get_bounds()
            covered += (right - left) * (top - bottom)
        elif raw.FPDFTextObj_GetTextRenderMode(held) == raw.FPDF_TEXTRENDERMODE_INVISIBLE:
            return True
    return covered > width * height / 2


def _pdf(content: bytes) -> Parts:
    """A PDF page by page: the text the file holds, then a picture of the page. Not the file itself: Anthropic's
    OpenAI-compatible endpoint refuses one (HTTP 400, 2026-12-22). A scan holds no text, or text that a machine read off
    it, wrong where the scan is poor: the page says so (told nothing, Haiku 5.5 copied 8 of 8 such mistakes)."""
    import pypdfium2 as pdfium
    from pypdfium2.raw import FPDF_ERR_PASSWORD

    parts: Parts = []
    try:
        with pdfium.PdfDocument(content) as pdf:
            pdf.init_forms()  # without it, what someone typed into a form is not drawn
            if len(pdf) > MAX_PDF_PAGES:
                raise CannotOpen(f"This PDF has {len(pdf)} pages and at most {MAX_PDF_PAGES} can be read at once. "
                                 "Add the pages that matter as a smaller PDF.")
            for number, page in enumerate(pdf, 1):
                text, label = page.get_textpage().get_text_bounded().strip(), f"Page {number} of {len(pdf)}"
                if text and _is_scan(page):
                    label += ", a scan. A machine read this text off it, and may have misread it"
                parts.append(_text(f"{label}:" + (f"\n{text}" if text else "")))
                parts.append(_as_jpeg(page.render(scale=PAGE_PX / max(page.get_size())).to_pil()))
    except pdfium.PdfiumError as e:
        raise CannotOpen("This PDF is locked with a password. Save a copy without one and add that."
                         if e.err_code == FPDF_ERR_PASSWORD else
                         "This PDF could not be opened; it may be damaged. Save it again, or add photos of its pages."
                         ) from e
    return parts


_OPENERS: dict[str, Callable[[bytes], Parts]] = {"csv": _csv, "sheet": _sheet, "photo": _photo, "pdf": _pdf}


def _kind(filename: str, content_type: str) -> str:
    name = filename.lower()
    if name.endswith(".csv"):
        return "csv"
    if name.endswith((".xlsx", ".xls")):
        return "sheet"
    if content_type in _CALLED.values():
        return "photo"
    if content_type == "application/pdf" or name.endswith(".pdf"):
        return "pdf"
    raise CannotOpen("Add a PDF, a photo (JPEG, PNG) or a spreadsheet (xlsx, csv)")


def _open(content: bytes, kind: str) -> Parts:
    parts = _OPENERS[kind](content)
    if sum(len(part.get("text", "")) for part in parts) > MAX_LETTERS:
        raise CannotOpen("This document holds too much text to read at once. Add the part that matters as a smaller file.")
    return parts


_one_file = asyncio.Lock()


async def open_document(content: bytes, filename: str, content_type: str) -> Parts:
    """A document as the parts of a message to the model."""
    kind = _kind(filename, content_type)
    try:
        async with asyncio.timeout(WAIT_S):
            await _one_file.acquire()
    except TimeoutError:
        raise CannotOpen("Other documents are being opened first. Try again in a minute.") from None
    try:
        answer = json.loads(await _in_its_own_process(kind, content))
    finally:
        _one_file.release()
    if "refused" in answer:
        raise CannotOpen(answer["refused"])
    return answer["parts"]


async def _in_its_own_process(kind: str, content: bytes) -> bytes:
    process = await asyncio.create_subprocess_exec(sys.executable, "-m", __name__, kind,
                                                   stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    try:
        said, _ = await within(process.communicate(content), LIMIT_S)
    except TimeoutError:
        logger.warning("a document (%s, %d bytes) was not open after %.0f s; stopped", kind, len(content), LIMIT_S)
        raise CannotOpen("This file takes too long to open. Add photos of its pages instead.") from None
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode:  # its own words are in the log already
        logger.warning("a document (%s, %d bytes) could not be opened: code %d", kind, len(content), process.returncode)
        raise CannotOpen("This file could not be opened. Save it again, or add photos of its pages.")
    return said


if __name__ == "__main__":
    background_jobs.stop_me_first()
    try:
        answer: dict[str, Any] = {"parts": _open(sys.stdin.buffer.read(), sys.argv[1])}
    except CannotOpen as why:
        answer = {"refused": str(why)}
    json.dump(answer, sys.stdout)

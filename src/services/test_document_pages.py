"""A document that a person adds, opened in a process of its own: what a model is shown of it, and what is refused."""

from __future__ import annotations

import asyncio
import base64
import io
import signal

import pytest
from PIL import Image

from src.services import document_pages


def _opened(content: bytes, filename: str, content_type: str) -> document_pages.Parts:
    return asyncio.run(document_pages.open_document(content, filename, content_type))


def test_spreadsheets_are_sent_as_text_and_unknown_files_refused():
    import pandas as pd

    out = io.BytesIO()
    pd.DataFrame({"Block": ["A-01"], "Harvest (kg)": [210]}).to_excel(out, index=False)
    (part,) = _opened(out.getvalue(), "register.xlsx", "application/vnd.ms-excel")
    assert part["type"] == "text" and "A-01 | 210" in part["text"]
    with pytest.raises(ValueError):
        _opened(b"x", "notes.docx", "application/msword")


def test_a_csv_with_title_lines_above_its_table_is_read_as_text():
    content = b"Soil laboratory report\nLab: Example\nSample,Place,GPS,pH\nS1,North,\"-1.69677, 30.42697\",4.9\n"
    (part,) = _opened(content, "lab.csv", "text/csv")
    text = part["text"]
    assert text.splitlines()[1] == "Soil laboratory report" and '"-1.69677, 30.42697"' in text


def _pdf(*pages: str) -> bytes:
    """A PDF with one A4 page for each text, as a lab's software writes it: letters, not a picture of them."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objects = ["<</Type/Catalog/Pages 2 0 R>>", f"<</Type/Pages/Kids[{kids}]/Count {len(pages)}>>",
               "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    for i, text in enumerate(pages):
        drawn = f"BT /F1 14 Tf 40 780 Td ({text}) Tj ET"
        objects += [f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Resources<</Font<</F1 3 0 R>>>>/Contents {5 + 2 * i} 0 R>>",
                    f"<</Length {len(drawn)}>>\nstream\n{drawn}\nendstream"]
    return _pdf_file(objects)


def _typed_form(value: str) -> bytes:
    """A one-page form with `value` typed into its one field, and no drawn copy of it in the file."""
    return _pdf_file([
        "<</Type/Catalog/Pages 2 0 R/AcroForm<</Fields[5 0 R]/NeedAppearances true/DR<</Font<</F1 4 0 R>>>>>>>>",
        "<</Type/Pages/Kids[3 0 R]/Count 1>>", "<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Annots[5 0 R]>>",
        "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
        f"<</Type/Annot/Subtype/Widget/FT/Tx/T(ph)/V({value})/DA(/F1 40 Tf 0 g)/F 4/Rect[60 600 400 680]>>"])


def _pdf_file(objects: list[str]) -> bytes:
    out, starts = "%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        starts.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n"
    table = "".join(f"{at:010d} 00000 n \n" for at in starts)
    return (f"{out}xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}"
            f"trailer\n<</Size {len(objects) + 1}/Root 1 0 R>>\nstartxref\n{len(out)}\n%%EOF\n").encode()


def _scan(pages: int) -> bytes:
    """A PDF as a scanner writes it: pictures of pages, no letters."""
    out = io.BytesIO()
    first, *rest = [Image.new("RGB", (620, 877), "white") for _ in range(pages)]
    first.save(out, "PDF", save_all=True, append_images=rest)
    return out.getvalue()


def _scan_read_by_a_machine(text: str, kept: str) -> bytes:
    """A scan as scanners' apps write it: a picture of the page, and `text`, which was read off the picture. It is `kept`
    "undrawn" (3 Tr), "undrawn, the picture in a form" (a drawing of its own, made large from outside), or "underneath"
    the picture."""
    out = io.BytesIO()
    Image.new("L", (62, 88), 255).save(out, "JPEG")
    picture, words = out.getvalue().hex() + ">", f"/F1 14 Tf 40 780 Td ({text}) Tj ET"
    shown = "q 595 0 0 842 0 0 cm /Shown Do Q"
    page = f"BT {words} {shown}" if kept == "underneath" else f"{shown} BT 3 Tr {words}"
    return _pdf_file([
        "<</Type/Catalog/Pages 2 0 R>>", "<</Type/Pages/Kids[4 0 R]/Count 1>>", "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
        f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Resources<</Font<</F1 3 0 R>>"
        f"/XObject<</Shown {7 if 'form' in kept else 6} 0 R>>>>/Contents 5 0 R>>",
        f"<</Length {len(page)}>>\nstream\n{page}\nendstream",
        f"<</Type/XObject/Subtype/Image/Width 62/Height 88/ColorSpace/DeviceGray/BitsPerComponent 8"
        f"/Filter[/ASCIIHexDecode/DCTDecode]/Length {len(picture)}>>\nstream\n{picture}\nendstream",
        "<</Type/XObject/Subtype/Form/BBox[0 0 1 1]/Resources<</XObject<</Scan 6 0 R>>>>/Length 8>>\nstream\n/Scan Do\nendstream"])


def _locked(pdf: bytes) -> bytes:
    from pypdf import PdfReader, PdfWriter

    writer, out = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf))), io.BytesIO()
    writer.encrypt("secret", algorithm="RC4-128")
    writer.write(out)
    return out.getvalue()


def _shown(part: dict) -> Image.Image:
    """The picture of a page, as the model gets it."""
    header, data = part["image_url"]["url"].split(",")
    assert header == "data:image/jpeg;base64"
    return Image.open(io.BytesIO(base64.b64decode(data))).convert("L")


def _has_letters(page: Image.Image) -> bool:
    return sum(page.histogram()[:60]) > 0  # something almost black is drawn on it


def _photo_file(pixels, quality=75, held=1) -> bytes:
    out, exif = io.BytesIO(), Image.Exif()
    exif[0x0112] = held  # how the phone was held: 1 upright, 6 turned a quarter
    Image.fromarray(pixels).save(out, "JPEG", quality=quality, exif=exif)
    return out.getvalue()


def test_a_pdf_is_shown_page_by_page_as_pictures_with_the_text_the_file_holds():
    parts = _opened(_pdf("Sample S1 pH 5.2", "Sample S2 pH 5.8"), "report.pdf", "application/pdf")
    assert [p["type"] for p in parts] == ["text", "image_url", "text", "image_url"]
    assert "Page 1 of 2" in parts[0]["text"] and "Sample S1 pH 5.2" in parts[0]["text"]
    assert "Page 2 of 2" in parts[2]["text"] and "Sample S2 pH 5.8" in parts[2]["text"]
    assert max(_shown(parts[1]).size) == 2000 and _has_letters(_shown(parts[1]))


def test_a_scanned_pdf_is_shown_as_its_pictures():
    label, picture = _opened(_scan(1), "scan.PDF", "application/octet-stream")
    assert label == {"type": "text", "text": "Page 1 of 1:"} and not _has_letters(_shown(picture))  # a blank page


@pytest.mark.parametrize("kept", ["undrawn", "undrawn, the picture in a form", "underneath"])
def test_text_that_a_machine_read_off_a_scan_is_sent_as_such(kept):
    # Told nothing, Haiku 5.5 copied 8 of 8 misread numbers from such text where the scan was poor (2026-12-22).
    read, _ = _opened(_scan_read_by_a_machine("pH 5.43", kept), "scan.pdf", "application/pdf")
    assert read["text"] == "Page 1 of 1, a scan. A machine read this text off it, and may have misread it:\npH 5.43"


def test_typed_text_is_not_called_a_scan():
    typed, _ = _opened(_pdf("pH 5.48"), "report.pdf", "application/pdf")
    assert typed["text"] == "Page 1 of 1:\npH 5.48"


def test_what_someone_typed_into_a_pdf_form_is_on_its_picture():
    _, picture = _opened(_typed_form("5.2"), "form.pdf", "application/pdf")
    assert _has_letters(_shown(picture))


@pytest.mark.parametrize("content, said", [
    pytest.param(_locked(_pdf("pH 5.2")), "password", id="locked"),
    pytest.param(b"%PDF-1.4 cut off", "damaged", id="damaged"),
    pytest.param(_scan(21), "21 pages", id="too many pages"),
])
def test_a_pdf_that_cannot_be_read_is_refused_in_plain_words(content, said):
    with pytest.raises(ValueError, match=said) as refused:
        _opened(content, "report.pdf", "application/pdf")
    assert "pdfium" not in str(refused.value).lower()


@pytest.mark.parametrize("content", [b"not a picture", b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 9 9\n%%EOF\n"])
def test_a_photo_that_is_damaged_or_no_photo_is_refused_in_plain_words(content):
    with pytest.raises(document_pages.CannotOpen, match="could not be opened"):
        _opened(content, "page.jpg", "image/jpeg")


def test_a_file_that_ends_its_process_is_refused_in_plain_words():
    with pytest.raises(document_pages.CannotOpen, match="could not be opened") as refused:
        _opened(b"PK\x03\x04 cut off", "harvest.xlsx", "application/vnd.ms-excel")
    assert "zip" not in str(refused.value)


def test_a_document_with_more_text_than_anyone_would_read_is_refused():
    with pytest.raises(document_pages.CannotOpen, match="too much text"):
        _opened(b"1," * document_pages.MAX_LETTERS, "harvest.csv", "text/csv")


@pytest.fixture
def processes(monkeypatch):
    """The processes that opened a file; each starts only when the one before it has ended."""
    started, start = [], asyncio.create_subprocess_exec

    async def watched(*args, **kwargs):
        assert all(process.returncode is not None for process in started)
        started.append(await start(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(document_pages.asyncio, "create_subprocess_exec", watched)
    monkeypatch.setattr(document_pages, "_one_file", asyncio.Lock())  # a lock once waited for belongs to one event loop
    return started


def test_a_page_that_takes_too_long_to_draw_is_stopped_and_the_next_document_is_read(processes, monkeypatch):
    lines = _pdf_file(["<</Type/Catalog/Pages 2 0 R>>", "<</Type/Pages/Kids[3 0 R]/Count 1>>",
                       "<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Contents 4 0 R>>",
                       "<</Length 5700000>>\nstream\n" + "0 0 m 595 842 l S 0 842 m 595 0 l S \n\n" * 150_000 + "\nendstream"])
    with monkeypatch.context() as hurried:  # it would take most of a minute
        hurried.setattr(document_pages, "LIMIT_S", 1.0)
        with pytest.raises(document_pages.CannotOpen, match="too long to open"):
            _opened(lines, "map.pdf", "application/pdf")
    assert "pH 5.2" in _opened(_pdf("pH 5.2"), "report.pdf", "application/pdf")[0]["text"]
    assert [process.returncode for process in processes] == [-signal.SIGKILL, 0]


async def _both() -> list:
    return await asyncio.gather(*(document_pages.open_document(_pdf(text), "report.pdf", "application/pdf")
                                  for text in ("pH 5.2", "pH 5.8")), return_exceptions=True)


def test_one_file_is_opened_at_a_time(processes):
    assert ["pH 5.2" in parts[0]["text"] for parts in asyncio.run(_both())] == [True, False]
    assert len(processes) == 2  # and the second waited for the first (`processes` checks)


def test_a_document_does_not_wait_long_for_the_ones_before_it(processes, monkeypatch):
    monkeypatch.setattr(document_pages, "WAIT_S", 0.05)  # a process takes longer than that to start
    first, second = asyncio.run(_both())
    assert "pH 5.2" in first[0]["text"]
    assert isinstance(second, document_pages.CannotOpen) and "Try again in a minute" in str(second)
    assert "pH 5.8" in _opened(_pdf("pH 5.8"), "report.pdf", "application/pdf")[0]["text"]

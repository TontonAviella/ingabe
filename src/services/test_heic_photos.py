"""A HEIC photo as the JPEG Ingabe keeps: what is written in it goes with it, and a file made to do harm ends only the
process that opened it."""

import io
import sys

import pytest
from PIL import Image

from src.services import heic_photos
from src.services import photo_inspections as pi
from test_fixtures.drone_photos import drone_jpg, heic, phone_jpg

FARM = (-1.9441, 30.0619)


def _write(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


async def _kept(tmp_path, name, data):
    folder = tmp_path / "jpegs"
    folder.mkdir(exist_ok=True)
    return await pi.as_kept([(_write(tmp_path, name, data), name)], str(folder))


@pytest.mark.anyio
@pytest.mark.parametrize("name", ["IMG_0001.HEIC", "IMG_0001.heif", "from a chat.jpg"])
async def test_a_heic_is_kept_as_a_jpeg_with_all_that_is_written_in_it(tmp_path, name):
    taken = phone_jpg(*FARM, error_m=5.8, second=43)
    [(path, called)] = await _kept(tmp_path, name, heic(taken))
    photo = pi.read_photo(path, called)
    assert photo.filename == name and photo.extension == ".jpg"  # known by its own name, stored as what it is now
    assert (photo.lat, photo.lon) == pytest.approx(FARM, abs=1e-5)
    assert photo.position_error_m == pytest.approx(5.8)
    assert (photo.taken_at, photo.make, photo.model) == ("2026-10-09T09:30:43+02:00", "Apple", "iPhone 14")
    with Image.open(path) as jpeg:
        assert jpeg.format == "JPEG"
        assert photo.upright_size == jpeg.size == (48, 64)  # upright already: shown turned once, not twice


@pytest.mark.anyio
async def test_other_photos_are_kept_as_they_came(tmp_path):
    jpeg = phone_jpg(*FARM, error_m=5.8)
    [(path, name)] = await _kept(tmp_path, "IMG_0001.heic", jpeg)  # some phones call a JPEG that
    assert open(path, "rb").read() == jpeg
    assert pi.read_photo(path, name).extension == ".jpg"


@pytest.mark.anyio
@pytest.mark.parametrize("data", [b"\0\0\0\x18ftypheic" + b"\0" * 60, heic(drone_jpg())[:400], b"no photo"],
                         ids=["empty", "cut short", "no photo"])
async def test_one_that_cannot_be_opened_is_named(tmp_path, data):
    with pytest.raises(pi.UnreadablePhoto, match="IMG_0001.HEIC could not be read as a photo"):
        [(path, name)] = await _kept(tmp_path, "IMG_0001.HEIC", data)
        pi.read_photo(path, name)


@pytest.mark.anyio
async def test_one_with_more_pixels_than_a_photo_has_is_not_opened(tmp_path, monkeypatch):
    monkeypatch.setattr(heic_photos, "MAX_PIXELS", 64 * 48 - 1)
    with pytest.raises(SystemExit, match="more than the photo reader accepts"):
        heic_photos._write_jpeg(_write(tmp_path, "a.heic", heic(drone_jpg())), str(tmp_path / "a.jpg"))
    assert not (tmp_path / "a.jpg").exists()


def _instead(monkeypatch, tmp_path, script):
    """The process that opens a HEIC runs `script` instead."""
    python = tmp_path / "python"
    python.write_text(f"#!/bin/sh\n{script}\n")
    python.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(python))


@pytest.mark.anyio
async def test_the_process_that_opens_it_knows_none_of_our_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_API_KEY", "not for a photo")
    told = tmp_path / "told"
    _instead(monkeypatch, tmp_path, f"/usr/bin/env > '{told}'")
    await heic_photos.as_jpeg(_write(tmp_path, "a.heic", heic(drone_jpg())), str(tmp_path / "a.jpg"))
    names = {line.split("=")[0] for line in told.read_text().splitlines()}
    assert "PATH" in names
    assert names <= {*heic_photos._PATHS, "PWD", "SHLVL", "_", "OLDPWD"}  # the last four are the shell's own


@pytest.mark.anyio
async def test_one_that_takes_too_long_is_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(heic_photos, "LIMIT_S", 0.2)
    _instead(monkeypatch, tmp_path, "exec sleep 30")
    with pytest.raises(heic_photos.CannotOpen):
        await heic_photos.as_jpeg(_write(tmp_path, "a.heic", heic(drone_jpg())), str(tmp_path / "a.jpg"))


@pytest.mark.anyio
async def test_photos_that_would_fill_the_disk_as_jpegs_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(pi, "MAX_UNPACKED_BYTES", 100)
    with pytest.raises(pi.TooMuchRoom, match="Add fewer at a time"):
        await _kept(tmp_path, "a.heic", heic(drone_jpg()))


def test_only_a_heic_is_taken_for_one(tmp_path):
    avif = io.BytesIO()
    Image.new("RGB", (8, 8)).save(avif, "AVIF")
    given = {"heic": heic(drone_jpg()), "jpeg": drone_jpg(), "avif": avif.getvalue(), "short": b"ftyp"}
    assert [name for name, data in given.items() if heic_photos.is_heic(_write(tmp_path, name, data))] == ["heic"]

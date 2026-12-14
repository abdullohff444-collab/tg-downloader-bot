"""Service smoke tests: i18n, ffmpeg, PDF, images."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

import config
from services import ffmpeg, files, image, pdf

LOCALES = Path(__file__).resolve().parent.parent / "locales"


def test_locales_have_same_keys() -> None:
    base = json.loads((LOCALES / "ru.json").read_text(encoding="utf-8"))
    for lang in ("en", "uz"):
        data = json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))
        assert set(base) == set(data), lang
        assert all(value.strip() for value in data.values())


def test_pdf_merge_split_compress(tmp_path: Path) -> None:
    from pypdf import PdfReader, PdfWriter

    paths = []
    for index in range(2):
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        path = tmp_path / f"{index}.pdf"
        with path.open("wb") as fh:
            writer.write(fh)
        paths.append(path)

    merged = pdf.merge(paths, tmp_path / "merged.pdf")
    assert len(PdfReader(str(merged)).pages) == 2
    assert pdf.parse_page_ranges("1-2,2", 2) == [0, 1]
    parts = pdf.split(merged, [1], tmp_path)
    assert len(parts) == 1
    compressed = pdf.compress(merged, tmp_path / "compressed.pdf")
    assert compressed.is_file()


def test_zip(tmp_path: Path) -> None:
    source = tmp_path / "a.txt"
    source.write_text("hello", encoding="utf-8")
    archive = files.make_zip([source], tmp_path / "a.zip")
    assert archive.stat().st_size > 0


def _tone(tmp_path: Path) -> Path:
    source = tmp_path / "tone.mp3"
    subprocess.run(
        [
            config.FFMPEG,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-ac",
            "2",
            str(source),
        ],
        capture_output=True,
        check=True,
    )
    return source


def test_audio_tools(tmp_path: Path) -> None:
    source = _tone(tmp_path)
    info = ffmpeg.probe(source)
    assert info["has_audio"]
    wav = ffmpeg.convert_audio(source, tmp_path / "out.wav", "wav")
    assert wav.stat().st_size > 1000
    edited = ffmpeg.edit_audio(source, tmp_path / "edit.mp3", 1.5, 3, 0.2, 1.8)
    assert edited.stat().st_size > 1000
    vocal = ffmpeg.vocal_remove(source, tmp_path / "vocal.mp3")
    assert vocal.stat().st_size > 1000
    clean = ffmpeg.clean_audio(source, tmp_path / "clean.mp3")
    assert clean.stat().st_size > 1000


def test_images(tmp_path: Path) -> None:
    paths = []
    for index, color in enumerate(("red", "green", "blue")):
        path = tmp_path / f"{index}.jpg"
        img = Image.new("RGB", (400, 300), color)
        ImageDraw.Draw(img).text((20, 20), f"photo {index}", fill="white")
        img.save(path)
        paths.append(path)

    thumb = image.make_thumbnail(paths[0], "Test title", tmp_path)
    assert Image.open(thumb).size == (1280, 720)
    enhanced = image.enhance_photo(paths[1], tmp_path)
    assert Image.open(enhanced).size == (800, 600)
    collage = image.make_collage(paths, tmp_path)
    assert Image.open(collage).size[0] > 800


def test_qr(tmp_path: Path) -> None:
    pytest.importorskip("qrcode")
    from qrcode import QRCode

    qr = QRCode(border=2, box_size=8)
    qr.add_data("https://example.com")
    qr.make(fit=True)
    out = tmp_path / "qr.png"
    qr.make_image().save(out)
    assert out.stat().st_size > 100

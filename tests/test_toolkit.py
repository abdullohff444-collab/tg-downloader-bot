"""Tests for the local toolbox operations and menu/locale wiring."""

from __future__ import annotations

import json
import wave
from pathlib import Path

import pytest
from PIL import Image

import config
from keyboards import main as kb
from services import files, toolkit_ops as ops
from utils import navigation

ROOT = Path(__file__).resolve().parent.parent


def _write_wav(path: Path, seconds: float = 0.2) -> Path:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(b"\x00\x00" * int(8000 * seconds))
    return path


def _make_audio(tmp_path: Path, name: str = "tone.mp3") -> Path:
    """Make a tiny real MP3 with ffmpeg; skip when no encoder is available."""
    target = tmp_path / name
    try:
        from services import ffmpeg as ff

        ff._run(["-f", "lavfi", "-i", "sine=frequency=440:duration=0.3", "-codec:a", "libmp3lame", str(target)])
    except Exception:  # noqa: BLE001
        pytest.skip("ffmpeg mp3 encoder unavailable")
    if not target.is_file() or target.stat().st_size == 0:
        pytest.skip("ffmpeg mp3 encoder unavailable")
    return target


# ------------------------------------------------------------------ files


def test_file_hash_and_info(tmp_path: Path) -> None:
    path = tmp_path / "hello.txt"
    path.write_text("hello world\nsecond line\n", encoding="utf-8")
    digest = ops.file_hash(path)
    import hashlib

    data = path.read_bytes()
    assert digest["sha256"] == hashlib.sha256(data).hexdigest()
    assert digest["md5"] == hashlib.md5(data).hexdigest()
    assert digest["size"] == len(data)
    info = ops.file_info(path)
    assert info["binary"] is False and info["lines"] == 2 and info["extension"] == "txt"
    binary = tmp_path / "blob.bin"
    binary.write_bytes(b"\x00\x01\x02\xff" * 8)
    assert ops.file_info(binary)["binary"] is True


def test_archive_unpack_roundtrip(tmp_path: Path) -> None:
    import zipfile

    src = tmp_path / "src.zip"
    with zipfile.ZipFile(src, "w") as zf:
        zf.writestr("a.txt", "alpha")
        zf.writestr("sub/b.txt", "beta")
    outdir = tmp_path / "out"
    outdir.mkdir()
    result = ops.archive_unpack(src, outdir)
    assert result["count"] == 2 and result["bytes"] == 9
    with zipfile.ZipFile(result["path"]) as zf:
        assert sorted(zf.namelist()) == ["a.txt", "sub/b.txt"]
        assert zf.read("sub/b.txt") == b"beta"


def test_archive_unpack_rejects_traversal_and_links(tmp_path: Path) -> None:
    import io
    import tarfile
    import zipfile

    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("../evil.txt", "boom")
    outdir = tmp_path / "out"
    outdir.mkdir()
    with pytest.raises(ops.ToolkitError) as err:
        ops.archive_unpack(bad, outdir)
    assert err.value.code == "unsafe"
    assert not (tmp_path / "evil.txt").exists()

    tar_path = tmp_path / "link.tar"
    with tarfile.open(tar_path, "w") as tf:
        info = tarfile.TarInfo("link")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tf.addfile(info)
    with pytest.raises(ops.ToolkitError) as err:
        ops.archive_unpack(tar_path, outdir)
    assert err.value.code == "unsafe"

    empty = tmp_path / "empty.zip"
    with zipfile.ZipFile(empty, "w"):
        pass
    with pytest.raises(ops.ToolkitError) as err:
        ops.archive_unpack(empty, outdir)
    assert err.value.code == "empty"

    garbage = tmp_path / "garbage.bin"
    garbage.write_bytes(io.BytesIO(b"not an archive").read())
    with pytest.raises(ops.ToolkitError):
        ops.archive_unpack(garbage, outdir)


# ----------------------------------------------------------------- images


def _make_png(path: Path, size=(640, 360), alpha: bool = False) -> Path:
    mode = "RGBA" if alpha else "RGB"
    color = (40, 120, 200, 128) if alpha else (40, 120, 200)
    Image.new(mode, size, color).save(path, "PNG")
    return path


def test_image_compress_webp_resize(tmp_path: Path) -> None:
    src = _make_png(tmp_path / "in.png", (2400, 1200), alpha=True)
    out1 = tmp_path / "o1"
    out2 = tmp_path / "o2"
    out3 = tmp_path / "o3"
    for folder in (out1, out2, out3):
        folder.mkdir()
    compressed = ops.compress_image(src, out1)
    assert compressed["path"].name == "compressed.jpg"
    with Image.open(compressed["path"]) as img:
        assert img.format == "JPEG" and max(img.size) <= 1920
    webp = ops.image_to_webp(src, out2)
    with Image.open(webp["path"]) as img:
        assert img.format == "WEBP" and img.size == (2400, 1200)
    width, height = ops.parse_size("800")
    resized = ops.resize_image(src, out3, width, height)
    with Image.open(resized["path"]) as img:
        assert img.size == (800, 400) and img.format == "PNG"


def test_parse_size_validation() -> None:
    assert ops.parse_size("1280") == (1280, None)
    assert ops.parse_size("1280x720") == (1280, 720)
    assert ops.parse_size("800*600") == (800, 600)
    for bad in ("", "abc", "5", "9999", "1280x", "-100", "1280x9999"):
        with pytest.raises(ops.ToolkitError) as err:
            ops.parse_size(bad)
        assert err.value.code == "bad_input"


# -------------------------------------------------------------- documents


def test_docx_pdf_text_roundtrip(tmp_path: Path) -> None:
    import zipfile

    docx = tmp_path / "doc.docx"
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>Привет мир</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>Second line</w:t></w:r></w:p></w:body></w:document>"
    )
    with zipfile.ZipFile(docx, "w") as zf:
        zf.writestr("word/document.xml", xml)
    outdir = tmp_path / "out"
    outdir.mkdir()
    result = ops.docx_to_text(docx, outdir)
    assert result["path"].suffix == ".txt"
    assert "Привет мир" in result["path"].read_text(encoding="utf-8")

    txt = tmp_path / "note.txt"
    txt.write_text("Hello PDF\n" + ("длинная строка текста " * 30) + "\n", encoding="utf-8")
    pdf_out = tmp_path / "pdfout"
    pdf_out.mkdir()
    made = ops.txt_to_pdf(txt, pdf_out)
    assert made["path"].read_bytes().startswith(b"%PDF")
    from pypdf import PdfReader

    extracted = "\n".join(page.extract_text() or "" for page in PdfReader(str(made["path"])).pages)
    assert "Hello PDF" in extracted

    # The text layer of the generated PDF is readable back through our PDF tool.
    back_dir = tmp_path / "back"
    back_dir.mkdir()
    back = ops.pdf_to_text(made["path"], back_dir)
    assert "Hello PDF" in back["path"].read_text(encoding="utf-8")


def test_pdf_to_text_bad_file(tmp_path: Path) -> None:
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    out = tmp_path / "o"
    out.mkdir()
    with pytest.raises(ops.ToolkitError) as err:
        ops.pdf_to_text(bad, out)
    assert err.value.code == "unsupported"


# ------------------------------------------------------------------- data


def test_csv_xlsx_roundtrip(tmp_path: Path) -> None:
    csv_path = tmp_path / "table.csv"
    csv_path.write_text("name;city\nАлиса;Москва\nBob;Berlin\n", encoding="utf-8")
    out = tmp_path / "x"
    out.mkdir()
    made = ops.csv_to_xlsx(csv_path, out)
    assert made["rows"] == 3 and made["path"].suffix == ".xlsx"
    from openpyxl import load_workbook

    wb = load_workbook(made["path"])
    sheet = wb.worksheets[0]
    assert [cell.value for cell in sheet[2]] == ["Алиса", "Москва"]
    wb.close()
    out2 = tmp_path / "c"
    out2.mkdir()
    back = ops.xlsx_to_csv(made["path"], out2)
    text = back["path"].read_text(encoding="utf-8-sig")
    assert "Алиса,Москва" in text and "Bob,Berlin" in text


def test_csv_and_xlsx_errors(tmp_path: Path) -> None:
    out = tmp_path / "o"
    out.mkdir()
    empty = tmp_path / "empty.csv"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(ops.ToolkitError) as err:
        ops.csv_to_xlsx(empty, out)
    assert err.value.code == "empty"
    bad = tmp_path / "bad.xlsx"
    bad.write_bytes(b"nope")
    with pytest.raises(ops.ToolkitError) as err:
        ops.xlsx_to_csv(bad, out)
    assert err.value.code == "unsupported"


def test_format_json() -> None:
    assert ops.format_json('{"b":1,"a":[1,2]}') == '{\n  "b": 1,\n  "a": [\n    1,\n    2\n  ]\n}'
    with pytest.raises(ops.ToolkitError) as err:
        ops.format_json('{"a":}')
    assert err.value.code == "invalid_json" and "line" in str(err.value)
    with pytest.raises(ops.ToolkitError) as err:
        ops.format_json("   ")
    assert err.value.code == "empty"


# ----------------------------------------------------------- audio metadata


def test_audio_tags_and_edit(tmp_path: Path) -> None:
    pytest.importorskip("mutagen")
    # A plain WAV without tag chunks still yields a readable (empty) tag view.
    plain_wav = _write_wav(tmp_path / "plain.wav")
    plain_view = ops.audio_tags(plain_wav)
    assert plain_view["title"] == "" and plain_view["size"] > 0
    wav = _make_audio(tmp_path)
    import mutagen

    audio = mutagen.File(wav, easy=True)
    assert audio is not None
    if audio.tags is None:
        audio.add_tags()
    audio["title"] = ["Old title"]
    audio.save()
    view = ops.audio_tags(wav)
    assert view["title"] == "Old title" and view["duration"] > 0 and view["bitrate"] > 0

    tags = ops.parse_tag_spec("New Title | Artist | Album")
    out = tmp_path / "o"
    out.mkdir()
    result = ops.audio_set_tags(wav, out, tags)
    again = ops.audio_tags(result["path"])
    assert again["title"] == "New Title" and again["artist"] == "Artist" and again["album"] == "Album"
    # The original file is untouched (output is a copy).
    assert ops.audio_tags(wav)["title"] == "Old title"


def test_parse_tag_spec_validation() -> None:
    assert ops.parse_tag_spec("A | B | C") == {"title": "A", "artist": "B", "album": "C"}
    assert ops.parse_tag_spec("Only title") == {"title": "Only title", "artist": "", "album": ""}
    for bad in ("", "   ", "a|b|c|d", "| |"):
        with pytest.raises(ops.ToolkitError) as err:
            ops.parse_tag_spec(bad)
        assert err.value.code == "bad_input"


def test_audio_cover_extract_and_missing(tmp_path: Path) -> None:
    pytest.importorskip("mutagen")
    pytest.importorskip("PIL")
    from PIL import Image as PILImage

    wav = _write_wav(tmp_path / "cover.wav")
    out = tmp_path / "o"
    out.mkdir()
    with pytest.raises(ops.ToolkitError) as err:
        ops.audio_cover(wav, out)
    assert err.value.code == "no_cover"
    # Build an MP3 with embedded cover art.
    mp3 = _make_audio(tmp_path, "song.mp3")
    cover = tmp_path / "art.jpg"
    PILImage.new("RGB", (64, 64), (200, 30, 30)).save(cover, "JPEG")
    from mutagen.id3 import APIC, ID3

    id3 = ID3()
    id3.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=cover.read_bytes()))
    id3.save(mp3)
    out2 = tmp_path / "o2"
    out2.mkdir()
    result = ops.audio_cover(mp3, out2)
    assert result["path"].suffix == ".jpg" and result["size"] == (64, 64)
    view = ops.audio_tags(mp3)
    assert view["has_cover"] is True and view["duration"] > 0


# ------------------------------------------------------------------- text


def test_text_tools() -> None:
    result = ops.generate_password("20")
    assert len(result["password"]) == 20 and result["symbols"] is True
    assert any(ch.isdigit() for ch in result["password"])
    assert any(ch in "!@#$%^&*-_=+?" for ch in result["password"])
    simple = ops.generate_password("12 simple")
    assert len(simple["password"]) == 12 and simple["symbols"] is False
    assert ops.generate_password("")["length"] == 16
    for bad in ("7", "129", "abc", "20 weird"):
        with pytest.raises(ops.ToolkitError):
            ops.generate_password(bad)
    # Randomness: two generations differ.
    assert ops.generate_password("32")["password"] != ops.generate_password("32")["password"]

    encoded = ops.base64_encode("Привет, мир!")
    assert ops.base64_decode(encoded) == "Привет, мир!"
    assert ops.base64_decode("aGVs\nbG8=") == "hello"
    with pytest.raises(ops.ToolkitError) as err:
        ops.base64_decode("@@@")
    assert err.value.code == "invalid_base64"
    with pytest.raises(ops.ToolkitError) as err:
        ops.base64_encode("   ")
    assert err.value.code == "empty"

    stats = ops.text_stats("Hello world. This is a test!\nSecond line?")
    assert stats["words"] == 8 and stats["lines"] == 2
    assert stats["sentences"] == 3 and stats["chars"] == len("Hello world. This is a test!\nSecond line?")
    with pytest.raises(ops.ToolkitError):
        ops.text_stats("  ")


# ----------------------------------------------------- menu / locale wiring


def test_every_menu_tool_is_fully_wired() -> None:
    from handlers import common, toolkit

    ru = json.loads((ROOT / "locales" / "ru.json").read_text(encoding="utf-8"))
    en = json.loads((ROOT / "locales" / "en.json").read_text(encoding="utf-8"))
    uz = json.loads((ROOT / "locales" / "uz.json").read_text(encoding="utf-8"))
    assert set(ru) == set(en) == set(uz)

    for category, keys in kb.TOOLS.items():
        category_key = f"cat_{category}"
        assert category_key in ru, category_key
        assert category in dict(kb.CATEGORIES)
        for tool in keys:
            assert navigation.TOOL_CATEGORY.get(tool) == category, tool
            assert navigation.is_repeatable(tool) or tool in {"assistant", "music_find", "video_download", "movie"}, tool
            assert f"tool_{tool}" in ru, f"tool_{tool}"
            assert common.PROMPT_KEYS.get(tool, "st_working") in ru, tool

    for tool, prompt_key in toolkit.PROMPTS.items():
        assert common.PROMPT_KEYS.get(tool) == prompt_key, tool
        assert prompt_key in ru, prompt_key
    for name in (
        "e_tk_bad_input",
        "e_tk_unsupported",
        "e_tk_missing_lib",
        "e_tk_no_cover",
        "e_tk_unsafe",
        "e_tk_empty",
        "e_tk_invalid_json",
        "e_tk_invalid_base64",
        "e_tk_media_error",
    ):
        assert name in ru and name in en and name in uz, name
    # Every tool button fits Telegram's 64-byte callback_data limit.
    for keys in kb.TOOLS.values():
        for tool in keys:
            assert len(f"t:{tool}".encode()) <= 64


def test_toolkit_categories_in_main_menu() -> None:
    markup = kb.main_menu("ru")
    callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
    for category in ("video", "music", "images", "docs", "files", "data", "audio", "productivity", "extra"):
        assert f"c:{category}" in callbacks
    files_menu = kb.category_menu("files", "ru")
    data = [b.callback_data for row in files_menu.inline_keyboard for b in row]
    assert "t:file_hash" in data and "t:archive_unpack" in data
    assert "m" in data


def test_toolkit_temp_cleanup_and_limits(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(config, "TEMP_ROOT", tmp_path)
    folder = files.temp_dir("mh-tool-")
    assert folder.parent == tmp_path
    files.cleanup(folder)
    assert not folder.exists()

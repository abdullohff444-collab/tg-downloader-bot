"""Temporary files and Telegram download/send helpers."""

from __future__ import annotations

import shutil
import tempfile
import zipfile
from pathlib import Path

import config
from telegram.error import TelegramError
from utils.validators import safe_filename, suffix_for_document


class FileTooBig(RuntimeError):
    pass


class NoFile(RuntimeError):
    pass


def temp_dir(prefix: str = "mh-") -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix, dir=str(config.TEMP_ROOT)))


def cleanup(path: Path | None) -> None:
    if path:
        shutil.rmtree(path, ignore_errors=True)


def media_size(media) -> int:
    return int(getattr(media, "file_size", 0) or 0)


async def download_media(media, outdir: Path, filename: str | None = None) -> Path:
    """Download a Telegram media object into outdir, enforcing the 20 MB cap."""
    size = media_size(media)
    if size and size > config.MAX_INPUT_BYTES:
        raise FileTooBig
    if filename is None:
        suffix = suffix_for_document(media) if hasattr(media, "file_name") else ""
        filename = safe_filename(getattr(media, "file_name", "") or "input") + suffix
    path = outdir / safe_filename(filename)
    tg_file = await media.get_file()
    if int(getattr(tg_file, "file_size", 0) or 0) > config.MAX_INPUT_BYTES:
        raise FileTooBig
    try:
        await tg_file.download_to_drive(
            path, read_timeout=120, write_timeout=120
        )
    except TelegramError as exc:
        raise NoFile(str(exc)) from exc
    if not path.is_file() or path.stat().st_size == 0:
        raise NoFile("empty file")
    return path


async def download_photo(message, outdir: Path) -> Path:
    photo = message.photo[-1]
    if media_size(photo) > config.MAX_INPUT_BYTES:
        raise FileTooBig
    path = outdir / "photo.jpg"
    tg_file = await photo.get_file()
    await tg_file.download_to_drive(path, read_timeout=120, write_timeout=120)
    if not path.is_file():
        raise NoFile("empty photo")
    return path


def make_zip(paths: list[Path], out: Path) -> Path:
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in paths:
            if path.is_file():
                zf.write(path, arcname=safe_filename(path.name))
    return out

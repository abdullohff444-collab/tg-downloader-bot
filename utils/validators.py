"""Input validation and small shared helpers."""

from __future__ import annotations

import ipaddress
import re
import socket
from pathlib import Path
from urllib.parse import urlsplit

URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
SAFE_NAME_RE = re.compile(r"[^\w\-. ()\[\]]+", re.UNICODE)

_BAD_HOSTS = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "metadata",
}

_BAD_PORTS = {22, 23, 25, 53, 110, 143, 445, 3306, 5432, 6379, 27017}


class ValidationError(ValueError):
    """A user-facing validation problem."""


def extract_url(text: str) -> str | None:
    match = URL_RE.search(text or "")
    return match.group(0).rstrip(").,;!?]}\"'") if match else None


def safe_filename(name: str, fallback: str = "file") -> str:
    name = SAFE_NAME_RE.sub("_", name or "").strip().strip(".")
    if not name:
        name = fallback
    return name[:90]


def human_size(size: int | float) -> str:
    size = float(size)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if size < 1024 or unit == "ГБ":
            return f"{size:.1f} {unit}" if unit != "Б" else f"{int(size)} Б"
        size /= 1024
    return f"{size:.1f} ГБ"


def truncate(text: str, limit: int, suffix: str = "…") -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[: max(0, limit - len(suffix))] + suffix


def parse_timestamp(value: str) -> float:
    """Parse 12, 1:05, 01:02:03 or 90.5 into seconds."""
    value = (value or "").strip().replace(",", ".")
    if not value:
        raise ValidationError("Пустое время")
    parts = value.split(":")
    if len(parts) > 3:
        raise ValidationError("Неверный формат времени")
    try:
        numbers = [float(p) for p in parts]
    except ValueError as exc:
        raise ValidationError("Неверный формат времени") from exc
    seconds = 0.0
    for number in numbers:
        seconds = seconds * 60 + number
    if seconds < 0:
        raise ValidationError("Время не может быть отрицательным")
    return seconds


def _ip_is_public(ip: ipaddress._BaseAddress) -> bool:
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_public_url(url: str) -> str:
    """Reject SSRF-prone URLs. Blocks private ranges, credentials and odd ports.

    DNS resolution is done here, so call this from a worker thread.
    """
    url = (url or "").strip()
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        raise ValidationError("Нужна ссылка http:// или https://")
    if parts.username or parts.password:
        raise ValidationError("Ссылки с логином/паролем не поддерживаются")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise ValidationError("В ссылке нет домена")
    if host in _BAD_HOSTS or host.endswith(".local") or host.endswith(".internal"):
        raise ValidationError("Этот адрес запрещён")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if port in _BAD_PORTS:
        raise ValidationError("Этот порт запрещён")

    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise ValidationError("Не удалось найти домен") from exc
    if not infos:
        raise ValidationError("Не удалось найти домен")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not _ip_is_public(ip):
            raise ValidationError("Ссылка ведёт на внутренний адрес")
    return url


def looks_like_audio_document(document) -> bool:
    mime = (getattr(document, "mime_type", "") or "").lower()
    name = (getattr(document, "file_name", "") or "").lower()
    if mime.startswith("audio/"):
        return True
    return name.endswith((".mp3", ".wav", ".flac", ".ogg", ".oga", ".m4a", ".aac", ".opus"))


def looks_like_image_document(document) -> bool:
    mime = (getattr(document, "mime_type", "") or "").lower()
    name = (getattr(document, "file_name", "") or "").lower()
    return mime.startswith("image/") or name.endswith(
        (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff")
    )


def looks_like_video_document(document) -> bool:
    mime = (getattr(document, "mime_type", "") or "").lower()
    name = (getattr(document, "file_name", "") or "").lower()
    return mime.startswith("video/") or name.endswith(
        (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v")
    )


def is_pdf_document(document) -> bool:
    mime = (getattr(document, "mime_type", "") or "").lower()
    name = (getattr(document, "file_name", "") or "").lower()
    return mime == "application/pdf" or name.endswith(".pdf")


def suffix_for_document(document) -> str:
    name = getattr(document, "file_name", "") or ""
    suffix = Path(name).suffix.lower()
    if suffix and len(suffix) <= 8:
        return suffix
    mime = (getattr(document, "mime_type", "") or "").lower()
    mapping = {
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "audio/mpeg": ".mp3",
        "audio/mp4": ".m4a",
        "audio/ogg": ".ogg",
        "audio/wav": ".wav",
        "audio/x-wav": ".wav",
        "audio/flac": ".flac",
        "video/mp4": ".mp4",
        "video/quicktime": ".mov",
        "video/webm": ".webm",
        "application/pdf": ".pdf",
    }
    return mapping.get(mime, ".bin")

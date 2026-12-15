"""Central configuration for Media Hub 2.0.

All secrets come from environment variables (or a local .env file). Nothing
sensitive is hard-coded here.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from imageio_ffmpeg import get_ffmpeg_exe

BASE_DIR = Path(__file__).resolve().parent


def load_dotenv(path: Path | None = None) -> None:
    """Tiny .env reader: KEY=VALUE, ignores blanks and # comments."""
    env_path = path or (BASE_DIR / ".env")
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'\"")
        if key:
            os.environ.setdefault(key, value)


load_dotenv()

DATA_DIR = Path(os.environ.get("DATA_DIR", str(BASE_DIR / "data"))).expanduser()
DB_PATH = Path(
    os.environ.get("DATABASE_PATH", str(DATA_DIR / "media_hub.db"))
).expanduser()
TEMP_ROOT = Path(tempfile.gettempdir())

FFMPEG = get_ffmpeg_exe()

# Telegram Bot API: getFile is limited to 20 MB for bots, uploads to 50 MB.
MAX_INPUT_BYTES = min(
    int(os.environ.get("MAX_INPUT_MB", "20")), 20
) * 1024 * 1024
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_TOTAL_BYTES = 40 * 1024 * 1024

MAX_MEDIA_SECONDS = int(os.environ.get("MAX_MEDIA_SECONDS", "300"))
MAX_IMAGE_SIDE = int(os.environ.get("MAX_IMAGE_SIDE", "3000"))

DOWNLOAD_TIMEOUT = int(os.environ.get("DOWNLOAD_TIMEOUT", "900"))
FFMPEG_TIMEOUT = int(os.environ.get("FFMPEG_TIMEOUT", "240"))
AI_TIMEOUT = int(os.environ.get("AI_TIMEOUT", "120"))

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = (
    os.environ.get("GEMINI_MODEL", "gemini-3-flash-preview").strip()
    or "gemini-3-flash-preview"
)

REMBG_MODEL = os.environ.get("REMBG_MODEL", "u2netp").strip() or "u2netp"
SAFE_BROWSING_KEY = os.environ.get("SAFE_BROWSING_KEY", "").strip()
# Optional free Genius API client token (https://genius.com/api-clients).
GENIUS_TOKEN = os.environ.get("GENIUS_TOKEN", "").strip()

_admin = os.environ.get("ADMIN_ID", "").strip()
ADMIN_ID = int(_admin) if _admin.isdigit() else None
# The owner is configured only through the environment. OWNER_ID is the
# primary setting; ADMIN_ID stays supported as a backwards-compatible fallback.
_owner = os.environ.get("OWNER_ID", "").strip()
OWNER_ID = int(_owner) if _owner.isdigit() else ADMIN_ID
OWNER_ID_SOURCE = "OWNER_ID" if _owner.isdigit() else ("ADMIN_ID" if ADMIN_ID is not None else "")

# Rate limits: (requests, window seconds).
RATE_LIMITS = {
    "light": (20, 60),
    "heavy": (5, 60),
    "ai": (10, 60),
    "admin": (60, 60),
}

LANGUAGES = ("ru", "en", "uz")
DEFAULT_LANGUAGE = "ru"

# Feature flags let the bot stay usable if an optional dependency is missing.
ENABLE_REMBG = os.environ.get("ENABLE_REMBG", "1").strip() not in {"0", "false", "no"}


def language_from_telegram(code: str | None) -> str:
    code = (code or "").lower()
    if code.startswith("uz"):
        return "uz"
    if code.startswith("en"):
        return "en"
    return DEFAULT_LANGUAGE

"""Logging with secret redaction."""

from __future__ import annotations

import logging
import re
import sys

_SECRET_PATTERNS = (
    re.compile(r"(bot\d+:)[A-Za-z0-9_-]{20,}"),
    re.compile(r"(key=)[A-Za-z0-9._-]{10,}"),
    re.compile(r"(Bearer\s+)[A-Za-z0-9._-]{10,}"),
    re.compile(r"(TELEGRAM_BOT_TOKEN=)[^\s]+"),
    re.compile(r"(GEMINI_API_KEY=)[^\s]+"),
)


class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - never break logging
            return True
        for pattern in _SECRET_PATTERNS:
            message = pattern.sub(r"\1***", message)
        record.msg = message
        record.args = ()
        return True


def setup_logging(level: int = logging.INFO) -> None:
    if sys.stdout:
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - non-fatal on old consoles
            pass
    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        level=level,
    )
    redact = RedactFilter()
    for handler in logging.getLogger().handlers:
        handler.addFilter(redact)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

"""Broadcast delivery loop (text or photo + text), independent of handlers."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError

log = logging.getLogger("media-hub.broadcast")

MAX_TEXT = 3000
MAX_PHOTO_CAPTION = 1024
_running = False


def is_running() -> bool:
    return _running


def set_running(value: bool) -> None:
    global _running
    _running = bool(value)


def _retry_seconds(exc: RetryAfter) -> int:
    value = getattr(exc, "retry_after", 1)
    if hasattr(value, "total_seconds"):
        value = value.total_seconds()
    try:
        return max(1, min(30, int(value)))
    except (TypeError, ValueError):
        return 1


async def _send_one(bot, chat_id: int, text: str, photo: Path | None) -> None:
    if photo is not None:
        with photo.open("rb") as fh:
            await bot.send_photo(chat_id=chat_id, photo=fh, caption=text)
    else:
        await bot.send_message(chat_id=chat_id, text=text)


async def deliver_broadcast(
    bot,
    recipients: list[int],
    text: str,
    photo: Path | None = None,
    progress=None,
    delay: float = 0.05,
) -> dict:
    """Send a message to every recipient and classify each outcome.

    progress(done, stats) is awaited after each recipient (the caller throttles
    UI updates if needed).
    """
    stats = {"total": len(recipients), "sent": 0, "blocked": 0, "unreachable": 0, "failed": 0}
    for index, chat_id in enumerate(recipients, start=1):
        try:
            try:
                await _send_one(bot, int(chat_id), text, photo)
            except RetryAfter as exc:
                await asyncio.sleep(_retry_seconds(exc))
                await _send_one(bot, int(chat_id), text, photo)
            stats["sent"] += 1
        except Forbidden:
            stats["blocked"] += 1
        except BadRequest as exc:
            reason = str(exc).lower()
            if "blocked" in reason:
                stats["blocked"] += 1
            elif "chat not found" in reason or "user is deactivated" in reason or "not found" in reason:
                stats["unreachable"] += 1
            else:
                stats["failed"] += 1
                log.warning("broadcast to %s failed: %s", chat_id, str(exc)[:200])
        except TelegramError as exc:
            stats["failed"] += 1
            log.warning("broadcast to %s failed: %s", chat_id, str(exc)[:200])
        except Exception:  # noqa: BLE001 - one bad recipient must not stop the rest
            stats["failed"] += 1
            log.exception("broadcast to %s crashed", chat_id)
        if delay:
            await asyncio.sleep(delay)
        if progress is not None:
            try:
                await progress(index, stats)
            except Exception:  # noqa: BLE001 - progress UI must not break sending
                log.exception("broadcast progress update failed")
    return stats

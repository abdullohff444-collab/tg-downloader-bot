"""Shared handler helpers: users, limits, replies, history."""

from __future__ import annotations

import asyncio
import html
import logging
from pathlib import Path

from telegram import LinkPreviewOptions
from telegram.constants import ParseMode
from telegram.error import TelegramError

import config
from database import events, history, states, users
from services import ai
from utils import navigation
from utils.i18n import t
from utils.rate_limit import LIMITER

log = logging.getLogger("media-hub")


def lang_of(update) -> str:
    user = update.effective_user
    if user is None:
        return config.DEFAULT_LANGUAGE
    return users.language(user.id, config.language_from_telegram(user.language_code))


def user_id(update) -> int:
    return int(update.effective_user.id)


def register(update) -> str:
    user = update.effective_user
    if user is None:
        return config.DEFAULT_LANGUAGE
    record = users.ensure_user(user, config.language_from_telegram(user.language_code))
    return record.get("language") or config.DEFAULT_LANGUAGE


async def access_denied(update, lang: str, query=None) -> bool:
    """Check blocking and maintenance mode for non-owner users."""
    from admin.auth import is_owner

    user = update.effective_user
    if user is None or is_owner(user):
        return False
    uid = int(user.id)
    key = ""
    if users.is_blocked(uid):
        key = "e_blocked"
    elif events.get_setting("maintenance", "0") == "1":
        key = "e_maintenance"
    if not key:
        return False
    text = t(key, lang)
    if query is not None:
        try:
            await query.answer(text[:200], show_alert=True)
        except TelegramError:
            pass
        return True
    await send_text(update.effective_message, text, lang, navigation.error_nav(lang))
    return True


async def allow(update, bucket: str = "light") -> bool:
    """Rate limit; replies with a friendly message when the limit is hit."""
    uid = user_id(update)
    ok, retry = LIMITER.check(uid, bucket)
    if not ok:
        await send_text(
            update.effective_message,
            t("e_rate", lang_of(update), seconds=retry),
        )
        return False
    tool = (states.get(uid).get("tool") or "direct")[:64]
    events.record_request(uid, tool)
    return True


async def send_text(message, text: str, lang: str, markup=None) -> None:
    if not message:
        return
    if markup is None:
        markup = navigation.error_nav(lang)
    text = text or "…"
    chunks = [text[i : i + 4000] for i in range(0, len(text), 4000)] or ["…"]
    for index, chunk in enumerate(chunks):
        try:
            await message.reply_text(
                chunk,
                parse_mode=ParseMode.HTML,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
                reply_markup=markup if index == len(chunks) - 1 else None,
            )
        except TelegramError:
            try:
                await message.reply_text(chunk)
            except TelegramError:
                log.warning("failed to send text reply")
                return


async def edit(message, text: str, markup=None) -> None:
    text = text or "…"
    try:
        await message.edit_text(
            text,
            parse_mode=ParseMode.HTML,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
            reply_markup=markup,
        )
    except TelegramError as exc:
        if "not modified" in str(exc).lower():
            return
        # The target may be a media message or was deleted: show a fresh one.
        try:
            await message.reply_text(
                text,
                parse_mode=ParseMode.HTML,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
                reply_markup=markup,
            )
        except TelegramError:
            pass


async def edit_or_send(message, text: str, markup=None, lang: str = "ru") -> bool:
    """Edit a bot text message; if it is a media message, send a new prompt."""
    text = text or "…"
    try:
        await message.edit_text(
            text,
            parse_mode=ParseMode.HTML,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
            reply_markup=markup,
        )
        return True
    except TelegramError as exc:
        if "not modified" in str(exc).lower():
            return True
    if markup is None:
        markup = navigation.prompt_markup(lang)
    try:
        await message.reply_text(
            text,
            parse_mode=ParseMode.HTML,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
            reply_markup=markup,
        )
        return True
    except TelegramError:
        log.warning("failed to show prompt")
        return False


async def safe_delete(message) -> None:
    try:
        await message.delete()
    except TelegramError:
        pass


async def clear_state(uid: int) -> None:
    states.clear(uid)


async def run_blocking(func, *args, timeout: int | None = None):
    return await asyncio.wait_for(
        asyncio.to_thread(func, *args), timeout or config.DOWNLOAD_TIMEOUT
    )


def ai_error_text(exc: Exception, lang: str) -> str:
    if isinstance(exc, ai.AINotConfigured):
        return t("e_no_key", lang)
    if isinstance(exc, ai.AIQuota):
        return t("e_ai", lang)
    if isinstance(exc, (ai.AITemporary, ai.AIError)):
        return t("e_ai", lang)
    return t("e_generic", lang)


def _kind_for(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".mp4", ".mov", ".mkv", ".webm", ".m4v"}:
        return "video"
    if suffix in {".jpg", ".jpeg", ".png", ".webp"}:
        return "photo"
    if suffix in {".mp3", ".m4a", ".ogg", ".oga", ".opus", ".wav", ".flac"}:
        return "audio"
    return "document"


async def finish_file(
    message,
    path: Path,
    tool: str,
    lang: str,
    caption: str = "",
    kind: str = "auto",
    input_text: str = "",
    title: str = "",
) -> None:
    """Send a processed file, record it in history and offer ⭐."""
    kind = _kind_for(path) if kind == "auto" else kind
    caption = caption or ""
    size = path.stat().st_size if path.is_file() else 0
    uid = user_id_from_message(message)
    if size > config.MAX_UPLOAD_BYTES:
        events.record_result(uid, tool, "error", is_file=True)
        await send_text(
            message, t("e_send_size", lang, mb=size / 1024 / 1024), lang
        )
        return
    sent = None
    try:
        with path.open("rb") as fh:
            if kind == "video":
                sent = await message.reply_video(
                    fh,
                    filename=path.name,
                    caption=caption[:1024],
                    parse_mode=ParseMode.HTML,
                    supports_streaming=True,
                    read_timeout=120,
                    write_timeout=300,
                )
            elif kind == "photo":
                sent = await message.reply_photo(
                    fh,
                    filename=path.name,
                    caption=caption[:1024],
                    parse_mode=ParseMode.HTML,
                    read_timeout=120,
                    write_timeout=300,
                )
            elif kind == "audio":
                sent = await message.reply_audio(
                    fh,
                    filename=path.name,
                    title=(title or path.stem)[:64],
                    caption=caption[:1024],
                    parse_mode=ParseMode.HTML,
                    read_timeout=120,
                    write_timeout=300,
                )
            else:
                sent = await message.reply_document(
                    fh,
                    filename=path.name,
                    caption=caption[:1024],
                    parse_mode=ParseMode.HTML,
                    read_timeout=120,
                    write_timeout=300,
                )
    except TelegramError as exc:
        # Video containers sometimes fail; fall back to a document.
        if kind == "video":
            try:
                with path.open("rb") as fh:
                    sent = await message.reply_document(
                        fh,
                        filename=path.name,
                        caption=caption[:1024],
                        parse_mode=ParseMode.HTML,
                        read_timeout=120,
                        write_timeout=300,
                    )
                kind = "document"
            except TelegramError:
                log.warning("send failed: %s", exc)
                events.record_result(uid, tool, "error", is_file=True)
                await send_text(message, t("e_generic", lang), lang)
                return
        else:
            log.warning("send failed: %s", exc)
            events.record_result(uid, tool, "error", is_file=True)
            await send_text(message, t("e_generic", lang), lang)
            return

    file_id = None
    for attr in ("video", "document", "audio", "photo"):
        media = getattr(sent, attr, None)
        if media:
            if attr == "photo":
                file_id = media[-1].file_id
            else:
                file_id = media.file_id
            kind = "photo" if attr == "photo" else attr
            break

    history_id = history.add(
        uid,
        tool,
        input_text=input_text,
        result=(caption or path.name)[:500],
        file_id=file_id,
        file_type=kind,
    )
    events.record_result(uid, tool, "ok", is_file=True)
    markup = navigation.result_markup(lang, tool, favorite_id=history_id)
    try:
        await sent.edit_reply_markup(markup)
    except TelegramError:
        pass


async def finish_text(
    message,
    text: str,
    tool: str,
    lang: str,
    input_text: str = "",
    markup=None,
    retry: bool | None = None,
) -> None:
    uid = user_id_from_message(message)
    history_id = history.add(
        uid,
        tool,
        input_text=input_text,
        result=(text or "")[:2000],
    )
    events.record_result(uid, tool, "ok", is_file=False)
    if markup is None:
        markup = navigation.result_markup(
            lang, tool, favorite_id=history_id, retry=retry
        )
    await send_text(message, text, lang, markup=markup)


def user_id_from_message(message) -> int:
    chat = getattr(message, "chat", None)
    return int(getattr(chat, "id", 0) or 0)


def esc(text: str) -> str:
    return html.escape(text or "")


PROMPT_KEYS = {
    "video_download": "p_send_video_link",
    "movie": "p_send_movie",
    "music_find": "p_send_song",
    "lyrics_search": "p_lyrics_search",
    "subtitles": "p_send_video_or_audio",
    "vocal": "p_send_audio",
    "clean": "p_send_audio",
    "convert": "p_audio_convert",
    "editor": "p_audio_edit",
    "stt": "p_send_audio",
    "thumbnail": "p_send_photo",
    "bgremove": "p_send_photo",
    "enhance": "p_send_photo",
    "collage": "p_send_photos",
    "assistant": "assistant_start",
    "ocr": "p_send_photo",
    "translate": "p_translate_choose",
    "summarize": "p_summarize",
    "image_analyze": "p_send_photo",
    "qr": "p_qr",
    "pdf_merge": "p_send_pdfs",
    "pdf_split": "p_send_pdf",
    "pdf_compress": "p_send_pdf",
    "zip": "p_send_files",
    "link": "p_link",
    "file_hash": "p_send_document",
    "file_info": "p_send_document",
    "archive_unpack": "p_send_archive",
    "img_compress": "p_send_photo",
    "img_webp": "p_send_photo",
    "img_resize": "p_img_resize",
    "video_compress": "p_send_video",
    "video_mp3": "p_send_video",
    "video_gif": "p_send_video",
    "pdf_to_text": "p_send_pdf",
    "docx_to_text": "p_send_docx",
    "txt_to_pdf": "p_send_txt",
    "csv_to_xlsx": "p_send_csv",
    "xlsx_to_csv": "p_send_xlsx",
    "json_format": "p_json",
    "audio_tags": "p_send_audio",
    "audio_cover": "p_send_audio",
    "audio_tag_edit": "p_audio_tag_edit",
    "passgen": "p_passgen",
    "b64_encode": "p_b64enc",
    "b64_decode": "p_b64dec",
    "text_stats": "p_textstats",
}

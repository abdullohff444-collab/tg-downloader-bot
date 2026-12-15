"""Handlers for the local toolbox: files, images, video, documents, data,
audio metadata and text productivity tools.

All heavy work runs through ``common.run_blocking`` so the event loop stays
free; temporary directories are always removed in ``finally``.
"""

from __future__ import annotations

import logging
from pathlib import Path

from database import events, states
from handlers import common
from keyboards import main as kb
from services import files, toolkit_ops as ops
from utils import navigation
from utils.i18n import t
from utils.validators import (
    looks_like_audio_document,
    looks_like_image_document,
    looks_like_video_document,
)

log = logging.getLogger("media-hub.toolkit")

DOCUMENT_TOOLS = {
    "file_hash",
    "file_info",
    "archive_unpack",
    "pdf_to_text",
    "docx_to_text",
    "txt_to_pdf",
    "csv_to_xlsx",
    "xlsx_to_csv",
}
PHOTO_TOOLS = {"img_compress", "img_webp", "img_resize"}
VIDEO_TOOLS = {"video_compress", "video_mp3", "video_gif"}
AUDIO_META_TOOLS = {"audio_tags", "audio_cover", "audio_tag_edit"}
TEXT_TOOLS = {"json_format", "passgen", "b64_encode", "b64_decode", "text_stats"}
TEXT_FIRST = {"img_resize", "audio_tag_edit"}
ALL_TOOLS = DOCUMENT_TOOLS | PHOTO_TOOLS | VIDEO_TOOLS | AUDIO_META_TOOLS | TEXT_TOOLS

# The first word of the prompt for each tool; the rest is shared by section.
PROMPTS = {
    "file_hash": "p_send_document",
    "file_info": "p_send_document",
    "archive_unpack": "p_send_archive",
    "pdf_to_text": "p_send_pdf",
    "docx_to_text": "p_send_docx",
    "txt_to_pdf": "p_send_txt",
    "csv_to_xlsx": "p_send_csv",
    "xlsx_to_csv": "p_send_xlsx",
    "img_compress": "p_send_photo",
    "img_webp": "p_send_photo",
    "img_resize": "p_img_resize",
    "video_compress": "p_send_video",
    "video_mp3": "p_send_video",
    "video_gif": "p_send_video",
    "audio_tags": "p_send_audio",
    "audio_cover": "p_send_audio",
    "audio_tag_edit": "p_audio_tag_edit",
    "json_format": "p_json",
    "passgen": "p_passgen",
    "b64_encode": "p_b64enc",
    "b64_decode": "p_b64dec",
    "text_stats": "p_textstats",
}


def is_tool(tool: str) -> bool:
    return tool in ALL_TOOLS


def _prompt(tool: str, lang: str) -> tuple[str, object]:
    return t(PROMPTS[tool], lang), kb.cancel_menu(lang, tool)


async def start(update, lang: str) -> None:
    query = update.callback_query
    message = query.message
    uid = common.user_id(update)
    tool = (query.data or "")[2:]
    if tool not in ALL_TOOLS:
        return
    step = "wait_text" if tool in TEXT_FIRST else "wait_input"
    states.set(uid, tool, step, {})
    text, markup = _prompt(tool, lang)
    await common.edit_or_send(message, text, markup, lang=lang)


def _error_text(exc: Exception, lang: str) -> str:
    if isinstance(exc, ops.ToolkitError):
        detail = str(exc) if exc.code == "invalid_json" and str(exc) != exc.code else ""
        key = f"e_tk_{exc.code}"
        text = t(key, lang)
        if text == key:
            text = t("e_generic", lang)
        return text + (f"\n<code>{common.esc(detail)}</code>" if detail else "")
    if isinstance(exc, files.FileTooBig):
        return t("e_too_big", lang)
    if isinstance(exc, files.NoFile):
        return t("e_bad_file", lang)
    return t("e_generic", lang)


async def _fail(message, tool: str, lang: str, exc: Exception, status=None) -> None:
    log.info("toolkit %s failed: %s", tool, type(exc).__name__)
    text = _error_text(exc, lang)
    markup = navigation.error_nav(lang, tool, retry=True)
    if status is not None:
        await common.edit(status, text, markup)
    else:
        await common.send_text(message, text, lang, markup)


def _media_from_message(message, kind: str):
    """Return the Telegram media object matching the tool kind."""
    if kind == "video":
        for attr in ("video", "video_note", "animation"):
            media = getattr(message, attr, None)
            if media:
                return media
        document = getattr(message, "document", None)
        if document is not None and looks_like_video_document(document):
            return document
        return None
    if kind == "audio":
        for attr in ("audio", "voice"):
            media = getattr(message, attr, None)
            if media:
                return media
        document = getattr(message, "document", None)
        if document is not None and looks_like_audio_document(document):
            return document
        return None
    if kind == "photo":
        if getattr(message, "photo", None):
            return message.photo[-1]
        document = getattr(message, "document", None)
        if document is not None and looks_like_image_document(document):
            return document
        return None
    return getattr(message, "document", None)


def _suffix_for(media, message, kind: str) -> str:
    name = getattr(media, "file_name", "") or ""
    suffix = Path(name).suffix.lower()
    if suffix and len(suffix) <= 10:
        return suffix
    if kind == "photo":
        return ".jpg"
    if kind == "audio":
        if getattr(message, "voice", None):
            return ".ogg"
        return ".mp3"
    if kind == "video":
        return ".mp4"
    mime = (getattr(media, "mime_type", "") or "").lower()
    mapping = {
        "application/pdf": ".pdf",
        "application/zip": ".zip",
        "application/json": ".json",
        "text/plain": ".txt",
        "text/csv": ".csv",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
        "audio/mpeg": ".mp3",
        "audio/flac": ".flac",
        "audio/mp4": ".m4a",
    }
    return mapping.get(mime, ".bin")


async def _download(message, kind: str) -> tuple[Path, Path, object]:
    media = _media_from_message(message, kind)
    if media is None:
        raise files.NoFile("no matching media")
    outdir = files.temp_dir("mh-tool-")
    try:
        if kind == "photo" and getattr(message, "photo", None):
            path = await files.download_photo(message, outdir)
        else:
            path = await files.download_media(
                media, outdir, "input" + _suffix_for(media, message, kind)
            )
    except Exception:
        files.cleanup(outdir)
        raise
    return outdir, path, media


async def _finish(message, tool: str, lang: str, text: str, input_text: str = "") -> None:
    states.clear(common.user_id_from_message(message))
    await common.finish_text(message, text, tool, lang, input_text=input_text[:200])


async def _finish_file(message, tool: str, lang: str, path: Path, caption: str, input_text: str = "") -> None:
    states.clear(common.user_id_from_message(message))
    await common.finish_file(
        message, path, tool, lang, caption=caption, input_text=input_text[:200]
    )


# --------------------------------------------------------------- documents


async def on_document(update, lang: str) -> None:
    message = update.effective_message
    uid = common.user_id(update)
    state = states.get(uid)
    tool = state.get("tool") or ""
    if tool not in ALL_TOOLS:
        return
    status = await message.reply_text(t("st_processing", lang))
    outdir: Path | None = None
    try:
        outdir, path, _media = await _download(message, "document")
        data = state.get("data") or {}
        if tool == "file_hash":
            info = await common.run_blocking(ops.file_hash, path, timeout=120)
            text = (
                f"🔐 <b>SHA-256</b>\n<code>{info['sha256']}</code>\n\n"
                f"<b>MD5</b>\n<code>{info['md5']}</code>\n\n"
                f"<b>{t('tk_size', lang)}:</b> {ops.human_size(info['size'])}"
            )
            await common.safe_delete(status)
            await _finish(message, tool, lang, text, path.name)
            return
        if tool == "file_info":
            info = await common.run_blocking(ops.file_info, path, timeout=60)
            kind = t("tk_binary", lang) if info["binary"] else t("tk_text", lang)
            lines = [
                f"📄 <b>{common.esc(info['name'])}</b>",
                "",
                f"<b>{t('tk_size', lang)}:</b> {ops.human_size(info['size'])} ({info['size']} B)",
                f"<b>{t('tk_type', lang)}:</b> {common.esc(info['extension'])} · {kind}",
                f"<b>{t('tk_head', lang)}:</b> <code>{info['head_hex']}</code>",
            ]
            if info["lines"] is not None:
                lines.append(f"<b>{t('tk_lines', lang)}:</b> {info['lines']}")
            await common.safe_delete(status)
            await _finish(message, tool, lang, "\n".join(lines), path.name)
            return
        if tool == "archive_unpack":
            result = await common.run_blocking(ops.archive_unpack, path, outdir, timeout=180)
            names = result["names"]
            preview = "\n".join(f"• <code>{common.esc(name)}</code>" for name in names[:15])
            if result["count"] > len(names[:15]):
                preview += f"\n… +{result['count'] - 15}"
            caption = (
                f"📦 <b>{t('tk_archive_done', lang)}</b>\n\n"
                f"{t('tk_entries', lang)}: {result['count']} · {ops.human_size(result['bytes'])}\n"
                f"{preview}"
            )
            await common.safe_delete(status)
            await _finish_file(message, tool, lang, result["path"], caption, path.name)
            return
        if tool == "pdf_to_text":
            result = await common.run_blocking(ops.pdf_to_text, path, outdir, timeout=120)
            if result["chars"] == 0:
                raise ops.ToolkitError("empty", "no text layer")
            caption = f"📄 <b>PDF → TXT</b>\n{t('tk_chars', lang)}: {result['chars']}"
            await common.safe_delete(status)
            await _finish_file(message, tool, lang, result["path"], caption, path.name)
            return
        if tool == "docx_to_text":
            result = await common.run_blocking(ops.docx_to_text, path, outdir, timeout=120)
            if result["chars"] == 0:
                raise ops.ToolkitError("empty", "empty document")
            caption = f"📝 <b>DOCX → TXT</b>\n{t('tk_chars', lang)}: {result['chars']}"
            await common.safe_delete(status)
            await _finish_file(message, tool, lang, result["path"], caption, path.name)
            return
        if tool == "txt_to_pdf":
            result = await common.run_blocking(ops.txt_to_pdf, path, outdir, timeout=120)
            caption = f"📕 <b>TXT → PDF</b>\n{t('tk_pages', lang)}: {result['pages']}"
            await common.safe_delete(status)
            await _finish_file(message, tool, lang, result["path"], caption, path.name)
            return
        if tool == "csv_to_xlsx":
            result = await common.run_blocking(ops.csv_to_xlsx, path, outdir, timeout=120)
            caption = f"📊 <b>CSV → XLSX</b>\n{t('tk_rows', lang)}: {result['rows']}"
            await common.safe_delete(status)
            await _finish_file(message, tool, lang, result["path"], caption, path.name)
            return
        if tool == "xlsx_to_csv":
            result = await common.run_blocking(ops.xlsx_to_csv, path, outdir, timeout=120)
            caption = f"📊 <b>XLSX → CSV</b>\n{t('tk_rows', lang)}: {result['rows']}"
            await common.safe_delete(status)
            await _finish_file(message, tool, lang, result["path"], caption, path.name)
            return
        if tool in PHOTO_TOOLS:
            await _run_photo_job(message, status, tool, lang, outdir, path, data)
            return
        if tool in VIDEO_TOOLS:
            await _run_video_job(message, status, tool, lang, outdir, path)
            return
        if tool in AUDIO_META_TOOLS:
            await _run_audio_job(message, status, tool, lang, outdir, path, data)
            return
        raise ops.ToolkitError("unsupported", tool)
    except Exception as exc:  # noqa: BLE001 - every failure must stay friendly
        if isinstance(exc, Exception) and not isinstance(
            exc, (ops.ToolkitError, files.FileTooBig, files.NoFile)
        ):
            log.exception("document tool failed: %s", tool)
        await _fail(message, tool, lang, exc, status)
    finally:
        files.cleanup(outdir)


# ------------------------------------------------------------------ photos


async def _run_photo_job(message, status, tool: str, lang: str, outdir, path: Path, data: dict) -> None:
    if tool == "img_compress":
        result = await common.run_blocking(ops.compress_image, path, outdir, timeout=120)
        caption = (
            f"🖼 <b>{t('tk_compressed', lang)}</b>\n"
            f"{ops.human_size(result['before'])} → {ops.human_size(result['after'])}"
        )
    elif tool == "img_webp":
        result = await common.run_blocking(ops.image_to_webp, path, outdir, timeout=120)
        caption = (
            f"🖼 <b>WebP</b>\n"
            f"{ops.human_size(result['before'])} → {ops.human_size(result['after'])}"
        )
    else:
        width, height = data.get("width"), data.get("height")
        if not width:
            raise ops.ToolkitError("bad_input", "size missing")
        result = await common.run_blocking(
            ops.resize_image, path, outdir, int(width), int(height) if height else None, timeout=120
        )
        caption = (
            f"🖼 <b>{t('tk_resized', lang)}</b>\n"
            f"{result['before'][0]}×{result['before'][1]} → {result['after'][0]}×{result['after'][1]}"
        )
    await common.safe_delete(status)
    await _finish_file(message, tool, lang, result["path"], caption, path.name)


async def on_photo(update, lang: str) -> None:
    message = update.effective_message
    uid = common.user_id(update)
    state = states.get(uid)
    tool = state.get("tool") or ""
    if tool not in PHOTO_TOOLS:
        return
    status = await message.reply_text(t("st_processing", lang))
    outdir: Path | None = None
    try:
        outdir, path, _media = await _download(message, "photo")
        data = state.get("data") or {}
        if tool == "img_resize" and not data.get("width"):
            text, markup = _prompt(tool, lang)
            await common.edit(status, text, markup)
            return
        await _run_photo_job(message, status, tool, lang, outdir, path, data)
    except Exception as exc:  # noqa: BLE001
        if not isinstance(exc, (ops.ToolkitError, files.FileTooBig, files.NoFile)):
            log.exception("photo tool failed: %s", tool)
        await _fail(message, tool, lang, exc, status)
    finally:
        files.cleanup(outdir)


# ------------------------------------------------------------------- video


async def _run_video_job(message, status, tool: str, lang: str, outdir, path: Path) -> None:
    if tool == "video_compress":
        result = await common.run_blocking(ops.video_compress, path, outdir, timeout=600)
        caption = (
            f"🎬 <b>{t('tk_compressed', lang)}</b>\n"
            f"{ops.human_size(result['before'])} → {ops.human_size(result['after'])}"
        )
        kind = "video"
    elif tool == "video_mp3":
        result = await common.run_blocking(ops.video_to_mp3, path, outdir, timeout=600)
        caption = "🎵 <b>MP3</b>"
        kind = "audio"
    else:
        result = await common.run_blocking(ops.video_to_gif, path, outdir, timeout=600)
        caption = f"🎞 <b>GIF</b> · {result['seconds']}s"
        kind = "document"
    await common.safe_delete(status)
    states.clear(common.user_id_from_message(message))
    await common.finish_file(message, result["path"], tool, lang, caption=caption, kind=kind, input_text=path.name[:200])


async def on_video(update, lang: str) -> None:
    message = update.effective_message
    uid = common.user_id(update)
    tool = states.get(uid).get("tool") or ""
    if tool not in VIDEO_TOOLS:
        return
    status = await message.reply_text(t("st_processing", lang))
    outdir: Path | None = None
    try:
        outdir, path, _media = await _download(message, "video")
        await _run_video_job(message, status, tool, lang, outdir, path)
    except Exception as exc:  # noqa: BLE001
        if not isinstance(exc, (ops.ToolkitError, files.FileTooBig, files.NoFile)):
            log.exception("video tool failed: %s", tool)
            if exc.__class__.__name__ == "FFmpegError":
                exc = ops.ToolkitError("media_error", str(exc))
        await _fail(message, tool, lang, exc, status)
    finally:
        files.cleanup(outdir)


# ----------------------------------------------------------- audio metadata


def _format_duration(seconds: float) -> str:
    total = int(round(seconds or 0))
    return f"{total // 60}:{total % 60:02d}"


async def _run_audio_job(message, status, tool: str, lang: str, outdir, path: Path, data: dict) -> None:
    if tool == "audio_tags":
        info = await common.run_blocking(ops.audio_tags, path, timeout=60)
        lines = [
            f"🎧 <b>{common.esc(info['title'] or info['name'])}</b>",
            "",
            f"<b>{t('tk_artist', lang)}:</b> {common.esc(info['artist'] or '—')}",
            f"<b>{t('tk_album', lang)}:</b> {common.esc(info['album'] or '—')}",
            f"<b>{t('tk_genre', lang)}:</b> {common.esc(info['genre'] or '—')}",
            f"<b>{t('tk_year', lang)}:</b> {common.esc(info['date'] or '—')}",
            f"<b>{t('tk_duration', lang)}:</b> {_format_duration(info['duration'])}",
        ]
        if info.get("bitrate"):
            lines.append(f"<b>Bitrate:</b> {info['bitrate'] // 1000} kbps")
        if info.get("sample_rate"):
            lines.append(f"<b>Sample rate:</b> {info['sample_rate']} Hz · {info['channels']} ch")
        lines.append(f"<b>{t('tk_size', lang)}:</b> {ops.human_size(info['size'])}")
        if "has_cover" in info:
            lines.append(f"<b>{t('tk_cover', lang)}:</b> {'✅' if info['has_cover'] else '—'}")
        await common.safe_delete(status)
        await _finish(message, tool, lang, "\n".join(lines), path.name)
        return
    if tool == "audio_cover":
        result = await common.run_blocking(ops.audio_cover, path, outdir, timeout=60)
        await common.safe_delete(status)
        states.clear(common.user_id_from_message(message))
        await common.finish_file(
            message,
            result["path"],
            tool,
            lang,
            caption=f"🖼 <b>{t('tk_cover_saved', lang)}</b> · {result['size'][0]}×{result['size'][1]}",
            kind="photo",
            input_text=path.name[:200],
        )
        return
    tags = data.get("tags") or {}
    result = await common.run_blocking(ops.audio_set_tags, path, outdir, tags, timeout=60)
    caption = (
        "🏷 <b>ID3</b>\n"
        f"{common.esc(result['tags'].get('title') or '—')} — {common.esc(result['tags'].get('artist') or '—')}"
    )
    await common.safe_delete(status)
    states.clear(common.user_id_from_message(message))
    await common.finish_file(
        message, result["path"], tool, lang, caption=caption, kind="audio", input_text=path.name[:200]
    )


async def on_audio_meta(update, lang: str) -> None:
    message = update.effective_message
    uid = common.user_id(update)
    state = states.get(uid)
    tool = state.get("tool") or ""
    if tool not in AUDIO_META_TOOLS:
        return
    status = await message.reply_text(t("st_processing", lang))
    outdir: Path | None = None
    try:
        outdir, path, _media = await _download(message, "audio")
        if tool == "audio_tag_edit" and not (state.get("data") or {}).get("tags"):
            text, markup = _prompt(tool, lang)
            await common.edit(status, text, markup)
            return
        await _run_audio_job(message, status, tool, lang, outdir, path, state.get("data") or {})
    except Exception as exc:  # noqa: BLE001
        if not isinstance(exc, (ops.ToolkitError, files.FileTooBig, files.NoFile)):
            log.exception("audio meta tool failed: %s", tool)
        await _fail(message, tool, lang, exc, status)
    finally:
        files.cleanup(outdir)


# ------------------------------------------------------------ text handling


async def _send_text_tool(message, tool: str, text: str, lang: str) -> None:
    if tool == "json_format":
        pretty = await common.run_blocking(ops.format_json, text, timeout=10)
        uid = common.user_id_from_message(message)
        if len(pretty) > 2800:
            states.clear(uid)
            outdir = files.temp_dir("mh-tool-")
            try:
                out = outdir / "formatted.json"
                out.write_text(pretty, encoding="utf-8")
                await common.finish_file(
                    message, out, tool, lang, caption="🧩 <b>JSON</b>", input_text=text[:200]
                )
            finally:
                files.cleanup(outdir)
            return
        await _finish(message, tool, lang, f"🧩 <b>JSON</b>\n<pre>{common.esc(pretty)}</pre>", text[:200])
        return
    if tool == "passgen":
        result = await common.run_blocking(ops.generate_password, text, timeout=5)
        uid = common.user_id_from_message(message)
        states.clear(uid)
        events.record_result(uid, tool, "ok", is_file=False)
        body = (
            f"🔑 <b>{t('tk_password', lang)}</b>\n<code>{result['password']}</code>\n\n"
            f"{t('tk_password_note', lang)}"
        )
        await common.send_text(
            message, body, lang, navigation.result_markup(lang, tool, favorite_id=None)
        )
        return
    if tool == "b64_encode":
        encoded = await common.run_blocking(ops.base64_encode, text, timeout=10)
        if len(encoded) > 2800:
            states.clear(common.user_id_from_message(message))
            outdir = files.temp_dir("mh-tool-")
            try:
                out = outdir / "base64.txt"
                out.write_text(encoded, encoding="utf-8")
                await common.finish_file(
                    message, out, tool, lang, caption="🔤 <b>Base64</b>", input_text=text[:200]
                )
            finally:
                files.cleanup(outdir)
            return
        await _finish(message, tool, lang, f"🔤 <b>Base64</b>\n<pre>{common.esc(encoded)}</pre>", text[:200])
        return
    if tool == "b64_decode":
        decoded = await common.run_blocking(ops.base64_decode, text, timeout=10)
        await _finish(message, tool, lang, f"🔤 <b>Base64 → UTF-8</b>\n<pre>{common.esc(decoded)}</pre>", text[:200])
        return
    if tool == "text_stats":
        info = await common.run_blocking(ops.text_stats, text, timeout=5)
        body = (
            "📝 <b>Text stats</b>\n\n"
            f"{t('tk_chars', lang)}: <b>{info['chars']}</b>\n"
            f"{t('tk_chars_ns', lang)}: <b>{info['chars_no_spaces']}</b>\n"
            f"{t('tk_words', lang)}: <b>{info['words']}</b>\n"
            f"{t('tk_lines', lang)}: <b>{info['lines']}</b>\n"
            f"{t('tk_sentences', lang)}: <b>{info['sentences']}</b>\n"
            f"{t('tk_reading', lang)}: <b>~{info['reading_minutes']} min</b>"
        )
        await _finish(message, tool, lang, body, text[:200])
        return
    raise ops.ToolkitError("unsupported", tool)


async def on_text(update, text: str, lang: str) -> None:
    """Handle text sent while a toolkit tool is active (state was set)."""
    message = update.effective_message
    uid = common.user_id(update)
    state = states.get(uid)
    tool = state.get("tool") or ""
    if tool not in ALL_TOOLS:
        return
    step = state.get("step") or ""
    try:
        if tool == "img_resize" and step == "wait_text":
            width, height = ops.parse_size(text)
            states.set(uid, tool, "wait_input", {"width": width, "height": height})
            await common.send_text(
                message, t("p_send_photo", lang), lang, kb.cancel_menu(lang, tool)
            )
            return
        if tool == "audio_tag_edit" and step == "wait_text":
            tags = ops.parse_tag_spec(text)
            states.set(uid, tool, "wait_input", {"tags": tags})
            await common.send_text(
                message, t("p_send_audio", lang), lang, kb.cancel_menu(lang, tool)
            )
            return
        if tool in TEXT_TOOLS:
            await _send_text_tool(message, tool, text, lang)
            return
        # A text message during a media wait: remind what is expected.
        prompt, markup = _prompt(tool, lang)
        await common.send_text(message, prompt, lang, markup)
    except Exception as exc:  # noqa: BLE001
        if not isinstance(exc, ops.ToolkitError):
            log.exception("text tool failed: %s", tool)
        await _fail(message, tool, lang, exc)

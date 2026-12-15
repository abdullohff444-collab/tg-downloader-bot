"""Audio tools: vocal removal, cleanup, conversion, editing, STT, subtitles."""

from __future__ import annotations

import asyncio
import logging

import config
from pathlib import Path

from database import states
from handlers import common
from keyboards import main as kb
from services import ai, ffmpeg, files
from utils.i18n import t
from utils.validators import ValidationError, parse_timestamp

log = logging.getLogger("media-hub.audio")

AUDIO_TOOLS = {"vocal", "clean", "convert", "editor", "stt", "subtitles"}


def _audio_source(message):
    for attr in ("audio", "voice", "video", "video_note"):
        media = getattr(message, attr, None)
        if media:
            return media
    document = getattr(message, "document", None)
    if document is not None:
        mime = (getattr(document, "mime_type", "") or "").lower()
        if mime.startswith(("audio/", "video/")) or (document.file_name or "").lower().endswith(
            (".mp3", ".wav", ".m4a", ".ogg", ".flac", ".opus", ".aac", ".mp4", ".mov", ".mkv", ".webm")
        ):
            return document
    return None


async def _download(message, lang: str) -> tuple[Path, Path]:
    media = _audio_source(message)
    if media is None:
        raise files.NoFile("no audio")
    outdir = files.temp_dir("mh-sound-")
    suffix = Path(getattr(media, "file_name", "") or "").suffix.lower()
    if not suffix:
        if getattr(message, "voice", None):
            suffix = ".ogg"
        elif getattr(message, "video", None) or getattr(message, "video_note", None):
            suffix = ".mp4"
        elif getattr(message, "audio", None):
            suffix = ".mp3"
        else:
            suffix = ".bin"
    path = await files.download_media(media, outdir, "input" + suffix)
    return outdir, path


def config_limit() -> int:
    import config

    return config.MAX_MEDIA_SECONDS


async def handle_audio(update, tool: str, lang: str) -> None:
    message = update.effective_message
    if tool not in AUDIO_TOOLS:
        return
    status = await message.reply_text(t("st_processing", lang))
    outdir, path = await _download(message, lang)
    try:
        info = await common.run_blocking(ffmpeg.probe, path, timeout=60)
        if not info["has_audio"]:
            await common.edit(status, t("e_no_audio", lang), kb.back_menu(lang, "c:music"))
            return
        if info["duration"] > config_limit():
            await common.edit(
                status,
                t("e_duration", lang, minutes=config_limit() // 60),
                kb.back_menu(lang, "c:music"),
            )
            return

        if tool == "vocal":
            out = outdir / "instrumental.mp3"
            try:
                await common.run_blocking(ffmpeg.vocal_remove, path, out)
            except ffmpeg.FFmpegError as exc:
                text = (
                    "🎤 Нужен стереофайл: в моно вокал и инструменты не разделить."
                    if "stereo" in str(exc)
                    else t("e_ffmpeg", lang)
                )
                await common.edit(status, text, kb.back_menu(lang, "c:music"))
                return
            await common.safe_delete(status)
            await common.finish_file(
                message, out, "vocal", lang, caption=t("r_vocal", lang), kind="audio"
            )
            states.clear(common.user_id(update))
            return

        if tool == "clean":
            out = outdir / "clean.mp3"
            await common.run_blocking(ffmpeg.clean_audio, path, out)
            await common.safe_delete(status)
            await common.finish_file(
                message, out, "clean", lang, caption=t("r_clean", lang), kind="audio"
            )
            states.clear(common.user_id(update))
            return

        if tool == "convert":
            states.set(
                common.user_id(update),
                "convert",
                "choose_format",
                {"path": str(path), "dir": str(outdir)},
            )
            await common.edit(status, t("p_audio_convert", lang), kb.format_menu(lang))
            return

        if tool == "editor":
            states.set(
                common.user_id(update),
                "editor",
                "choose_action",
                {"path": str(path), "dir": str(outdir)},
            )
            await common.edit(status, t("p_audio_edit", lang), kb.edit_menu(lang))
            return

        if tool in {"stt", "subtitles"}:
            if not ai.available():
                await common.edit(status, t("e_no_key", lang), kb.back_menu(lang, "c:music"))
                return
            audio_path = outdir / "speech.mp3"
            await common.run_blocking(ffmpeg.extract_audio, path, audio_path)
            raw = await asyncio.to_thread(audio_path.read_bytes)
            await common.edit(status, t("st_transcribing", lang))
            try:
                if tool == "stt":
                    text = await common.run_blocking(
                        ai.transcribe_audio,
                        raw,
                        "audio/mpeg",
                        lang,
                        timeout=config.AI_TIMEOUT,
                    )
                    if not text:
                        await common.edit(status, t("e_no_text", lang), kb.back_menu(lang, "c:music"))
                        return
                    await common.safe_delete(status)
                    await common.finish_text(message, text, "stt", lang)
                    states.clear(common.user_id(update))
                else:
                    srt = await common.run_blocking(
                        ai.make_subtitles,
                        raw,
                        "audio/mpeg",
                        lang,
                        timeout=config.AI_TIMEOUT,
                    )
                    if not srt:
                        await common.edit(status, t("e_no_text", lang), kb.back_menu(lang, "c:music"))
                        return
                    srt_path = outdir / "subtitles.srt"
                    srt_path.write_text(srt, encoding="utf-8")
                    await common.safe_delete(status)
                    await common.finish_file(
                        message,
                        srt_path,
                        "subtitles",
                        lang,
                        caption=t("r_srt", lang),
                        kind="document",
                    )
                    states.clear(common.user_id(update))
            except Exception as exc:  # noqa: BLE001 - friendly AI errors
                await common.edit(status, common.ai_error_text(exc, lang), kb.back_menu(lang, "c:music"))
            return
    except ffmpeg.FFmpegError:
        await common.edit(status, t("e_ffmpeg", lang), kb.back_menu(lang, "c:music"))
    except files.FileTooBig:
        await common.edit(status, t("e_too_big", lang), kb.back_menu(lang, "c:music"))
    except Exception:  # noqa: BLE001
        log.exception("audio tool failed: %s", tool)
        await common.edit(status, t("e_generic", lang), kb.back_menu(lang, "c:music"))
    finally:
        state = states.get(common.user_id(update))
        if state.get("step") not in {"choose_format", "choose_action", "trim"}:
            files.cleanup(outdir)


async def on_format(update, lang: str, fmt: str) -> None:
    query = update.callback_query
    uid = common.user_id(update)
    state = states.get(uid)
    data = state.get("data") or {}
    if state.get("tool") != "convert" or not data.get("path"):
        await query.answer(t("e_no_state", lang), show_alert=True)
        return
    path = Path(data["path"])
    outdir = Path(data.get("dir") or path.parent)
    out = outdir / f"converted.{fmt}"
    try:
        await common.run_blocking(ffmpeg.convert_audio, path, out, fmt)
    except ffmpeg.FFmpegError:
        await common.edit(query.message, t("e_ffmpeg", lang), kb.back_menu(lang, "c:music"))
        files.cleanup(outdir)
        states.clear(uid)
        return
    await common.safe_delete(query.message)
    await common.finish_file(
        message=query.message,
        path=out,
        tool="convert",
        lang=lang,
        caption=t("r_converted", lang),
        kind="audio",
    )
    states.clear(uid)
    files.cleanup(outdir)


async def on_edit(update, lang: str, action: str) -> None:
    query = update.callback_query
    uid = common.user_id(update)
    state = states.get(uid)
    data = state.get("data") or {}
    if state.get("tool") != "editor" or not data.get("path"):
        await query.answer(t("e_no_state", lang), show_alert=True)
        return
    path = Path(data["path"])
    outdir = Path(data.get("dir") or path.parent)
    if action == "trim":
        data["step"] = "trim"
        states.set(uid, "editor", "trim", data)
        await common.edit(query.message, t("p_trim", lang), kb.cancel_menu(lang, "editor"))
        return

    speed = None
    volume = None
    if action.startswith("vol"):
        volume = float(action[3:])
    else:
        speed = float(action)
    out = outdir / "edited.mp3"
    try:
        await common.run_blocking(ffmpeg.edit_audio, path, out, speed, volume, None, None)
    except ffmpeg.FFmpegError:
        await common.edit(query.message, t("e_ffmpeg", lang), kb.back_menu(lang, "c:music"))
        files.cleanup(outdir)
        states.clear(uid)
        return
    await common.safe_delete(query.message)
    await common.finish_file(
        query.message, out, "editor", lang, caption=t("r_edited", lang), kind="audio"
    )
    states.clear(uid)
    files.cleanup(outdir)


async def on_trim_text(update, text: str, lang: str) -> None:
    message = update.effective_message
    uid = common.user_id(update)
    state = states.get(uid)
    data = state.get("data") or {}
    path = Path(data.get("path") or "")
    outdir = Path(data.get("dir") or (path.parent if path.name else ""))
    if not path.is_file():
        states.clear(uid)
        await common.send_text(message, t("e_no_state", lang), lang, kb.main_menu(lang))
        return
    try:
        if "-" not in text:
            raise ValidationError("range")
        left, right = text.split("-", 1)
        start = parse_timestamp(left)
        end = parse_timestamp(right)
        if end <= start:
            raise ValidationError("range")
    except ValidationError:
        await common.send_text(message, t("e_bad_time", lang), lang, kb.cancel_menu(lang, "editor"))
        return
    out = outdir / "trimmed.mp3"
    try:
        await common.run_blocking(ffmpeg.edit_audio, path, out, None, None, start, end)
    except ffmpeg.FFmpegError:
        await common.send_text(message, t("e_ffmpeg", lang), lang, kb.back_menu(lang, "c:music"))
        states.clear(uid)
        files.cleanup(outdir)
        return
    await common.finish_file(
        message, out, "editor", lang, caption=t("r_edited", lang), kind="audio"
    )
    states.clear(uid)
    files.cleanup(outdir)

"""Image tools: thumbnail, background removal, enhancement, collage, OCR, analysis."""

from __future__ import annotations

import logging
from pathlib import Path

from database import states
from handlers import common
from keyboards import main as kb
from services import ai, files, image
from utils.i18n import t
from utils.validators import looks_like_image_document

log = logging.getLogger("media-hub.images")

MAX_COLLAGE_PHOTOS = 6


async def _download_image(message) -> tuple[Path, Path]:
    outdir = files.temp_dir("mh-image-")
    if getattr(message, "photo", None):
        path = await files.download_photo(message, outdir)
    else:
        document = getattr(message, "document", None)
        if document is None or not looks_like_image_document(document):
            raise files.NoFile("no image")
        path = await files.download_media(document, outdir, "input" + (Path(document.file_name or "image.jpg").suffix or ".jpg"))
    return outdir, path


async def handle_photo(update, tool: str, lang: str) -> None:
    message = update.effective_message
    uid = common.user_id(update)
    status = await message.reply_text(t("st_processing", lang))
    outdir = None
    try:
        outdir, path = await _download_image(message)

        if tool == "thumbnail":
            states.set(uid, "thumbnail", "title", {"path": str(path), "dir": str(outdir)})
            await common.edit(
                status, t("p_thumbnail_title", lang), kb.skip_menu(lang)
            )
            return

        if tool == "bgremove":
            out = await common.run_blocking(
                image.remove_background, path, outdir, timeout=240
            )
            await common.safe_delete(status)
            await common.finish_file(
                message, out, "bgremove", lang, caption=t("r_bg", lang), kind="photo"
            )
            states.clear(uid)
            return

        if tool == "enhance":
            out = await common.run_blocking(image.enhance_photo, path, outdir)
            await common.safe_delete(status)
            await common.finish_file(
                message, out, "enhance", lang, caption=t("r_enhance", lang), kind="photo"
            )
            states.clear(uid)
            return

        if tool == "ocr":
            if not ai.available():
                await common.edit(status, t("e_no_key", lang), kb.back_menu(lang, "c:images"))
                return
            raw = await _read(path)
            mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
            text = await common.run_blocking(
                ai.ocr, raw, mime, lang, timeout=config_ai()
            )
            if not text or not text.strip():
                await common.edit(status, t("e_no_text", lang), kb.back_menu(lang, "c:images"))
                return
            await common.safe_delete(status)
            await common.finish_text(
                message,
                f"{t('r_ocr', lang)}\n\n{common.esc(text)}",
                "ocr",
                lang,
            )
            states.clear(uid)
            return

        if tool == "image_analyze":
            if not ai.available():
                await common.edit(status, t("e_no_key", lang), kb.back_menu(lang, "c:images"))
                return
            raw = await _read(path)
            mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
            text = await common.run_blocking(
                ai.describe_image, raw, mime, lang, timeout=config_ai()
            )
            await common.safe_delete(status)
            await common.finish_text(message, common.esc(text), "image_analyze", lang)
            states.clear(uid)
            return

        await common.edit(status, t("e_generic", lang), kb.back_menu(lang, "c:images"))
    except files.FileTooBig:
        await common.edit(status, t("e_too_big", lang), kb.back_menu(lang, "c:images"))
    except image.ImageError as exc:
        if "rembg" in str(exc):
            await common.edit(status, t("e_rembg", lang), kb.back_menu(lang, "c:images"))
        else:
            await common.edit(status, t("e_bad_file", lang), kb.back_menu(lang, "c:images"))
    except Exception as exc:  # noqa: BLE001 - AI errors and Pillow fallbacks
        if isinstance(exc, (ai.AIError, ai.AINotConfigured, ai.AIQuota)):
            await common.edit(status, common.ai_error_text(exc, lang), kb.back_menu(lang, "c:images"))
        else:
            log.exception("image tool failed: %s", tool)
            await common.edit(status, t("e_generic", lang), kb.back_menu(lang, "c:images"))
    finally:
        state = states.get(uid)
        if state.get("tool") != "thumbnail" or state.get("step") != "title":
            files.cleanup(outdir)


def config_ai() -> int:
    import config

    return config.AI_TIMEOUT


async def _read(path: Path) -> bytes:
    import asyncio

    return await asyncio.to_thread(path.read_bytes)


async def add_collage_photo(update, lang: str) -> None:
    message = update.effective_message
    uid = common.user_id(update)
    state = states.get(uid)
    data = state.get("data") or {}
    paths = list(data.get("paths") or [])
    if len(paths) >= MAX_COLLAGE_PHOTOS:
        await common.send_text(message, t("e_bad_file", lang), lang)
        return
    outdir = Path(data.get("dir") or files.temp_dir("mh-collage-"))
    try:
        if getattr(message, "photo", None):
            source = await files.download_photo(message, outdir)
        else:
            document = getattr(message, "document", None)
            if document is None:
                return
            if int(document.file_size or 0) > 20 * 1024 * 1024:
                await common.send_text(message, t("e_too_big", lang), lang)
                return
            source = await files.download_media(
                document, outdir, f"photo_{len(paths) + 1}.jpg"
            )
        dest = outdir / f"photo_{len(paths) + 1}{source.suffix or '.jpg'}"
        if source != dest:
            source.replace(dest)
        paths.append(str(dest))
        states.set(uid, "collage", "collect", {"paths": paths, "dir": str(outdir)})
        await common.send_text(
            message,
            t("collage_added", lang, count=len(paths)),
            lang,
            kb.done_menu(lang, "coll:done", "coll:clear", "collage"),
        )
    except files.FileTooBig:
        await common.send_text(message, t("e_too_big", lang), lang)


async def collage_done(update, lang: str) -> None:
    query = update.callback_query
    uid = common.user_id(update)
    state = states.get(uid)
    data = state.get("data") or {}
    paths = [Path(p) for p in data.get("paths") or [] if Path(p).is_file()]
    outdir = Path(data.get("dir") or "") if data.get("dir") else None
    if len(paths) < 2:
        await query.answer(t("collage_min", lang), show_alert=True)
        return
    try:
        out = await common.run_blocking(image.make_collage, paths, outdir or paths[0].parent)
    except Exception:  # noqa: BLE001
        await query.answer(t("e_generic", lang), show_alert=True)
        return
    await common.safe_delete(query.message)
    await common.finish_file(
        query.message, out, "collage", lang, caption=t("r_collage", lang), kind="photo"
    )
    states.clear(uid)
    files.cleanup(outdir)


async def collage_clear(update, lang: str) -> None:
    query = update.callback_query
    uid = common.user_id(update)
    state = states.get(uid)
    data = state.get("data") or {}
    files.cleanup(Path(data["dir"]) if data.get("dir") else None)
    states.set(uid, "collage", "collect", {"paths": [], "dir": str(files.temp_dir("mh-collage-"))})
    await common.edit(
        query.message,
        t("r_state_cleared", lang),
        kb.done_menu(lang, "coll:done", "coll:clear", "collage"),
    )


async def title_text(update, text: str, lang: str) -> None:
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
        out = await common.run_blocking(
            image.make_thumbnail, path, text.strip()[:80], outdir
        )
    except image.ImageError:
        await common.send_text(message, t("e_bad_file", lang), lang, kb.back_menu(lang, "c:images"))
        states.clear(uid)
        files.cleanup(outdir)
        return
    await common.finish_file(
        message, out, "thumbnail", lang, caption=t("r_thumbnail", lang), kind="photo"
    )
    states.clear(uid)
    files.cleanup(outdir)


async def title_skip(update, lang: str) -> None:
    query = update.callback_query
    uid = common.user_id(update)
    state = states.get(uid)
    data = state.get("data") or {}
    path = Path(data.get("path") or "")
    outdir = Path(data.get("dir") or (path.parent if path.name else ""))
    if not path.is_file():
        await query.answer(t("e_no_state", lang), show_alert=True)
        return
    try:
        out = await common.run_blocking(image.make_thumbnail, path, "", outdir)
    except image.ImageError:
        await query.answer(t("e_bad_file", lang), show_alert=True)
        return
    await common.safe_delete(query.message)
    await common.finish_file(
        query.message, out, "thumbnail", lang, caption=t("r_thumbnail", lang), kind="photo"
    )
    states.clear(uid)
    files.cleanup(outdir)

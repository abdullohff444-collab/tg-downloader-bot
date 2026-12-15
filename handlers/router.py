"""Message router: state-driven tools first, legacy behaviour as fallback."""

from __future__ import annotations

import logging

from database import states
from handlers import ai as ai_handlers
from handlers import audio as audio_handlers
from handlers import common
from handlers import documents as doc_handlers
from handlers import extra, images, legacy, menu
from keyboards import main as kb
from utils.i18n import t
from utils.validators import (
    looks_like_audio_document,
    looks_like_image_document,
    looks_like_video_document,
)

log = logging.getLogger("media-hub.router")

AUDIO_TOOLS = audio_handlers.AUDIO_TOOLS
PHOTO_TOOLS = {"thumbnail", "bgremove", "enhance", "ocr", "image_analyze"}
COLLECT_TOOLS = {"pdf_merge", "zip"}
PDF_TOOLS = {"pdf_split", "pdf_compress"}


def _state(update) -> tuple[str, str, dict]:
    state = states.get(common.user_id(update))
    return state.get("tool", ""), state.get("step", ""), state.get("data") or {}


async def on_text(update, context) -> None:
    lang = common.register(update)
    if await common.access_denied(update, lang):
        return
    message = update.effective_message
    text = (message.text or "").strip()
    if not text:
        return
    tool, step, _data = _state(update)
    if tool.startswith("admin_"):
        from admin import handlers as admin_handlers

        await admin_handlers.on_text_input(update, text, lang)
        return

    from handlers import toolkit

    if toolkit.is_tool(tool):
        if await common.allow(update, "light"):
            await toolkit.on_text(update, text, lang)
        return

    if tool == "assistant":
        if await common.allow(update, "ai"):
            await ai_handlers.assistant_message(update, text, lang)
        return
    if tool == "translate" and step == "wait_text":
        if await common.allow(update, "ai"):
            await ai_handlers.translate_text(update, text, lang)
        return
    if tool == "summarize" and step == "wait_text":
        if await common.allow(update, "ai"):
            await ai_handlers.summarize_text(update, text, lang)
        return
    if tool == "qr" and step == "wait_text":
        if await common.allow(update, "light"):
            await extra.make_qr(update, text, lang)
        return
    if tool == "link" and step == "wait_text":
        if await common.allow(update, "light"):
            await extra.analyze_link(update, text, lang)
        return
    if tool == "lyrics_search":
        from handlers import music_lyrics

        if await common.allow(update, "light"):
            await music_lyrics.search_text(update, text, lang)
        return
    if tool == "thumbnail" and step == "title":
        await images.title_text(update, text, lang)
        return
    if tool == "pdf_split" and step == "pages":
        await doc_handlers.split_pages(update, text, lang)
        return
    if tool == "editor" and step == "trim":
        await audio_handlers.on_trim_text(update, text, lang)
        return

    if tool in AUDIO_TOOLS:
        await common.send_text(
            message, t("p_send_audio", lang), lang, kb.cancel_menu(lang, tool)
        )
        return
    if tool in PHOTO_TOOLS:
        await common.send_text(
            message, t("p_send_photo", lang), lang, kb.cancel_menu(lang, tool)
        )
        return
    if tool == "collage":
        await common.send_text(
            message,
            t("p_send_photos", lang),
            lang,
            kb.done_menu(lang, "coll:done", "coll:clear", "collage"),
        )
        return
    if tool in COLLECT_TOOLS:
        await common.send_text(
            message,
            t("p_send_pdfs" if tool == "pdf_merge" else "p_send_files", lang),
            lang,
            kb.done_menu(lang, "docs:done", "docs:clear", tool),
        )
        return
    if tool in PDF_TOOLS:
        await common.send_text(
            message, t("p_send_pdf", lang), lang, kb.cancel_menu(lang, tool)
        )
        return

    if await common.allow(update, "heavy"):
        await legacy.on_text(update, lang)


async def on_photo(update, context) -> None:
    lang = common.register(update)
    if await common.access_denied(update, lang):
        return
    message = update.effective_message
    if not message.photo:
        return
    tool, _step, _data = _state(update)
    if tool.startswith("admin_"):
        from admin import handlers as admin_handlers

        await admin_handlers.on_photo_input(update, lang)
        return

    from handlers import toolkit

    if toolkit.is_tool(tool):
        if await common.allow(update, "light"):
            await toolkit.on_photo(update, lang)
        return

    if tool == "collage":
        if await common.allow(update, "light"):
            await images.add_collage_photo(update, lang)
        return
    if tool in PHOTO_TOOLS:
        if await common.allow(update, "heavy" if tool == "bgremove" else "light"):
            await images.handle_photo(update, tool, lang)
        return

    if await common.allow(update, "heavy"):
        await legacy.on_photo(update, lang)


async def on_media(update, context) -> None:
    lang = common.register(update)
    if await common.access_denied(update, lang):
        return
    message = update.effective_message
    tool, _step, _data = _state(update)
    document = getattr(message, "document", None)

    if tool.startswith("admin_"):
        from admin import handlers as admin_handlers

        if document is not None:
            await admin_handlers.on_document_input(update, lang)
        else:
            await common.send_text(
                message,
                "Отправьте фото как изображение или откройте /admin.",
                lang,
                kb.main_menu(lang),
            )
        return

    if tool == "restore":
        if document is not None:
            await menu.restore_database(message, lang)
        else:
            await common.send_text(message, t("r_restore_ask", lang), lang)
        return

    from handlers import toolkit

    if toolkit.is_tool(tool):
        if tool in toolkit.AUDIO_META_TOOLS:
            media = (
                getattr(message, "audio", None)
                or getattr(message, "voice", None)
                or (document if document is not None and looks_like_audio_document(document) else None)
            )
            if media is not None:
                if await common.allow(update, "light"):
                    await toolkit.on_audio_meta(update, lang)
                return
        if tool in toolkit.VIDEO_TOOLS:
            media = (
                getattr(message, "video", None)
                or getattr(message, "animation", None)
                or (document if document is not None and looks_like_video_document(document) else None)
            )
            if media is not None:
                if await common.allow(update, "heavy"):
                    await toolkit.on_video(update, lang)
                return
        if document is not None:
            if await common.allow(update, "light"):
                await toolkit.on_document(update, lang)
            return
        prompt_key = toolkit.PROMPTS.get(tool, "p_send_document")
        await common.send_text(
            message, t(prompt_key, lang), lang, kb.cancel_menu(lang, tool)
        )
        return

    if document is not None and looks_like_image_document(document):
        if tool == "collage":
            await images.add_collage_photo(update, lang)
            return
        if tool in PHOTO_TOOLS:
            await images.handle_photo(update, tool, lang)
            return

    if tool in AUDIO_TOOLS:
        if await common.allow(update, "heavy"):
            await audio_handlers.handle_audio(update, tool, lang)
        return

    if tool == "translate" and document is not None:
        if await common.allow(update, "ai"):
            await ai_handlers.translate_document(update, lang)
        return

    if tool == "summarize" and document is not None:
        if await common.allow(update, "ai"):
            await doc_handlers.summarize_document(update, lang)
        return

    if tool in COLLECT_TOOLS and document is not None:
        await doc_handlers.add_to_collection(update, tool, lang)
        return

    if tool in PDF_TOOLS and document is not None:
        await doc_handlers.handle_pdf(update, tool, lang)
        return

    is_movie_source = bool(
        getattr(message, "video", None)
        or getattr(message, "video_note", None)
        or getattr(message, "animation", None)
        or (document is not None and (document.mime_type or "").startswith("video/"))
    )
    if is_movie_source:
        if await common.allow(update, "heavy"):
            await legacy.on_media(update, lang)
        return

    if getattr(message, "audio", None) or getattr(message, "voice", None):
        await common.send_text(
            message,
            t("p_send_audio", lang),
            lang,
            kb.category_menu("music", lang),
        )
        return

    if document is not None:
        await common.send_text(
            message, t("e_bad_file", lang), lang, kb.main_menu(lang)
        )
        return

    await on_unsupported(update, context)


async def on_unsupported(update, context) -> None:
    lang = common.register(update)
    if await common.access_denied(update, lang):
        return
    await common.send_text(
        update.effective_message,
        t("help", lang),
        lang,
        kb.main_menu(lang),
    )

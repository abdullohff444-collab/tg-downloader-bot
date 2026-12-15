"""Start, main menu, settings, history and favorites."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from telegram import Update
from telegram.error import TelegramError
from telegram.ext import ContextTypes

import config
from database import db, favorites, history, states, users
from handlers import common
from keyboards import main as kb
from services import files
from utils import navigation
from utils.i18n import t

AUDIO_TOOLS = {"vocal", "clean", "convert", "editor", "stt"}
PHOTO_TOOLS = {"thumbnail", "bgremove", "enhance", "ocr", "image_analyze"}


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    lang = common.register(update)
    if await common.access_denied(update, lang):
        return
    states.clear(common.user_id(update))
    await common.send_text(
        update.effective_message,
        t("welcome", lang),
        lang,
        markup=kb.main_menu(lang),
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    lang = common.register(update)
    if await common.access_denied(update, lang):
        return
    await common.send_text(
        update.effective_message,
        t("help", lang),
        lang,
        markup=kb.back_menu(lang),
    )


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or query.message is None:
        return
    lang = common.register(update)
    if await common.access_denied(update, lang, query=query):
        return
    await query.answer()
    uid = common.user_id(update)
    data = query.data or ""
    message = query.message

    if data == "m":
        await common.clear_state(uid)
        await common.edit(message, t("menu_title", lang), kb.main_menu(lang))
        return

    if data == "help":
        await common.edit(message, t("help", lang), kb.back_menu(lang))
        return

    if data == "cancel":
        await common.clear_state(uid)
        await common.edit(message, t("r_cancelled", lang), kb.main_menu(lang))
        return

    if data.startswith("retry:"):
        tool = data.split(":", 1)[1]
        if navigation.known_tool(tool):
            await start_tool(update, context, tool, lang)
        return

    if data.startswith("c:"):
        category = data[2:]
        await common.clear_state(uid)
        await common.edit(
            message,
            t("choose_tool", lang, category=t(f"cat_{category}", lang)),
            kb.category_menu(category, lang),
        )
        return

    if data.startswith("t:") and not data.startswith("tr:"):
        tool = data[2:]
        if navigation.known_tool(tool):
            await start_tool(update, context, tool, lang)
        return

    if data.startswith("lyr:"):
        from handlers import music_lyrics

        await music_lyrics.on_callback(update, context, lang, data)
        return

    if data == "s":
        await settings_view(update, lang, message)
        return

    if data == "s:lang":
        await common.edit(
            message, t("s_language", lang), kb.language_menu(lang)
        )
        return

    if data.startswith("lang:"):
        new_lang = data.split(":", 1)[1]
        if new_lang in config.LANGUAGES:
            users.set_language(uid, new_lang)
            lang = new_lang
            await query.answer(t("done", lang), show_alert=False)
        await settings_view(update, lang, message)
        return

    if data == "s:stats":
        await common.edit(message, stats_text(lang, uid), kb.back_menu(lang, "s"))
        return

    if data == "s:clearhist":
        history.clear(uid)
        await common.edit(message, t("r_history_cleared", lang), kb.back_menu(lang, "s"))
        return

    if data == "s:backup":
        await backup_db(update, lang, message)
        return

    if data == "s:restore":
        if not is_admin(uid):
            await query.answer(t("e_admin", lang), show_alert=True)
            return
        states.set(uid, "restore", "wait_db", {})
        await common.edit(
            message, t("r_restore_ask", lang), kb.cancel_menu(lang, None)
        )
        return

    if data.startswith("h:"):
        await history_view(update, lang, message, data[2:])
        return

    if data.startswith("f:"):
        await favorites_view(update, lang, message, data[2:])
        return

    if data.startswith("fav:"):
        await favorite_action(update, lang, message, data[4:])
        return

    if data == "ai:clear":
        states.set(uid, "assistant", "chat", {"history": []})
        await query.answer(t("assistant_clear", lang), show_alert=False)
        return

    if data == "thumb:go":
        await thumbnail_title_skip(update, lang)
        return

    if data.startswith("fmt:"):
        from handlers import audio

        await audio.on_format(update, lang, data.split(":", 1)[1])
        return

    if data.startswith("ed:"):
        from handlers import audio

        await audio.on_edit(update, lang, data.split(":", 1)[1])
        return

    if data.startswith("tr:"):
        from handlers import ai as ai_handlers

        await ai_handlers.choose_translate_lang(update, lang, data.split(":", 1)[1])
        return

    if data == "coll:done":
        from handlers import images

        await images.collage_done(update, lang)
        return

    if data == "coll:clear":
        from handlers import images

        await images.collage_clear(update, lang)
        return

    if data == "docs:done":
        from handlers import documents

        await documents.docs_done(update, lang)
        return

    if data == "docs:clear":
        from handlers import documents

        await documents.docs_clear(update, lang)
        return


def is_admin(uid: int) -> bool:
    from admin.auth import is_owner

    return is_owner(uid)


async def start_tool(update, context, tool: str, lang: str) -> None:
    query = update.callback_query
    message = query.message
    uid = common.user_id(update)
    if not navigation.known_tool(tool) or message is None:
        return
    prompt = t(common.PROMPT_KEYS.get(tool, "st_working"), lang)
    await common.clear_state(uid)

    from handlers import toolkit

    if toolkit.is_tool(tool):
        await toolkit.start(update, lang)
        return

    if tool in AUDIO_TOOLS or tool in PHOTO_TOOLS or tool == "subtitles":
        step = "wait_audio" if tool in AUDIO_TOOLS else (
            "wait_media" if tool == "subtitles" else "wait_photo"
        )
        states.set(uid, tool, step, {})
        markup = kb.cancel_menu(lang, tool)
        if tool == "convert":
            markup = kb.format_menu(lang)
        await common.edit_or_send(message, prompt, markup, lang=lang)
        return

    if tool == "collage":
        states.set(uid, "collage", "collect", {"paths": [], "dir": str(files.temp_dir("mh-collage-"))})
        await common.edit_or_send(
            message,
            prompt,
            kb.done_menu(lang, "coll:done", "coll:clear", "collage"),
            lang=lang,
        )
        return

    if tool == "assistant":
        states.set(uid, "assistant", "chat", {"history": []})
        await common.edit_or_send(
            message,
            prompt + "\n\n" + t("ai_quota", lang),
            kb.assistant_menu(lang),
            lang=lang,
        )
        return

    if tool == "translate":
        states.set(uid, "translate", "choose_lang", {})
        await common.edit_or_send(
            message, t("p_translate_choose", lang), kb.target_language_menu(lang), lang=lang
        )
        return

    if tool in {"qr", "link", "summarize", "lyrics_search"}:
        states.set(uid, tool, "wait_text", {})
        await common.edit_or_send(
            message, prompt, kb.cancel_menu(lang, tool), lang=lang
        )
        return

    if tool in {"pdf_merge", "zip"}:
        states.set(uid, tool, "collect", {"paths": []})
        await common.edit_or_send(
            message,
            prompt,
            kb.done_menu(lang, "docs:done", "docs:clear", tool),
            lang=lang,
        )
        return

    if tool in {"pdf_split", "pdf_compress"}:
        states.set(uid, tool, "wait_pdf", {})
        await common.edit_or_send(
            message, prompt, kb.cancel_menu(lang, tool), lang=lang
        )
        return

    if tool == "speedtest":
        await run_speedtest(update, lang, message)
        return

    # Legacy tools: video download, movie recognition, music search.
    await common.edit_or_send(message, prompt, kb.cancel_menu(lang, tool), lang=lang)


async def run_speedtest(update, lang: str, message) -> None:
    from services import net

    await common.edit(message, t("st_testing", lang))
    try:
        result = await common.run_blocking(net.run_speedtest, timeout=180)
    except Exception:  # noqa: BLE001 - show friendly error
        await common.edit(message, t("e_generic", lang), kb.back_menu(lang, "c:extra"))
        return
    text = (
        f"<b>{t('r_speed', lang)}</b>\n"
        f"{t('l_download', lang)}: {result['download']:.1f} Mbps\n"
        f"{t('l_upload', lang)}: {result['upload']:.1f} Mbps\n"
        f"{t('l_ping', lang)}: {result['ping']:.0f} ms\n"
        f"{t('l_server', lang)}: {common.esc(result['server'])}"
    )
    await common.finish_text(message, text, "speedtest", lang)


def stats_text(lang: str, uid: int) -> str:
    stats = users.stats(uid)
    return (
        f"{t('s_title', lang)}\n\n"
        f"<b>{t('s_stats', lang)}</b>\n"
        f"{t('s_member_since', lang, date=str(stats.get('created_at', ''))[:10])}\n"
        f"{t('s_requests', lang, count=stats.get('requests', 0))}\n"
        f"{t('s_favorites', lang, count=stats.get('favorites', 0))}"
    )


async def settings_view(update, lang: str, message) -> None:
    uid = common.user_id(update)
    await common.edit(
        message,
        stats_text(lang, uid),
        kb.settings_menu(lang, is_admin(uid)),
    )


async def backup_db(update, lang: str, message) -> None:
    uid = common.user_id(update)
    if not is_admin(uid):
        await update.callback_query.answer(t("e_admin", lang), show_alert=True)
        return
    db.checkpoint()
    path = config.DB_PATH
    if not path.is_file():
        await common.send_text(message, t("e_generic", lang), lang)
        return
    try:
        with path.open("rb") as fh:
            await message.reply_document(fh, filename="media_hub_backup.db")
    except TelegramError:
        await common.send_text(message, t("e_generic", lang), lang)
        return
    await common.send_text(message, t("r_backup_sent", lang), lang, kb.back_menu(lang, "s"))


async def history_view(update, lang: str, message, rest: str) -> None:
    uid = common.user_id(update)
    if rest.startswith("info:"):
        item = history.get(uid, int(rest.split(":")[1]))
        if not item:
            await common.edit(message, t("r_history_empty", lang), kb.back_menu(lang, "h:0"))
            return
        tool_key = f"tool_{item['tool']}"
        tool_label = t(tool_key, lang)
        if tool_label == tool_key:
            tool_label = item.get("tool", "?")
        text = (
            f"<b>{tool_label}</b>\n"
            f"{str(item.get('created_at', ''))[:16].replace('T', ' ')}\n\n"
            f"{common.esc(item.get('input') or '—')}\n\n"
            f"{common.esc(item.get('result') or '—')}"
        )
        from telegram import InlineKeyboardButton as B
        from telegram import InlineKeyboardMarkup as M

        rows = []
        if item.get("file_id") or item.get("result"):
            rows.append([B(t("open", lang), callback_data=f"h:open:{item['id']}")])
        rows.append([B("⭐", callback_data=f"fav:h:{item['id']}")])
        rows.append([B(t("back", lang), callback_data="h:0"), B(t("menu", lang), callback_data="m")])
        await common.edit(message, text, M(rows))
        return

    if rest.startswith("open:"):
        await open_history_item(update, lang, rest.split(":")[1])
        return

    offset = int(rest) if rest.isdigit() else 0
    items = history.list_for(uid, limit=6, offset=offset)
    if not items:
        await common.edit(message, t("r_history_empty", lang), kb.back_menu(lang))
        return
    await common.edit(
        message,
        f"<b>{t('cat_history', lang)}</b>",
        kb.history_menu(lang, items, offset),
    )


async def open_history_item(update, lang: str, raw_id: str) -> None:
    uid = common.user_id(update)
    item = history.get(uid, int(raw_id))
    message = update.callback_query.message
    if not item:
        return
    if item.get("file_id"):
        await send_cached(message, item["file_id"], item.get("file_type") or "document")
    elif item.get("result"):
        await common.send_text(message, common.esc(item["result"]), lang)


async def send_cached(message, file_id: str, file_type: str) -> None:
    try:
        if file_type == "video":
            await message.reply_video(file_id)
        elif file_type == "photo":
            await message.reply_photo(file_id)
        elif file_type == "audio":
            await message.reply_audio(file_id)
        else:
            await message.reply_document(file_id)
    except TelegramError:
        pass


async def favorites_view(update, lang: str, message, rest: str) -> None:
    uid = common.user_id(update)
    offset = int(rest) if rest.isdigit() else 0
    items = favorites.list_for(uid, limit=6, offset=offset)
    if not items:
        await common.edit(message, t("r_favorites_empty", lang), kb.back_menu(lang))
        return
    await common.edit(
        message,
        f"<b>{t('cat_favorites', lang)}</b>",
        kb.favorites_menu(lang, items, offset),
    )


async def favorite_action(update, lang: str, message, rest: str) -> None:
    uid = common.user_id(update)
    query = update.callback_query
    if rest.startswith("h:"):
        item = history.get(uid, int(rest.split(":")[1]))
        if not item:
            return
        favorites.add(
            uid,
            item.get("tool") or "?",
            title=(item.get("result") or item.get("input") or "?")[:200],
            payload=item.get("result") or "",
            file_id=item.get("file_id"),
            file_type=item.get("file_type"),
        )
        await query.answer(t("r_favorite_added", lang), show_alert=False)
        return
    if rest.startswith("open:"):
        item = favorites.get(uid, int(rest.split(":")[1]))
        if not item:
            return
        if item.get("file_id"):
            await send_cached(message, item["file_id"], item.get("file_type") or "document")
        elif item.get("payload"):
            await common.send_text(message, common.esc(item["payload"]), lang)
        return
    if rest.startswith("del:"):
        favorites.delete(uid, int(rest.split(":")[1]))
        await query.answer(t("r_favorite_deleted", lang), show_alert=False)
        await favorites_view(update, lang, message, "0")
        return


async def thumbnail_title_skip(update, lang: str) -> None:
    from handlers import images

    await images.title_skip(update, lang)


async def restore_database(message, lang: str) -> None:
    """Replace the live database with a user-supplied backup (admin only)."""
    uid = common.user_id_from_message(message)
    state = states.get(uid)
    if state.get("tool") != "restore":
        return
    document = message.document
    if document is None:
        await common.send_text(message, t("e_bad_file", lang), lang)
        return
    if int(document.file_size or 0) > config.MAX_INPUT_BYTES:
        await common.send_text(message, t("e_too_big", lang), lang)
        return
    outdir = files.temp_dir("mh-restore-")
    try:
        path = await files.download_media(document, outdir, "backup.db")
        header = path.read_bytes()[:16]
        if not header.startswith(b"SQLite format 3"):
            await common.send_text(message, t("e_restore", lang), lang)
            return
        try:
            probe = sqlite3.connect(str(path))
            probe.execute("SELECT name FROM sqlite_master LIMIT 1")
            probe.close()
        except sqlite3.Error:
            await common.send_text(message, t("e_restore", lang), lang)
            return
        db.checkpoint()
        for suffix in ("-wal", "-shm"):
            side = Path(str(config.DB_PATH) + suffix)
            if side.exists():
                side.unlink(missing_ok=True)
        import shutil

        shutil.copyfile(path, config.DB_PATH)
        db.init_db(config.DB_PATH)
        states.clear(uid)
        await common.send_text(message, t("r_restore_ok", lang), lang, kb.main_menu(lang))
    except Exception:  # noqa: BLE001 - recovery path must stay friendly
        await common.send_text(message, t("e_restore", lang), lang)
    finally:
        files.cleanup(outdir)

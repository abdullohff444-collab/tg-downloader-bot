#!/usr/bin/env python3
"""Media Hub 2.0 — Telegram bot.

Existing features (video download, music search, movie recognition) stay the
default for plain links/texts/photos. The twenty new tools live in the inline
menu. Everything runs on free/open-source software; AI tools use the free
Gemini tier when GEMINI_API_KEY is configured.
"""

from __future__ import annotations

import logging
import os
import sys
import threading

from telegram import Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import config
from admin import handlers as admin_handlers
from database import db, events, states
from handlers import common, menu, router
from keyboards import main as kb
from utils.i18n import t
from utils.logger import setup_logging

log = logging.getLogger("media-hub")


async def cmd_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    lang = common.register(update)
    if await common.access_denied(update, lang):
        return
    states.clear(common.user_id(update))
    await common.send_text(
        update.effective_message, t("menu_title", lang), lang, kb.main_menu(lang)
    )


async def cmd_music(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    lang = common.register(update)
    if await common.access_denied(update, lang):
        return
    query = " ".join(context.args or []).strip()
    if not query:
        await common.send_text(
            update.effective_message,
            t("p_send_song", lang),
            lang,
        )
        return
    if await common.allow(update, "heavy"):
        async with common_semaphore():
            from handlers import legacy

            await legacy.handle_music(update.effective_message, query, lang)


def common_semaphore():
    from handlers import legacy

    return legacy.SEMAPHORE


async def cmd_backup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    lang = common.register(update)
    if await common.access_denied(update, lang):
        return
    uid = common.user_id(update)
    if not menu.is_admin(uid):
        await common.send_text(update.effective_message, t("e_admin", lang), lang)
        return
    db.checkpoint()
    if not config.DB_PATH.is_file():
        await common.send_text(update.effective_message, t("e_generic", lang), lang)
        return
    with config.DB_PATH.open("rb") as fh:
        await update.effective_message.reply_document(fh, filename="media_hub_backup.db")
    await common.send_text(
        update.effective_message, t("r_backup_sent", lang), lang
    )


async def cmd_restore(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    lang = common.register(update)
    if await common.access_denied(update, lang):
        return
    uid = common.user_id(update)
    if not menu.is_admin(uid):
        await common.send_text(update.effective_message, t("e_admin", lang), lang)
        return
    states.set(uid, "restore", "wait_db", {})
    await common.send_text(
        update.effective_message,
        t("r_restore_ask", lang),
        lang,
        kb.cancel_menu(lang),
    )


def _setup_console() -> None:
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        except Exception:
            pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _start_health_server(port: int) -> None:
    """Tiny HTTP server so free hosts see an open port."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 (stdlib API)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("Health server on port %s", port)


def _preflight(proxy: str | None, url: str) -> None:
    import httpx

    try:
        with httpx.Client(proxy=proxy, timeout=10) as client:
            client.get(url)
    except Exception as exc:
        raise SystemExit(
            "Нет связи с Telegram Bot API ({}).\n"
            "Похоже, провайдер блокирует api.telegram.org. Варианты:\n"
            "  1) включить VPN и перезапустить бота;\n"
            "  2) указать в .env PROXY_URL=socks5://127.0.0.1:1080 "
            "(или http://127.0.0.1:8080);\n"
            "  3) поднять бесплатный прокси на Cloudflare Worker и указать\n"
            "     TELEGRAM_API_BASE=https://<ваш-worker>.workers.dev\n"
            "     (пошагово — в README.md, раздел «Если Telegram API заблокирован»).\n"
            "Техническая ошибка: {}".format(url, exc)
        ) from exc


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log unhandled errors, store a short record and keep the bot alive."""
    exc = context.error
    log.error("unhandled error", exc_info=exc)
    try:
        events.record_error("handler", f"{type(exc).__name__}: {exc}")
    except Exception:  # noqa: BLE001 - never fail inside the error handler
        log.exception("could not record error")
    try:
        if isinstance(update, Update) and update.effective_message:
            lang = common.lang_of(update)
            await common.send_text(
                update.effective_message, t("e_generic", lang), lang
            )
    except Exception:  # noqa: BLE001
        pass


def build_application(token: str, proxy: str | None, api_base: str) -> Application:
    builder = (
        Application.builder()
        .token(token)
        .connect_timeout(30)
        .read_timeout(120)
        .write_timeout(300)
        .media_write_timeout(300)
    )
    if proxy:
        builder = builder.proxy(proxy).get_updates_proxy(proxy)
    if api_base:
        builder = builder.base_url(api_base + "/bot").base_file_url(
            api_base + "/file/bot"
        )
    app = builder.build()

    app.add_handler(CommandHandler(["start"], menu.cmd_start))
    app.add_handler(CommandHandler("help", menu.cmd_help))
    app.add_handler(CommandHandler("menu", cmd_menu))
    app.add_handler(CommandHandler("music", cmd_music))
    app.add_handler(CommandHandler("backup", cmd_backup))
    app.add_handler(CommandHandler("restore", cmd_restore))
    app.add_handler(CommandHandler("admin", admin_handlers.cmd_admin))
    app.add_handler(CallbackQueryHandler(admin_handlers.on_callback, pattern=r"^adm:"))
    app.add_handler(CallbackQueryHandler(menu.on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, router.on_text))
    app.add_handler(MessageHandler(filters.PHOTO, router.on_photo))
    app.add_handler(
        MessageHandler(
            filters.AUDIO
            | filters.VOICE
            | filters.VIDEO
            | filters.VIDEO_NOTE
            | filters.ANIMATION,
            router.on_media,
        )
    )
    app.add_handler(MessageHandler(filters.Document.ALL, router.on_media))
    app.add_handler(MessageHandler(~filters.TEXT, router.on_unsupported))
    app.add_error_handler(on_error)
    return app


def main() -> None:
    _setup_console()
    setup_logging()
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token or token == "PASTE_YOUR_TOKEN_HERE":
        raise SystemExit(
            "Нет токена.\n"
            "Создайте файл .env рядом с bot.py со строкой:\n"
            "    TELEGRAM_BOT_TOKEN=123456:ABC...\n"
            "Токен выдаёт @BotFather в Telegram (команда /newbot)."
        )

    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    db.init_db(config.DB_PATH)
    log.info("Database: %s", config.DB_PATH)
    if config.OWNER_ID is None:
        log.warning("OWNER_ID is not set: the admin panel is disabled")
    else:
        log.info("Admin auth: configured via %s", config.OWNER_ID_SOURCE)
    if not config.GEMINI_API_KEY:
        log.warning("GEMINI_API_KEY is not set: AI tools will show a setup hint")

    proxy = os.environ.get("PROXY_URL", "").strip() or None
    api_base = os.environ.get("TELEGRAM_API_BASE", "").strip().rstrip("/")
    public_url = (
        os.environ.get("WEBHOOK_URL", "").strip()
        or os.environ.get("RENDER_EXTERNAL_URL", "").strip()
    ).rstrip("/")
    port = os.environ.get("PORT", "").strip()

    if port.isdigit() and not public_url:
        _start_health_server(int(port))

    _preflight(proxy, api_base + "/bot" if api_base else "https://api.telegram.org/bot")

    app = build_application(token, proxy, api_base)

    log.info("Media Hub 2.0 запущен")
    if public_url:
        app.run_webhook(
            listen="0.0.0.0",
            port=int(port) if port.isdigit() else 8080,
            url_path=token,
            webhook_url=f"{public_url}/{token}",
            allowed_updates=Update.ALL_TYPES,
            drop_pending_updates=False,
        )
    else:
        app.run_polling(
            allowed_updates=Update.ALL_TYPES, drop_pending_updates=True
        )


if __name__ == "__main__":
    main()

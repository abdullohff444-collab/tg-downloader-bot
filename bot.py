#!/usr/bin/env python3
"""Telegram bot: video downloader without watermark + music finder.

Send a link (TikTok, Instagram, YouTube, X/Twitter, VK Video, ...) and the bot
replies with the video file. Send a song title (or /music <link|title>) and the
bot finds the track on YouTube and replies with an mp3.

Setup:
    pip install -r requirements.txt
    copy .env.example .env        # then paste your token from @BotFather
    python bot.py
"""

from __future__ import annotations

import asyncio
import base64
import html
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
from pathlib import Path

import imageio_ffmpeg
import yt_dlp
import httpx
from telegram import LinkPreviewOptions, Update
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

BASE_DIR = Path(__file__).resolve().parent
COOKIES_FILE = BASE_DIR / "cookies.txt"  # optional, for sites that require login
# Render secret files are mounted here; upload cookies.txt in the dashboard.
SECRET_COOKIES = Path("/etc/secrets/cookies.txt")
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()

MAX_UPLOAD = 50 * 1024 * 1024  # Telegram cloud limit for bot uploads
DOWNLOAD_TIMEOUT = 900  # seconds
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
SEMAPHORE = asyncio.Semaphore(3)  # parallel downloads cap
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3-flash-preview").strip() or "gemini-3-flash-preview"

log = logging.getLogger("tg-downloader")

WELCOME = (
    "<b>Привет!</b> Я качаю видео, музыку и угадываю фильмы.\n\n"
    "🎬 <b>Видео по ссылке:</b> пришлите ссылку (TikTok, Instagram, YouTube, X, VK…) — "
    "пришлю файл без водяного знака.\n"
    "🎧 <b>Музыка:</b> напишите название песни или исполнителя — найду и пришлю mp3. "
    "Можно и так: <code>/music название или ссылка</code>.\n"
    "🎞 <b>Какой это фильм?</b> пришлите фото/скриншот или короткое видео/кружок — "
    "попробую определить название.\n\n"
    "⚠️ Telegram разрешает ботам присылать файлы до 50 МБ."
)


# --- helpers ---------------------------------------------------------------


def load_dotenv(path: Path = BASE_DIR / ".env") -> None:
    """Tiny .env reader: KEY=VALUE, ignores blanks and # comments."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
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


def _trim(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _file_name(path: Path) -> str:
    name = re.sub(r"[^\w\-. ()\[\]]+", "_", path.name, flags=re.UNICODE).strip()
    return _trim(name, 80) or "file" + path.suffix


def _cookies_path() -> Path | None:
    """Where cookies live: env path, Render secret file, local file or base64 env."""
    env_path = os.environ.get("COOKIES_FILE", "").strip()
    for candidate in (Path(env_path) if env_path else None, SECRET_COOKIES, COOKIES_FILE):
        if candidate and candidate.is_file():
            return candidate

    encoded = os.environ.get("COOKIES_B64", "").strip()
    if encoded:
        target = Path(tempfile.gettempdir()) / "yt-cookies.txt"
        try:
            target.write_bytes(base64.b64decode(encoded))
            return target
        except (ValueError, OSError):
            log.warning("COOKIES_B64 is not valid base64; ignored")
    return None


def _friendly_error(exc: Exception) -> str:
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(exc))
    low = text.lower()
    log.warning("download error: %s", text.strip()[:500])
    if "unsupported url" in low:
        return (
            "🤷 Этот сайт не поддерживается. Пришлите ссылку на TikTok, "
            "Instagram, YouTube, X или VK."
        )
    if "youtube" in low and ("not a bot" in low or "sign in" in low):
        return (
            "🎬 YouTube блокирует скачивание с серверов бота. "
            "Пришлите название песни — поищу её на SoundCloud. "
            "Видео скачиваю из TikTok, Instagram, X и VK."
        )
    if "sign in" in low or "login" in low or "log in" in low:
        return (
            "🔒 Сайт требует вход. Нужны cookies.txt — инструкция в README, "
            "раздел «Cookies»."
        )
    if "private" in low:
        return "🔒 Видео приватное или доступно только по подписке."
    if "not found" in low or "unavailable" in low or "removed" in low:
        return "🔍 Не нашёл — возможно, видео удалено или ссылка битая."
    return "❌ Не получилось скачать. Проверьте ссылку или попробуйте позже."


async def _edit(message, text: str) -> None:
    try:
        await message.edit_text(text)
    except TelegramError:
        pass


async def _delete(message) -> None:
    try:
        await message.delete()
    except TelegramError:
        pass


async def _run_in_thread(func, *args):
    return await asyncio.wait_for(asyncio.to_thread(func, *args), DOWNLOAD_TIMEOUT)


# --- movie recognition -----------------------------------------------------


GEMINI_PROMPT = (
    "Определи, из какого фильма или сериала этот кадр. Ответь по-русски и кратко:\n"
    "1) Название (оригинальное и русское), год выхода.\n"
    "2) Уверенность: высокая / средняя / низкая.\n"
    "3) Какая это сцена или персонаж и по каким признакам ты узнал.\n"
    "Смотри на лица, одежду, обстановку и стиль съёмки. Не полагайся на надписи "
    "в кадре: это может быть трейлер, субтитры или мем — такие надписи часто "
    "вводят в заблуждение. Если однозначно определить нельзя, перечисли 2–3 "
    "наиболее вероятных варианта с примерной уверенностью для каждого. "
    "Не выдумывай название, которого не знаешь."
)


def _gemini_identify(image: bytes, mime: str = "image/jpeg") -> str:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set")
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent"
    )
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": GEMINI_PROMPT},
                    {
                        "inline_data": {
                            "mime_type": mime,
                            "data": base64.b64encode(image).decode("ascii"),
                        }
                    },
                ]
            }
        ],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 700},
    }
    with httpx.Client(timeout=60) as client:
        resp = client.post(url, params={"key": key}, json=payload)
    if resp.status_code != 200:
        raise RuntimeError(f"gemini http {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    try:
        parts = data["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError) as exc:
        raise RuntimeError(f"gemini bad response: {str(data)[:300]}") from exc
    return "".join(p.get("text", "") for p in parts).strip()


def _extract_frame(video: Path, outdir: Path) -> Path:
    """Grab one frame from a video with ffmpeg."""
    import subprocess

    frame = outdir / "frame.jpg"
    for ts in ("1", "0"):
        proc = subprocess.run(
            [
                FFMPEG,
                "-y",
                "-ss",
                ts,
                "-i",
                str(video),
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(frame),
            ],
            capture_output=True,
        )
        if proc.returncode == 0 and frame.is_file() and frame.stat().st_size > 0:
            return frame
    raise RuntimeError("could not extract a frame from the video")


async def _identify_and_reply(
    message, image: bytes, mime: str = "image/jpeg", status=None
) -> None:
    if status is None:
        status = await message.reply_text("🔎 Смотрю кадр и ищу фильм…")
    try:
        text = await _run_in_thread(_gemini_identify, image, mime)
    except asyncio.TimeoutError:
        await _edit(status, "⌛ Распознавание заняло слишком много времени.")
        return
    except Exception as exc:  # noqa: BLE001 - show a friendly error
        low = str(exc).lower()
        log.warning("movie recognition failed: %s", str(exc)[:300])
        if "gemini_api_key" in low:
            await _edit(
                status,
                "🎞 Распознавание фильмов пока не настроено: нет ключа Gemini. "
                "Добавьте GEMINI_API_KEY в переменные окружения.",
            )
        else:
            await _edit(status, "❌ Не получилось распознать кадр. Попробуйте другой скриншот.")
        return
    if not text:
        text = "🤷 Не смог определить фильм по этому кадру."
    await _edit(status, text)


async def handle_photo(message) -> None:
    photo = message.photo[-1]
    tg_file = await photo.get_file()
    image = bytes(await tg_file.download_as_bytearray())
    await _identify_and_reply(message, image, "image/jpeg")


async def handle_media(message) -> None:
    media = message.video or message.video_note or message.animation or message.document
    mime = (getattr(media, "mime_type", "") or "").lower()
    status = await message.reply_text("🔎 Беру кадр и ищу фильм…")
    outdir = Path(tempfile.mkdtemp(prefix="tgdl-movie-"))
    try:
        if message.document is not None and mime.startswith("image/"):
            await _delete(status)
            tg_file = await media.get_file()
            image = bytes(await tg_file.download_as_bytearray())
            await _identify_and_reply(message, image, mime)
            return

        tg_file = await media.get_file()
        video_path = outdir / "input.mp4"
        try:
            await tg_file.download_to_drive(video_path)
        except TelegramError as exc:
            log.warning("media download failed: %s", exc)
            await _edit(
                status,
                "📦 Файл слишком большой для скачивания ботом. "
                "Пришлите скриншот или короткий фрагмент.",
            )
            return

        frame = await _run_in_thread(_extract_frame, video_path, outdir)
        image = frame.read_bytes()
        await _identify_and_reply(message, image, "image/jpeg", status=status)
    finally:
        shutil.rmtree(outdir, ignore_errors=True)


# --- yt-dlp plumbing -------------------------------------------------------


def _ydl_options(outdir: Path, audio: bool) -> dict:
    opts = {
        "outtmpl": str(outdir / "%(title).80B [%(id)s].%(ext)s"),
        "ffmpeg_location": FFMPEG,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "socket_timeout": 30,
        "retries": 3,
        "concurrent_fragment_downloads": 4,
        "http_headers": {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
            )
        },
    }
    cookies = _cookies_path()
    if cookies:
        # yt-dlp writes the cookie jar back; secret mounts are read-only, so
        # work on a throwaway copy that is deleted with the download folder.
        local_cookies = outdir / "cookies.txt"
        try:
            if cookies.resolve() != local_cookies.resolve():
                shutil.copyfile(cookies, local_cookies)
                cookies = local_cookies
        except OSError:
            log.warning("cannot copy cookies from %s", cookies)
        opts["cookiefile"] = str(cookies)
    if os.environ.get("DIAG_ON_START", "").strip():
        opts.update({"quiet": False, "no_warnings": False, "verbose": True})
    if audio:
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }
        ]
    else:
        # Prefer H.264/AAC mp4 so Telegram plays it without re-encoding.
        opts["format"] = "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b"
        opts["merge_output_format"] = "mp4"
    return opts


def _pick_file(outdir: Path) -> Path | None:
    files = [
        p
        for p in outdir.iterdir()
        if p.is_file() and not p.name.endswith((".part", ".ytdl"))
    ]
    return max(files, key=lambda p: p.stat().st_size, default=None)


def _is_youtube(source: str) -> bool:
    low = source.lower()
    return "youtube.com" in low or "youtu.be" in low or low.startswith("ytsearch")


def _auth_error(exc: Exception) -> bool:
    low = str(exc).lower()
    return any(
        marker in low
        for marker in ("sign in", "log in", "login", "not a bot", "cookies")
    )


def _clear_dir(outdir: Path) -> None:
    for item in outdir.iterdir():
        try:
            if item.is_dir():
                shutil.rmtree(item, ignore_errors=True)
            else:
                item.unlink()
        except OSError:
            pass


def _youtube_client_opts() -> dict:
    # Datacenter IPs often get "Sign in to confirm you're not a bot".
    # android_vr needs no login and sometimes passes where the default fails.
    return {"extractor_args": {"youtube": {"player_client": ["android_vr"]}}}


def _download_video(url: str, outdir: Path) -> tuple[Path, str]:
    attempts = [{}, _youtube_client_opts()] if _is_youtube(url) else [{}]
    last_error: Exception | None = None
    info = None
    for extra in attempts:
        opts = _ydl_options(outdir, audio=False)
        opts.update(extra)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
            break
        except yt_dlp.utils.DownloadError as exc:
            last_error = exc
            _clear_dir(outdir)
            if not _auth_error(exc):
                break
    if info is None:
        raise last_error or yt_dlp.utils.DownloadError("no info")

    entry = info
    if isinstance(info, dict) and info.get("entries"):
        entry = next((e for e in info["entries"] if e), info)

    path = _pick_file(outdir)
    if path is None:
        raise yt_dlp.utils.DownloadError("no file after download")

    title = (entry.get("title") if isinstance(entry, dict) else None) or path.stem
    return path, title


def _audio_from_source(
    source: str, outdir: Path, extra: dict
) -> tuple[Path, dict]:
    opts = _ydl_options(outdir, audio=True)
    opts.update(extra)
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(source, download=True)

    entry = info["entries"][0] if info.get("entries") else info
    path = None
    for item in entry.get("requested_downloads") or []:
        candidate = item.get("filepath")
        if candidate and Path(candidate).is_file():
            path = Path(candidate)
    if path is None:
        path = _pick_file(outdir)
    if path is None:
        raise yt_dlp.utils.DownloadError("no file after download")
    return path, entry


def _search_soundcloud(query: str, outdir: Path) -> tuple[Path, dict]:
    opts = _ydl_options(outdir, audio=True)
    opts.update({"extract_flat": True, "skip_download": True})
    with yt_dlp.YoutubeDL(opts) as ydl:
        results = ydl.extract_info(f"scsearch5:{query}", download=False)

    entries = [e for e in (results.get("entries") or []) if e]
    last_error: Exception | None = None
    # The first result is sometimes DRM-protected; try a few more.
    for entry in entries[:4]:
        url = entry.get("url") or entry.get("webpage_url")
        if not url:
            continue
        try:
            return _audio_from_source(url, outdir, {})
        except yt_dlp.utils.DownloadError as exc:
            last_error = exc
            _clear_dir(outdir)
    raise last_error or yt_dlp.utils.DownloadError("no playable SoundCloud result")


def _download_audio(query: str, outdir: Path) -> tuple[Path, dict]:
    if URL_RE.search(query):
        candidates = [(query, {})]
        if _is_youtube(query):
            candidates.append((query, _youtube_client_opts()))
    else:
        candidates = [
            (f"ytsearch1:{query}", {}),
            (f"ytsearch1:{query}", _youtube_client_opts()),
        ]

    last_error: Exception | None = None
    for source, extra in candidates:
        try:
            return _audio_from_source(source, outdir, extra)
        except yt_dlp.utils.DownloadError as exc:
            last_error = exc
            _clear_dir(outdir)

    if not URL_RE.search(query):
        try:
            return _search_soundcloud(query, outdir)
        except yt_dlp.utils.DownloadError as exc:
            last_error = exc
    raise last_error or yt_dlp.utils.DownloadError("no info")


# --- handlers --------------------------------------------------------------


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        WELCOME,
        parse_mode=ParseMode.HTML,
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


async def cmd_music(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = " ".join(context.args or []).strip()
    if not query:
        await update.effective_message.reply_text(
            "Напишите название: <code>/music Кино — Группа крови</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    async with SEMAPHORE:
        await handle_music(update.effective_message, query)


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message or not message.text:
        return
    text = message.text.strip()
    match = URL_RE.search(text)
    async with SEMAPHORE:
        if match:
            await handle_video(message, match.group(0))
        else:
            await handle_music(message, text)


async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message or not message.photo:
        return
    async with SEMAPHORE:
        await handle_photo(message)


async def on_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return
    async with SEMAPHORE:
        await handle_media(message)


async def on_unsupported(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "Пришлите ссылку на видео, название песни или фото/видео из фильма 🙂"
    )


async def handle_video(message, url: str) -> None:
    status = await message.reply_text("🎬 Скачиваю видео…")
    outdir = Path(tempfile.mkdtemp(prefix="tgdl-video-"))
    try:
        await message.chat.send_action(ChatAction.UPLOAD_VIDEO)
        try:
            path, title = await _run_in_thread(_download_video, url, outdir)
        except asyncio.TimeoutError:
            await _edit(status, "⌛ Скачивание заняло слишком много времени.")
            return
        except yt_dlp.utils.DownloadError as exc:
            await _edit(status, _friendly_error(exc))
            return
        except Exception:
            log.exception("video download failed: %s", url)
            await _edit(status, "❌ Не получилось скачать видео. Ссылка рабочая?")
            return

        size = path.stat().st_size
        if size > MAX_UPLOAD:
            await _edit(
                status,
                "📦 Видео весит {:.0f} МБ — это больше лимита Telegram "
                "в 50 МБ для ботов.".format(size / 1024 / 1024),
            )
            return

        caption = html.escape(_trim(title, 900))
        await _edit(status, "📤 Отправляю видео…")
        try:
            with path.open("rb") as fh:
                await message.reply_video(
                    fh,
                    filename=_file_name(path),
                    supports_streaming=True,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    read_timeout=120,
                    write_timeout=300,
                )
        except BadRequest:
            with path.open("rb") as fh:
                await message.reply_document(
                    fh,
                    filename=_file_name(path),
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    read_timeout=120,
                    write_timeout=300,
                )
        await _delete(status)
    finally:
        shutil.rmtree(outdir, ignore_errors=True)


async def handle_music(message, query: str) -> None:
    status = await message.reply_text(
        "🎧 Ищу «{}»…".format(_trim(query.replace("\n", " "), 100))
    )
    outdir = Path(tempfile.mkdtemp(prefix="tgdl-audio-"))
    try:
        await message.chat.send_action(ChatAction.UPLOAD_VOICE)
        try:
            path, entry = await _run_in_thread(_download_audio, query, outdir)
        except asyncio.TimeoutError:
            await _edit(status, "⌛ Поиск занял слишком много времени.")
            return
        except yt_dlp.utils.DownloadError as exc:
            await _edit(status, _friendly_error(exc))
            return
        except Exception:
            log.exception("audio download failed: %s", query)
            await _edit(status, "❌ Не получилось найти трек. Попробуйте иначе.")
            return

        if path.stat().st_size > MAX_UPLOAD:
            await _edit(status, "📦 Трек слишком большой для отправки (лимит 50 МБ).")
            return

        title = entry.get("track") or entry.get("title") or path.stem
        artist = (
            entry.get("artist")
            or entry.get("creator")
            or entry.get("uploader")
            or "Неизвестен"
        )
        duration = int(entry.get("duration") or 0)
        caption = "🎵 <b>{}</b>\n{}".format(
            html.escape(_trim(title, 64)), html.escape(_trim(artist, 64))
        )

        await _edit(status, "📤 Отправляю трек…")
        with path.open("rb") as fh:
            await message.reply_audio(
                fh,
                filename=_file_name(path),
                title=_trim(title, 64),
                performer=_trim(artist, 64),
                duration=duration,
                caption=caption,
                parse_mode=ParseMode.HTML,
                read_timeout=120,
                write_timeout=300,
            )
        await _delete(status)
    finally:
        shutil.rmtree(outdir, ignore_errors=True)


# --- entry point -----------------------------------------------------------


def _setup_console() -> None:
    """Make Russian logs readable on the Windows console (cp866 -> UTF-8)."""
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
    """Tiny HTTP server so free hosts (Render/Koyeb) see an open port."""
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
    """Check that the Bot API is reachable, with a human hint if it is blocked."""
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


def main() -> None:
    _setup_console()
    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        level=logging.INFO,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # hide token in URLs

    load_dotenv()
    log.info("Cookies: %s", _cookies_path() or "none")
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token or token == "PASTE_YOUR_TOKEN_HERE":
        raise SystemExit(
            "Нет токена.\n"
            "Создайте файл .env рядом с bot.py со строкой:\n"
            "    TELEGRAM_BOT_TOKEN=123456:ABC...\n"
            "Токен выдаёт @BotFather в Telegram (команда /newbot)."
        )

    proxy = os.environ.get("PROXY_URL", "").strip() or None
    api_base = os.environ.get("TELEGRAM_API_BASE", "").strip().rstrip("/")
    public_url = (
        os.environ.get("WEBHOOK_URL", "").strip()
        or os.environ.get("RENDER_EXTERNAL_URL", "").strip()
    ).rstrip("/")
    port = os.environ.get("PORT", "").strip()

    # In webhook mode the web server takes the port itself.
    if port.isdigit() and not public_url:
        _start_health_server(int(port))

    _preflight(proxy, api_base + "/bot" if api_base else "https://api.telegram.org/bot")

    if os.environ.get("DIAG_ON_START", "").strip():
        def _diagnose() -> None:
            outdir = Path(tempfile.mkdtemp(prefix="tgdl-diag-"))
            try:
                path, entry = _download_audio(
                    "Nirvana Smells Like Teen Spirit", outdir
                )
                log.info(
                    "DIAG ok: %s (%.2f MB, source=%s)",
                    path.name,
                    path.stat().st_size / 1024 / 1024,
                    entry.get("extractor_key"),
                )
            except Exception as exc:  # noqa: BLE001 - diagnostics only
                log.info("DIAG fail: %s", str(exc)[:500])
            finally:
                shutil.rmtree(outdir, ignore_errors=True)

        threading.Thread(target=_diagnose, daemon=True).start()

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
        # A relay in front of api.telegram.org (for blocked regions).
        builder = builder.base_url(api_base + "/bot").base_file_url(
            api_base + "/file/bot"
        )
    app = builder.build()
    app.add_handler(CommandHandler(["start", "help"], cmd_start))
    app.add_handler(CommandHandler("music", cmd_music))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(MessageHandler(filters.PHOTO, on_photo))
    app.add_handler(
        MessageHandler(
            filters.VIDEO | filters.VIDEO_NOTE | filters.ANIMATION,
            on_media,
        )
    )
    app.add_handler(
        MessageHandler(filters.Document.IMAGE | filters.Document.VIDEO, on_media)
    )
    app.add_handler(MessageHandler(~filters.TEXT, on_unsupported))

    log.info("Бот запущен. Остановить: Ctrl+C")
    if public_url:
        # Hosted mode (Render/Koyeb): Telegram calls our webhook and wakes the
        # free instance up, so no separate keep-alive pinger is needed.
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

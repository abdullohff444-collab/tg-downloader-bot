"""Existing features kept alive: video download, music search, movie recognition."""

from __future__ import annotations

import asyncio
import base64
import html
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path

import yt_dlp
from telegram.constants import ChatAction
from telegram.error import TelegramError

import config
from handlers import common
from services import ai, files
from utils import navigation
from utils.validators import ValidationError, extract_url, validate_public_url

log = logging.getLogger("media-hub.legacy")

URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
SEMAPHORE = asyncio.Semaphore(3)
SECRET_COOKIES = Path("/etc/secrets/cookies.txt")

MOVIE_PROMPT = (
    "Определи, из какого фильма или сериала этот кадр. Ответь кратко:\n"
    "1) Название (оригинальное и русское), год выхода.\n"
    "2) Уверенность: высокая / средняя / низкая.\n"
    "3) Какая это сцена или персонаж и по каким признакам ты узнал.\n"
    "Смотри на лица, одежду, обстановку и стиль съёмки. Не полагайся на надписи "
    "в кадре: это может быть трейлер, субтитры или мем. Если однозначно определить "
    "нельзя, перечисли 2–3 наиболее вероятных варианта с примерной уверенностью. "
    "Не выдумывай название, которого не знаешь."
)


def _cookies_path() -> Path | None:
    env_path = os.environ.get("COOKIES_FILE", "").strip()
    for candidate in (
        Path(env_path) if env_path else None,
        SECRET_COOKIES,
        config.BASE_DIR / "cookies.txt",
    ):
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


def _friendly_error(exc: Exception, lang: str) -> str:
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(exc))
    low = text.lower()
    log.warning("download error: %s", text.strip()[:500])
    if "unsupported url" in low:
        return t_key("e_unsupported", lang)
    if "youtube" in low and ("not a bot" in low or "sign in" in low):
        return t_key("e_youtube", lang)
    if "sign in" in low or "login" in low or "log in" in low:
        return t_key("e_login", lang)
    if "private" in low:
        return t_key("e_private", lang)
    if "not found" in low or "unavailable" in low or "removed" in low:
        return t_key("e_notfound", lang)
    return t_key("e_download", lang)


def t_key(key: str, lang: str) -> str:
    from utils.i18n import t

    return t(key, lang)


def _ydl_options(outdir: Path, audio: bool) -> dict:
    opts = {
        "outtmpl": str(outdir / "%(title).80B [%(id)s].%(ext)s"),
        "ffmpeg_location": config.FFMPEG,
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
        opts["format"] = "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b"
        opts["merge_output_format"] = "mp4"
    return opts


def _pick_file(outdir: Path) -> Path | None:
    files_found = [
        p
        for p in outdir.iterdir()
        if p.is_file() and not p.name.endswith((".part", ".ytdl"))
    ]
    return max(files_found, key=lambda p: p.stat().st_size, default=None)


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


def _audio_from_source(source: str, outdir: Path, extra: dict) -> tuple[Path, dict]:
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


async def handle_video(message, url: str, lang: str) -> None:
    try:
        await common.run_blocking(validate_public_url, url, timeout=15)
    except (ValidationError, asyncio.TimeoutError):
        await common.send_text(message, t_key("e_download", lang), lang)
        return
    status = await message.reply_text(t_key("st_download", lang))
    outdir = files.temp_dir("mh-video-")
    try:
        await message.chat.send_action(ChatAction.UPLOAD_VIDEO)
        try:
            path, title = await common.run_blocking(_download_video, url, outdir)
        except asyncio.TimeoutError:
            await common.edit(
                status, t_key("e_timeout", lang), navigation.error_nav(lang, "video_download")
            )
            return
        except yt_dlp.utils.DownloadError as exc:
            await common.edit(
                status,
                _friendly_error(exc, lang),
                navigation.error_nav(lang, "video_download"),
            )
            return
        except Exception:  # noqa: BLE001 - user-facing fallback
            log.exception("video download failed: %s", url)
            await common.edit(
                status, t_key("e_download", lang), navigation.error_nav(lang, "video_download")
            )
            return

        size = path.stat().st_size
        if size > config.MAX_UPLOAD_BYTES:
            await common.edit(
                status,
                t_key("e_send_size", lang).format(mb=size / 1024 / 1024),
                navigation.error_nav(lang, "video_download"),
            )
            return

        await common.safe_delete(status)
        await common.finish_file(
            message,
            path,
            "video_download",
            lang,
            caption="<b>{}</b>".format(html.escape(title[:900])),
            kind="video",
            input_text=url,
        )
    finally:
        files.cleanup(outdir)


async def handle_music(message, query: str, lang: str) -> None:
    status = await message.reply_text(
        t_key("st_working", lang) + " " + html.escape(query[:100])
    )
    outdir = files.temp_dir("mh-audio-")
    try:
        await message.chat.send_action(ChatAction.UPLOAD_VOICE)
        try:
            path, entry = await common.run_blocking(_download_audio, query, outdir)
        except asyncio.TimeoutError:
            await common.edit(
                status, t_key("e_timeout", lang), navigation.error_nav(lang, "music_find")
            )
            return
        except yt_dlp.utils.DownloadError as exc:
            await common.edit(
                status, _friendly_error(exc, lang), navigation.error_nav(lang, "music_find")
            )
            return
        except Exception:  # noqa: BLE001
            log.exception("audio download failed: %s", query)
            await common.edit(
                status, t_key("e_notfound", lang), navigation.error_nav(lang, "music_find")
            )
            return

        if path.stat().st_size > config.MAX_UPLOAD_BYTES:
            await common.edit(
                status,
                t_key("e_send_size", lang).format(mb=50),
                navigation.error_nav(lang, "music_find"),
            )
            return

        title = entry.get("track") or entry.get("title") or path.stem
        artist = (
            entry.get("artist")
            or entry.get("creator")
            or entry.get("uploader")
            or "?"
        )
        caption = "🎵 <b>{}</b>\n{}".format(
            html.escape(str(title)[:64]), html.escape(str(artist)[:64])
        )
        await common.safe_delete(status)
        await common.finish_file(
            message,
            path,
            "music_find",
            lang,
            caption=caption,
            kind="audio",
            input_text=query,
            title=str(title),
        )
    finally:
        files.cleanup(outdir)


def _frame(video: Path, outdir: Path) -> Path:
    import subprocess

    frame = outdir / "frame.jpg"
    for ts in ("1", "0"):
        proc = subprocess.run(
            [
                config.FFMPEG,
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
            timeout=60,
        )
        if proc.returncode == 0 and frame.is_file() and frame.stat().st_size > 0:
            return frame
    raise RuntimeError("no frame")


async def identify_movie(message, image: bytes, mime: str, lang: str, status=None) -> None:
    if status is None:
        status = await message.reply_text(t_key("st_recognizing", lang))
    try:
        text = await common.run_blocking(
            ai.vision,
            image,
            mime,
            MOVIE_PROMPT,
            lang,
            0.2,
            800,
            timeout=config.AI_TIMEOUT,
        )
    except asyncio.TimeoutError:
        await common.edit(status, t_key("e_timeout", lang), navigation.error_nav(lang, "movie"))
        return
    except Exception as exc:  # noqa: BLE001 - friendly error
        log.warning("movie recognition failed: %s", str(exc)[:300])
        await common.edit(
            status, common.ai_error_text(exc, lang), navigation.error_nav(lang, "movie")
        )
        return
    if not text:
        text = t_key("e_notfound", lang)
    await common.safe_delete(status)
    await common.finish_text(message, text, "movie", lang, input_text="кадр")


async def handle_movie_photo(message, lang: str) -> None:
    photo = message.photo[-1]
    if int(getattr(photo, "file_size", 0) or 0) > config.MAX_INPUT_BYTES:
        await common.send_text(message, t_key("e_too_big", lang), lang)
        return
    tg_file = await photo.get_file()
    image = bytes(await tg_file.download_as_bytearray())
    await identify_movie(message, image, "image/jpeg", lang)


async def handle_movie_media(message, lang: str) -> None:
    media = message.video or message.video_note or message.animation or message.document
    if media is None:
        return
    mime = (getattr(media, "mime_type", "") or "").lower()
    status = await message.reply_text(t_key("st_recognizing", lang))
    outdir = files.temp_dir("mh-movie-")
    try:
        if message.document is not None and mime.startswith("image/"):
            tg_file = await media.get_file()
            image = bytes(await tg_file.download_as_bytearray())
            await identify_movie(message, image, mime, lang, status=status)
            return
        path = await files.download_media(media, outdir, "input" + (Path(getattr(media, "file_name", "") or "").suffix or ".mp4"))
        frame = await common.run_blocking(_frame, path, outdir, timeout=90)
        await identify_movie(message, frame.read_bytes(), "image/jpeg", lang, status=status)
    except files.FileTooBig:
        await common.edit(
            status, t_key("e_too_big", lang), navigation.error_nav(lang, "movie")
        )
    except TelegramError:
        await common.edit(
            status, t_key("e_media_small", lang), navigation.error_nav(lang, "movie")
        )
    except Exception:  # noqa: BLE001 - friendly fallback
        log.exception("movie media failed")
        await common.edit(
            status, t_key("e_generic", lang), navigation.error_nav(lang, "movie")
        )
    finally:
        files.cleanup(outdir)


async def on_text(update, lang: str) -> None:
    message = update.effective_message
    text = (message.text or "").strip()
    url = extract_url(text)
    async with SEMAPHORE:
        if url:
            await handle_video(message, url, lang)
        else:
            await handle_music(message, text, lang)


async def on_photo(update, lang: str) -> None:
    async with SEMAPHORE:
        await handle_movie_photo(update.effective_message, lang)


async def on_media(update, lang: str) -> None:
    async with SEMAPHORE:
        await handle_movie_media(update.effective_message, lang)

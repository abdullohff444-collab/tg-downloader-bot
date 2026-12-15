"""Telegram UI for reverse lyrics search."""

from __future__ import annotations

import html
import logging

from telegram import InlineKeyboardButton as B
from telegram import InlineKeyboardMarkup as M

from database import states
from handlers import common
from keyboards import main as kb
from modules.music import lyrics_search as core
from utils import navigation
from utils.i18n import t

log = logging.getLogger("media-hub.lyrics")
TOOL = "lyrics_search"
PAGE_SIZE = 4


def _esc(text: str) -> str:
    return html.escape(str(text or ""), quote=True)


def _fmt_duration(seconds: int | None) -> str:
    if not seconds or seconds <= 0:
        return "—"
    minutes, sec = divmod(int(seconds), 60)
    return f"{minutes}:{sec:02d}"


def _match_label(match: core.LyricsMatch, lang: str) -> str:
    percent = max(0, min(100, round(match.score * 100)))
    notes = {
        "exact": "lyr_match_exact",
        "partial": "lyr_match_partial",
        "metadata": "lyr_match_metadata",
    }
    note_key = notes.get(match.match_note, "lyr_match_partial")
    return f"{percent}% · {t(note_key, lang)}"


def _source_label(source: str) -> str:
    return {"lrclib": "LRCLIB", "genius": "Genius"}.get(source, source or "—")


def render_list(lang: str, query: str, matches: list[core.LyricsMatch], offset: int) -> tuple[str, M]:
    total = len(matches)
    offset = max(0, min(offset, max(0, total - 1)))
    visible = matches[offset : offset + PAGE_SIZE]
    lines = [
        f"<b>{t('lyr_results_title', lang)}</b>",
        f"<i>{_esc(query[:100])}</i>",
        "",
    ]
    for number, match in enumerate(visible, start=offset + 1):
        title = _esc(match.title)
        if match.url:
            title = f'<a href="{_esc(match.url)}">{title}</a>'
        lines.append(f"<b>{number}. {title}</b>")
        lines.append(f"{t('lyr_artist', lang)}: {_esc(match.artist or '—')}")
        if match.album:
            lines.append(f"{t('lyr_album', lang)}: {_esc(match.album)}")
        lines.append(
            f"{t('lyr_duration', lang)}: {_fmt_duration(match.duration)} · "
            f"{_source_label(match.source)} · {_match_label(match, lang)}"
        )
        lines.append("")
    lines.append(
        t(
            "lyr_page_info",
            lang,
            start=offset + 1,
            end=offset + len(visible),
            total=total,
        )
    )

    rows: list[list[B]] = []
    for index, match in enumerate(visible, start=offset):
        label = f"🎵 {index + 1}. {match.title} — {match.artist or '—'}"
        rows.append([B(label[:48], callback_data=f"lyr:open:{index}:{offset}")])
    if offset + PAGE_SIZE < total:
        rows.append([B(t("lyr_next", lang), callback_data=f"lyr:page:{offset + PAGE_SIZE}")])
    if offset > 0:
        rows.append([B(t("lyr_prev", lang), callback_data=f"lyr:page:{max(0, offset - PAGE_SIZE)}")])
    rows.append([B(t("lyr_new_search", lang), callback_data="lyr:new")])
    rows.extend(navigation.nav_footer(lang, TOOL))
    return "\n".join(lines), M(rows)


def render_detail(lang: str, match: core.LyricsMatch, offset: int) -> tuple[str, M]:
    title = _esc(match.title)
    lines = [
        f"<b>{t('lyr_detail_title', lang)}</b>",
        f"<b>{title}</b>",
        f"{t('lyr_artist', lang)}: {_esc(match.artist or '—')}",
        f"{t('lyr_album', lang)}: {_esc(match.album or '—')}",
        f"{t('lyr_duration', lang)}: {_fmt_duration(match.duration)}",
        f"{t('lyr_source', lang)}: {_source_label(match.source)}",
        f"{t('lyr_match', lang)}: {_match_label(match, lang)}",
    ]
    if match.url:
        lines.append(f'{t("lyr_link", lang)}: <a href="{_esc(match.url)}">{_esc(match.url[:80])}</a>')
    lines.append("")
    lines.append(t("lyr_no_lyrics_note", lang))
    rows = [
        [B(t("lyr_audio", lang), callback_data=f"lyr:audio:{offset}")],
        [B(t("lyr_back_results", lang), callback_data=f"lyr:page:{_page_of(offset)}")],
        [B(t("lyr_new_search", lang), callback_data="lyr:new")],
        *navigation.nav_footer(lang, TOOL),
    ]
    return "\n".join(lines), M(rows)


def _page_of(index: int) -> int:
    return (max(0, index) // PAGE_SIZE) * PAGE_SIZE


def _detail_markup(lang: str, index: int) -> M:
    return M(
        [
            [B(t("lyr_back_results", lang), callback_data=f"lyr:page:{_page_of(index)}")],
            [B(t("lyr_new_search", lang), callback_data="lyr:new")],
            *navigation.nav_footer(lang, TOOL),
        ]
    )


def friendly_error(exc: Exception, lang: str) -> str:
    key = "e_lyrics_unavailable"
    if isinstance(exc, core.EmptyQuery):
        key = "e_lyrics_empty"
    elif isinstance(exc, core.QueryTooShort):
        key = "e_lyrics_short"
    elif isinstance(exc, core.QueryTooLong):
        key = "e_lyrics_long"
    elif isinstance(exc, core.NoResults):
        key = "e_lyrics_noresults"
    elif isinstance(exc, core.RateLimited):
        key = "e_lyrics_rate"
    elif isinstance(exc, core.UpstreamTimeout):
        key = "e_lyrics_timeout"
    elif isinstance(exc, core.SourceUnavailable):
        key = "e_lyrics_unavailable"
    return t(key, lang)


def _load(uid: int) -> tuple[str, list[core.LyricsMatch]]:
    state = states.get(uid)
    if state.get("tool") != TOOL:
        return "", []
    data = state.get("data") or {}
    matches = []
    for raw in data.get("matches") or []:
        try:
            matches.append(core.LyricsMatch.from_dict(raw))
        except (TypeError, ValueError):
            continue
    return str(data.get("query") or ""), matches


async def search_text(update, text: str, lang: str) -> None:
    message = update.effective_message
    uid = common.user_id(update)
    # Show progress by editing the current prompt when possible.
    await common.edit(message, t("st_lyrics_searching", lang), navigation.prompt_markup(lang, TOOL))
    try:
        outcome = await common.run_blocking(core.search_lyrics, text, timeout=30)
    except core.LyricsError as exc:
        log.info("lyrics search failed: %s", exc)
        states.set(uid, TOOL, "wait_text", {"query": text[:300]})
        await common.edit(
            message,
            friendly_error(exc, lang),
            navigation.error_nav(lang, TOOL, retry=True),
        )
        return
    except Exception:  # noqa: BLE001 - never crash the bot on a provider bug
        log.exception("lyrics search crashed")
        states.set(uid, TOOL, "wait_text", {"query": text[:300]})
        await common.edit(
            message,
            t("e_lyrics_unavailable", lang),
            navigation.error_nav(lang, TOOL, retry=True),
        )
        return

    matches = outcome.matches
    data = {
        "query": outcome.query,
        "matches": [match.to_dict() for match in matches],
        "statuses": outcome.statuses,
    }
    states.set(uid, TOOL, "results", data)
    text_out, markup = render_list(lang, outcome.query, matches, 0)
    await common.edit(message, text_out, markup)


async def on_callback(update, _context, lang: str, data: str) -> None:
    query = update.callback_query
    message = query.message if query else None
    if message is None:
        return
    uid = common.user_id(update)
    parts = data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    if action == "new":
        states.set(uid, TOOL, "wait_text", {})
        await common.edit(
            message,
            t("p_lyrics_search", lang),
            kb.cancel_menu(lang, TOOL),
        )
        return

    stored_query, matches = _load(uid)
    if not matches:
        states.set(uid, TOOL, "wait_text", {})
        await common.edit(
            message,
            t("e_lyrics_session", lang),
            navigation.prompt_markup(lang, TOOL),
        )
        return

    if action == "page":
        try:
            offset = int(parts[2])
        except (IndexError, ValueError):
            offset = 0
        text_out, markup = render_list(lang, stored_query, matches, offset)
        await common.edit(message, text_out, markup)
        return

    if action == "open" and len(parts) >= 3:
        try:
            index = int(parts[2])
        except ValueError:
            return
        if not 0 <= index < len(matches):
            return
        text_out, markup = render_detail(lang, matches[index], index)
        await common.edit(message, text_out, markup)
        return

    if action == "audio" and len(parts) >= 3:
        from handlers import legacy

        try:
            index = int(parts[2])
        except ValueError:
            return
        if not 0 <= index < len(matches):
            return
        match = matches[index]
        audio_query = match.audio_query[:150]
        await common.edit(
            message,
            t("lyr_audio_searching", lang, query=_esc(audio_query)),
            _detail_markup(lang, index),
        )
        if await common.allow(update, "heavy"):
            await legacy.handle_music(message, audio_query, lang)

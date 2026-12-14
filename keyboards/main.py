"""Menus and small keyboards."""

from __future__ import annotations

from telegram import InlineKeyboardButton as B
from telegram import InlineKeyboardMarkup as M

from config import LANGUAGES
from utils.i18n import t

CATEGORIES = (
    ("video", "cat_video"),
    ("music", "cat_music"),
    ("images", "cat_images"),
    ("ai", "cat_ai"),
    ("docs", "cat_docs"),
    ("extra", "cat_extra"),
    ("history", "cat_history"),
    ("favorites", "cat_favorites"),
    ("settings", "cat_settings"),
    ("help", "cat_help"),
)

TOOLS = {
    "video": ("video_download", "movie", "subtitles"),
    "music": ("music_find", "vocal", "clean", "convert", "editor", "stt"),
    "images": ("thumbnail", "bgremove", "enhance", "collage"),
    "ai": ("assistant", "ocr", "translate", "summarize", "image_analyze"),
    "docs": ("pdf_merge", "pdf_split", "pdf_compress", "zip"),
    "extra": ("qr", "speedtest", "link"),
}


def main_menu(lang: str) -> M:
    rows = [
        [
            B(t("cat_video", lang), callback_data="c:video"),
            B(t("cat_music", lang), callback_data="c:music"),
        ],
        [
            B(t("cat_images", lang), callback_data="c:images"),
            B(t("cat_ai", lang), callback_data="c:ai"),
        ],
        [
            B(t("cat_docs", lang), callback_data="c:docs"),
            B(t("cat_extra", lang), callback_data="c:extra"),
        ],
        [
            B(t("cat_history", lang), callback_data="h:0"),
            B(t("cat_favorites", lang), callback_data="f:0"),
        ],
        [
            B(t("cat_settings", lang), callback_data="s"),
            B(t("cat_help", lang), callback_data="help"),
        ],
    ]
    return M(rows)


def category_menu(category: str, lang: str) -> M:
    keys = TOOLS.get(category, ())
    buttons = [B(t(f"tool_{key}", lang), callback_data=f"t:{key}") for key in keys]
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    rows.append([B(t("back", lang), callback_data="m")])
    return M(rows)


def back_menu(lang: str, target: str = "m") -> M:
    return M([[B(t("back", lang), callback_data=target)]])


def cancel_menu(lang: str) -> M:
    return M(
        [
            [B(t("cancel", lang), callback_data="cancel")],
            [B(t("menu", lang), callback_data="m")],
        ]
    )


def done_menu(lang: str, done: str, clear: str | None = None) -> M:
    rows = [[B(t("done", lang), callback_data=done)]]
    if clear:
        rows.append([B(t("clear", lang), callback_data=clear)])
    rows.append([B(t("cancel", lang), callback_data="cancel")])
    return M(rows)


def language_menu(lang: str) -> M:
    rows = []
    for code in LANGUAGES:
        rows.append([B(t(f"lang_{code}", lang), callback_data=f"lang:{code}")])
    rows.append([B(t("back", lang), callback_data="s")])
    return M(rows)


def target_language_menu(lang: str) -> M:
    codes = ("ru", "en", "uz", "es", "de", "fr", "tr", "ar", "zh")
    buttons = [
        B(t(f"lang_{code}", lang), callback_data=f"tr:{code}") for code in codes
    ]
    rows = [buttons[i : i + 3] for i in range(0, len(buttons), 3)]
    rows.append([B(t("back", lang), callback_data="c:ai")])
    return M(rows)


def format_menu(lang: str) -> M:
    formats = ("mp3", "wav", "flac", "ogg", "m4a")
    buttons = [B(t(f"btn_{fmt}", lang), callback_data=f"fmt:{fmt}") for fmt in formats]
    return M([buttons[:3], buttons[3:], [B(t("cancel", lang), callback_data="cancel")]])


def edit_menu(lang: str) -> M:
    rows = [
        [
            B(t("ed_speed_05", lang), callback_data="ed:0.5"),
            B(t("ed_speed_15", lang), callback_data="ed:1.5"),
            B(t("ed_speed_2", lang), callback_data="ed:2"),
        ],
        [
            B(t("ed_vol_down", lang), callback_data="ed:vol-6"),
            B(t("ed_vol_up", lang), callback_data="ed:vol+6"),
        ],
        [B(t("ed_trim", lang), callback_data="ed:trim")],
        [B(t("cancel", lang), callback_data="cancel")],
    ]
    return M(rows)


def skip_menu(lang: str, done: str = "thumb:go") -> M:
    return M(
        [
            [B(t("skip", lang), callback_data=done)],
            [B(t("cancel", lang), callback_data="cancel")],
        ]
    )


def settings_menu(lang: str, is_admin: bool = False) -> M:
    rows = [
        [B(t("s_language", lang), callback_data="s:lang")],
        [B(t("s_stats", lang), callback_data="s:stats")],
        [B(t("s_clear_history", lang), callback_data="s:clearhist")],
    ]
    if is_admin:
        rows.append([B(t("s_backup", lang), callback_data="s:backup")])
        rows.append([B(t("s_restore", lang), callback_data="s:restore")])
    rows.append([B(t("back", lang), callback_data="m")])
    return M(rows)


def history_menu(lang: str, items: list[dict], offset: int = 0, page: int = 6) -> M:
    rows = []
    for item in items:
        label = t(f"tool_{item.get('tool')}", lang)
        if label.startswith("tool_"):
            label = item.get("tool", "?")
        label = f"{label} · {str(item.get('created_at', ''))[5:16].replace('T', ' ')}"
        rows.append(
            [
                B(label[:60], callback_data=f"h:info:{item['id']}"),
                B("⭐", callback_data=f"fav:h:{item['id']}"),
            ]
        )
    nav = []
    if offset > 0:
        nav.append(B("◀", callback_data=f"h:{max(0, offset - page)}"))
    if len(items) == page:
        nav.append(B("▶", callback_data=f"h:{offset + page}"))
    if nav:
        rows.append(nav)
    rows.append([B(t("menu", lang), callback_data="m")])
    return M(rows)


def favorites_menu(lang: str, items: list[dict], offset: int = 0, page: int = 6) -> M:
    rows = []
    for item in items:
        title = (item.get("title") or "?")[:40]
        rows.append(
            [
                B(title, callback_data=f"fav:open:{item['id']}"),
                B("🗑", callback_data=f"fav:del:{item['id']}"),
            ]
        )
    nav = []
    if offset > 0:
        nav.append(B("◀", callback_data=f"f:{max(0, offset - page)}"))
    if len(items) == page:
        nav.append(B("▶", callback_data=f"f:{offset + page}"))
    if nav:
        rows.append(nav)
    rows.append([B(t("menu", lang), callback_data="m")])
    return M(rows)


def favorite_button(lang: str, history_id: int) -> M:
    return M([[B("⭐", callback_data=f"fav:h:{history_id}")]])


def assistant_menu(lang: str) -> M:
    return M(
        [
            [B("🧹 " + t("clear", lang), callback_data="ai:clear")],
            [B(t("menu", lang), callback_data="m")],
        ]
    )

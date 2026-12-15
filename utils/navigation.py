"""Navigation Manager.

Single source of truth for persistent navigation: main menu, section back
targets, retry buttons and result/error/propmt keyboards. Every handler goes
through these helpers so users never have to send /start again after an
operation finishes, fails or is cancelled.
"""

from __future__ import annotations

from telegram import InlineKeyboardButton as B
from telegram import InlineKeyboardMarkup as M

from utils.i18n import t

HOME = "m"
CATEGORY_PREFIX = "c:"
TOOL_PREFIX = "t:"
RETRY_PREFIX = "retry:"
FAVORITE_PREFIX = "fav:h:"

# Tool -> section. Keep in sync with keyboards.main.TOOLS.
TOOL_CATEGORY: dict[str, str] = {
    "video_download": "video",
    "movie": "video",
    "subtitles": "video",
    "music_find": "music",
    "lyrics_search": "music",
    "vocal": "music",
    "clean": "music",
    "convert": "music",
    "editor": "music",
    "stt": "music",
    "thumbnail": "images",
    "bgremove": "images",
    "enhance": "images",
    "collage": "images",
    "assistant": "ai",
    "ocr": "ai",
    "translate": "ai",
    "summarize": "ai",
    "image_analyze": "ai",
    "pdf_merge": "docs",
    "pdf_split": "docs",
    "pdf_compress": "docs",
    "zip": "docs",
    "qr": "extra",
    "speedtest": "extra",
    "link": "extra",
    "file_hash": "files",
    "file_info": "files",
    "archive_unpack": "files",
    "img_compress": "images",
    "img_webp": "images",
    "img_resize": "images",
    "video_compress": "video",
    "video_mp3": "video",
    "video_gif": "video",
    "pdf_to_text": "docs",
    "docx_to_text": "docs",
    "txt_to_pdf": "docs",
    "csv_to_xlsx": "data",
    "xlsx_to_csv": "data",
    "json_format": "data",
    "audio_tags": "audio",
    "audio_cover": "audio",
    "audio_tag_edit": "audio",
    "passgen": "productivity",
    "b64_encode": "productivity",
    "b64_decode": "productivity",
    "text_stats": "productivity",
}

# Tools whose prompt can be re-opened from a finished result.
REPEATABLE: frozenset[str] = frozenset(
    {
        "video_download",
        "movie",
        "music_find",
        "lyrics_search",
        "subtitles",
        "vocal",
        "clean",
        "convert",
        "editor",
        "stt",
        "thumbnail",
        "bgremove",
        "enhance",
        "collage",
        "ocr",
        "translate",
        "summarize",
        "image_analyze",
        "qr",
        "pdf_merge",
        "pdf_split",
        "pdf_compress",
        "zip",
        "link",
        "speedtest",
        "file_hash",
        "file_info",
        "archive_unpack",
        "img_compress",
        "img_webp",
        "img_resize",
        "video_compress",
        "video_mp3",
        "video_gif",
        "pdf_to_text",
        "docx_to_text",
        "txt_to_pdf",
        "csv_to_xlsx",
        "xlsx_to_csv",
        "json_format",
        "audio_tags",
        "audio_cover",
        "audio_tag_edit",
        "passgen",
        "b64_encode",
        "b64_decode",
        "text_stats",
    }
)


def known_tool(tool: str) -> bool:
    return tool in TOOL_CATEGORY


def is_repeatable(tool: str | None) -> bool:
    return bool(tool) and tool in REPEATABLE


def category_of(tool: str | None) -> str | None:
    return TOOL_CATEGORY.get(tool or "")


def back_target(tool: str | None = None) -> str:
    """Callback data for the "back" button of a tool (its section or home)."""
    category = category_of(tool)
    return f"{CATEGORY_PREFIX}{category}" if category else HOME


def home_button(lang: str) -> B:
    return B(t("menu", lang), callback_data=HOME)


def back_button(lang: str, tool: str | None = None, target: str | None = None) -> B:
    return B(t("back", lang), callback_data=target or back_target(tool))


def repeat_button(lang: str, tool: str) -> B:
    return B(t("retry", lang), callback_data=f"{RETRY_PREFIX}{tool}")


def _back_home_rows(lang: str, tool: str | None = None, target: str | None = None) -> list[list[B]]:
    destination = target or back_target(tool)
    if destination == HOME:
        return [[home_button(lang)]]
    return [[B(t("back", lang), callback_data=destination), home_button(lang)]]


def result_markup(
    lang: str,
    tool: str | None = None,
    favorite_id: int | None = None,
    retry: bool | None = None,
) -> M:
    """Keyboard under a successful result: repeat (when applicable), back, home."""
    rows: list[list[B]] = []
    if favorite_id is not None:
        rows.append([B("⭐", callback_data=f"{FAVORITE_PREFIX}{favorite_id}")])
    allow_retry = is_repeatable(tool) if retry is None else bool(retry and tool)
    if allow_retry and tool:
        rows.append([repeat_button(lang, tool)])
    rows.extend(_back_home_rows(lang, tool))
    return M(rows)


def error_nav(lang: str, tool: str | None = None, retry: bool = False) -> M:
    """Keyboard under an error or informational message."""
    rows: list[list[B]] = []
    if retry and tool:
        rows.append([repeat_button(lang, tool)])
    rows.extend(_back_home_rows(lang, tool))
    return M(rows)


def prompt_markup(
    lang: str,
    tool: str | None = None,
    extra_rows: list[list[B]] | None = None,
) -> M:
    """Keyboard while waiting for user input: cancel + back + home."""
    rows: list[list[B]] = list(extra_rows or [])
    rows.append([B(t("cancel", lang), callback_data="cancel")])
    rows.extend(_back_home_rows(lang, tool))
    return M(rows)


def nav_footer(lang: str, tool: str | None = None) -> list[list[B]]:
    """Rows to append to custom menus (collect/done screens)."""
    return _back_home_rows(lang, tool)

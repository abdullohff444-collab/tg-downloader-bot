"""Navigation manager and persistent navigation keyboards."""

from __future__ import annotations

import asyncio
from pathlib import Path

from database import db, events, history, users
from handlers import common
from keyboards import main as kb
from utils import navigation


def _callbacks(markup) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row]


def test_every_menu_tool_has_category() -> None:
    for category, tools in kb.TOOLS.items():
        for tool in tools:
            assert navigation.category_of(tool) == category, tool
            assert navigation.known_tool(tool), tool


def test_result_markup_has_favorite_retry_back_home() -> None:
    markup = navigation.result_markup("ru", "qr", favorite_id=7)
    assert _callbacks(markup) == ["fav:h:7", "retry:qr", "c:extra", "m"]


def test_non_repeatable_tool_has_no_retry() -> None:
    markup = navigation.result_markup("en", "assistant", favorite_id=1)
    data = _callbacks(markup)
    assert "retry:assistant" not in data
    assert data == ["fav:h:1", "c:ai", "m"]


def test_error_nav_returns_to_section() -> None:
    assert _callbacks(navigation.error_nav("en", "pdf_merge")) == ["c:docs", "m"]
    assert _callbacks(navigation.error_nav("ru")) == ["m"]


def test_prompt_markup_has_cancel_back_home() -> None:
    markup = navigation.prompt_markup("uz", "vocal")
    assert _callbacks(markup) == ["cancel", "c:music", "m"]


def test_known_and_repeatable_helpers() -> None:
    assert navigation.known_tool("music_find")
    assert not navigation.known_tool("unknown")
    assert navigation.is_repeatable("music_find")
    assert not navigation.is_repeatable("assistant")
    assert navigation.back_target("nope") == "m"


def test_cancel_menu_is_persistent() -> None:
    assert _callbacks(kb.cancel_menu("ru", "editor")) == ["cancel", "c:music", "m"]
    assert _callbacks(kb.cancel_menu("ru")) == ["cancel", "m"]
    done = _callbacks(kb.done_menu("ru", "docs:done", "docs:clear", "zip"))
    assert done == ["docs:done", "docs:clear", "cancel", "c:docs", "m"]
    assert _callbacks(kb.back_menu("ru", "c:docs")) == ["c:docs", "m"]


class _Sent:
    def __init__(self) -> None:
        self.markup = None

    async def edit_reply_markup(self, markup=None):
        self.markup = markup

    async def edit_text(self, *args, **kwargs):
        return None

    async def reply_text(self, *args, **kwargs):
        return _Sent()


class _Message:
    def __init__(self, uid: int = 42) -> None:
        self.chat_id = uid
        self.replies: list[dict] = []

    async def reply_text(self, text, **kwargs):
        self.replies.append({"text": text, **kwargs})
        return _Sent()

    def __getattr__(self, name):
        async def _noop(*args, **kwargs):
            return None

        return _noop

    @property
    def chat(self):
        class _Chat:
            id = self.chat_id

        return _Chat()


class _FakeUser:
    def __init__(self, uid: int = 42) -> None:
        self.id = uid
        self.username = "tester"
        self.first_name = "Test"


def test_finish_text_attaches_navigation_and_metrics(tmp_path: Path) -> None:
    db.init_db(tmp_path / "nav.db")
    users.ensure_user(_FakeUser())
    message = _Message()
    asyncio.run(common.finish_text(message, "QR ready", "qr", "ru"))
    assert message.replies and message.replies[0]["text"] == "QR ready"
    markup = message.replies[0]["reply_markup"]
    assert _callbacks(markup) == ["fav:h:1", "retry:qr", "c:extra", "m"]
    assert history.count(42) == 1
    summary = events.stats_summary()
    assert summary["all"]["success"] == 1
    assert summary["all"]["files"] == 0


def test_send_text_default_has_return_button(tmp_path: Path) -> None:
    db.init_db(tmp_path / "nav.db")
    message = _Message()
    asyncio.run(common.send_text(message, "Ошибка", "ru"))
    markup = message.replies[0]["reply_markup"]
    assert _callbacks(markup) == ["m"]

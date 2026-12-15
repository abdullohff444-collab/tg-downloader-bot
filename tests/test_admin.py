"""Owner-only admin panel: auth, services, broadcast and handler flow."""

from __future__ import annotations

import asyncio
import shutil
import sqlite3
import pytest
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter

import config
from admin import auth, broadcast, handlers as admin_handlers, service
from database import db, events, states, users
from handlers import common


class FakeUser:
    def __init__(self, uid: int, username: str = "user", first_name: str = "User") -> None:
        self.id = uid
        self.username = username
        self.first_name = first_name
        self.last_name = ""
        self.language_code = "ru"


class FakeSent:
    def __init__(self, text: str = "") -> None:
        self.text = text
        self.markup = None
        self.caption = ""
        self.document = None
        self.edited: list[tuple[str, object]] = []
        self.reply_markup = None

    async def edit_text(self, text, **kwargs):
        self.text = text
        self.markup = kwargs.get("reply_markup")
        self.edited.append((text, self.markup))
        return self

    async def edit_reply_markup(self, markup=None):
        self.reply_markup = markup

    async def reply_text(self, text, **kwargs):
        child = FakeSent(text)
        child.markup = kwargs.get("reply_markup")
        return child

    async def edit_caption(self, **kwargs):
        return self


class FakeChat:
    def __init__(self, cid: int) -> None:
        self.id = cid


class FakeMessage:
    def __init__(self, chat_id: int = 1000, text: str = "") -> None:
        self.chat_id = chat_id
        self.chat = FakeChat(chat_id)
        self.text = text
        self.caption = ""
        self.markup = None
        self.replies: list[FakeSent] = []
        self.documents: list[dict] = []
        self.photos: list[dict] = []
        self.deleted = False
        self.document = None
        self.photo = None

    async def edit_text(self, text, **kwargs):
        self.text = text
        self.markup = kwargs.get("reply_markup")
        return self

    async def edit_reply_markup(self, markup=None):
        self.reply_markup = markup

    async def reply_text(self, text, **kwargs):
        child = FakeSent(text)
        child.markup = kwargs.get("reply_markup")
        self.replies.append(child)
        return child

    async def reply_document(self, fh, filename=None, **kwargs):
        self.documents.append({"filename": filename, "data": fh.read()})
        return FakeSent(filename or "")

    async def reply_photo(self, photo, caption=None, reply_markup=None, **kwargs):
        self.photos.append({"photo": photo, "caption": caption, "markup": reply_markup})
        return FakeSent(caption or "")

    async def delete(self):
        self.deleted = True

    async def send_action(self, *args, **kwargs):
        return None


class FakeQuery:
    def __init__(self, data: str, message: FakeMessage) -> None:
        self.data = data
        self.message = message
        self.answers: list[tuple[tuple, dict]] = []

    async def answer(self, *args, **kwargs):
        self.answers.append((args, kwargs))


class FakeUpdate:
    def __init__(self, user, message=None, data: str | None = None) -> None:
        self.effective_user = user
        self.effective_message = message
        self.callback_query = FakeQuery(data, message) if data is not None and message is not None else None


class FakeBot:
    def __init__(self) -> None:
        self.messages: list[dict] = []
        self.sent: list[FakeSent] = []
        self.photos: list[dict] = []
        self.fail: dict[int, list[Exception]] = {}

    async def send_message(self, chat_id, text, **kwargs):
        self.messages.append({"chat_id": chat_id, "text": text})
        queue = self.fail.get(chat_id)
        if queue:
            exc = queue.pop(0)
            if exc is not None:
                raise exc
        sent = FakeSent(text)
        sent.chat_id = chat_id
        self.sent.append(sent)
        return sent

    async def send_photo(self, chat_id, photo, caption=None, **kwargs):
        self.photos.append({"chat_id": chat_id, "caption": caption})
        return FakeSent(caption or "")


class FakeApplication:
    def __init__(self) -> None:
        self.tasks = []

    def create_task(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.append(task)
        return task


class FakeContext:
    def __init__(self) -> None:
        self.bot = FakeBot()
        self.application = FakeApplication()


@pytest.fixture
def env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    db_path = data_dir / "media_hub.db"
    monkeypatch.setattr(config, "OWNER_ID", 1000)
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "TEMP_ROOT", tmp_path / "temp")
    (tmp_path / "temp").mkdir()
    db.init_db(db_path)
    users.ensure_user(FakeUser(2000, "regular", "Regular"), "ru")
    users.ensure_user(FakeUser(3000, "second", "Second"), "ru")
    broadcast.set_running(False)
    yield tmp_path
    broadcast.set_running(False)


def _callbacks(markup) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row]


# ---------------------------------------------------------------- auth


def test_owner_auth_only_numeric_env(env, monkeypatch) -> None:
    assert auth.is_owner(1000)
    assert auth.is_owner(FakeUser(1000))
    assert not auth.is_owner(2000)
    assert not auth.is_owner("1000")
    monkeypatch.setattr(config, "OWNER_ID", None)
    assert not auth.is_owner(1000)


def test_non_owner_cannot_open_admin_panel(env) -> None:
    message = FakeMessage(2000)
    asyncio.run(admin_handlers.cmd_admin(FakeUpdate(FakeUser(2000), message), None))
    assert message.replies[0].text == "⛔ Доступ запрещён."
    assert not any("Админ-панель Media Hub" in r.text for r in message.replies)


def test_owner_opens_admin_panel(env) -> None:
    message = FakeMessage(1000)
    asyncio.run(admin_handlers.cmd_admin(FakeUpdate(FakeUser(1000), message), None))
    reply = message.replies[0]
    assert "Админ-панель Media Hub" in reply.text
    callbacks = _callbacks(reply.markup)
    assert {"adm:dash", "adm:users:0", "adm:bc:start", "adm:bot", "adm:db", "adm:sys", "adm:log:0"} <= set(callbacks)


def test_non_owner_callback_rejected_server_side(env) -> None:
    message = FakeMessage(2000)
    update = FakeUpdate(FakeUser(2000), message, data="adm:home")
    asyncio.run(admin_handlers.on_callback(update, FakeContext()))
    assert message.text == ""  # nothing was rendered
    assert update.callback_query.answers
    assert update.callback_query.answers[-1][1].get("show_alert") is True
    assert "Доступ запрещён" in update.callback_query.answers[-1][0][0]
    assert any("denied" in row["message"] for row in events.recent_errors())


# ---------------------------------------------------------------- services


def test_backup_validation_and_restore(env) -> None:
    backup = env / "backup.db"
    db.checkpoint()
    shutil.copyfile(config.DB_PATH, backup)
    users.ensure_user(FakeUser(4000, "added", "Added"), "ru")
    assert users.get_user(4000)
    info = service.validate_backup(backup)
    assert info["users"] == 2 and "tables" in info
    result = service.restore_database(backup)
    assert users.get_user(4000) == {}
    assert users.get_user(2000)
    assert result["users"] == 2
    assert (config.DATA_DIR / "backups" / result["safety_copy"]).is_file()


def test_invalid_backups_rejected(env) -> None:
    bad = env / "bad.db"
    bad.write_text("not sqlite", encoding="utf-8")
    with pytest.raises(service.BackupError):
        service.validate_backup(bad)
    unrelated = env / "unrelated.db"
    conn = sqlite3.connect(unrelated)
    conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    with pytest.raises(service.BackupError):
        service.restore_database(unrelated)
    assert users.get_user(2000)  # live DB untouched


def test_db_integrity_dashboard_and_log(env) -> None:
    events.record_request(2000, "qr")
    events.record_result(2000, "qr", "ok", is_file=True)
    summary = service.dashboard()
    assert summary["today"]["requests"] == 1
    assert summary["all"]["files"] == 1
    ok, detail = service.integrity_check()
    assert ok and detail == "ok"
    events.log_admin(1000, "broadcast", "users=5", "ok")
    assert events.admin_log_page(8, 0)[0]["action"] == "broadcast"


def test_temp_cleanup_only_stale(env) -> None:
    import os
    import time

    root = config.TEMP_ROOT
    stale = root / "mh-stale"
    stale.mkdir()
    (stale / "a.bin").write_bytes(b"x" * 10)
    fresh = root / "mh-fresh"
    fresh.mkdir()
    (fresh / "b.bin").write_bytes(b"y" * 5)
    old = time.time() - 2 * 3600
    os.utime(stale, (old, old))
    stats = service.temp_stats()
    assert stats["count"] == 2
    result = service.cleanup_temp(60)
    assert result["removed"] == 1 and result["skipped"] == 1
    assert not stale.exists() and fresh.exists()


# ---------------------------------------------------------------- broadcast


def test_deliver_broadcast_outcomes(env, monkeypatch) -> None:
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(broadcast.asyncio, "sleep", no_sleep)
    bot = FakeBot()
    bot.fail = {
        2: [Forbidden("bot was blocked by the user")],
        3: [BadRequest("Chat not found")],
        4: [NetworkError("boom")],
        5: [RetryAfter(1), None],
    }
    progress_calls = []

    async def progress(done, stats):
        progress_calls.append(done)

    stats = asyncio.run(
        broadcast.deliver_broadcast(bot, [1, 2, 3, 4, 5], "hello", None, progress, delay=0)
    )
    assert stats == {"total": 5, "sent": 2, "blocked": 1, "unreachable": 1, "failed": 1}
    assert progress_calls == [1, 2, 3, 4, 5]
    assert [m["chat_id"] for m in bot.messages].count(5) == 2


# ---------------------------------------------------------------- callbacks/flow


def _run_callback(env, data: str, uid: int = 1000, message: FakeMessage | None = None, context=None):
    message = message or FakeMessage(uid)
    update = FakeUpdate(FakeUser(uid), message, data=data)
    context = context or FakeContext()
    asyncio.run(admin_handlers.on_callback(update, context))
    return message, update, context


def test_owner_dashboard_users_and_block(env) -> None:
    message, _, _ = _run_callback(env, "adm:dash")
    assert "Дашборд" in message.text and "За всё время" in message.text

    users_msg, _, _ = _run_callback(env, "adm:users:0")
    callbacks = _callbacks(users_msg.markup)
    assert "adm:u:2000" in callbacks and "adm:users:search" in callbacks

    card, _, _ = _run_callback(env, "adm:u:2000")
    assert "Regular" in card.text and "adm:ublockask:2000:1" in _callbacks(card.markup)

    ask, _, _ = _run_callback(env, "adm:ublockask:2000:1")
    assert "Подтвердите" in ask.text
    assert "adm:ublock:2000:1" in _callbacks(ask.markup)

    context = FakeContext()
    done, _, _ = _run_callback(env, "adm:ublock:2000:1", context=context)
    assert users.is_blocked(2000)
    assert "заблокирован" in done.text
    assert any(m["chat_id"] == 2000 for m in context.bot.messages)
    assert events.admin_log(1)[0]["action"] == "block_user"

    # Blocked user is denied by the shared gate.
    blocked_update = FakeUpdate(FakeUser(2000), FakeMessage(2000))
    assert asyncio.run(common.access_denied(blocked_update, "ru")) is True
    assert FakeMessage(2000).replies == []  # messages are created per update in real flow

    # Unblock restores access.
    _run_callback(env, "adm:ublock:2000:0", context=FakeContext())
    assert not users.is_blocked(2000)
    allowed_update = FakeUpdate(FakeUser(2000), FakeMessage(2000))
    assert asyncio.run(common.access_denied(allowed_update, "ru")) is False


def test_owner_cannot_block_self(env) -> None:
    users.ensure_user(FakeUser(1000, "owner", "Owner"), "ru")
    ask, _, _ = _run_callback(env, "adm:ublockask:1000:1")
    assert "нельзя заблокировать" in ask.text
    assert not users.is_blocked(1000)


def test_user_search_input(env) -> None:
    _run_callback(env, "adm:users:search")
    assert states.get(1000)["tool"] == "admin_users"
    message = FakeMessage(1000)
    asyncio.run(admin_handlers.on_text_input(FakeUpdate(FakeUser(1000), message, ), "2000", "ru"))
    assert message.replies and "Regular" in message.replies[0].text
    assert "adm:u:2000" in _callbacks(message.replies[0].markup)

    # A non-owner can never use admin input even if a state exists.
    states.set(2000, "admin_users", "wait_search", {})
    other = FakeMessage(2000)
    asyncio.run(admin_handlers.on_text_input(FakeUpdate(FakeUser(2000), other), "1000", "ru"))
    assert other.replies[-1].text == "⛔ Доступ запрещён."


def test_maintenance_flow_and_owner_bypass(env) -> None:
    ask, _, _ = _run_callback(env, "adm:maintask:1")
    assert "Включить режим обслуживания" in ask.text
    done, _, _ = _run_callback(env, "adm:maint:1")
    assert service.is_maintenance()
    assert "включён" in done.text
    assert events.admin_log(1)[0]["action"] == "maintenance_on"

    regular = FakeUpdate(FakeUser(2000), FakeMessage(2000))
    assert asyncio.run(common.access_denied(regular, "ru")) is True
    owner = FakeUpdate(FakeUser(1000), FakeMessage(1000))
    assert asyncio.run(common.access_denied(owner, "ru")) is False

    _run_callback(env, "adm:maint:0")
    assert not service.is_maintenance()

    # Callback path: non-owner gets an alert instead of the menu.
    _run_callback(env, "adm:maint:1")
    callback_msg = FakeMessage(2000)
    q_update = FakeUpdate(FakeUser(2000), callback_msg, data="adm:home")
    assert asyncio.run(common.access_denied(q_update, "ru", query=q_update.callback_query)) is True
    assert q_update.callback_query.answers[-1][1]["show_alert"] is True
    _run_callback(env, "adm:maint:0")


def test_broadcast_preview_confirm_and_stats(env) -> None:
    start, _, _ = _run_callback(env, "adm:bc:start")
    assert "Новая рассылка" in start.text
    assert states.get(1000)["tool"] == "admin_broadcast"

    preview_msg = FakeMessage(1000)
    asyncio.run(
        admin_handlers.on_text_input(
            FakeUpdate(FakeUser(1000), preview_msg), "Привет всем!", "ru"
        )
    )
    preview = preview_msg.replies[-1]
    assert "Предпросмотр рассылки" in preview.text
    callbacks = _callbacks(preview.markup)
    assert "adm:bc:confirm" in callbacks and "adm:bc:photo" in callbacks

    async def scenario():
        context = FakeContext()
        result_msg = FakeMessage(1000)
        update = FakeUpdate(FakeUser(1000), result_msg, data="adm:bc:confirm")
        await admin_handlers.on_callback(update, context)
        if context.application.tasks:
            await asyncio.gather(*context.application.tasks)
        return context, result_msg

    context, result_msg = asyncio.run(scenario())
    # Broadcast went to both non-blocked regular users, not to the owner.
    recipients = {m["chat_id"] for m in context.bot.messages if m["chat_id"] != 1000}
    assert 2000 in recipients and 3000 in recipients
    assert all(m["text"] == "Привет всем!" for m in context.bot.messages if m["chat_id"] != 1000)
    # Final progress message has stats and a new-broadcast button.
    final_messages = [m for m in context.bot.sent if "Рассылка завершена" in m.text]
    assert final_messages
    assert "Доставлено: 2" in final_messages[-1].text
    log = events.admin_log(1)[0]
    assert log["action"] == "broadcast" and "Привет всем!" not in str(log)
    assert not broadcast.is_running()
    # Previews never expose a "sent" state: confirmation was required first.
    assert states.get(1000) == {}


def test_broadcast_blocks_when_already_running(env) -> None:
    broadcast.set_running(True)
    msg, _, _ = _run_callback(env, "adm:bc:start")
    assert "уже выполняется" in msg.text


def test_db_menu_integrity_and_backup(env) -> None:
    message, _, _ = _run_callback(env, "adm:db")
    assert "База данных" in message.text
    assert "adm:db:backup" in _callbacks(message.markup)
    checked, _, _ = _run_callback(env, "adm:db:integrity")
    assert "База данных в порядке" in checked.text
    backup_msg, _, _ = _run_callback(env, "adm:db:backup")
    assert backup_msg.documents and backup_msg.documents[0]["data"].startswith(b"SQLite format 3")
    assert "Резервная копия отправлена" in backup_msg.text


def test_system_and_log_screens(env) -> None:
    sys_msg, _, _ = _run_callback(env, "adm:sys")
    assert "Python:" in sys_msg.text and "Модули" in sys_msg.text
    events.log_admin(1000, "test_action", "target", "ok")
    log_msg, _, _ = _run_callback(env, "adm:log:0")
    assert "test_action" in log_msg.text and "1000" in log_msg.text


def test_admin_log_never_stores_secrets(env) -> None:
    secret = "bot123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    events.log_admin(1000, "test", secret, "AIzaABCDEFGHIJKLMNOPQRSTUV")
    row = events.admin_log(1)[0]
    assert "bot123456" not in row["target"] and "AIza" not in row["result"]
    assert "[скрыто]" in row["target"]

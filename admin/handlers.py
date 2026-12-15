"""Owner-only admin panel: commands, callbacks, inputs and broadcast UI."""

from __future__ import annotations

import asyncio
import html
import logging
import time
from pathlib import Path

from telegram import InlineKeyboardButton as B
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from admin import auth, broadcast, keyboards as ak, service
from database import events, states, users
from handlers import common
from keyboards import main as kb

log = logging.getLogger("media-hub.admin")

TASKS: set[asyncio.Task] = set()
STATE_USERS = "admin_users"
STATE_DB = "admin_db"
STATE_BROADCAST = "admin_broadcast"


def esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def short_time(value: str | None) -> str:
    return str(value or "").replace("T", " ")[:16]


def _is_admin_state(tool: str) -> bool:
    return tool in {STATE_USERS, STATE_DB, STATE_BROADCAST}


def _log(uid: int, action: str, target: str = "", result: str = "ok") -> None:
    try:
        events.log_admin(uid, action, target, result)
    except Exception:  # noqa: BLE001 - journal must not break actions
        log.exception("could not write admin log")


async def _safe_answer(query, *args, **kwargs) -> None:
    try:
        await query.answer(*args, **kwargs)
    except TelegramError:
        pass


def _home_text() -> str:
    maintenance = "🛠 включён" if service.is_maintenance() else "🟢 выключен"
    return (
        "🛠 <b>Админ-панель Media Hub</b>\n\n"
        "Приватный раздел владельца. Все действия записываются в журнал.\n"
        f"Режим обслуживания: <b>{maintenance}</b>"
    )


async def cmd_admin(update, _context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    lang = common.lang_of(update)
    if not auth.is_owner(user):
        uid = int(getattr(user, "id", 0) or 0)
        await auth.deny_callback(None, uid, "command /admin")
        # Do not reveal that an admin panel exists.
        await common.send_text(update.effective_message, "⛔ Доступ запрещён.", lang)
        return
    uid = int(user.id)
    _ = common.register(update)
    states.clear(uid)
    await common.send_text(
        update.effective_message, _home_text(), lang, ak.main_menu()
    )


# --------------------------------------------------------------------------
# Renderers


def _render_users(offset: int) -> tuple[str, object]:
    page = 8
    offset = max(0, int(offset))
    items = users.list_users(limit=page, offset=offset)
    total = service.user_count()
    if not items and offset > 0:
        offset = 0
        items = users.list_users(limit=page, offset=0)
    rows: list[list[B]] = []
    lines = ["👥 <b>Пользователи</b>", f"Всего: <b>{total}</b>", ""]
    if not items:
        lines.append("Пользователей пока нет.")
    for item in items:
        mark = "🚫" if item.get("is_blocked") else "🟢"
        name = item.get("first_name") or "—"
        username = f"@{item['username']}" if item.get("username") else "без username"
        lines.append(
            f"{mark} <b>{esc(name)}</b> ({esc(username)})\n"
            f"   ID: <code>{item['tg_id']}</code> · {esc(item.get('language') or '—')} · "
            f"был(а): {short_time(item.get('last_seen'))}"
        )
        label = f"{mark} {name} · {item['tg_id']}"
        rows.append([B(label[:55], callback_data=f"adm:u:{item['tg_id']}")])
    if not items:
        lines.append("")
    lines.append("")
    lines.append(f"Показано: {offset + 1}–{offset + len(items)} из {total}" if items else "")
    nav: list[B] = []
    if offset > 0:
        nav.append(B("◀️", callback_data=f"adm:users:{max(0, offset - page)}"))
    if offset + page < total:
        nav.append(B("▶️", callback_data=f"adm:users:{offset + page}"))
    if nav:
        rows.append(nav)
    rows.append([B("🔎 Поиск по ID / имени", callback_data="adm:users:search")])
    rows.append([B("⬅️ Назад", callback_data="adm:home")])
    return "\n".join(lines).strip(), ak.users_menu(rows)


def _render_search(query: str, items: list[dict]) -> tuple[str, object]:
    rows: list[list[B]] = []
    lines = [f"🔎 <b>Поиск:</b> <code>{esc(query)}</code>", ""]
    if not items:
        lines.append("Ничего не найдено.")
    for item in items:
        mark = "🚫" if item.get("is_blocked") else "🟢"
        name = item.get("first_name") or "—"
        username = f"@{item['username']}" if item.get("username") else "без username"
        lines.append(f"{mark} <b>{esc(name)}</b> · {esc(username)} · <code>{item['tg_id']}</code>")
        rows.append([B(f"{mark} {name} · {item['tg_id']}"[:55], callback_data=f"adm:u:{item['tg_id']}")])
    rows.append([B("🔎 Новый поиск", callback_data="adm:users:search"), B("👥 Все пользователи", callback_data="adm:users:0")])
    rows.append([B("🏠 Админ-панель", callback_data="adm:home")])
    return "\n".join(lines).strip(), ak.users_menu(rows)


def _render_user(tg_id: int, notice: str = "") -> tuple[str, object] | None:
    user = users.user_details(tg_id)
    if not user:
        return None
    blocked = bool(user.get("is_blocked"))
    username = f"@{user['username']}" if user.get("username") else "—"
    text = (
        f"👤 <b>{esc(user.get('first_name') or '—')}</b>\n"
        f"ID: <code>{user['tg_id']}</code>\n"
        f"Username: {esc(username)}\n"
        f"Язык: {esc(user.get('language') or '—')}\n"
        f"Первый вход: {short_time(user.get('created_at'))}\n"
        f"Последняя активность: {short_time(user.get('last_seen'))}\n"
        f"Статус: {'🚫 заблокирован' if blocked else '🟢 активен'}\n"
        + (f"Заблокирован: {short_time(user.get('blocked_at'))}\n" if blocked else "")
        + f"Запросов: {user.get('requests', 0)}\n"
        f"История: {user.get('history', 0)}\n"
        f"Избранное: {user.get('favorites', 0)}"
    )
    if notice:
        text += f"\n\n{notice}"
    return text, ak.user_card_menu(tg_id, blocked)


def _render_bot() -> tuple[str, object]:
    maintenance = service.is_maintenance()
    temp = service.temp_stats()
    try:
        from handlers import legacy

        sem = legacy.SEMAPHORE
        free_slots = int(getattr(sem, "_value", 0))
        waiting = len(getattr(sem, "_waiters", []) or [])
    except Exception:  # noqa: BLE001 - status screen must still render
        free_slots, waiting = 0, 0
    active = service.active_states()
    total_states = service.total_states()
    lines = [
        "⚙️ <b>Управление ботом</b>",
        "",
        f"Статус: {'🛠 режим обслуживания' if maintenance else '🟢 работает'}",
        f"Аптайм: {service.format_uptime()}",
        f"Рассылка: {'⏳ выполняется' if broadcast.is_running() else '💤 не запущена'}",
        "",
        "<b>Очередь загрузок</b>",
        f"Свободных слотов: {free_slots}, ожидают: {waiting}",
        f"Активных состояний: {total_states}",
    ]
    if active:
        lines.append("")
        lines.append("<b>Текущие задачи (последние)</b>")
        for row in active[:6]:
            lines.append(
                f"• <code>{row['user_id']}</code> — {esc(row.get('tool'))} / {esc(row.get('step') or '—')}"
                f" · {short_time(row.get('updated_at'))}"
            )
    lines.extend(
        [
            "",
            "<b>Временные файлы</b>",
            f"Объектов: {temp['count']}, объём: {service.human_bytes(temp['bytes'])}",
            "Очистка удаляет только временные объекты старше 60 минут.",
        ]
    )
    return "\n".join(lines), ak.bot_menu(maintenance)


def _render_errors() -> str:
    rows = events.recent_errors(limit=10)
    lines = ["⚠️ <b>Последние ошибки</b>", ""]
    if not rows:
        lines.append("Ошибок не зафиксировано.")
    for row in rows:
        lines.append(
            f"<b>#{row['id']}</b> · {short_time(row.get('created_at'))} · {esc(row.get('source'))}\n"
            f"<code>{esc((row.get('message') or '')[:280])}</code>"
        )
    return "\n".join(lines)


def _render_db(notice: str = "") -> tuple[str, object]:
    info = service.db_info()
    counts = info["counts"]
    lines = [
        "🗄 <b>База данных</b>",
        "",
        f"Файл: <code>{esc(info['name'])}</code>",
        f"Размер: <b>{service.human_bytes(info['bytes'])}</b> (WAL: {service.human_bytes(info['wal_bytes'])})",
        f"Целостность: {'✅ ok' if info['integrity'] else '❌ есть проблемы'}",
        "",
        f"Пользователи: {counts.get('users', 0)}",
        f"История: {counts.get('history', 0)}",
        f"Избранное: {counts.get('favorites', 0)}",
        f"Запросы (usage): {counts.get('usage', 0)}",
        f"События: {counts.get('events', 0)}",
        f"Ошибки: {counts.get('errors', 0)}",
        f"Записи журнала: {counts.get('admin_log', 0)}",
    ]
    if notice:
        lines.extend(["", notice])
    return "\n".join(lines), ak.db_menu()


def _render_system() -> tuple[str, object]:
    info = service.system_info()
    memory = info.get("memory") or {}
    if memory:
        memory_text = (
            f"{service.human_bytes(memory.get('used', 0))} / "
            f"{service.human_bytes(memory.get('total', 0))} "
            f"(свободно {service.human_bytes(memory.get('available', 0))})"
        )
    else:
        memory_text = "данные ОС недоступны"
    disk = info["disk"]
    lines = [
        "🖥 <b>Система</b>",
        "",
        f"Python: {esc(info['python'])} ({esc(info['implementation'])})",
        f"Платформа: {esc(info['platform'])}",
        f"Аптайм процесса: {esc(info['uptime'])}",
        f"PID: {info['pid']}",
        f"RAM: {memory_text}",
        f"Диск: {service.human_bytes(disk['used'])} / {service.human_bytes(disk['total'])}"
        f" (свободно {service.human_bytes(disk['free'])})",
        f"FFmpeg: {'✅' if info['ffmpeg'] else '❌'} <code>{esc(info['ffmpeg_name'])}</code>",
        "",
        "<b>Модули</b>",
    ]
    for name, (ok, version) in info["modules"].items():
        lines.append(f"{'✅' if ok else '❌'} <code>{esc(name)}</code> — {esc(version)}")
    return "\n".join(lines), ak.system_menu()


def _render_logs(offset: int) -> tuple[str, object]:
    page = 8
    offset = max(0, int(offset))
    total = events.admin_log_count()
    rows = events.admin_log_page(limit=page, offset=offset)
    lines = ["📜 <b>Журнал администратора</b>", ""]
    if not rows:
        lines.append("Журнал пуст.")
    for row in rows:
        lines.append(
            f"<b>#{row['id']}</b> · {short_time(row.get('created_at'))} · admin <code>{row['admin_id']}</code>\n"
            f"Действие: <b>{esc(row.get('action'))}</b>\n"
            f"Цель: {esc(row.get('target') or '—')}\n"
            f"Результат: {esc(row.get('result') or '—')}"
        )
    is_last = offset + page >= total
    return "\n".join(lines), ak.log_menu(offset, page, is_last or total == 0)


def _render_dashboard() -> tuple[str, object]:
    data = service.dashboard()
    today, total = data["today"], data["all"]
    text = (
        "📊 <b>Дашборд</b>\n\n"
        "<b>Сегодня (UTC)</b>\n"
        f"👥 Пользователи: {today['users']} (новых: {today['new_users']})\n"
        f"📨 Запросы: {today['requests']}\n"
        f"✅ Успешно: {today['success']}\n"
        f"⚠️ Ошибки обработки: {today['failed_results']}, сбои: {today['errors']}\n"
        f"📥 Скачивания: {today['downloads']}\n"
        f"📁 Файлы: {today['files']}\n\n"
        "<b>За всё время</b>\n"
        f"👥 Пользователи: {total['users']} (активны 24ч: {total['active_24h']}, заблокировано: {data['blocked']})\n"
        f"📨 Запросы: {total['requests']}\n"
        f"✅ Успешно: {total['success']}\n"
        f"⚠️ Ошибки обработки: {total['failed_results']}, сбои: {total['errors']}\n"
        f"📥 Скачивания: {total['downloads']}\n"
        f"📁 Файлы: {total['files']}\n\n"
        f"🗄 Размер БД: {service.human_bytes(data['db_bytes'])}\n"
        f"🛠 Обслуживание: {'включено' if data['maintenance'] else 'выключено'}"
    )
    return text, ak.dashboard_menu()


# --------------------------------------------------------------------------
# Broadcast


def _preview_text(text: str, total: int) -> str:
    return (
        "📢 <b>Предпросмотр рассылки</b>\n\n"
        f"Получателей: <b>{total}</b> (заблокированные исключены)\n\n"
        f"<blockquote>{esc(text)}</blockquote>\n\n"
        "Проверьте текст. Отправка начнётся только после подтверждения."
    )


def _preview_caption(text: str) -> str:
    return f"📢 Предпросмотр рассылки\n\n{text}"[:1024]


async def _show_text_preview(message, uid: int, data: dict, edit: bool = False) -> None:
    text = str(data.get("text") or "")
    total = len(users.broadcast_ids())
    markup = ak.broadcast_preview_menu(bool(data.get("photo")))
    body = _preview_text(text, total)
    if edit:
        await common.edit(message, body, markup)
    else:
        await common.send_text(message, body, "ru", markup)


def _cleanup_broadcast_photo(photo: str | None) -> None:
    if not photo:
        return
    path = Path(photo)
    try:
        parent = path.parent
        if path.exists():
            path.unlink(missing_ok=True)
        if parent.name.startswith("mh-admin-bc-") and parent.exists():
            parent.rmdir()
    except OSError:
        pass


def _progress_text(stats: dict) -> str:
    done = stats["sent"] + stats["blocked"] + stats["unreachable"] + stats["failed"]
    return (
        "🚀 <b>Рассылка выполняется…</b>\n\n"
        f"Обработано: {done} / {stats['total']}\n"
        f"✅ Доставлено: {stats['sent']}\n"
        f"🚫 Заблокировали бота: {stats['blocked']}\n"
        f"👻 Недоступны: {stats['unreachable']}\n"
        f"⚠️ Ошибки: {stats['failed']}"
    )


def _summary_text(stats: dict) -> str:
    return (
        "✅ <b>Рассылка завершена</b>\n\n"
        f"Всего получателей: {stats['total']}\n"
        f"✅ Доставлено: {stats['sent']}\n"
        f"🚫 Пропущено (заблокировали бота): {stats['blocked']}\n"
        f"👻 Недоступны: {stats['unreachable']}\n"
        f"⚠️ Не доставлено из-за ошибок: {stats['failed']}"
    )


async def _run_broadcast(
    bot, message, uid: int, text: str, photo_path: str, total: int
) -> None:
    photo = Path(photo_path) if photo_path else None
    last_update = 0.0

    async def progress(done: int, stats: dict) -> None:
        nonlocal last_update
        now = time.monotonic()
        if done < stats["total"] and now - last_update < 1.5:
            return
        last_update = now
        await common.edit(message, _progress_text(stats), None)

    try:
        recipients = users.broadcast_ids()
        await common.edit(message, _progress_text({"total": total, "sent": 0, "blocked": 0, "unreachable": 0, "failed": 0}), None)
        stats = await broadcast.deliver_broadcast(bot, recipients, text, photo, progress)
        _log(uid, "broadcast", f"получателей={len(recipients)}", _summary_text(stats).replace("\n", " ")[:150])
        await common.edit(message, _summary_text(stats), ak.broadcast_done_menu())
    except Exception as exc:  # noqa: BLE001 - report failure to owner
        log.exception("broadcast failed")
        try:
            events.record_error("broadcast", f"{type(exc).__name__}: {exc}")
        except Exception:  # noqa: BLE001
            pass
        try:
            await common.edit(
                message,
                "❌ Рассылка прервана из-за ошибки. Подробности в разделе «Последние ошибки».",
                ak.broadcast_done_menu(),
            )
        except Exception:  # noqa: BLE001
            pass
    finally:
        broadcast.set_running(False)
        _cleanup_broadcast_photo(photo_path)


async def _start_broadcast_task(context, message, uid: int, text: str, photo: str, total: int) -> None:
    coro = _run_broadcast(context.bot, message, uid, text, photo, total)
    application = getattr(context, "application", None)
    if application is not None:
        task = application.create_task(coro)
    else:  # pragma: no cover - fallback for stripped contexts
        task = asyncio.create_task(coro)
    TASKS.add(task)
    task.add_done_callback(TASKS.discard)


# --------------------------------------------------------------------------
# Callback dispatcher


async def on_callback(update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    user = update.effective_user
    data = query.data or ""
    if not auth.is_owner(user):
        await auth.deny_callback(query, int(getattr(user, "id", 0) or 0), data)
        return
    uid = int(user.id)
    ok, retry = auth.check_admin_rate(uid)
    if not ok:
        await _safe_answer(query, f"⏳ Слишком часто. Повторите через {retry} с.", show_alert=True)
        return
    await _safe_answer(query)
    message = query.message
    parts = data.split(":")
    action = parts[1] if len(parts) > 1 else "home"
    try:
        await _dispatch(update, context, uid, action, parts, data, message)
    except Exception:  # noqa: BLE001 - admin UI must stay alive
        log.exception("admin callback failed: %s", data)
        try:
            events.record_error("admin", f"callback {data[:80]}: {type(query).__name__}")
        except Exception:  # noqa: BLE001
            pass
        await common.edit(message, "❌ Не удалось выполнить действие. Попробуйте ещё раз.", ak.main_menu())


async def _dispatch(update, context, uid: int, action: str, parts: list[str], data: str, message) -> None:
    if action == "home":
        states.clear(uid)
        await common.edit(message, _home_text(), ak.main_menu())
        return

    if action == "close":
        states.clear(uid)
        await common.edit(message, "✖️ Админ-панель закрыта.", None)
        return

    if action == "dash":
        text, markup = _render_dashboard()
        await common.edit(message, text, markup)
        return

    if action == "users":
        rest = parts[2] if len(parts) > 2 else "0"
        if rest == "search":
            states.set(uid, STATE_USERS, "wait_search", {})
            await common.edit(
                message,
                "🔎 <b>Поиск пользователя</b>\n\nОтправьте Telegram ID, username или имя.",
                ak.prompt_cancel_menu("adm:users:0"),
            )
            return
        text, markup = _render_users(int(rest) if rest.isdigit() else 0)
        await common.edit(message, text, markup)
        return

    if action == "u" and len(parts) >= 3 and parts[2].lstrip("-").isdigit():
        rendered = _render_user(int(parts[2]))
        if rendered is None:
            await common.edit(message, "Пользователь не найден.", ak.users_menu([[B("⬅️ Назад", callback_data="adm:users:0")]]))
            return
        await common.edit(message, rendered[0], rendered[1])
        return

    if action == "ublockask" and len(parts) >= 4:
        target = int(parts[2])
        block = parts[3] == "1"
        user = users.user_details(target)
        if not user:
            await common.edit(message, "Пользователь не найден.", ak.users_menu([[B("⬅️ Назад", callback_data="adm:users:0")]]))
            return
        if block and auth.is_owner(target):
            await common.edit(message, "Владельца нельзя заблокировать.", ak.users_menu([[B("⬅️ Назад", callback_data="adm:users:0")]]))
            return
        verb = "заблокировать" if block else "разблокировать"
        text = (
            f"Подтвердите: <b>{verb}</b> пользователя "
            f"<b>{esc(user.get('first_name') or '—')}</b> (<code>{target}</code>)?\n\n"
            + ("Пользователь потеряет доступ к боту до разблокировки." if block else "Пользователь снова получит доступ к боту.")
        )
        await common.edit(message, text, ak.confirm_menu(f"adm:ublock:{target}:{parts[3]}", f"adm:u:{target}"))
        return

    if action == "ublock" and len(parts) >= 4:
        target = int(parts[2])
        block = parts[3] == "1"
        if block and auth.is_owner(target):
            await common.edit(message, "Владельца нельзя заблокировать.", ak.main_menu())
            return
        changed = users.set_blocked(target, block)
        _log(uid, "block_user" if block else "unblock_user", f"user={target}", "ok" if changed else "not found")
        if block and changed:
            await _notify_blocked(context, target)
        rendered = _render_user(target, "✅ Пользователь заблокирован." if block else "✅ Пользователь разблокирован.")
        if rendered is None:
            await common.edit(message, "Пользователь не найден.", ak.main_menu())
        else:
            await common.edit(message, rendered[0], rendered[1], )
        return

    if action == "bot":
        text, markup = _render_bot()
        await common.edit(message, text, markup)
        return

    if action == "maintask" and len(parts) >= 3:
        enable = parts[2] == "1"
        text = (
            "🛠 <b>Включить режим обслуживания?</b>\n\n"
            "Обычные пользователи временно не смогут пользоваться ботом. Владелец сохранит доступ."
            if enable
            else "🟢 <b>Выключить режим обслуживания?</b>\n\nПользователи снова получат доступ к боту."
        )
        await common.edit(message, text, ak.confirm_menu(f"adm:maint:{parts[2]}", "adm:bot"))
        return

    if action == "maint" and len(parts) >= 3:
        enable = parts[2] == "1"
        service.set_maintenance(enable)
        _log(uid, "maintenance_on" if enable else "maintenance_off", "global", "ok")
        text, markup = _render_bot()
        await common.edit(message, text + f"\n\n✅ Режим обслуживания {'включён' if enable else 'выключен'}.", markup)
        return

    if action == "tempask":
        stats = service.temp_stats()
        text = (
            "🧹 <b>Очистить временные файлы?</b>\n\n"
            f"Найдено объектов: {stats['count']}, объём: {service.human_bytes(stats['bytes'])}.\n"
            "Будут удалены только объекты <code>mh-*</code> старше 60 минут; активные задачи не затрагиваются."
        )
        await common.edit(message, text, ak.confirm_menu("adm:temp", "adm:bot"))
        return

    if action == "temp":
        result = await common.run_blocking(service.cleanup_temp, timeout=120)
        _log(uid, "temp_cleanup", f"removed={result['removed']}", f"freed={result['freed']} skipped={result['skipped']}")
        text = (
            "🧹 <b>Очистка завершена</b>\n\n"
            f"Удалено объектов: {result['removed']}\n"
            f"Освобождено: {service.human_bytes(result['freed'])}\n"
            f"Пропущено (свежие): {result['skipped']}"
        )
        await common.edit(message, text, ak.bot_menu(service.is_maintenance()))
        return

    if action == "errors":
        await common.edit(message, _render_errors(), ak.bot_errors_menu())
        return

    if action == "db":
        rest = parts[2] if len(parts) > 2 else ""
        if rest == "":
            text, markup = _render_db()
            await common.edit(message, text, markup)
            return
        if rest == "backup":
            await _backup_database(update, uid, message)
            return
        if rest == "restore":
            if len(parts) >= 4 and parts[3] == "confirm":
                await _confirm_restore(update, uid, message)
                return
            if len(parts) >= 4 and parts[3] == "cancel":
                await _cancel_restore(uid, message)
                return
            states.set(uid, STATE_DB, "wait_restore", {})
            await common.edit(
                message,
                "📥 <b>Восстановление базы данных</b>\n\n"
                "Отправьте файл бэкапа <code>.db</code> (до 20 МБ).\n"
                "Перед заменой я проверю целостность и структуру файла, затем попрошу подтверждение.",
                ak.prompt_cancel_menu("adm:db"),
            )
            return
        if rest == "integrity":
            ok, detail = await common.run_blocking(service.integrity_check, timeout=60)
            _log(uid, "db_integrity", "database", "ok" if ok else "failed")
            body = (
                "🩺 <b>Проверка целостности</b>\n\n"
                + ("✅ База данных в порядке (PRAGMA integrity_check = ok)." if ok else f"❌ Обнаружены проблемы:\n<code>{esc(detail)}</code>")
            )
            await common.edit(message, body, ak.db_back_menu())
            return

    if action == "sys":
        text, markup = _render_system()
        await common.edit(message, text, markup)
        return

    if action == "log":
        offset = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        text, markup = _render_logs(offset)
        await common.edit(message, text, markup)
        return

    if action == "bc":
        await _dispatch_broadcast(update, context, uid, parts, message)
        return

    await common.edit(message, _home_text(), ak.main_menu())


async def _notify_blocked(context, target: int) -> None:
    try:
        await context.bot.send_message(chat_id=int(target), text="🚫 Доступ к боту ограничен администратором.")
    except TelegramError:
        pass


async def _backup_database(update, uid: int, message) -> None:
    try:
        path = await common.run_blocking(service.backup_database, timeout=60)
        await common.edit(message, "📤 Готовлю резервную копию…", None)
        filename = f"media_hub_backup_{time.strftime('%Y%m%d_%H%M%S')}.db"
        with path.open("rb") as fh:
            await message.reply_document(fh, filename=filename)
        _log(uid, "db_backup", filename, "ok")
        await common.edit(
            message,
            "✅ Резервная копия отправлена отдельным файлом.\n"
            "Храните её в надёжном месте: в ней есть данные пользователей.",
            ak.db_back_menu(),
        )
    except (service.BackupError, TelegramError, OSError) as exc:
        log.warning("db backup failed: %s", type(exc).__name__)
        _log(uid, "db_backup", "database", "failed")
        await common.edit(
            message,
            "❌ Не удалось подготовить или отправить бэкап. Проверьте размер базы (лимит Telegram — 50 МБ).",
            ak.db_back_menu(),
        )


async def _confirm_restore(update, uid: int, message) -> None:
    state = states.get(uid)
    data = state.get("data") or {}
    if state.get("tool") != STATE_DB or state.get("step") != "wait_confirm" or not data.get("path"):
        await common.edit(message, "Сессия восстановления устарела. Загрузите файл заново.", ak.db_menu())
        return
    source = Path(data["path"])
    try:
        info = await common.run_blocking(service.restore_database, source, timeout=180)
    except service.BackupError as exc:
        log.warning("restore rejected: %s", exc)
        _log(uid, "db_restore", data.get("name") or "backup", f"failed: {exc}")
        await common.edit(
            message,
            f"❌ Восстановление не выполнено: {esc(exc)}. Текущая база не изменена.",
            ak.db_menu(),
        )
        _cleanup_restore_file(source)
        return
    _log(uid, "db_restore", data.get("name") or "backup", f"ok: users={info.get('users', 0)}")
    _cleanup_restore_file(source)
    states.clear(uid)
    await common.edit(
        message,
        "✅ <b>База данных восстановлена</b>\n\n"
        f"Пользователей в восстановленной базе: {info.get('users', 0)}\n"
        f"Записей истории: {info.get('history', 0)}\n"
        + (f"Страховочная копия прежней базы: <code>{esc(info.get('safety_copy'))}</code>\n" if info.get("safety_copy") else ""),
        ak.main_menu(),
    )


async def _cancel_restore(uid: int, message) -> None:
    state = states.get(uid)
    data = state.get("data") or {}
    if data.get("path"):
        _cleanup_restore_file(Path(data["path"]))
    states.clear(uid)
    text, markup = _render_db("Восстановление отменено.")
    await common.edit(message, text, markup)


def _cleanup_restore_file(path: Path) -> None:
    try:
        parent = path.parent
        if path.exists():
            path.unlink(missing_ok=True)
        if parent.name.startswith("mh-admin-restore-") and parent.exists():
            parent.rmdir()
    except OSError:
        pass


async def _dispatch_broadcast(update, context, uid: int, parts: list[str], message) -> None:
    action = parts[2] if len(parts) > 2 else "start"
    if action == "start":
        if broadcast.is_running():
            await common.edit(message, "⏳ Рассылка уже выполняется. Дождитесь завершения.", ak.broadcast_done_menu())
            return
        states.set(uid, STATE_BROADCAST, "wait_text", {"text": "", "photo": ""})
        await common.edit(
            message,
            "📢 <b>Новая рассылка</b>\n\n"
            "Отправьте текст сообщения (до 3000 символов).\n"
            "Затем можно добавить одно фото и подтвердить отправку в предпросмотре.\n"
            "Заблокированные пользователи и те, кто заблокировал бота, будут пропущены.",
            ak.prompt_cancel_menu("adm:home"),
        )
        return

    if action == "cancel":
        data = states.get(uid).get("data") or {}
        _cleanup_broadcast_photo(data.get("photo"))
        states.clear(uid)
        await common.edit(message, "❌ Рассылка отменена.", ak.main_menu())
        return

    state = states.get(uid)
    data = state.get("data") or {}
    text = str(data.get("text") or "")
    if state.get("tool") != STATE_BROADCAST or not text:
        await common.edit(message, "Черновик рассылки не найден. Начните заново.", ak.broadcast_done_menu())
        return

    if action == "preview":
        await _show_text_preview(message, uid, data, edit=True)
        return

    if action == "photo":
        if len(text) > broadcast.MAX_PHOTO_CAPTION:
            await common.edit(
                message,
                "⚠️ Текст длиннее 1024 символов — с фото он не поместится в подпись.\n"
                "Сократите текст или отправьте рассылку без фото.",
                ak.broadcast_preview_menu(bool(data.get("photo"))),
            )
            return
        data["photo"] = data.get("photo") or ""
        states.set(uid, STATE_BROADCAST, "wait_photo", data)
        await common.edit(
            message,
            "🖼 Отправьте одно фото для рассылки (как фото, не файлом).\n"
            "Текст сообщения: <code>" + str(len(text)) + "</code> символов.",
            ak.prompt_cancel_menu("adm:bc:preview"),
        )
        return

    if action == "confirm":
        if broadcast.is_running():
            await common.edit(message, "⏳ Рассылка уже выполняется.", ak.broadcast_done_menu())
            return
        photo = str(data.get("photo") or "")
        total = len(users.broadcast_ids())
        states.clear(uid)
        try:
            await message.edit_reply_markup(None)
        except TelegramError:
            pass
        if total == 0:
            _cleanup_broadcast_photo(photo)
            await common.edit(message, "📭 Нет доступных получателей для рассылки.", ak.main_menu())
            return
        broadcast.set_running(True)
        try:
            progress_message = await context.bot.send_message(
                chat_id=message.chat_id, text=_progress_text({"total": total, "sent": 0, "blocked": 0, "unreachable": 0, "failed": 0})
            )
        except TelegramError:
            broadcast.set_running(False)
            _cleanup_broadcast_photo(photo)
            await common.edit(message, "❌ Не удалось запустить рассылку.", ak.main_menu())
            return
        await _start_broadcast_task(context, progress_message, uid, text, photo, total)
        return


# --------------------------------------------------------------------------
# State-driven inputs from router


async def on_text_input(update, text: str, lang: str) -> None:
    user = update.effective_user
    message = update.effective_message
    uid = int(user.id) if user else 0
    if not auth.is_owner(user):
        states.clear(uid)
        await common.send_text(message, "⛔ Доступ запрещён.", lang)
        return

    state = states.get(uid)
    tool, step, data = state.get("tool"), state.get("step"), state.get("data") or {}

    if tool == STATE_USERS and step == "wait_search":
        query = text.strip()[:100]
        items = users.search_users(query)
        states.clear(uid)
        body, markup = _render_search(query, items)
        await common.send_text(message, body, lang, markup)
        return

    if tool == STATE_BROADCAST and step == "wait_text":
        body = text.strip()
        if not body:
            await common.send_text(message, "Текст не может быть пустым. Отправьте текст рассылки.", lang, ak.prompt_cancel_menu("adm:home"))
            return
        if len(body) > broadcast.MAX_TEXT:
            await common.send_text(
                message,
                f"Слишком длинный текст: {len(body)} символов (максимум {broadcast.MAX_TEXT}).",
                lang,
                ak.prompt_cancel_menu("adm:home"),
            )
            return
        data = {"text": body, "photo": ""}
        states.set(uid, STATE_BROADCAST, "preview", data)
        await _show_text_preview(message, uid, data, edit=False)
        return

    # Unexpected text for an admin state: guide back to the panel.
    await common.send_text(message, "Этот ввод сейчас не ожидается. Откройте /admin.", lang, kb.main_menu(lang))


async def on_photo_input(update, lang: str) -> None:
    user = update.effective_user
    message = update.effective_message
    uid = int(user.id) if user else 0
    if not auth.is_owner(user):
        states.clear(uid)
        await common.send_text(message, "⛔ Доступ запрещён.", lang)
        return
    state = states.get(uid)
    if state.get("tool") != STATE_BROADCAST or state.get("step") != "wait_photo":
        await common.send_text(message, "Фото сейчас не ожидается.", lang, kb.main_menu(lang))
        return
    data = dict(state.get("data") or {})
    from services import files

    outdir = files.temp_dir("mh-admin-bc-")
    try:
        path = await files.download_photo(message, outdir)
    except (files.FileTooBig, files.NoFile):
        files.cleanup(outdir)
        await common.send_text(
            message,
            "Не удалось скачать фото (возможно, оно больше 20 МБ). Попробуйте другое фото или отправьте без фото.",
            lang,
            ak.prompt_cancel_menu("adm:bc:preview"),
        )
        return
    old_photo = data.get("photo")
    if old_photo:
        _cleanup_broadcast_photo(old_photo)
    data["photo"] = str(path)
    # The preview step is stored first so the confirm button works immediately.
    states.set(uid, STATE_BROADCAST, "preview", data)
    text = str(data.get("text") or "")
    caption = _preview_caption(text)
    markup = ak.broadcast_preview_menu(True)
    try:
        await message.reply_photo(path, caption=caption, reply_markup=markup)
    except TelegramError:
        await common.send_text(message, caption, lang, markup)


async def on_document_input(update, lang: str) -> None:
    user = update.effective_user
    message = update.effective_message
    uid = int(user.id) if user else 0
    if not auth.is_owner(user):
        states.clear(uid)
        await common.send_text(message, "⛔ Доступ запрещён.", lang)
        return
    state = states.get(uid)
    if state.get("tool") != STATE_DB or state.get("step") != "wait_restore":
        await common.send_text(message, "Файл сейчас не ожидается.", lang, kb.main_menu(lang))
        return
    document = getattr(message, "document", None)
    if document is None:
        await common.send_text(message, "Отправьте файл бэкапа <code>.db</code>.", lang, ak.prompt_cancel_menu("adm:db"))
        return
    from services import files

    outdir = files.temp_dir("mh-admin-restore-")
    try:
        path = await files.download_media(document, outdir, "backup.db")
    except (files.FileTooBig, files.NoFile):
        files.cleanup(outdir)
        await common.send_text(message, "Не удалось скачать файл (лимит 20 МБ).", lang, ak.prompt_cancel_menu("adm:db"))
        return
    try:
        info = await common.run_blocking(service.validate_backup, path, timeout=60)
    except service.BackupError as exc:
        _cleanup_restore_file(path)
        await common.send_text(
            message,
            f"❌ Файл не похож на корректный бэкап Media Hub: {esc(exc)}.\nТекущая база не изменена.",
            lang,
            ak.prompt_cancel_menu("adm:db"),
        )
        return
    original_name = (document.file_name or "backup.db")[:100]
    data = {"path": str(path), "name": original_name, "info": info}
    states.set(uid, STATE_DB, "wait_confirm", data)
    await common.send_text(
        message,
        "📥 <b>Проверка бэкапа пройдена</b>\n\n"
        f"Файл: <code>{esc(original_name)}</code>\n"
        f"Размер: {service.human_bytes(info['bytes'])}\n"
        f"Пользователей: {info['users']}, записей истории: {info['history']}\n"
        f"Таблиц: {info['tables']}, целостность: ✅ ok\n\n"
        "⚠️ <b>Восстановление заменит текущую базу данных.</b>\n"
        "Перед заменой будет сохранена страховочная копия. Подтвердите действие.",
        lang,
        ak.restore_confirm_menu(),
    )

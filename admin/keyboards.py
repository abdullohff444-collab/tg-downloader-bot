"""Inline keyboards for the owner admin panel."""

from __future__ import annotations

from telegram import InlineKeyboardButton as B
from telegram import InlineKeyboardMarkup as M

MAIN_MENU = "m"


def home_row() -> list[B]:
    return [B("🏠 Админ-панель", callback_data="adm:home"), B("🏠 Главное меню", callback_data=MAIN_MENU)]


def nav_rows() -> list[list[B]]:
    return [home_row()]


def main_menu() -> M:
    rows = [
        [B("📊 Дашборд", callback_data="adm:dash"), B("👥 Пользователи", callback_data="adm:users:0")],
        [B("📢 Рассылка", callback_data="adm:bc:start"), B("⚙️ Управление ботом", callback_data="adm:bot")],
        [B("🗄 База данных", callback_data="adm:db"), B("🖥 Система", callback_data="adm:sys")],
        [B("📜 Журнал администратора", callback_data="adm:log:0")],
        [B("✖️ Закрыть панель", callback_data="adm:close"), B("🏠 Главное меню", callback_data=MAIN_MENU)],
    ]
    return M(rows)


def dashboard_menu() -> M:
    return M(
        [
            [B("🔄 Обновить", callback_data="adm:dash")],
            [B("⬅️ Назад", callback_data="adm:home")],
        ]
    )


def users_menu(rows: list[list[B]]) -> M:
    return M(rows)


def user_card_menu(tg_id: int, blocked: bool) -> M:
    action = "0" if blocked else "1"
    label = "✅ Разблокировать" if blocked else "🚫 Заблокировать"
    return M(
        [
            [B(label, callback_data=f"adm:ublockask:{tg_id}:{action}")],
            [B("⬅️ Назад", callback_data="adm:users:0"), B("🏠 Админ-панель", callback_data="adm:home")],
        ]
    )


def confirm_menu(yes_data: str, no_data: str) -> M:
    return M(
        [
            [B("✅ Подтвердить", callback_data=yes_data), B("❌ Отмена", callback_data=no_data)],
        ]
    )


def broadcast_preview_menu(has_photo: bool) -> M:
    photo_label = "🖼 Заменить фото" if has_photo else "🖼 Добавить фото"
    return M(
        [
            [B("✅ Подтвердить и отправить", callback_data="adm:bc:confirm")],
            [B(photo_label, callback_data="adm:bc:photo")],
            [B("❌ Отмена", callback_data="adm:bc:cancel"), B("🏠 Админ-панель", callback_data="adm:home")],
        ]
    )


def broadcast_done_menu() -> M:
    return M(
        [
            [B("📢 Новая рассылка", callback_data="adm:bc:start")],
            home_row(),
        ]
    )


def bot_menu(maintenance: bool) -> M:
    toggle_label = "🟢 Выключить режим обслуживания" if maintenance else "🛠 Включить режим обслуживания"
    toggle_data = "adm:maintask:0" if maintenance else "adm:maintask:1"
    return M(
        [
            [B("🔄 Обновить статус", callback_data="adm:bot")],
            [B(toggle_label, callback_data=toggle_data)],
            [B("⚠️ Последние ошибки", callback_data="adm:errors"), B("🧹 Очистить temp", callback_data="adm:tempask")],
            home_row(),
        ]
    )


def bot_errors_menu() -> M:
    return M(
        [
            [B("⬅️ Назад", callback_data="adm:bot"), B("🏠 Админ-панель", callback_data="adm:home")],
        ]
    )


def db_menu() -> M:
    return M(
        [
            [B("📤 Скачать базу (бэкап)", callback_data="adm:db:backup"), B("📥 Восстановить из файла", callback_data="adm:db:restore")],
            [B("🩺 Проверить целостность", callback_data="adm:db:integrity")],
            [B("⬅️ Назад", callback_data="adm:home")],
        ]
    )


def restore_confirm_menu() -> M:
    return M(
        [
            [B("✅ Восстановить", callback_data="adm:db:restore:confirm"), B("❌ Отмена", callback_data="adm:db:restore:cancel")],
        ]
    )


def db_back_menu() -> M:
    return M(
        [
            [B("⬅️ Назад", callback_data="adm:db"), B("🏠 Админ-панель", callback_data="adm:home")],
        ]
    )


def system_menu() -> M:
    return M(
        [
            [B("🔄 Обновить", callback_data="adm:sys")],
            [B("⬅️ Назад", callback_data="adm:home")],
        ]
    )


def log_menu(offset: int, page_size: int, is_last: bool) -> M:
    rows: list[list[B]] = []
    nav: list[B] = []
    if offset > 0:
        nav.append(B("◀️ Новее", callback_data=f"adm:log:{max(0, offset - page_size)}"))
    if not is_last:
        nav.append(B("➡️ Старее", callback_data=f"adm:log:{offset + page_size}"))
    if nav:
        rows.append(nav)
    rows.append([B("⬅️ Назад", callback_data="adm:home")])
    return M(rows)


def prompt_cancel_menu(back_data: str = "adm:home") -> M:
    return M(
        [
            [B("❌ Отмена", callback_data=back_data), B("🏠 Админ-панель", callback_data="adm:home")],
        ]
    )

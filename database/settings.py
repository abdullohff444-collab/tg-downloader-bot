"""Per-user settings."""

from __future__ import annotations

from database import db


def get(user_id: int, key: str, default: str | None = None) -> str | None:
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT value FROM settings WHERE user_id = ? AND key = ?",
            (int(user_id), key),
        ).fetchone()
    return row["value"] if row else default


def set(user_id: int, key: str, value: str) -> None:
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO settings (user_id, key, value) VALUES (?, ?, ?)"
            " ON CONFLICT(user_id, key) DO UPDATE SET value = excluded.value",
            (int(user_id), key, value),
        )


def all_for(user_id: int) -> dict:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT key, value FROM settings WHERE user_id = ?", (int(user_id),)
        ).fetchall()
    return {r["key"]: r["value"] for r in rows}


def clear(user_id: int) -> None:
    with db.get_conn() as conn:
        conn.execute("DELETE FROM settings WHERE user_id = ?", (int(user_id),))

"""Saved results."""

from __future__ import annotations

from database import db


def add(
    user_id: int,
    tool: str,
    title: str,
    payload: str = "",
    file_id: str | None = None,
    file_type: str | None = None,
) -> int:
    with db.get_conn() as conn:
        cursor = conn.execute(
            "INSERT INTO favorites (user_id, tool, title, payload, file_id, file_type, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (int(user_id), tool, (title or "")[:200], payload or "", file_id, file_type, db.now()),
        )
        return int(cursor.lastrowid)


def list_for(user_id: int, limit: int = 8, offset: int = 0) -> list[dict]:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM favorites WHERE user_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
            (int(user_id), int(limit), int(offset)),
        ).fetchall()
    return [dict(r) for r in rows]


def get(user_id: int, item_id: int) -> dict:
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM favorites WHERE id = ? AND user_id = ?",
            (int(item_id), int(user_id)),
        ).fetchone()
    return dict(row) if row else {}


def delete(user_id: int, item_id: int) -> bool:
    with db.get_conn() as conn:
        cursor = conn.execute(
            "DELETE FROM favorites WHERE id = ? AND user_id = ?",
            (int(item_id), int(user_id)),
        )
        return cursor.rowcount > 0


def count(user_id: int) -> int:
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM favorites WHERE user_id = ?", (int(user_id),)
        ).fetchone()
    return int(row["c"]) if row else 0

"""Users: registration, language, personal stats."""

from __future__ import annotations

from database import db


def ensure_user(tg_user, default_language: str = "ru") -> dict:
    if tg_user is None:
        return {}
    tg_id = int(tg_user.id)
    username = getattr(tg_user, "username", None)
    first_name = getattr(tg_user, "first_name", None)
    stamp = db.now()
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE tg_id = ?", (tg_id,)).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO users (tg_id, username, first_name, language, created_at, last_seen)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (tg_id, username, first_name, default_language, stamp, stamp),
            )
        else:
            conn.execute(
                "UPDATE users SET username = ?, first_name = ?, last_seen = ?"
                " WHERE tg_id = ?",
                (username, first_name, stamp, tg_id),
            )
        row = conn.execute("SELECT * FROM users WHERE tg_id = ?", (tg_id,)).fetchone()
    return dict(row) if row else {}


def get_user(tg_id: int) -> dict:
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE tg_id = ?", (int(tg_id),)).fetchone()
    return dict(row) if row else {}


def language(tg_id: int, fallback: str = "ru") -> str:
    user = get_user(tg_id)
    return user.get("language") or fallback


def set_language(tg_id: int, lang: str) -> None:
    with db.get_conn() as conn:
        conn.execute("UPDATE users SET language = ? WHERE tg_id = ?", (lang, int(tg_id)))


def stats(tg_id: int) -> dict:
    with db.get_conn() as conn:
        user = conn.execute("SELECT created_at FROM users WHERE tg_id = ?", (int(tg_id),)).fetchone()
        requests = conn.execute(
            "SELECT COUNT(*) AS c FROM usage WHERE user_id = ?", (int(tg_id),)
        ).fetchone()
        favorites = conn.execute(
            "SELECT COUNT(*) AS c FROM favorites WHERE user_id = ?", (int(tg_id),)
        ).fetchone()
    return {
        "created_at": user["created_at"] if user else "",
        "requests": int(requests["c"]) if requests else 0,
        "favorites": int(favorites["c"]) if favorites else 0,
    }


def global_stats() -> dict:
    return {
        "users": db.table_count("users"),
        "requests": db.table_count("usage"),
        "favorites": db.table_count("favorites"),
    }


def is_blocked(tg_id: int) -> bool:
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT is_blocked FROM users WHERE tg_id = ?", (int(tg_id),)
        ).fetchone()
    return bool(row and row["is_blocked"])


def set_blocked(tg_id: int, blocked: bool) -> bool:
    with db.get_conn() as conn:
        cursor = conn.execute(
            "UPDATE users SET is_blocked = ?, blocked_at = ? WHERE tg_id = ?",
            (1 if blocked else 0, db.now() if blocked else None, int(tg_id)),
        )
        return cursor.rowcount > 0


def count_users(include_blocked: bool = True) -> int:
    sql = "SELECT COUNT(*) AS c FROM users"
    if not include_blocked:
        sql += " WHERE is_blocked = 0"
    with db.get_conn() as conn:
        row = conn.execute(sql).fetchone()
    return int(row["c"]) if row else 0


def list_users(limit: int = 10, offset: int = 0) -> list[dict]:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT tg_id, username, first_name, language, created_at, last_seen,"
            " is_blocked, blocked_at FROM users ORDER BY last_seen DESC, tg_id DESC"
            " LIMIT ? OFFSET ?",
            (int(limit), int(offset)),
        ).fetchall()
    return [dict(row) for row in rows]


def search_users(query: str, limit: int = 12) -> list[dict]:
    text = (query or "").strip().lstrip("@")
    if not text:
        return []
    like = f"%{text}%"
    with db.get_conn() as conn:
        if text.isdigit():
            rows = conn.execute(
                "SELECT tg_id, username, first_name, language, created_at, last_seen,"
                " is_blocked, blocked_at FROM users WHERE tg_id = ? OR username LIKE ?"
                " OR first_name LIKE ? ORDER BY last_seen DESC LIMIT ?",
                (int(text), like, like, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT tg_id, username, first_name, language, created_at, last_seen,"
                " is_blocked, blocked_at FROM users WHERE username LIKE ? OR first_name LIKE ?"
                " ORDER BY last_seen DESC LIMIT ?",
                (like, like, int(limit)),
            ).fetchall()
    return [dict(row) for row in rows]


def user_details(tg_id: int) -> dict:
    user = get_user(tg_id)
    if not user:
        return {}
    with db.get_conn() as conn:
        requests = conn.execute(
            "SELECT COUNT(*) AS c FROM usage WHERE user_id = ?", (int(tg_id),)
        ).fetchone()
        favorites = conn.execute(
            "SELECT COUNT(*) AS c FROM favorites WHERE user_id = ?", (int(tg_id),)
        ).fetchone()
        history_rows = conn.execute(
            "SELECT COUNT(*) AS c FROM history WHERE user_id = ?", (int(tg_id),)
        ).fetchone()
    user["requests"] = int(requests["c"]) if requests else 0
    user["favorites"] = int(favorites["c"]) if favorites else 0
    user["history"] = int(history_rows["c"]) if history_rows else 0
    return user


def broadcast_ids() -> list[int]:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT tg_id FROM users WHERE is_blocked = 0 ORDER BY tg_id"
        ).fetchall()
    return [int(row["tg_id"]) for row in rows]

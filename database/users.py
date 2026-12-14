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

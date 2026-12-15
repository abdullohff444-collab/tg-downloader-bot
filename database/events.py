"""Usage metrics and error journal.

The `usage` table is kept in sync for backwards compatibility, while `events`
stores richer records (requests, results, errors) for the owner dashboard.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from database import db

DOWNLOAD_TOOLS = ("video_download", "music_find")

_SECRET_RE = re.compile(
    r"(bot\d+:[A-Za-z0-9_-]{10,}|AIza[0-9A-Za-z_-]{10,}|ghp_[0-9A-Za-z]{10,}"
    r"|sk-[0-9A-Za-z_-]{10,})"
)


def scrub(text: str, limit: int = 400) -> str:
    """Hide anything that looks like a token and truncate the text."""
    clean = _SECRET_RE.sub("[скрыто]", str(text or ""))
    return clean[:limit]


def record_request(user_id: int, tool: str = "") -> None:
    stamp = db.now()
    tool_name = (tool or "direct")[:64]
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO usage (user_id, tool, created_at) VALUES (?, ?, ?)",
            (int(user_id), tool_name, stamp),
        )
        conn.execute(
            "INSERT INTO events (user_id, kind, tool, status, created_at)"
            " VALUES (?, 'request', ?, 'ok', ?)",
            (int(user_id), tool_name, stamp),
        )


def record_result(
    user_id: int,
    tool: str,
    status: str = "ok",
    is_file: bool = False,
    meta: dict | None = None,
) -> None:
    payload = json.dumps(meta or {}, ensure_ascii=False)[:1000] if meta else None
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO events (user_id, kind, tool, status, is_file, meta, created_at)"
            " VALUES (?, 'result', ?, ?, ?, ?, ?)",
            (
                int(user_id),
                (tool or "unknown")[:64],
                "ok" if status == "ok" else "error",
                1 if is_file else 0,
                payload,
                db.now(),
            ),
        )


def record_error(source: str, message: str) -> None:
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO errors (source, message, created_at) VALUES (?, ?, ?)",
            ((source or "unknown")[:80], scrub(message, 500), db.now()),
        )


def recent_errors(limit: int = 10) -> list[dict]:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, source, message, created_at FROM errors ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    return [dict(row) for row in rows]


def _counters(conn, since: str | None = None) -> dict:
    suffix = " AND created_at >= ?" if since else ""
    day = (since,) if since else ()

    def one(sql: str, extra: tuple = ()) -> int:
        row = conn.execute(sql, extra).fetchone()
        return int(row[0]) if row and row[0] is not None else 0

    return {
        "users": one(f"SELECT COUNT(*) FROM users WHERE 1=1{suffix}", day),
        "new_users": one(
            "SELECT COUNT(*) FROM users" + (" WHERE created_at >= ?" if since else ""), day
        ),
        "requests": one(
            f"SELECT COUNT(*) FROM events WHERE kind = 'request'{suffix}", day
        ),
        "success": one(
            f"SELECT COUNT(*) FROM events WHERE kind = 'result' AND status = 'ok'{suffix}",
            day,
        ),
        "failed_results": one(
            f"SELECT COUNT(*) FROM events WHERE kind = 'result' AND status = 'error'{suffix}",
            day,
        ),
        "errors": one(f"SELECT COUNT(*) FROM errors WHERE 1=1{suffix}", day),
        "downloads": one(
            "SELECT COUNT(*) FROM events WHERE kind = 'result' AND status = 'ok'"
            f" AND tool IN ('video_download', 'music_find'){suffix}",
            day,
        ),
        "files": one(
            "SELECT COUNT(*) FROM events WHERE kind = 'result' AND status = 'ok'"
            f" AND is_file = 1{suffix}",
            day,
        ),
    }


def stats_summary(now: datetime | None = None) -> dict:
    """Totals for the whole time and for the current UTC day."""
    moment = now or datetime.now(timezone.utc)
    day_start = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    active_since = (moment - timedelta(hours=24)).isoformat(timespec="seconds")
    with db.get_conn() as conn:
        total = _counters(conn)
        today = _counters(conn, day_start.isoformat(timespec="seconds"))
        active_row = conn.execute(
            "SELECT COUNT(*) FROM users WHERE last_seen >= ?", (active_since,)
        ).fetchone()
    total["active_24h"] = int(active_row[0]) if active_row else 0
    return {"all": total, "today": today}


def log_admin(admin_id: int, action: str, target: str = "", result: str = "ok") -> None:
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO admin_log (admin_id, action, target, result, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (int(admin_id), scrub(action, 120), scrub(target, 160), scrub(result, 160), db.now()),
        )


def admin_log(limit: int = 20) -> list[dict]:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, admin_id, action, target, result, created_at"
            " FROM admin_log ORDER BY id DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
    return [dict(row) for row in rows]


def admin_log_page(limit: int = 8, offset: int = 0) -> list[dict]:
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, admin_id, action, target, result, created_at"
            " FROM admin_log ORDER BY id DESC LIMIT ? OFFSET ?",
            (int(limit), int(offset)),
        ).fetchall()
    return [dict(row) for row in rows]


def admin_log_count() -> int:
    with db.get_conn() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM admin_log").fetchone()
    return int(row["c"]) if row else 0


def get_setting(key: str, default: str = "") -> str:
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT value FROM bot_settings WHERE key = ?", (str(key),)
        ).fetchone()
    return row["value"] if row and row["value"] is not None else default


def set_setting(key: str, value: str) -> None:
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO bot_settings (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(key), str(value)),
        )

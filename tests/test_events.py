"""Metrics events, admin log helpers and safe migrations."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from database import db, events, users


class FakeUser:
    def __init__(self, uid: int = 7) -> None:
        self.id = uid
        self.username = "u"
        self.first_name = "U"


def test_events_and_usage_counts(tmp_path: Path) -> None:
    db.init_db(tmp_path / "events.db")
    users.ensure_user(FakeUser())
    events.record_request(7, "qr")
    events.record_request(7, "video_download")
    events.record_result(7, "qr", "ok", is_file=True)
    events.record_result(7, "video_download", "ok", is_file=True)
    events.record_result(7, "music_find", "error", is_file=True)
    summary = events.stats_summary()
    total = summary["all"]
    assert total["users"] == 1
    assert total["requests"] == 2
    assert total["success"] == 2
    assert total["failed_results"] == 1
    assert total["downloads"] == 1
    assert total["files"] == 2
    assert total["active_24h"] == 1
    assert summary["today"]["requests"] == 2
    assert users.stats(7)["requests"] == 2


def test_record_error_scrubs_secrets(tmp_path: Path) -> None:
    db.init_db(tmp_path / "errors.db")
    events.record_error(
        "test",
        "failed bot123456:ABCDEFGHIJKLMNOPQRSTUV and AIzaABCDEFGHIJKLMNOPQRSTUV",
    )
    rows = events.recent_errors()
    assert rows and "bot123456" not in rows[0]["message"]
    assert "AIza" not in rows[0]["message"]
    assert "[скрыто]" in rows[0]["message"]


def test_admin_log(tmp_path: Path) -> None:
    db.init_db(tmp_path / "admin.db")
    events.log_admin(1, "broadcast", "all users", "ok")
    rows = events.admin_log()
    assert rows[0]["action"] == "broadcast"
    assert rows[0]["admin_id"] == 1


def test_migration_keeps_old_data(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE users (
            tg_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,
            language TEXT NOT NULL DEFAULT 'ru',
            created_at TEXT NOT NULL, last_seen TEXT NOT NULL
        );
        INSERT INTO users VALUES (5, 'old', 'Old', 'ru', '2026-01-01T00:00:00', '2026-01-01T00:00:00');
        """
    )
    conn.commit()
    conn.close()
    db.init_db(path)
    with db.get_conn() as check:
        columns = {row["name"] for row in check.execute("PRAGMA table_info(users)")}
        row = check.execute("SELECT * FROM users WHERE tg_id = 5").fetchone()
        tables = {
            r["name"] for r in check.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    assert {"is_blocked", "blocked_at"} <= columns
    assert row is not None and row["username"] == "old" and row["is_blocked"] == 0
    assert {"events", "errors", "admin_log", "bot_settings"} <= tables

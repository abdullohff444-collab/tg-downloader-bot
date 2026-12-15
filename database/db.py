"""SQLite storage. One short-lived connection per operation (thread-safe)."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import config

DB_PATH: Path = config.DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    tg_id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    language TEXT NOT NULL DEFAULT 'ru',
    created_at TEXT NOT NULL,
    last_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    tool TEXT NOT NULL,
    input TEXT,
    result TEXT,
    status TEXT NOT NULL DEFAULT 'ok',
    file_id TEXT,
    file_type TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS favorites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    tool TEXT NOT NULL,
    title TEXT,
    payload TEXT,
    file_id TEXT,
    file_type TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    user_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    value TEXT,
    PRIMARY KEY (user_id, key)
);

CREATE TABLE IF NOT EXISTS states (
    user_id INTEGER PRIMARY KEY,
    tool TEXT NOT NULL,
    step TEXT,
    data TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    tool TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_history_user ON history(user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_usage_user ON usage(user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_favorites_user ON favorites(user_id, id DESC);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'request',
    tool TEXT,
    status TEXT NOT NULL DEFAULT 'ok',
    is_file INTEGER NOT NULL DEFAULT 0,
    meta TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at);
CREATE INDEX IF NOT EXISTS idx_events_user ON events(user_id, id DESC);

CREATE TABLE IF NOT EXISTS errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT,
    message TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS admin_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    admin_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    target TEXT,
    result TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bot_settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def set_path(path: Path | str) -> None:
    """Used by tests and by the optional DATABASE_PATH setting."""
    global DB_PATH
    DB_PATH = Path(path)


@contextmanager
def get_conn():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        yield conn
        conn.commit()
    finally:
        conn.close()


def migrate() -> None:
    """Create missing tables/columns without touching existing data."""
    with get_conn() as conn:
        conn.executescript(SCHEMA)
        user_columns = {row["name"] for row in conn.execute("PRAGMA table_info(users)")}
        if "is_blocked" not in user_columns:
            conn.execute(
                "ALTER TABLE users ADD COLUMN is_blocked INTEGER NOT NULL DEFAULT 0"
            )
        if "blocked_at" not in user_columns:
            conn.execute("ALTER TABLE users ADD COLUMN blocked_at TEXT")
        event_columns = {row["name"] for row in conn.execute("PRAGMA table_info(events)")}
        if "is_file" not in event_columns:
            conn.execute(
                "ALTER TABLE events ADD COLUMN is_file INTEGER NOT NULL DEFAULT 0"
            )


def init_db(path: Path | str | None = None) -> None:
    if path is not None:
        set_path(path)
    migrate()


def checkpoint() -> None:
    with get_conn() as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def table_count(table: str) -> int:
    if table not in {"users", "history", "favorites", "usage"}:
        raise ValueError("bad table")
    with get_conn() as conn:
        row = conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()
    return int(row["c"]) if row else 0

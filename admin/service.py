"""Infrastructure services behind the owner admin panel (no Telegram imports)."""

from __future__ import annotations

import importlib
import importlib.util
import os
import platform
import shutil
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import config
from database import db, events, users

STARTED_AT = time.time()
REQUIRED_TABLES = {"users", "history", "favorites", "states", "usage"}
TEMP_PREFIX = "mh-"
TEMP_MAX_AGE_MINUTES = 60

LIBRARIES = (
    "telegram",
    "httpx",
    "PIL",
    "pypdf",
    "yt_dlp",
    "docx",
    "reportlab",
    "fitz",
    "openpyxl",
    "mutagen",
    "py7zr",
    "qrcode",
    "speedtest",
    "rembg",
)


class BackupError(RuntimeError):
    pass


def is_maintenance() -> bool:
    return events.get_setting("maintenance", "0") == "1"


def set_maintenance(enabled: bool) -> None:
    events.set_setting("maintenance", "1" if enabled else "0")


def dashboard() -> dict:
    summary = events.stats_summary()
    summary["blocked"] = users.count_users(include_blocked=True) - users.count_users(
        include_blocked=False
    )
    summary["maintenance"] = is_maintenance()
    summary["db_bytes"] = db_size_bytes()
    return summary


def format_uptime(seconds: float | None = None) -> str:
    total = int(max(0, (time.time() - STARTED_AT) if seconds is None else seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        return f"{days}д {hours}ч {minutes}м"
    if hours:
        return f"{hours}ч {minutes}м"
    if minutes:
        return f"{minutes}м {secs}с"
    return f"{secs}с"


def _dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        if path.is_file():
            return path.stat().st_size
        total = 0
        for item in path.rglob("*"):
            try:
                if item.is_file():
                    total += item.stat().st_size
            except OSError:
                continue
        return total
    except OSError:
        return 0


def db_size_bytes() -> int:
    return _dir_size(config.DB_PATH) + _dir_size(Path(str(config.DB_PATH) + "-wal"))


def db_info() -> dict:
    tables = ("users", "history", "favorites", "usage", "events", "errors", "admin_log")
    counts: dict[str, int] = {}
    try:
        with db.get_conn() as conn:
            for table in tables:
                try:
                    row = conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()
                    counts[table] = int(row["c"]) if row else 0
                except sqlite3.Error:
                    counts[table] = 0
    except sqlite3.Error:
        pass
    return {
        "path": str(config.DB_PATH),
        "name": config.DB_PATH.name,
        "bytes": db_size_bytes(),
        "wal_bytes": _dir_size(Path(str(config.DB_PATH) + "-wal")),
        "counts": counts,
        "integrity": integrity_check()[0],
    }


def integrity_check() -> tuple[bool, str]:
    try:
        with db.get_conn() as conn:
            rows = conn.execute("PRAGMA integrity_check").fetchall()
        messages = [str(row[0]) for row in rows]
        ok = len(messages) == 1 and messages[0].lower() == "ok"
        return ok, ("ok" if ok else "; ".join(messages)[:400])
    except sqlite3.Error as exc:
        return False, str(exc)[:400]


def backup_database() -> Path:
    if not config.DB_PATH.is_file():
        raise BackupError("database file is missing")
    db.checkpoint()
    return config.DB_PATH


def _safety_copy_path() -> Path:
    folder = config.DATA_DIR / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return folder / f"before_restore_{stamp}.db"


def validate_backup(path: Path) -> dict:
    """Strictly validate a user-supplied SQLite backup before any replacement."""
    path = Path(path)
    if not path.is_file():
        raise BackupError("file not found")
    size = path.stat().st_size
    if size <= 0 or size > config.MAX_INPUT_BYTES:
        raise BackupError("bad size")
    with path.open("rb") as fh:
        if fh.read(16) != b"SQLite format 3\x00":
            raise BackupError("not a SQLite database")
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            check = [str(row[0]) for row in conn.execute("PRAGMA integrity_check").fetchall()]
            if len(check) != 1 or check[0].lower() != "ok":
                raise BackupError("integrity check failed")
            tables = {
                str(row[0])
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            missing = REQUIRED_TABLES - tables
            if missing:
                raise BackupError("missing tables: " + ", ".join(sorted(missing)))
            user_count = int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])
            history_count = int(conn.execute("SELECT COUNT(*) FROM history").fetchone()[0])
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise BackupError("cannot read SQLite database") from exc
    return {
        "bytes": size,
        "users": user_count,
        "history": history_count,
        "tables": len(tables),
    }


def restore_database(path: Path) -> dict:
    """Replace the live DB with a validated backup, keeping a safety copy."""
    path = Path(path)
    info = validate_backup(path)
    db.checkpoint()
    safety = _safety_copy_path()
    try:
        if config.DB_PATH.is_file():
            shutil.copyfile(config.DB_PATH, safety)
    except OSError:
        safety = Path()
    for suffix in ("-wal", "-shm"):
        side = Path(str(config.DB_PATH) + suffix)
        if side.exists():
            try:
                side.unlink()
            except OSError:
                pass
    try:
        config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, config.DB_PATH)
    except OSError as exc:
        raise BackupError("could not write database") from exc
    db.init_db(config.DB_PATH)
    info["safety_copy"] = safety.name if str(safety) else ""
    return info


def temp_stats() -> dict:
    count = 0
    total = 0
    try:
        for item in config.TEMP_ROOT.glob(TEMP_PREFIX + "*"):
            count += 1
            total += _dir_size(item)
    except OSError:
        pass
    return {"count": count, "bytes": total}


def cleanup_temp(max_age_minutes: int = TEMP_MAX_AGE_MINUTES) -> dict:
    """Remove stale Media Hub temp entries only (young active tasks are kept)."""
    removed = 0
    freed = 0
    skipped = 0
    now = time.time()
    try:
        items = list(config.TEMP_ROOT.glob(TEMP_PREFIX + "*"))
    except OSError:
        items = []
    for item in items:
        try:
            age_minutes = (now - item.stat().st_mtime) / 60.0
        except OSError:
            continue
        if age_minutes < max_age_minutes:
            skipped += 1
            continue
        size = _dir_size(item)
        try:
            if item.is_dir():
                shutil.rmtree(item, ignore_errors=True)
            else:
                item.unlink(missing_ok=True)
        except OSError:
            skipped += 1
            continue
        removed += 1
        freed += size
    return {"removed": removed, "freed": freed, "skipped": skipped}


def _memory_info() -> dict:
    """Return total/available RAM bytes when the OS exposes it cheaply."""
    meminfo = Path("/proc/meminfo")
    try:
        if meminfo.is_file():
            values: dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[0].endswith(":"):
                    values[parts[0][:-1]] = int(parts[1]) * 1024
            total = values.get("MemTotal", 0)
            available = values.get("MemAvailable", values.get("MemFree", 0))
            if total:
                return {"total": total, "available": available, "used": total - available}
    except (OSError, ValueError):
        pass
    return {}


def _module_version(name: str) -> tuple[bool, str]:
    if importlib.util.find_spec(name) is None:
        return False, "не установлен"
    try:
        module = importlib.import_module(name)
        version = getattr(module, "__version__", "")
        if not version and name == "fitz":
            version = getattr(module, "VersionBind", "")
        if not version and name == "PIL":
            version = getattr(module, "__version__", "")
        return True, str(version or "установлен")
    except Exception as exc:  # noqa: BLE001 - broken optional package
        return False, f"ошибка импорта: {type(exc).__name__}"


def system_info() -> dict:
    disk = shutil.disk_usage(config.DATA_DIR if config.DATA_DIR.exists() else Path("."))
    memory = _memory_info()
    modules = {}
    for name in LIBRARIES:
        modules[name] = _module_version(name)
    ffmpeg_path = Path(config.FFMPEG)
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "implementation": platform.python_implementation(),
        "uptime": format_uptime(),
        "disk": {"total": disk.total, "used": disk.used, "free": disk.free},
        "memory": memory,
        "modules": modules,
        "ffmpeg": ffmpeg_path.exists(),
        "ffmpeg_name": ffmpeg_path.name,
        "pid": os.getpid(),
        "cwd": str(Path.cwd()),
    }


def active_states() -> list[dict]:
    try:
        with db.get_conn() as conn:
            rows = conn.execute(
                "SELECT user_id, tool, step, updated_at FROM states ORDER BY updated_at DESC LIMIT 20"
            ).fetchall()
        return [dict(row) for row in rows]
    except sqlite3.Error:
        return []


def total_states() -> int:
    try:
        with db.get_conn() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM states").fetchone()
        return int(row["c"]) if row else 0
    except sqlite3.Error:
        return 0


def user_count() -> int:
    return users.count_users(include_blocked=True)


def human_bytes(size: float) -> str:
    value = float(max(0, size or 0))
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if value < 1024 or unit == "ТБ":
            return f"{value:.1f} {unit}" if unit != "Б" else f"{int(value)} Б"
        value /= 1024
    return f"{value:.1f} ТБ"


def py_version() -> str:
    return sys.version.split()[0]

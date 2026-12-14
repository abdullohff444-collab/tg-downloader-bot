"""Multi-step tool state, persisted so a restart does not lose context."""

from __future__ import annotations

import json

from database import db


def set(user_id: int, tool: str, step: str = "", data: dict | None = None) -> None:
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO states (user_id, tool, step, data, updated_at) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(user_id) DO UPDATE SET tool = excluded.tool, step = excluded.step,"
            " data = excluded.data, updated_at = excluded.updated_at",
            (
                int(user_id),
                tool,
                step or "",
                json.dumps(data or {}, ensure_ascii=False),
                db.now(),
            ),
        )


def get(user_id: int) -> dict:
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM states WHERE user_id = ?", (int(user_id),)
        ).fetchone()
    if not row:
        return {}
    try:
        data = json.loads(row["data"] or "{}")
    except ValueError:
        data = {}
    return {"tool": row["tool"], "step": row["step"] or "", "data": data}


def update(user_id: int, data: dict, step: str | None = None) -> None:
    state = get(user_id)
    if not state:
        return
    set(user_id, state["tool"], step if step is not None else state["step"], data)


def clear(user_id: int) -> None:
    with db.get_conn() as conn:
        conn.execute("DELETE FROM states WHERE user_id = ?", (int(user_id),))

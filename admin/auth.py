"""Server-side owner authentication for the private admin panel.

Every admin command and callback calls these helpers; hiding buttons is never
treated as security. The owner ID comes only from the environment.
"""

from __future__ import annotations

import config
from database import events
from utils.rate_limit import LIMITER


def is_owner(user_or_id) -> bool:
    owner = config.OWNER_ID
    if owner is None:
        return False
    uid = getattr(user_or_id, "id", user_or_id)
    if isinstance(uid, bool) or not isinstance(uid, int):
        return False
    return uid == int(owner)


def check_admin_rate(uid: int) -> tuple[bool, int]:
    return LIMITER.check(int(uid), "admin")


async def deny_callback(query, uid: int, action: str = "callback") -> None:
    """Reject a non-owner callback without revealing panel internals."""
    try:
        events.record_error("admin-auth", f"denied {action[:40]} by uid={int(uid)}")
    except Exception:  # noqa: BLE001 - logging must not break rejection
        pass
    if query is not None:
        try:
            await query.answer("⛔ Доступ запрещён", show_alert=True)
        except Exception:  # noqa: BLE001
            pass

"""Tiny in-memory sliding-window rate limiter."""

from __future__ import annotations

import time
from collections import defaultdict, deque

from config import RATE_LIMITS


class RateLimiter:
    def __init__(self) -> None:
        self._events: dict[tuple[int, str], deque[float]] = defaultdict(deque)

    def check(self, user_id: int, bucket: str = "light") -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        limit, window = RATE_LIMITS.get(bucket, RATE_LIMITS["light"])
        now = time.monotonic()
        queue = self._events[(user_id, bucket)]
        while queue and now - queue[0] > window:
            queue.popleft()
        if len(queue) >= limit:
            retry = max(1, int(window - (now - queue[0])) + 1)
            return False, retry
        queue.append(now)
        return True, 0

    def clear(self, user_id: int | None = None) -> None:
        if user_id is None:
            self._events.clear()
            return
        for key in [k for k in self._events if k[0] == user_id]:
            self._events.pop(key, None)


LIMITER = RateLimiter()

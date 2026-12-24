"""Request rate limits (M16).

A sliding window per key ("user id + bucket", or "client address" for
sign-in): at most ``limit`` requests in the last ``window`` seconds. A request
over the limit is not counted, so a client that waits gets through again.

The counts live in this process. One API process is how the app runs until
M17; with several, each would allow the limit, and the counts move to Redis
then.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from typing import Callable


class RateLimited(Exception):
    def __init__(self, retry_after: float) -> None:
        super().__init__(f"Too many requests; try again in {math.ceil(retry_after)} s.")
        self.retry_after = max(1, math.ceil(retry_after))


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window: float = 60.0) -> None:
        """Count one request for ``key``; raise :class:`RateLimited` when over.

        ``limit`` 0 or less turns the limit off.
        """
        if limit <= 0:
            return
        now = self._clock()
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and hits[0] <= now - window:
                hits.popleft()
            if len(hits) >= limit:
                raise RateLimited(hits[0] + window - now)
            hits.append(now)
            if len(self._hits) > 10_000:
                self._forget_idle(now, window)

    def _forget_idle(self, now: float, window: float) -> None:
        for key in [k for k, v in self._hits.items() if not v or v[-1] <= now - window]:
            del self._hits[key]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()

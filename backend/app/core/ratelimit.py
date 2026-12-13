"""In-memory sliding-window rate limiter for the single api process."""

import math
import time
from collections import deque
from collections.abc import Callable

WINDOW_SECONDS = 60.0
_PRUNE_ABOVE = 10_000


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}

    def hit(self, key: str, limit: int) -> int | None:
        """Count one request for `key`. Returns None when allowed, else the seconds to wait."""
        if limit <= 0:
            return None
        now = self._clock()
        cutoff = now - WINDOW_SECONDS
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= cutoff:
            hits.popleft()
        if len(hits) >= limit:
            return max(1, math.ceil(hits[0] - cutoff))
        hits.append(now)
        if len(self._hits) > _PRUNE_ABOVE:
            self._prune(cutoff)
        return None

    def reset(self) -> None:
        self._hits.clear()

    def _prune(self, cutoff: float) -> None:
        for key in [k for k, hits in self._hits.items() if not hits or hits[-1] <= cutoff]:
            del self._hits[key]


limiter = RateLimiter()

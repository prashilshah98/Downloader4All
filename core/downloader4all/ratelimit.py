"""Token-bucket limiter shared by every download thread (caps total speed)."""

from __future__ import annotations

import threading
import time


class RateLimiter:
    def __init__(self, bytes_per_second: float | None) -> None:
        self.rate = bytes_per_second if bytes_per_second and bytes_per_second > 0 else None
        self._tokens = float(self.rate or 0)
        self._last = time.monotonic()
        self._lock = threading.Lock()

    def consume(self, num_bytes: int) -> None:
        """Block the calling thread until num_bytes fit in the shared budget."""
        if self.rate is None or num_bytes <= 0:
            return
        with self._lock:
            now = time.monotonic()
            self._tokens = min(self.rate, self._tokens + (now - self._last) * self.rate)
            self._last = now
            self._tokens -= num_bytes
            deficit = -self._tokens
        if deficit > 0:
            time.sleep(deficit / self.rate)

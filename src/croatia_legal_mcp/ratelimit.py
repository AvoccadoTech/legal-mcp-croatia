"""One token bucket, shared by every register client in the process.

Neither e-Oglasna nor Sudreg documents a rate limit, and both return 429.
We stay deliberately well under whatever they tolerate rather than
discovering the ceiling in production, on a working day, for a lawyer.
"""

from __future__ import annotations

import asyncio
import time


class RateLimiter:
    """Token bucket. One instance per client, not per request."""

    def __init__(self, rate_per_sec: float = 2.0, burst: int = 2) -> None:
        self._rate = rate_per_sec
        self._capacity = float(burst)
        self._tokens = float(burst)
        self._updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                elapsed = now - self._updated
                self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
                self._updated = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                await asyncio.sleep((1.0 - self._tokens) / self._rate)

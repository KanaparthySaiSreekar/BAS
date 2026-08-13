"""Async rate limiting for outbound Telegram sends and scraper politeness."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict


class TokenBucket:
    """Classic token bucket. `acquire()` waits until a token is available.

    Used to keep the notifier under Telegram's ~30 messages/second ceiling.
    """

    def __init__(self, rate_per_s: float, capacity: int | None = None) -> None:
        if rate_per_s <= 0:
            raise ValueError("rate_per_s must be > 0")
        self.rate = rate_per_s
        self.capacity = float(capacity if capacity is not None else max(rate_per_s, 1))
        self._tokens = self.capacity
        self._updated = time.monotonic()
        self._lock = asyncio.Lock()

    def _refill(self) -> None:
        now = time.monotonic()
        elapsed = now - self._updated
        if elapsed > 0:
            self._tokens = min(self.capacity, self._tokens + elapsed * self.rate)
            self._updated = now

    async def acquire(self, tokens: float = 1.0) -> None:
        while True:
            async with self._lock:
                self._refill()
                if self._tokens >= tokens:
                    self._tokens -= tokens
                    return
                deficit = tokens - self._tokens
                wait = deficit / self.rate
            await asyncio.sleep(wait)


class PerKeyLimiter:
    """Minimum spacing between actions sharing a key.

    Telegram permits ~1 message/second to a single chat, and we owe scraped
    hosts a polite gap between requests; both are the same primitive.
    """

    def __init__(self, min_interval_s: float, max_keys: int = 10_000) -> None:
        self.min_interval = min_interval_s
        self.max_keys = max_keys
        self._last: OrderedDict[str, float] = OrderedDict()
        self._lock = asyncio.Lock()

    async def acquire(self, key: str) -> None:
        while True:
            async with self._lock:
                now = time.monotonic()
                last = self._last.get(key)
                if last is None or now - last >= self.min_interval:
                    self._last[key] = now
                    self._last.move_to_end(key)
                    while len(self._last) > self.max_keys:
                        self._last.popitem(last=False)
                    return
                wait = self.min_interval - (now - last)
            await asyncio.sleep(wait)


def backoff_delay(attempt: int, base: float = 1.0, cap: float = 60.0) -> float:
    """Exponential backoff with decorrelated jitter, for scraper retries."""
    import random

    exponential = min(cap, base * (2**attempt))
    return random.uniform(base, max(base, exponential))

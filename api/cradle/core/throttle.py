"""In memory sliding window limiter. One API replica in this deployment (Security.md, accepted risk);
Redis replaces it before scaling out."""

import threading
import time
from collections import OrderedDict, deque


class SlidingWindow:
    def __init__(self, limit: int, window_seconds: float, max_keys: int = 50_000):
        self.limit = limit
        self.window = window_seconds
        self.max_keys = max_keys
        self._hits: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                hits = self._hits[key] = deque()
                # Bound memory under a flood of distinct IPs by dropping the least recently seen keys.
                # Never clear everything: that would also reset the counter of whoever is flooding.
                while len(self._hits) > self.max_keys:
                    self._hits.popitem(last=False)
            else:
                self._hits.move_to_end(key)
            while hits and now - hits[0] > self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            return True


class InFlight:
    """At most `limit` running jobs per key (open chat streams per user).

    Entries also expire after `ttl_seconds`, so a stream whose cleanup never ran (a client that went
    away before the body started) cannot lock its user out for good.
    """

    def __init__(self, limit: int, ttl_seconds: float = 300.0):
        self.limit = limit
        self.ttl = ttl_seconds
        self._running: dict[str, dict[int, float]] = {}
        self._next = 0
        self._lock = threading.Lock()

    def acquire(self, key: str) -> int | None:
        """A ticket to pass to release(), or None when the key already has `limit` running."""
        now = time.monotonic()
        with self._lock:
            running = self._running.setdefault(key, {})
            for ticket, started in list(running.items()):
                if now - started > self.ttl:
                    del running[ticket]
            if len(running) >= self.limit:
                return None
            self._next += 1
            running[self._next] = now
            return self._next

    def release(self, key: str, ticket: int) -> None:
        with self._lock:
            running = self._running.get(key)
            if running is not None:
                running.pop(ticket, None)
                if not running:
                    del self._running[key]

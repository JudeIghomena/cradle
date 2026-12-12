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

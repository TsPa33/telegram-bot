"""Rate limits, concurrency and resource budgets (defence layers 9-10)."""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from contextlib import contextmanager

MAX_ROWS_NORMAL = 1000
MAX_RESPONSE_BYTES = 900_000
REQUESTS_PER_MINUTE = 120
DEEP_PER_MINUTE = 6
DB_SECONDS_PER_HOUR = 1800.0  # per caller
NORMAL_CONCURRENCY = 3


class LimitExceeded(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class Limiter:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.requests = defaultdict(deque)
        self.deep = defaultdict(deque)
        self.db_time = defaultdict(deque)
        self.normal = threading.BoundedSemaphore(NORMAL_CONCURRENCY)
        self.heavy = threading.Lock()

    def _window(self, bucket, horizon):
        now = self.clock()
        while bucket and bucket[0][0] < now - horizon:
            bucket.popleft()
        return now

    def admit(self, caller: str, *, deep: bool = False):
        with self.lock:
            bucket = self.requests[caller]
            now = self._window(bucket, 60)
            if len(bucket) >= REQUESTS_PER_MINUTE:
                raise LimitExceeded("rate_limited", f"More than {REQUESTS_PER_MINUTE} research calls per minute")
            if deep:
                dbucket = self.deep[caller]
                self._window(dbucket, 60)
                if len(dbucket) >= DEEP_PER_MINUTE:
                    raise LimitExceeded("rate_limited", f"More than {DEEP_PER_MINUTE} deep queries per minute")
                dbucket.append((now, 1))
            tbucket = self.db_time[caller]
            self._window(tbucket, 3600)
            used = sum(v for _, v in tbucket)
            if used >= DB_SECONDS_PER_HOUR:
                raise LimitExceeded("budget_exhausted",
                                    f"Database time budget {DB_SECONDS_PER_HOUR:.0f}s/hour exhausted")
            bucket.append((now, 1))

    def charge(self, caller: str, seconds: float):
        with self.lock:
            self.db_time[caller].append((self.clock(), max(0.0, seconds)))

    def usage(self, caller: str) -> dict:
        with self.lock:
            self._window(self.db_time[caller], 3600)
            self._window(self.requests[caller], 60)
            return dict(calls_last_minute=len(self.requests[caller]),
                        db_seconds_last_hour=round(sum(v for _, v in self.db_time[caller]), 3),
                        db_seconds_budget_per_hour=DB_SECONDS_PER_HOUR)

    @contextmanager
    def slot(self, *, heavy: bool):
        """Heavy work is strictly sequential; normal work is bounded."""
        if heavy:
            if not self.heavy.acquire(timeout=35):
                raise LimitExceeded("busy", "Another heavy research query is running; retry later")
            try:
                yield
            finally:
                self.heavy.release()
        else:
            if not self.normal.acquire(timeout=10):
                raise LimitExceeded("busy", "Research engine is busy; retry later")
            try:
                yield
            finally:
                self.normal.release()

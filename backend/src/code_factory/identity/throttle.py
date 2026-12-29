"""In-process login throttling for local account sign-in.

The supported deployment model is a single application process with a single
Worker (see ``docs/mcp/SECURITY.md``). This throttle therefore keeps failure
counters in memory: it protects each account against password guessing and
limits password spraying from one client address. Multi-process deployments
should additionally enforce rate limiting at the reverse proxy.

State is keyed by the normalized username and by the connecting client
address. Both buckets use a sliding window of failures. A successful sign-in
clears the username bucket. Unknown usernames are throttled too, so the
behavior is indistinguishable from a wrong password.
"""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable

# Upper bound on tracked keys to keep memory bounded under random usernames.
_MAX_TRACKED_KEYS = 10_000


class LoginThrottle:
    """Sliding-window failure throttle for password-based login endpoints."""

    def __init__(
        self,
        *,
        max_failures: int = 5,
        max_failures_per_client: int = 50,
        window_seconds: int = 900,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_failures <= 0 or max_failures_per_client <= 0 or window_seconds <= 0:
            raise ValueError("Login throttle limits must be positive.")
        self._max_failures = max_failures
        self._max_failures_per_client = max_failures_per_client
        self._window = float(window_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()

    @staticmethod
    def _normalize(username: str) -> str:
        return (username or "").strip().lower()[:64]

    @staticmethod
    def _client_key(client: str) -> str:
        return f"client:{(client or 'unknown')[:128]}"

    @staticmethod
    def _subject_key(username: str) -> str:
        return f"user:{username or 'anonymous'}"

    def _prune(self, key: str, now: float) -> deque[float] | None:
        bucket = self._failures.get(key)
        if bucket is None:
            return None
        cutoff = now - self._window
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if not bucket:
            self._failures.pop(key, None)
            return None
        return bucket

    def _wait_seconds(self, bucket: deque[float] | None, limit: int, now: float) -> int:
        if bucket is None or len(bucket) < limit:
            return 0
        # Blocked until enough of the oldest failures leave the window.
        oldest = bucket[len(bucket) - limit]
        remaining = self._window - (now - oldest)
        return max(1, int(math.ceil(remaining)))

    def retry_after(self, *, username: str, client: str) -> int:
        """Return seconds to wait for this (username, client), or 0 when allowed."""
        now = self._clock()
        normalized = self._normalize(username)
        with self._lock:
            subject_wait = self._wait_seconds(
                self._prune(self._subject_key(normalized), now),
                self._max_failures,
                now,
            )
            client_wait = self._wait_seconds(
                self._prune(self._client_key(client), now),
                self._max_failures_per_client,
                now,
            )
        return max(subject_wait, client_wait)

    def record_failure(self, *, username: str, client: str) -> None:
        now = self._clock()
        normalized = self._normalize(username)
        with self._lock:
            for key in (self._subject_key(normalized), self._client_key(client)):
                bucket = self._prune(key, now)
                if bucket is None:
                    bucket = deque()
                    self._failures[key] = bucket
                    while len(self._failures) > _MAX_TRACKED_KEYS:
                        self._failures.popitem(last=False)
                else:
                    self._failures.move_to_end(key)
                bucket.append(now)
                # Bound the per-key history.
                max_bucket = max(
                    self._max_failures,
                    self._max_failures_per_client,
                )
                while len(bucket) > max_bucket:
                    bucket.popleft()

    def record_success(self, *, username: str, client: str = "") -> None:
        normalized = self._normalize(username)
        with self._lock:
            self._failures.pop(self._subject_key(normalized), None)

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()

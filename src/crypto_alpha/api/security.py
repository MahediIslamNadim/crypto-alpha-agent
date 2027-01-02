"""API security hardening: login brute-force rate limiter and HTTP security headers."""

from __future__ import annotations

import math
import time
from collections import deque
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from fastapi import FastAPI, Request, Response


class LoginRateLimiter:
    """In-memory sliding-window rate limiter for failed authentication attempts."""

    def __init__(
        self,
        *,
        max_attempts: int = 5,
        window_sec: int = 60,
        max_tracked_keys: int = 4096,
    ) -> None:
        self.max_attempts = max(1, max_attempts)
        self.window_sec = max(1, window_sec)
        self.max_tracked_keys = max(64, max_tracked_keys)
        self._failures: dict[str, deque[float]] = {}

    def _prune_key(self, key: str, now: float) -> deque[float]:
        bucket = self._failures.get(key)
        if bucket is None:
            return deque()
        cutoff = now - self.window_sec
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if not bucket:
            self._failures.pop(key, None)
        return bucket

    def _evict_if_needed(self, now: float) -> None:
        if len(self._failures) < self.max_tracked_keys:
            return
        for key in list(self._failures):
            self._prune_key(key, now)
        while len(self._failures) >= self.max_tracked_keys:
            oldest_key = next(iter(self._failures))
            self._failures.pop(oldest_key, None)

    def retry_after_seconds(self, client_key: str, *, now: float | None = None) -> int:
        """Return 0 if allowed, or remaining cooldown seconds if rate-limited."""
        ts = now if now is not None else time.monotonic()
        bucket = self._prune_key(client_key, ts)
        if len(bucket) < self.max_attempts:
            return 0
        remaining = (bucket[0] + self.window_sec) - ts
        return max(1, math.ceil(remaining))

    def record_failure(self, client_key: str, *, now: float | None = None) -> None:
        """Record a failed login attempt for `client_key`."""
        ts = now if now is not None else time.monotonic()
        self._evict_if_needed(ts)
        bucket = self._prune_key(client_key, ts)
        bucket.append(ts)
        self._failures[client_key] = bucket

    def record_success(self, client_key: str) -> None:
        """Clear failed-attempt history after a successful login."""
        self._failures.pop(client_key, None)


def extract_client_ip(request: Request) -> str:
    """Resolve client IP from X-Forwarded-For (Nginx) or direct peer address."""
    forwarded = (request.headers.get("x-forwarded-for") or "").strip()
    if forwarded:
        first_hop = forwarded.split(",", 1)[0].strip()
        if first_hop:
            return first_hop
    if request.client is not None and request.client.host:
        return request.client.host
    return "unknown"


def register_security_headers_middleware(app: FastAPI) -> None:
    """Attach baseline HTTP security headers to all FastAPI responses."""

    @app.middleware("http")
    async def _security_headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

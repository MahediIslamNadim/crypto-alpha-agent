"""Tests for API security hardening: login brute-force rate limiter & HTTP headers."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from crypto_alpha.api.security import LoginRateLimiter
from crypto_alpha.api.server import create_app
from crypto_alpha.storage.db import Database

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_login_rate_limiter_and_security_headers(tmp_path: Path) -> None:
    async with Database(tmp_path / "sec.db") as db:
        limiter = LoginRateLimiter(max_attempts=3, window_sec=60)
        app = create_app(
            db=db,
            auth_token="valid-token",
            session_secret="sec-test-secret",
            login_limiter=limiter,
        )

        with TestClient(app) as client:
            # Baseline security headers + no-store on /api/* responses.
            health = client.get("/api/health")
            assert health.status_code == 200
            assert health.headers["x-content-type-options"] == "nosniff"
            assert health.headers["x-frame-options"] == "DENY"
            assert health.headers["referrer-policy"] == "strict-origin-when-cross-origin"
            assert health.headers["cache-control"] == "no-store"

            # 3 failed attempts from the same forwarded IP trigger 429 on attempt #4.
            fwd = {"X-Forwarded-For": "203.0.113.10"}
            for _ in range(3):
                r = client.post("/api/auth/login", json={"token": "bad"}, headers=fwd)
                assert r.status_code == 401

            blocked = client.post("/api/auth/login", json={"token": "valid-token"}, headers=fwd)
            assert blocked.status_code == 429
            assert int(blocked.headers["retry-after"]) >= 1

            # Different client IP is unaffected and clears its counter on valid login.
            other_ip = {"X-Forwarded-For": "198.51.100.22"}
            assert client.post("/api/auth/login", json={"token": "bad"}, headers=other_ip).status_code == 401
            ok = client.post("/api/auth/login", json={"token": "valid-token"}, headers=other_ip)
            assert ok.status_code == 200
            assert limiter.retry_after_seconds("198.51.100.22") == 0

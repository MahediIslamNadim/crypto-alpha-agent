"""Tests for SourceHealthMonitor adaptive circuit breaker and /api/monitoring endpoints."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from crypto_alpha.api.server import create_app
from crypto_alpha.monitoring.health import SourceHealthMonitor
from crypto_alpha.storage.db import Database

if TYPE_CHECKING:
    from pathlib import Path


def test_circuit_breaker_lifecycle_and_latency_metrics() -> None:
    monitor = SourceHealthMonitor(failure_threshold=2, recovery_timeout_sec=30.0)

    assert monitor.allow_request("goplus", now=100.0) is True
    monitor.record_success("goplus", latency_ms=120.0, now=101.0)
    monitor.record_success("goplus", latency_ms=280.0, now=102.0)

    # First failure keeps circuit CLOSED
    s1 = monitor.record_failure("goplus", "timeout", latency_ms=500.0, now=105.0)
    assert s1.state == "CLOSED"
    assert s1.consecutive_failures == 1
    assert monitor.allow_request("goplus", now=106.0) is True

    # Second consecutive failure trips circuit OPEN
    s2 = monitor.record_failure("goplus", "502 bad gateway", now=110.0)
    assert s2.state == "OPEN"
    assert s2.cooldown_remaining_sec == 30.0
    assert monitor.allow_request("goplus", now=125.0) is False

    # After cooldown expires, transitions to HALF_OPEN and allows a probe
    assert monitor.allow_request("goplus", now=140.0) is True
    snap_half = monitor.snapshot(now=140.0)
    assert snap_half.status == "DEGRADED"
    assert snap_half.half_open_circuits == 1

    # Failed probe in HALF_OPEN immediately re-opens circuit
    s3 = monitor.record_failure("goplus", "still down", now=141.0)
    assert s3.state == "OPEN"
    assert monitor.allow_request("goplus", now=150.0) is False

    # Successful probe after next cooldown closes circuit cleanly
    assert monitor.allow_request("goplus", now=172.0) is True
    s4 = monitor.record_success("goplus", latency_ms=95.0, now=173.0)
    assert s4.state == "CLOSED"
    assert s4.consecutive_failures == 0
    assert s4.p95_latency_ms >= s4.avg_latency_ms > 0.0
    assert monitor.snapshot(now=173.0).status == "HEALTHY"


def test_overall_status_critical_when_multiple_circuits_open() -> None:
    monitor = SourceHealthMonitor(failure_threshold=1, recovery_timeout_sec=60.0)
    monitor.record_failure("bsc_rpc", "429 rate limited", now=1000.0)
    assert monitor.snapshot(now=1001.0).status == "CRITICAL"  # 1/1 all open

    monitor.record_success("freellmapi", latency_ms=42.0, now=1002.0)
    assert monitor.snapshot(now=1002.0).status == "DEGRADED"  # 1/2 open

    monitor.record_failure("defillama", "connection reset", now=1003.0)
    summary = monitor.snapshot(now=1004.0)
    assert summary.status == "CRITICAL"  # 2/3 open
    assert summary.open_circuits == 2


@pytest.mark.asyncio
async def test_monitoring_api_endpoints_and_manual_reset(tmp_path: Path) -> None:
    monitor = SourceHealthMonitor(failure_threshold=2, recovery_timeout_sec=120.0)
    monitor.record_success("freellmapi", latency_ms=55.0)
    monitor.record_failure("solana_rpc", "429 too many requests")
    monitor.record_failure("solana_rpc", "429 too many requests")

    async with Database(tmp_path / "mon.db") as db:
        app = create_app(
            db=db,
            auth_token="mon-token",
            session_secret="mon-secret",
            health_monitor=monitor,
        )
        headers = {"Authorization": "Bearer mon-token"}

        with TestClient(app) as client:
            assert client.get("/api/monitoring/sources").status_code == 401

            resp = client.get("/api/monitoring/sources", headers=headers)
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == "DEGRADED"
            assert body["total_sources"] == 2
            assert body["open_circuits"] == 1

            missing = client.post("/api/monitoring/sources/unknown_src/reset", headers=headers)
            assert missing.status_code == 404

            reset_resp = client.post("/api/monitoring/sources/solana_rpc/reset", headers=headers)
            assert reset_resp.status_code == 200
            assert reset_resp.json()["source"]["state"] == "CLOSED"

            after = client.get("/api/monitoring/sources", headers=headers).json()
            assert after["status"] == "HEALTHY"
            assert after["open_circuits"] == 0

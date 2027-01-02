"""Adaptive circuit breaker and latency/error telemetry for upstream data sources."""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

CircuitState = Literal["CLOSED", "OPEN", "HALF_OPEN"]
HealthStatus = Literal["HEALTHY", "DEGRADED", "CRITICAL"]


class SourceHealthSnapshot(BaseModel):
    """Point-in-time health and circuit-breaker metrics for a single upstream source."""

    source: str
    state: CircuitState
    total_requests: int = Field(ge=0)
    total_failures: int = Field(ge=0)
    consecutive_failures: int = Field(ge=0)
    success_rate_pct: float = Field(ge=0.0, le=100.0)
    avg_latency_ms: float = Field(ge=0.0)
    p95_latency_ms: float = Field(ge=0.0)
    last_error: str | None = None
    last_ok_at: float | None = None
    last_error_at: float | None = None
    cooldown_remaining_sec: float = Field(default=0.0, ge=0.0)


class HealthSummary(BaseModel):
    """Aggregated runtime health across all tracked upstream providers."""

    status: HealthStatus
    total_sources: int = Field(ge=0)
    open_circuits: int = Field(ge=0)
    half_open_circuits: int = Field(ge=0)
    sources: list[SourceHealthSnapshot] = Field(default_factory=list)


@dataclass
class _SourceState:
    source: str
    state: CircuitState = "CLOSED"
    total_requests: int = 0
    total_failures: int = 0
    consecutive_failures: int = 0
    opened_at: float | None = None
    last_ok_at: float | None = None
    last_error_at: float | None = None
    last_error: str | None = None
    latencies_ms: deque[float] = field(default_factory=lambda: deque(maxlen=50))


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 2)


class SourceHealthMonitor:
    """Tracks per-source latency, failure streaks, and adaptive circuit-breaker states."""

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        recovery_timeout_sec: float = 60.0,
        latency_window: int = 50,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        if recovery_timeout_sec <= 0:
            raise ValueError("recovery_timeout_sec must be > 0")
        self.failure_threshold = failure_threshold
        self.recovery_timeout_sec = recovery_timeout_sec
        self.latency_window = max(5, latency_window)
        self._sources: dict[str, _SourceState] = {}

    def _get_or_create(self, source: str) -> _SourceState:
        key = source.strip().lower()
        if not key:
            raise ValueError("source name must be non-empty")
        entry = self._sources.get(key)
        if entry is None:
            entry = _SourceState(source=key, latencies_ms=deque(maxlen=self.latency_window))
            self._sources[key] = entry
        return entry

    def _refresh_state(self, entry: _SourceState, now: float) -> None:
        if (
            entry.state == "OPEN"
            and entry.opened_at is not None
            and (now - entry.opened_at) >= self.recovery_timeout_sec
        ):
            entry.state = "HALF_OPEN"

    def allow_request(self, source: str, *, now: float | None = None) -> bool:
        """Return True if a request to `source` is currently permitted."""
        ts = time.time() if now is None else float(now)
        key = source.strip().lower()
        entry = self._sources.get(key)
        if entry is None:
            return True
        self._refresh_state(entry, ts)
        return entry.state in ("CLOSED", "HALF_OPEN")

    def record_success(
        self,
        source: str,
        *,
        latency_ms: float = 0.0,
        now: float | None = None,
    ) -> SourceHealthSnapshot:
        """Record a successful call, closing any HALF_OPEN/OPEN circuit."""
        ts = time.time() if now is None else float(now)
        entry = self._get_or_create(source)
        entry.total_requests += 1
        entry.consecutive_failures = 0
        entry.state = "CLOSED"
        entry.opened_at = None
        entry.last_ok_at = ts
        entry.latencies_ms.append(max(0.0, float(latency_ms)))
        return self._build_snapshot(entry, ts)

    def record_failure(
        self,
        source: str,
        error: str,
        *,
        latency_ms: float | None = None,
        now: float | None = None,
    ) -> SourceHealthSnapshot:
        """Record a failed call and trip the circuit breaker when threshold is reached."""
        ts = time.time() if now is None else float(now)
        entry = self._get_or_create(source)
        self._refresh_state(entry, ts)

        entry.total_requests += 1
        entry.total_failures += 1
        entry.consecutive_failures += 1
        entry.last_error = error.strip()[:300] or "unknown error"
        entry.last_error_at = ts
        if latency_ms is not None:
            entry.latencies_ms.append(max(0.0, float(latency_ms)))

        if entry.state == "HALF_OPEN" or entry.consecutive_failures >= self.failure_threshold:
            entry.state = "OPEN"
            entry.opened_at = ts

        return self._build_snapshot(entry, ts)

    def reset_source(self, source: str, *, now: float | None = None) -> SourceHealthSnapshot | None:
        """Manually reset a tracked source's circuit breaker back to CLOSED."""
        ts = time.time() if now is None else float(now)
        key = source.strip().lower()
        entry = self._sources.get(key)
        if entry is None:
            return None
        entry.state = "CLOSED"
        entry.consecutive_failures = 0
        entry.opened_at = None
        return self._build_snapshot(entry, ts)

    def _build_snapshot(self, entry: _SourceState, now: float) -> SourceHealthSnapshot:
        self._refresh_state(entry, now)
        latencies = list(entry.latencies_ms)
        avg_lat = round(sum(latencies) / len(latencies), 2) if latencies else 0.0
        p95_lat = _percentile(latencies, 95.0)
        if entry.total_requests > 0:
            ok_count = entry.total_requests - entry.total_failures
            success_rate = round((ok_count / entry.total_requests) * 100.0, 2)
        else:
            success_rate = 100.0

        cooldown_left = 0.0
        if entry.state == "OPEN" and entry.opened_at is not None:
            cooldown_left = round(max(0.0, self.recovery_timeout_sec - (now - entry.opened_at)), 2)

        return SourceHealthSnapshot(
            source=entry.source,
            state=entry.state,
            total_requests=entry.total_requests,
            total_failures=entry.total_failures,
            consecutive_failures=entry.consecutive_failures,
            success_rate_pct=success_rate,
            avg_latency_ms=avg_lat,
            p95_latency_ms=p95_lat,
            last_error=entry.last_error,
            last_ok_at=entry.last_ok_at,
            last_error_at=entry.last_error_at,
            cooldown_remaining_sec=cooldown_left,
        )

    def snapshot(self, *, now: float | None = None) -> HealthSummary:
        """Return aggregated health status and per-source telemetry snapshots."""
        ts = time.time() if now is None else float(now)
        items = [
            self._build_snapshot(entry, ts)
            for _, entry in sorted(self._sources.items(), key=lambda kv: kv[0])
        ]
        open_count = sum(1 for item in items if item.state == "OPEN")
        half_open_count = sum(1 for item in items if item.state == "HALF_OPEN")

        if open_count >= 2 or (items and open_count == len(items)):
            status: HealthStatus = "CRITICAL"
        elif open_count == 1 or half_open_count > 0:
            status = "DEGRADED"
        else:
            status = "HEALTHY"

        return HealthSummary(
            status=status,
            total_sources=len(items),
            open_circuits=open_count,
            half_open_circuits=half_open_count,
            sources=items,
        )

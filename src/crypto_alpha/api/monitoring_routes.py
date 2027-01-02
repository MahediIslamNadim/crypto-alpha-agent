"""Authenticated FastAPI routes for upstream source health and circuit-breaker control."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from crypto_alpha.api.auth import require_auth
from crypto_alpha.monitoring.health import SourceHealthMonitor


def _get_monitor(request: Request) -> SourceHealthMonitor:
    monitor = getattr(request.app.state, "health_monitor", None)
    if monitor is None:
        monitor = SourceHealthMonitor()
        request.app.state.health_monitor = monitor
    return monitor


def build_monitoring_router() -> APIRouter:
    """Create the `/api/monitoring` router for source telemetry and circuit resets."""
    router = APIRouter(prefix="/api/monitoring", tags=["monitoring"])

    @router.get("/sources")
    async def list_source_health(
        request: Request,
        _auth: str = Depends(require_auth),
    ) -> dict[str, Any]:
        monitor = _get_monitor(request)
        return monitor.snapshot().model_dump(mode="json")

    @router.post("/sources/{source}/reset")
    async def reset_source_circuit(
        source: str,
        request: Request,
        _auth: str = Depends(require_auth),
    ) -> dict[str, Any]:
        monitor = _get_monitor(request)
        snapshot = monitor.reset_source(source)
        if snapshot is None:
            raise HTTPException(status_code=404, detail=f"Unknown source: {source}")
        return {"status": "reset", "source": snapshot.model_dump(mode="json")}

    return router

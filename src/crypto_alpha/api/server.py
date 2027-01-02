"""FastAPI application factory with optional static Web Control Panel mount."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from crypto_alpha import __version__
from crypto_alpha.api.auth import AuthConfig
from crypto_alpha.api.exports import build_exports_router
from crypto_alpha.api.monitoring_routes import build_monitoring_router
from crypto_alpha.api.risk_routes import build_risk_router
from crypto_alpha.api.routes import SignalBroadcaster, build_api_router
from crypto_alpha.api.security import (
    LoginRateLimiter,
    register_security_headers_middleware,
)
from crypto_alpha.config import Settings
from crypto_alpha.monitoring.health import SourceHealthMonitor
from crypto_alpha.paper_trade.risk_manager import PortfolioRiskManager

if TYPE_CHECKING:
    from pathlib import Path

    from crypto_alpha.storage.db import Database


def create_app(
    *,
    db: Database,
    settings: Settings | None = None,
    auth_token: str = "",
    session_secret: str = "",
    broadcaster: SignalBroadcaster | None = None,
    login_limiter: LoginRateLimiter | None = None,
    health_monitor: SourceHealthMonitor | None = None,
    risk_manager: PortfolioRiskManager | None = None,
    web_dir: Path | None = None,
) -> FastAPI:
    """Create and configure the CryptoAlpha FastAPI application."""
    cfg = settings or Settings()
    resolved_token = auth_token or str(getattr(cfg, "dashboard_token", "") or "")
    resolved_secret = session_secret or str(getattr(cfg, "session_secret", "") or "")

    app = FastAPI(
        title="CryptoAlpha AI Agent API",
        version=__version__,
        docs_url="/api/docs",
        redoc_url=None,
    )
    app.state.db = db
    app.state.settings = cfg
    app.state.auth = AuthConfig(
        api_token=resolved_token,
        session_secret=resolved_secret,
    )
    app.state.broadcaster = broadcaster or SignalBroadcaster()
    app.state.login_limiter = login_limiter or LoginRateLimiter()
    app.state.health_monitor = health_monitor or SourceHealthMonitor()
    app.state.risk_manager = risk_manager or PortfolioRiskManager()

    register_security_headers_middleware(app)
    app.include_router(build_api_router())
    app.include_router(build_exports_router())
    app.include_router(build_monitoring_router())
    app.include_router(build_risk_router())

    if web_dir is not None and web_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")

    return app

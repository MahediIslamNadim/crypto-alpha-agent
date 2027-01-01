"""FastAPI backend and live WebSocket feed package."""

from crypto_alpha.api.auth import (
    SESSION_COOKIE_NAME,
    AuthConfig,
    require_auth,
)
from crypto_alpha.api.routes import SignalBroadcaster, build_api_router
from crypto_alpha.api.server import create_app

__all__ = [
    "SESSION_COOKIE_NAME",
    "AuthConfig",
    "SignalBroadcaster",
    "build_api_router",
    "create_app",
    "require_auth",
]

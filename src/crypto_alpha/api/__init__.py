"""FastAPI backend and live WebSocket feed package."""

from crypto_alpha.api.auth import (
    SESSION_COOKIE_NAME,
    AuthConfig,
    require_auth,
)
from crypto_alpha.api.exports import build_exports_router, sanitize_csv_cell
from crypto_alpha.api.routes import SignalBroadcaster, build_api_router
from crypto_alpha.api.security import (
    LoginRateLimiter,
    extract_client_ip,
    register_security_headers_middleware,
)
from crypto_alpha.api.server import create_app

__all__ = [
    "SESSION_COOKIE_NAME",
    "AuthConfig",
    "LoginRateLimiter",
    "SignalBroadcaster",
    "build_api_router",
    "build_exports_router",
    "create_app",
    "extract_client_ip",
    "register_security_headers_middleware",
    "require_auth",
    "sanitize_csv_cell",
]

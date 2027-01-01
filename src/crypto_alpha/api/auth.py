"""Token and signed HttpOnly cookie authentication for FastAPI & WebSockets."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import TYPE_CHECKING

from fastapi import HTTPException, Request, WebSocket, status

if TYPE_CHECKING:
    from fastapi import Response

SESSION_COOKIE_NAME = "crypto_alpha_session"
DEFAULT_SESSION_TTL_SEC = 86_400


class AuthConfig:
    """Authentication configuration supporting API tokens and signed session cookies."""

    def __init__(
        self,
        *,
        api_token: str = "",
        session_secret: str = "",
        session_ttl_sec: int = DEFAULT_SESSION_TTL_SEC,
    ) -> None:
        self.api_token = api_token.strip()
        # Generate an ephemeral CSPRNG secret when none is supplied (never hardcoded).
        self.session_secret = session_secret.strip() or secrets.token_urlsafe(32)
        self.session_ttl_sec = max(60, session_ttl_sec)

    @property
    def auth_enabled(self) -> bool:
        """Return True when an API/dashboard access token is configured."""
        return bool(self.api_token)

    def verify_api_token(self, candidate: str) -> bool:
        """Constant-time check against configured API token."""
        if not self.auth_enabled:
            return True
        if not candidate:
            return False
        return hmac.compare_digest(candidate.encode("utf-8"), self.api_token.encode("utf-8"))

    def issue_session_cookie(self, *, now: int | None = None) -> str:
        """Issue a signed `<expires_at>.<hmac_hex>` session token."""
        ts = now if now is not None else int(time.time())
        expires = ts + self.session_ttl_sec
        payload = f"{expires}".encode()
        sig = hmac.new(
            self.session_secret.encode("utf-8"),
            payload,
            hashlib.sha256,
        ).hexdigest()
        return f"{expires}.{sig}"

    def verify_session_cookie(self, cookie_value: str, *, now: int | None = None) -> bool:
        """Verify HMAC signature and expiration of a session cookie value."""
        if not self.auth_enabled:
            return True
        if not cookie_value or "." not in cookie_value:
            return False
        expires_str, sig = cookie_value.split(".", 1)
        if not expires_str.isdigit() or not sig:
            return False
        expires = int(expires_str)
        ts = now if now is not None else int(time.time())
        if ts >= expires:
            return False
        expected = hmac.new(
            self.session_secret.encode("utf-8"),
            expires_str.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(sig, expected)

    def set_cookie(self, response: Response, *, secure: bool = False) -> None:
        """Attach an HttpOnly SameSite=Lax session cookie to `response`."""
        token = self.issue_session_cookie()
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            max_age=self.session_ttl_sec,
            httponly=True,
            samesite="lax",
            secure=secure,
        )

    def clear_cookie(self, response: Response) -> None:
        """Delete the session cookie from `response`."""
        response.delete_cookie(key=SESSION_COOKIE_NAME)

    def _extract_bearer(self, header_value: str | None) -> str:
        if not header_value:
            return ""
        parts = header_value.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1].strip()
        return ""

    def is_request_authorized(self, request: Request) -> bool:
        """Check Bearer header, X-API-Key header, or signed session cookie."""
        if not self.auth_enabled:
            return True
        bearer = self._extract_bearer(request.headers.get("authorization"))
        if bearer and self.verify_api_token(bearer):
            return True
        api_key = (request.headers.get("x-api-key") or "").strip()
        if api_key and self.verify_api_token(api_key):
            return True
        cookie_val = (request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
        return bool(cookie_val and self.verify_session_cookie(cookie_val))

    def is_websocket_authorized(self, websocket: WebSocket) -> bool:
        """Check query `token`, Authorization header, or session cookie for WebSockets."""
        if not self.auth_enabled:
            return True
        query_token = (websocket.query_params.get("token") or "").strip()
        if query_token and self.verify_api_token(query_token):
            return True
        bearer = self._extract_bearer(websocket.headers.get("authorization"))
        if bearer and self.verify_api_token(bearer):
            return True
        cookie_val = (websocket.cookies.get(SESSION_COOKIE_NAME) or "").strip()
        return bool(cookie_val and self.verify_session_cookie(cookie_val))


def require_auth(request: Request) -> None:
    """FastAPI dependency enforcing `AuthConfig` stored on `app.state`."""
    auth: AuthConfig = request.app.state.auth
    if not auth.is_request_authorized(request):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: valid API token or session cookie required",
        )

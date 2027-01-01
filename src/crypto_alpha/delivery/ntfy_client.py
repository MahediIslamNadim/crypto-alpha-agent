"""UTF-8 safe, header-sanitized ntfy alert client (JSON + PNG attachment)."""

from __future__ import annotations

import logging
from email.header import Header
from typing import TYPE_CHECKING, Any

import aiohttp

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path
    from types import TracebackType
    from typing import Self

logger = logging.getLogger(__name__)


def truncate_utf8_safe(text: str, max_bytes: int = 3800) -> str:
    """Truncate text on character boundaries so UTF-8 byte length stays <= `max_bytes`."""
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text

    ellipsis = "..."
    budget = max(0, max_bytes - len(ellipsis.encode("utf-8")))
    # Decode with 'ignore' to safely drop any trailing partial multi-byte sequence.
    trimmed = encoded[:budget].decode("utf-8", errors="ignore").rstrip()
    return f"{trimmed}{ellipsis}" if trimmed else ellipsis[:max_bytes]


def sanitize_header_value(value: str, *, max_len: int = 200) -> str:
    """Strip CR/LF and RFC-2047 encode non-ASCII text for safe HTTP headers."""
    cleaned = " ".join(value.replace("\r", " ").replace("\n", " ").split())
    if len(cleaned) > max_len:
        cleaned = f"{cleaned[: max_len - 3].rstrip()}..."
    try:
        cleaned.encode("ascii")
    except UnicodeEncodeError:
        return Header(cleaned, "utf-8", maxlinelen=1000).encode()
    return cleaned


class NtfyClient:
    """Async ntfy notification client supporting UTF-8 Bengali alerts and PNG charts."""

    def __init__(
        self,
        *,
        base_url: str = "https://ntfy.sh",
        topic: str = "",
        token: str = "",
        timeout_sec: float = 15.0,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.topic = topic.strip().strip("/")
        self.token = token.strip()
        self.timeout_sec = timeout_sec
        self._session = session
        self._owns_session = session is None

    async def __aenter__(self) -> Self:
        if self._session is None:
            self._session = aiohttp.ClientSession()
            self._owns_session = True
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        """Close any internally owned aiohttp session."""
        if self._owns_session and self._session is not None and not self._session.closed:
            await self._session.close()
            self._session = None

    def _auth_headers(self) -> dict[str, str]:
        if not self.token:
            return {}
        return {"Authorization": f"Bearer {self.token}"}

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession()
            self._owns_session = True
        return self._session

    async def send_alert(
        self,
        *,
        title: str,
        message: str,
        priority: int = 4,
        tags: Sequence[str] = (),
        click_url: str = "",
        chart_path: Path | None = None,
    ) -> bool:
        """Publish a UTF-8 alert via JSON POST, optionally attaching a PNG chart via PUT."""
        if not self.topic:
            logger.debug("NtfyClient skipped alert: no topic configured")
            return False

        session = await self._ensure_session()
        clamped_priority = max(1, min(5, priority))
        safe_title = truncate_utf8_safe(title, max_bytes=240)
        safe_message = truncate_utf8_safe(message, max_bytes=3800)
        tag_list = [t.strip() for t in tags if t.strip()]

        payload: dict[str, Any] = {
            "topic": self.topic,
            "title": safe_title,
            "message": safe_message,
            "priority": clamped_priority,
        }
        if tag_list:
            payload["tags"] = tag_list
        if click_url:
            payload["click"] = click_url

        text_ok = False
        try:
            async with session.post(
                f"{self.base_url}/",
                json=payload,
                headers=self._auth_headers(),
                timeout=aiohttp.ClientTimeout(total=self.timeout_sec),
            ) as resp:
                text_ok = 200 <= resp.status < 300
                if not text_ok:
                    logger.warning("ntfy JSON publish returned HTTP %s", resp.status)
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            logger.warning("ntfy JSON publish failed: %s", exc)
            return False

        if chart_path is not None and chart_path.is_file():
            await self.send_attachment(
                file_path=chart_path,
                title=f"{safe_title} (Chart)",
                priority=max(1, clamped_priority - 1),
                tags=tag_list,
                click_url=click_url,
            )

        return text_ok

    async def send_attachment(
        self,
        *,
        file_path: Path,
        title: str = "Chart",
        priority: int = 3,
        tags: Sequence[str] = (),
        click_url: str = "",
    ) -> bool:
        """Upload a binary PNG attachment using header-based PUT with sanitized headers."""
        if not self.topic or not file_path.is_file():
            return False

        session = await self._ensure_session()
        headers = self._auth_headers()
        headers["Title"] = sanitize_header_value(title)
        headers["Filename"] = sanitize_header_value(file_path.name, max_len=120)
        headers["Priority"] = str(max(1, min(5, priority)))
        if tags:
            headers["Tags"] = sanitize_header_value(",".join(t.strip() for t in tags if t.strip()))
        if click_url:
            headers["Click"] = sanitize_header_value(click_url, max_len=500)

        data = file_path.read_bytes()
        try:
            async with session.put(
                f"{self.base_url}/{self.topic}",
                data=data,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=self.timeout_sec),
            ) as resp:
                ok = 200 <= resp.status < 300
                if not ok:
                    logger.warning("ntfy attachment upload returned HTTP %s", resp.status)
                return ok
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            logger.warning("ntfy attachment upload failed: %s", exc)
            return False

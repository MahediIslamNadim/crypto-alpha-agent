"""Async HTTP client with connection pooling, rate limiting, and backoff retries."""

from __future__ import annotations

import asyncio
from types import TracebackType
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import aiohttp

if TYPE_CHECKING:
    from typing import Self

DEFAULT_USER_AGENT = "Mozilla/5.0 (compatible; CryptoAlphaAgent/1.0)"


class AsyncHTTPClient:
    """Shared aiohttp client with per-host semaphore limits and exponential backoff."""

    def __init__(
        self,
        timeout_sec: float = 20.0,
        max_concurrency_per_host: int = 4,
        default_retries: int = 2,
    ) -> None:
        self.timeout_sec = timeout_sec
        self.max_concurrency_per_host = max_concurrency_per_host
        self.default_retries = default_retries
        self._session: aiohttp.ClientSession | None = None
        self._host_sems: dict[str, asyncio.Semaphore] = {}

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def start(self) -> None:
        if self._session is None or self._session.closed:
            connector = aiohttp.TCPConnector(limit=50, limit_per_host=10, ttl_dns_cache=300)
            timeout = aiohttp.ClientTimeout(total=self.timeout_sec)
            self._session = aiohttp.ClientSession(
                connector=connector,
                timeout=timeout,
                headers={"User-Agent": DEFAULT_USER_AGENT},
            )

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    @property
    def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            raise RuntimeError("AsyncHTTPClient not started. Use `async with AsyncHTTPClient()`.")
        return self._session

    def _semaphore_for(self, url: str) -> asyncio.Semaphore:
        host = (urlparse(url).hostname or "default").lower()
        sem = self._host_sems.get(host)
        if sem is None:
            sem = asyncio.Semaphore(self.max_concurrency_per_host)
            self._host_sems[host] = sem
        return sem

    async def get_json(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        retries: int | None = None,
        timeout_sec: float | None = None,
    ) -> Any:
        """Perform GET request and return parsed JSON, or None after retries exhaust."""
        max_retries = self.default_retries if retries is None else retries
        req_timeout = (
            aiohttp.ClientTimeout(total=timeout_sec) if timeout_sec is not None else None
        )
        sem = self._semaphore_for(url)
        for attempt in range(max_retries + 1):
            try:
                async with sem, self.session.get(
                    url, params=params, headers=headers, timeout=req_timeout
                ) as resp:
                    if resp.status == 429 or resp.status >= 500:
                        if attempt < max_retries:
                            await asyncio.sleep(min(2.0 * (attempt + 1), 6.0))
                            continue
                        return None
                    if resp.status >= 400:
                        return None
                    return await resp.json(content_type=None)
            except (TimeoutError, aiohttp.ClientError, ValueError):
                if attempt < max_retries:
                    await asyncio.sleep(min(1.5 * (attempt + 1), 5.0))
                    continue
                return None
        return None

    async def get_text(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        retries: int | None = None,
        timeout_sec: float | None = None,
    ) -> str | None:
        """Perform GET request and return decoded text, or None after retries exhaust."""
        max_retries = self.default_retries if retries is None else retries
        req_timeout = (
            aiohttp.ClientTimeout(total=timeout_sec) if timeout_sec is not None else None
        )
        sem = self._semaphore_for(url)
        for attempt in range(max_retries + 1):
            try:
                async with sem, self.session.get(
                    url, params=params, headers=headers, timeout=req_timeout
                ) as resp:
                    if resp.status == 429 or resp.status >= 500:
                        if attempt < max_retries:
                            await asyncio.sleep(min(2.0 * (attempt + 1), 6.0))
                            continue
                        return None
                    if resp.status >= 400:
                        return None
                    return await resp.text()
            except (TimeoutError, aiohttp.ClientError):
                if attempt < max_retries:
                    await asyncio.sleep(min(1.5 * (attempt + 1), 5.0))
                    continue
                return None
        return None

    async def post_json(
        self,
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
        timeout_sec: float | None = None,
    ) -> Any:
        """Perform POST JSON request and return parsed JSON or None on failure."""
        req_timeout = (
            aiohttp.ClientTimeout(total=timeout_sec) if timeout_sec is not None else None
        )
        sem = self._semaphore_for(url)
        try:
            async with sem, self.session.post(
                url, json=payload, headers=headers, timeout=req_timeout
            ) as resp:
                if resp.status >= 400:
                    return None
                return await resp.json(content_type=None)
        except (TimeoutError, aiohttp.ClientError, ValueError):
            return None

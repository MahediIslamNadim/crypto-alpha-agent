"""Real-time CEX WebSocket clients (Binance & MEXC) with auto-reconnect."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from typing import TYPE_CHECKING, Any, Literal

import aiohttp
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence
    from types import TracebackType
    from typing import Self

logger = logging.getLogger(__name__)

BINANCE_MINI_TICKER_WS = "wss://stream.binance.com:9443/ws/!miniTicker@arr"
MEXC_SPOT_WS = "wss://wbs.mexc.com/ws"
DEFAULT_MEXC_CHANNELS: tuple[str, ...] = ("spot@public.miniTickers.v3.api@UTC+0",)

ExchangeName = Literal["binance", "mexc"]


class TickerTick(BaseModel):
    """Normalized real-time ticker snapshot emitted by a CEX WebSocket stream."""

    exchange: ExchangeName
    symbol: str
    price: float = Field(gt=0.0)
    open_price: float = 0.0
    high_price: float = 0.0
    low_price: float = 0.0
    base_volume: float = 0.0
    quote_volume: float = 0.0
    timestamp: float = Field(default_factory=time.time)
    raw_event: str = ""


def _safe_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _normalize_timestamp(raw_ts: Any, fallback: float | None = None) -> float:
    ts = _safe_float(raw_ts, default=0.0)
    if ts <= 0.0:
        return fallback if fallback is not None else time.time()
    # Convert millisecond timestamps to seconds.
    if ts > 1e12:
        return ts / 1000.0
    return ts


def parse_binance_mini_ticker(payload: Any, *, now: float | None = None) -> list[TickerTick]:
    """Parse Binance `!miniTicker@arr` or single `24hrMiniTicker` WS payload."""
    data = payload
    if isinstance(payload, dict) and "data" in payload:
        data = payload["data"]

    items: list[dict[str, Any]]
    if isinstance(data, list):
        items = [item for item in data if isinstance(item, dict)]
    elif isinstance(data, dict):
        items = [data]
    else:
        return []

    ticks: list[TickerTick] = []
    for item in items:
        symbol = str(item.get("s") or "").strip().upper()
        price = _safe_float(item.get("c"))
        if not symbol or price <= 0.0:
            continue
        ticks.append(
            TickerTick(
                exchange="binance",
                symbol=symbol,
                price=price,
                open_price=_safe_float(item.get("o")),
                high_price=_safe_float(item.get("h")),
                low_price=_safe_float(item.get("l")),
                base_volume=_safe_float(item.get("v")),
                quote_volume=_safe_float(item.get("q")),
                timestamp=_normalize_timestamp(item.get("E"), fallback=now),
                raw_event=str(item.get("e") or "24hrMiniTicker"),
            )
        )
    return ticks


def parse_mexc_mini_ticker(payload: Any, *, now: float | None = None) -> list[TickerTick]:
    """Parse MEXC Spot V3 miniTicker / miniTickers WebSocket JSON payload."""
    if not isinstance(payload, dict):
        return []

    # Ignore PONG / subscription acknowledgement frames.
    if "d" not in payload and "s" not in payload:
        return []

    channel = str(payload.get("c") or "mexc.miniTicker")
    outer_ts = _normalize_timestamp(payload.get("t"), fallback=now)
    data = payload.get("d", payload)

    items: list[dict[str, Any]]
    if isinstance(data, list):
        items = [item for item in data if isinstance(item, dict)]
    elif isinstance(data, dict):
        items = [data]
    else:
        return []

    ticks: list[TickerTick] = []
    for item in items:
        symbol = str(item.get("s") or "").strip().upper()
        price = _safe_float(item.get("p") if item.get("p") is not None else item.get("c"))
        if not symbol or price <= 0.0:
            continue
        item_ts = _normalize_timestamp(item.get("t"), fallback=outer_ts)
        quote_vol = _safe_float(item.get("q") if item.get("q") is not None else item.get("v"))
        base_vol = _safe_float(item.get("v"))
        ticks.append(
            TickerTick(
                exchange="mexc",
                symbol=symbol,
                price=price,
                open_price=_safe_float(item.get("o")),
                high_price=_safe_float(item.get("h")),
                low_price=_safe_float(item.get("l")),
                base_volume=base_vol,
                quote_volume=quote_vol,
                timestamp=item_ts,
                raw_event=channel,
            )
        )
    return ticks


def build_mexc_subscribe_payload(
    channels: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Build a MEXC Spot V3 WebSocket subscription message."""
    params = list(channels) if channels else list(DEFAULT_MEXC_CHANNELS)
    return {"method": "SUBSCRIPTION", "params": params}


class CexWebSocketClient:
    """Async WebSocket stream client for Binance and MEXC with exponential backoff."""

    def __init__(
        self,
        exchange: ExchangeName = "binance",
        *,
        ws_url: str | None = None,
        subscribe_payload: dict[str, Any] | None = None,
        base_backoff: float = 1.0,
        max_backoff: float = 60.0,
        heartbeat_sec: float = 20.0,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self.exchange: ExchangeName = exchange
        self.ws_url = ws_url or (
            BINANCE_MINI_TICKER_WS if exchange == "binance" else MEXC_SPOT_WS
        )
        if subscribe_payload is not None:
            self.subscribe_payload: dict[str, Any] | None = subscribe_payload
        elif exchange == "mexc":
            self.subscribe_payload = build_mexc_subscribe_payload()
        else:
            self.subscribe_payload = None

        self.base_backoff = max(0.01, base_backoff)
        self.max_backoff = max(self.base_backoff, max_backoff)
        self.heartbeat_sec = heartbeat_sec

        self._session = session
        self._owns_session = session is None
        self._stop_event = asyncio.Event()

        self.messages_received = 0
        self.ticks_emitted = 0
        self.reconnects = 0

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
        """Stop streaming and close any owned aiohttp session."""
        self.stop()
        if self._owns_session and self._session is not None and not self._session.closed:
            await self._session.close()
            self._session = None

    def stop(self) -> None:
        """Signal the reconnect loop to exit cleanly."""
        self._stop_event.set()

    def compute_backoff(self, attempt: int) -> float:
        """Return capped exponential backoff delay in seconds for 1-based `attempt`."""
        exponent = max(0, attempt - 1)
        delay: float = self.base_backoff * (2**exponent)
        return min(self.max_backoff, delay)

    def parse_message(self, raw_text: str) -> list[TickerTick]:
        """Decode raw JSON text into normalized `TickerTick` instances."""
        try:
            payload = json.loads(raw_text)
        except json.JSONDecodeError:
            return []
        if self.exchange == "binance":
            return parse_binance_mini_ticker(payload)
        return parse_mexc_mini_ticker(payload)

    async def _sleep_or_stop(self, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stop_event.wait(), timeout=seconds)

    async def run(
        self,
        on_ticks: Callable[[list[TickerTick]], Awaitable[None]],
        *,
        max_reconnects: int | None = None,
    ) -> None:
        """Connect, stream ticks to `on_ticks`, and auto-reconnect on disconnects."""
        self._stop_event.clear()
        if self._session is None:
            self._session = aiohttp.ClientSession()
            self._owns_session = True

        consecutive_failures = 0

        while not self._stop_event.is_set():
            try:
                async with self._session.ws_connect(
                    self.ws_url,
                    heartbeat=self.heartbeat_sec,
                ) as ws:
                    if self.subscribe_payload is not None:
                        await ws.send_json(self.subscribe_payload)

                    async for msg in ws:
                        if self._stop_event.is_set():
                            break
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            consecutive_failures = 0
                            self.messages_received += 1
                            ticks = self.parse_message(msg.data)
                            if ticks:
                                self.ticks_emitted += len(ticks)
                                await on_ticks(ticks)
                        elif msg.type in (
                            aiohttp.WSMsgType.CLOSED,
                            aiohttp.WSMsgType.CLOSING,
                            aiohttp.WSMsgType.ERROR,
                        ):
                            break
            except (aiohttp.ClientError, TimeoutError, OSError) as exc:
                logger.warning(
                    "CEX WS (%s) connection error: %s",
                    self.exchange,
                    exc,
                )

            if self._stop_event.is_set():
                break

            consecutive_failures += 1
            self.reconnects += 1
            if max_reconnects is not None and self.reconnects > max_reconnects:
                break

            delay = self.compute_backoff(consecutive_failures)
            await self._sleep_or_stop(delay)

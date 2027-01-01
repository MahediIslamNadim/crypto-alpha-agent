"""Tests for Step 4: Real-Time CEX WebSocket client and ScoutAgent."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import aiohttp
import pytest

from crypto_alpha.agents.scout import ScoutAgent
from crypto_alpha.config import Settings
from crypto_alpha.ingestion.cex_ws import (
    CexWebSocketClient,
    TickerTick,
    build_mexc_subscribe_payload,
    parse_binance_mini_ticker,
    parse_mexc_mini_ticker,
)
from crypto_alpha.storage.db import Database

if TYPE_CHECKING:
    from pathlib import Path


@dataclass
class _FakeWSMsg:
    type: aiohttp.WSMsgType
    data: Any = ""


class _FakeWebSocket:
    def __init__(self, messages: list[_FakeWSMsg]) -> None:
        self._messages = list(messages)
        self.sent_json: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        self.sent_json.append(payload)

    def __aiter__(self) -> _FakeWebSocket:
        return self

    async def __anext__(self) -> _FakeWSMsg:
        if not self._messages:
            raise StopAsyncIteration
        return self._messages.pop(0)


class _FakeWSContext:
    def __init__(self, ws: _FakeWebSocket | Exception) -> None:
        self._ws = ws

    async def __aenter__(self) -> _FakeWebSocket:
        if isinstance(self._ws, Exception):
            raise self._ws
        return self._ws

    async def __aexit__(self, *args: object) -> None:
        return None


class _FakeSession:
    def __init__(self, outcomes: list[_FakeWebSocket | Exception]) -> None:
        self._outcomes = list(outcomes)
        self.connect_calls = 0
        self.closed = False

    def ws_connect(self, url: str, *, heartbeat: float = 20.0) -> _FakeWSContext:
        _ = (url, heartbeat)
        self.connect_calls += 1
        outcome = self._outcomes.pop(0)
        return _FakeWSContext(outcome)


def test_parse_binance_mini_ticker_array_and_wrapper() -> None:
    payload = [
        {
            "e": "24hrMiniTicker",
            "E": 1_700_000_000_000,
            "s": "pepeusdt",
            "c": "0.0000125",
            "o": "0.0000100",
            "h": "0.0000130",
            "l": "0.0000098",
            "v": "1000000000",
            "q": "1250000",
        },
        {"s": "BAD", "c": "0"},
    ]
    ticks = parse_binance_mini_ticker({"stream": "!miniTicker@arr", "data": payload})
    assert len(ticks) == 1
    tick = ticks[0]
    assert tick.exchange == "binance"
    assert tick.symbol == "PEPEUSDT"
    assert tick.price == pytest.approx(0.0000125)
    assert tick.quote_volume == pytest.approx(1_250_000.0)
    assert tick.timestamp == pytest.approx(1_700_000_000.0)


def test_parse_mexc_mini_ticker_and_ignore_pong() -> None:
    assert parse_mexc_mini_ticker({"id": 0, "code": 0, "msg": "PONG"}) == []

    payload = {
        "c": "spot@public.miniTickers.v3.api@UTC+0",
        "t": 1_700_000_123_000,
        "d": [
            {
                "s": "WIFUSDT",
                "p": "2.45",
                "o": "2.10",
                "h": "2.50",
                "l": "2.05",
                "v": "500000",
                "q": "1225000",
            }
        ],
    }
    ticks = parse_mexc_mini_ticker(payload)
    assert len(ticks) == 1
    assert ticks[0].exchange == "mexc"
    assert ticks[0].symbol == "WIFUSDT"
    assert ticks[0].price == pytest.approx(2.45)
    assert ticks[0].quote_volume == pytest.approx(1_225_000.0)
    assert ticks[0].timestamp == pytest.approx(1_700_000_123.0)

    sub = build_mexc_subscribe_payload()
    assert sub["method"] == "SUBSCRIPTION"
    assert len(sub["params"]) == 1


@pytest.mark.asyncio
async def test_cex_ws_client_auto_reconnect_and_dispatch() -> None:
    ws_ok = _FakeWebSocket(
        [
            _FakeWSMsg(
                type=aiohttp.WSMsgType.TEXT,
                data=json.dumps(
                    {
                        "c": "spot@public.miniTickers.v3.api@UTC+0",
                        "t": 1_700_000_500_000,
                        "d": [{"s": "SOLUSDT", "p": "180.5", "q": "9000000"}],
                    }
                ),
            ),
            _FakeWSMsg(type=aiohttp.WSMsgType.CLOSED),
        ]
    )
    fake_session = _FakeSession(
        [
            aiohttp.ClientError("temporary disconnect"),
            ws_ok,
        ]
    )

    client = CexWebSocketClient(
        exchange="mexc",
        base_backoff=0.01,
        max_backoff=0.05,
        session=fake_session,  # type: ignore[arg-type]
    )
    assert client.compute_backoff(1) == pytest.approx(0.01)
    assert client.compute_backoff(2) == pytest.approx(0.02)
    assert client.compute_backoff(10) == pytest.approx(0.05)

    received: list[TickerTick] = []

    async def on_ticks(ticks: list[TickerTick]) -> None:
        received.extend(ticks)
        client.stop()

    await client.run(on_ticks, max_reconnects=3)

    assert fake_session.connect_calls == 2
    assert client.reconnects == 1
    assert client.ticks_emitted == 1
    assert len(ws_ok.sent_json) == 1
    assert ws_ok.sent_json[0]["method"] == "SUBSCRIPTION"
    assert received[0].symbol == "SOLUSDT"


def _make_tick(
    symbol: str,
    price: float,
    quote_volume: float,
    timestamp: float,
    exchange: str = "binance",
) -> TickerTick:
    return TickerTick(
        exchange=exchange,  # type: ignore[arg-type]
        symbol=symbol,
        price=price,
        quote_volume=quote_volume,
        timestamp=timestamp,
    )


@pytest.mark.asyncio
async def test_scout_agent_triggers_on_pump_and_3x_volume_confluence(tmp_path: Path) -> None:
    settings = Settings(
        pump_pct=8.0,
        dump_pct=8.0,
        pump_window_min=15,
        min_quote_vol=100_000.0,
        cooldown_min=120,
    )
    async with Database(tmp_path / "scout.db") as db:
        scout = ScoutAgent(settings=settings, db=db, volume_spike_multiplier=3.0)

        # Steady baseline: +10,000 USDT volume per 60s interval, price 1.00 -> 1.02.
        t0 = 1_700_000_000.0
        baseline_ticks = [
            _make_tick("ALPHAUSDT", 1.00, 200_000.0, t0),
            _make_tick("ALPHAUSDT", 1.01, 210_000.0, t0 + 60),
            _make_tick("ALPHAUSDT", 1.01, 220_000.0, t0 + 120),
            _make_tick("ALPHAUSDT", 1.02, 230_000.0, t0 + 180),
        ]
        assert await scout.process_ticks(baseline_ticks) == []

        # Sudden +10% pump from 1.00 -> 1.10 with 5x volume spike (+50,000 in 60s).
        spike_tick = _make_tick("ALPHAUSDT", 1.10, 280_000.0, t0 + 240)
        candidate = await scout.process_tick(spike_tick)
        assert candidate is not None
        assert candidate.symbol == "ALPHAUSDT"
        assert candidate.direction == "PUMP"
        assert candidate.price_change_pct == pytest.approx(10.0)
        assert candidate.volume_spike_ratio == pytest.approx(5.0)

        # Persisting as SignalRecord works cleanly.
        signal_id = await db.insert_signal(scout.to_signal_record(candidate))
        assert signal_id > 0

        # Second immediate spike is suppressed by DB cooldown.
        second_spike = _make_tick("ALPHAUSDT", 1.20, 400_000.0, t0 + 300)
        assert await scout.process_tick(second_spike) is None


@pytest.mark.asyncio
async def test_scout_agent_rejects_pump_without_volume_confluence() -> None:
    scout = ScoutAgent(
        settings=Settings(pump_pct=8.0, min_quote_vol=100_000.0),
        volume_spike_multiplier=3.0,
    )
    t0 = 1_700_000_000.0
    ticks = [
        _make_tick("LOWVOLUSDT", 1.00, 200_000.0, t0),
        _make_tick("LOWVOLUSDT", 1.01, 210_000.0, t0 + 60),
        _make_tick("LOWVOLUSDT", 1.02, 220_000.0, t0 + 120),
        _make_tick("LOWVOLUSDT", 1.03, 230_000.0, t0 + 180),
        # +12% price jump, but volume delta is only 1.5x (+15,000 vs 10,000 baseline).
        _make_tick("LOWVOLUSDT", 1.12, 245_000.0, t0 + 240),
    ]
    assert await scout.process_ticks(ticks) == []


@pytest.mark.asyncio
async def test_scout_agent_dump_and_market_regime_monitor() -> None:
    scout = ScoutAgent(
        settings=Settings(pump_pct=8.0, dump_pct=8.0, min_quote_vol=100_000.0),
        volume_spike_multiplier=3.0,
    )
    t0 = 1_700_000_000.0

    # Feed BTC/ETH/BNB dropping >3% to trigger BEARISH regime.
    major_ticks = [
        _make_tick("BTCUSDT", 100_000.0, 5_000_000_000.0, t0),
        _make_tick("ETHUSDT", 3_500.0, 2_000_000_000.0, t0),
        _make_tick("BNBUSDT", 600.0, 500_000_000.0, t0),
        _make_tick("BTCUSDT", 96_000.0, 5_200_000_000.0, t0 + 120),
        _make_tick("ETHUSDT", 3_350.0, 2_100_000_000.0, t0 + 120),
        _make_tick("BNBUSDT", 575.0, 520_000_000.0, t0 + 120),
    ]
    # Majors should never emit altcoin candidates.
    assert await scout.process_ticks(major_ticks) == []

    regime = scout.get_market_regime(now=t0 + 120)
    assert regime.state == "BEARISH"
    assert regime.btc_change_pct == pytest.approx(-4.0)

    # Now feed an altcoin dumping -9% with 4x volume spike during BEARISH regime.
    alt_ticks = [
        _make_tick("DUMPUSDT", 10.0, 500_000.0, t0),
        _make_tick("DUMPUSDT", 9.9, 510_000.0, t0 + 60),
        _make_tick("DUMPUSDT", 9.8, 520_000.0, t0 + 120),
        _make_tick("DUMPUSDT", 9.7, 530_000.0, t0 + 180),
        _make_tick("DUMPUSDT", 9.0, 570_000.0, t0 + 240),
    ]
    candidates = await scout.process_ticks(alt_ticks)
    assert len(candidates) == 1
    assert candidates[0].direction == "DUMP"
    assert candidates[0].market_regime == "BEARISH"
    assert candidates[0].price_change_pct == pytest.approx(-10.0)
    assert candidates[0].volume_spike_ratio == pytest.approx(4.0)

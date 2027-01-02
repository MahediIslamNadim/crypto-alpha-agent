"""Tests for MultiTimeframeTechnicals OHLCV structure and ATR dynamic risk levels."""

from __future__ import annotations

import pytest

from crypto_alpha.scoring.technicals import (
    Candle,
    MultiTimeframeTechnicals,
    compute_atr,
    compute_ema,
    compute_rsi,
)


def _make_trend_candles(
    *,
    count: int = 60,
    start_price: float = 1.0,
    step: float = 0.015,
    pullback_every: int = 2,
    pullback_ratio: float = 0.55,
    volume: float = 10_000.0,
    final_volume_mult: float = 1.0,
) -> list[Candle]:
    candles: list[Candle] = []
    price = start_price
    ts = 1_750_000_000.0
    for i in range(count):
        if pullback_every > 0 and i > 4 and i < count - 1 and i % pullback_every == 0:
            nxt = max(0.01, price - step * pullback_ratio)
        else:
            nxt = max(0.01, price + step)
        high = max(price, nxt) * 1.01
        low = min(price, nxt) * 0.99
        vol = volume * (final_volume_mult if i == count - 1 else 1.0 + (i % 3) * 0.05)
        candles.append(
            Candle(
                timestamp=ts + i * 3600,
                open=price,
                high=high,
                low=low,
                close=nxt,
                volume=vol,
            )
        )
        price = nxt
    return candles


def test_bullish_mtf_alignment_and_atr_levels() -> None:
    engine = MultiTimeframeTechnicals()
    bars_15m = _make_trend_candles(count=60, start_price=1.0, step=0.012, final_volume_mult=3.5)
    bars_1h = _make_trend_candles(count=60, start_price=1.0, step=0.015, final_volume_mult=3.0)
    bars_4h = _make_trend_candles(count=60, start_price=0.9, step=0.014, final_volume_mult=2.5)

    report = engine.evaluate(
        symbol="aero",
        chain="Base",
        candles_by_tf={"15m": bars_15m, "1h": bars_1h, "4h": bars_4h},
    )
    assert report.symbol == "AERO"
    assert report.chain == "base"
    assert report.overall_bias in ("STRONG_BULLISH", "BULLISH")
    assert report.conviction_adjustment >= 8
    assert report.chase_warning is False
    assert report.alignment_ratio == 1.0
    assert report.levels.stop_loss < report.levels.entry_price
    assert report.levels.take_profit_1 > report.levels.entry_price
    assert report.levels.take_profit_2 > report.levels.take_profit_1
    assert report.levels.rr_tp1 > 1.5
    assert "ATR স্টপ-লস" in report.summary_bn


def test_overextended_blowoff_triggers_chase_warning() -> None:
    engine = MultiTimeframeTechnicals()
    # Parabolic straight-up candles with zero pullbacks -> RSI near 100 -> chase warning.
    parabolic = _make_trend_candles(
        count=60, start_price=1.0, step=0.08, pullback_every=0, final_volume_mult=2.0
    )
    report = engine.evaluate(
        symbol="PUMP",
        chain="solana",
        candles_by_tf={"1h": parabolic},
    )
    assert report.chase_warning is True
    assert report.overall_bias == "OVEREXTENDED"
    assert report.timeframes[0].rsi_14 >= 78.0


def test_bearish_downtrend_yields_negative_conviction_adjustment() -> None:
    engine = MultiTimeframeTechnicals()
    downtrend = _make_trend_candles(
        count=60, start_price=10.0, step=-0.10, pullback_every=0, final_volume_mult=3.0
    )
    report = engine.evaluate(
        symbol="DUMP",
        chain="ethereum",
        candles_by_tf={"1h": downtrend, "4h": downtrend},
    )
    assert report.overall_bias == "BEARISH"
    assert report.conviction_adjustment <= -6
    assert report.timeframes[0].above_vwap is False


def test_indicator_edge_cases_and_validation() -> None:
    assert compute_ema([], 9) == []
    assert compute_rsi([1.0], 14) == 50.0
    assert compute_atr([], 14) == 0.0

    engine = MultiTimeframeTechnicals()
    with pytest.raises(ValueError, match="at least one timeframe"):
        engine.evaluate(symbol="EMPTY", candles_by_tf={})

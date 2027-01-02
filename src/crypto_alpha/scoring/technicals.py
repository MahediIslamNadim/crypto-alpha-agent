"""Multi-Timeframe Technical Structure & ATR Dynamic Risk Engine.

Pure-Python (zero C-extension / TA-Lib dependency) OHLCV analyzer computing:
- EMA Ribbon (9 / 21 / 50) trend alignment
- Wilder RSI (14) momentum & blow-off overextension guard
- ATR (14) dynamic stop-loss & take-profit levels (SL / TP1 / TP2)
- Session VWAP & rolling volume surge z-score
- Multi-timeframe confluence scoring (-15 to +15 conviction delta) with
  bilingual (Bengali / English) tactical summaries.
"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, Field

TimeframeBias = Literal[
    "STRONG_BULLISH",
    "BULLISH",
    "NEUTRAL",
    "OVEREXTENDED",
    "BEARISH",
]


class Candle(BaseModel):
    """Single OHLCV candlestick bar."""

    timestamp: float = Field(gt=0.0)
    open: float = Field(gt=0.0)
    high: float = Field(gt=0.0)
    low: float = Field(gt=0.0)
    close: float = Field(gt=0.0)
    volume: float = Field(default=0.0, ge=0.0)


class TimeframeSnapshot(BaseModel):
    """Technical indicator snapshot for a single timeframe."""

    timeframe: str
    candle_count: int = Field(ge=0)
    last_close: float = Field(gt=0.0)
    ema_fast: float = Field(gt=0.0)
    ema_mid: float = Field(gt=0.0)
    ema_slow: float = Field(gt=0.0)
    rsi_14: float = Field(ge=0.0, le=100.0)
    atr_14: float = Field(ge=0.0)
    atr_pct: float = Field(ge=0.0)
    vwap: float = Field(gt=0.0)
    above_vwap: bool
    volume_zscore: float
    bias: TimeframeBias
    score_delta: int = Field(ge=-15, le=15)
    notes: list[str] = Field(default_factory=list)


class DynamicTradeLevels(BaseModel):
    """ATR-anchored stop-loss, take-profit, and reward-to-risk structure."""

    entry_price: float = Field(gt=0.0)
    stop_loss: float = Field(gt=0.0)
    take_profit_1: float = Field(gt=0.0)
    take_profit_2: float = Field(gt=0.0)
    atr_used: float = Field(ge=0.0)
    risk_pct: float = Field(ge=0.0)
    rr_tp1: float = Field(ge=0.0)
    rr_tp2: float = Field(ge=0.0)


class MultiTimeframeReport(BaseModel):
    """Synthesized multi-timeframe technical structure & dynamic levels report."""

    symbol: str
    chain: str = "ethereum"
    overall_bias: TimeframeBias
    conviction_adjustment: int = Field(ge=-15, le=15)
    chase_warning: bool = False
    alignment_ratio: float = Field(ge=0.0, le=1.0)
    timeframes: list[TimeframeSnapshot] = Field(default_factory=list)
    levels: DynamicTradeLevels
    summary_bn: str
    summary_en: str


def compute_ema(values: list[float], period: int) -> list[float]:
    """Compute Exponential Moving Average series for `values`."""
    if not values:
        return []
    if period <= 1:
        return list(values)
    alpha = 2.0 / (period + 1.0)
    ema = [values[0]]
    for val in values[1:]:
        ema.append(alpha * val + (1.0 - alpha) * ema[-1])
    return ema


def compute_rsi(closes: list[float], period: int = 14) -> float:
    """Compute Wilder-smoothed RSI (0–100); returns 50.0 when history is insufficient."""
    if len(closes) < 2:
        return 50.0
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0.0) for d in deltas]
    losses = [max(-d, 0.0) for d in deltas]

    window = min(period, len(deltas))
    avg_gain = sum(gains[:window]) / window
    avg_loss = sum(losses[:window]) / window

    for i in range(window, len(deltas)):
        avg_gain = ((avg_gain * (period - 1)) + gains[i]) / period
        avg_loss = ((avg_loss * (period - 1)) + losses[i]) / period

    if avg_loss == 0.0:
        return 100.0 if avg_gain > 0.0 else 50.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 2)


def compute_atr(candles: list[Candle], period: int = 14) -> float:
    """Compute Wilder Average True Range (ATR) in price units."""
    if not candles:
        return 0.0
    if len(candles) == 1:
        return max(0.0, candles[0].high - candles[0].low)

    true_ranges: list[float] = [max(0.0, candles[0].high - candles[0].low)]
    for i in range(1, len(candles)):
        prev_close = candles[i - 1].close
        tr = max(
            candles[i].high - candles[i].low,
            abs(candles[i].high - prev_close),
            abs(candles[i].low - prev_close),
        )
        true_ranges.append(max(0.0, tr))

    window = min(period, len(true_ranges))
    atr = sum(true_ranges[:window]) / window
    for tr in true_ranges[window:]:
        atr = ((atr * (period - 1)) + tr) / period
    return atr


def compute_vwap(candles: list[Candle]) -> float:
    """Compute volume-weighted average price across the provided candle window."""
    if not candles:
        return 0.0
    total_vol = sum(c.volume for c in candles)
    if total_vol <= 0.0:
        return candles[-1].close
    pv = sum(((c.high + c.low + c.close) / 3.0) * c.volume for c in candles)
    return pv / total_vol


def compute_volume_zscore(volumes: list[float], lookback: int = 20) -> float:
    """Compute z-score of the latest bar's volume against the prior lookback window."""
    if len(volumes) < 3:
        return 0.0
    baseline = volumes[-(lookback + 1) : -1]
    mean = sum(baseline) / len(baseline)
    variance = sum((v - mean) ** 2 for v in baseline) / len(baseline)
    std = math.sqrt(variance)
    if std <= 1e-12:
        return 0.0 if abs(volumes[-1] - mean) <= 1e-12 else 3.0
    return round((volumes[-1] - mean) / std, 2)


class MultiTimeframeTechnicals:
    """Evaluates multi-timeframe trend alignment, momentum, and ATR risk levels."""

    def __init__(
        self,
        *,
        fast_ema: int = 9,
        mid_ema: int = 21,
        slow_ema: int = 50,
        rsi_overbought: float = 78.0,
        rsi_oversold: float = 30.0,
        atr_sl_mult: float = 1.5,
        atr_tp1_mult: float = 2.5,
        atr_tp2_mult: float = 4.5,
    ) -> None:
        self.fast_ema = fast_ema
        self.mid_ema = mid_ema
        self.slow_ema = slow_ema
        self.rsi_overbought = rsi_overbought
        self.rsi_oversold = rsi_oversold
        self.atr_sl_mult = atr_sl_mult
        self.atr_tp1_mult = atr_tp1_mult
        self.atr_tp2_mult = atr_tp2_mult

    def analyze_timeframe(self, timeframe: str, candles: list[Candle]) -> TimeframeSnapshot:
        """Compute EMA ribbon, RSI, ATR, VWAP, and volume surge for one timeframe."""
        if not candles:
            raise ValueError(f"Candles list for timeframe '{timeframe}' cannot be empty")

        ordered = sorted(candles, key=lambda c: c.timestamp)
        closes = [c.close for c in ordered]
        volumes = [c.volume for c in ordered]

        last_close = closes[-1]
        ema_fast = compute_ema(closes, self.fast_ema)[-1]
        ema_mid = compute_ema(closes, self.mid_ema)[-1]
        ema_slow = compute_ema(closes, self.slow_ema)[-1]
        rsi_14 = compute_rsi(closes, 14)
        atr_14 = compute_atr(ordered, 14)
        atr_pct = round((atr_14 / last_close) * 100.0, 2) if last_close > 0 else 0.0
        vwap = compute_vwap(ordered)
        above_vwap = last_close >= vwap
        vol_z = compute_volume_zscore(volumes, lookback=20)

        delta = 0
        notes: list[str] = []

        bullish_stack = ema_fast > ema_mid > ema_slow
        bearish_stack = ema_fast < ema_mid < ema_slow

        if bullish_stack:
            delta += 6
            notes.append("Bullish EMA ribbon (9 > 21 > 50)")
        elif bearish_stack:
            delta -= 6
            notes.append("Bearish EMA ribbon (9 < 21 < 50)")
        else:
            notes.append("Mixed EMA structure")

        if above_vwap:
            delta += 2
            notes.append("Price holding above VWAP")
        else:
            delta -= 2
            notes.append("Price trading below VWAP")

        if vol_z >= 2.0 and above_vwap:
            delta += 3
            notes.append(f"Volume breakout surge (z={vol_z:.1f})")
        elif vol_z >= 2.0 and not above_vwap:
            delta -= 3
            notes.append(f"Heavy sell-side volume spike (z={vol_z:.1f})")

        overextended = rsi_14 >= self.rsi_overbought
        if overextended:
            delta -= 5
            notes.append(f"Overbought blow-off risk (RSI {rsi_14:.1f})")
        elif 50.0 <= rsi_14 <= 70.0 and bullish_stack:
            delta += 3
            notes.append(f"Healthy bullish momentum (RSI {rsi_14:.1f})")
        elif rsi_14 <= self.rsi_oversold:
            notes.append(f"Oversold zone (RSI {rsi_14:.1f})")

        delta = max(-15, min(15, delta))

        if overextended and bullish_stack:
            bias: TimeframeBias = "OVEREXTENDED"
        elif delta >= 9:
            bias = "STRONG_BULLISH"
        elif delta >= 3:
            bias = "BULLISH"
        elif delta <= -4:
            bias = "BEARISH"
        else:
            bias = "NEUTRAL"

        return TimeframeSnapshot(
            timeframe=timeframe,
            candle_count=len(ordered),
            last_close=round(last_close, 8),
            ema_fast=round(ema_fast, 8),
            ema_mid=round(ema_mid, 8),
            ema_slow=round(ema_slow, 8),
            rsi_14=rsi_14,
            atr_14=round(atr_14, 8),
            atr_pct=atr_pct,
            vwap=round(vwap, 8),
            above_vwap=above_vwap,
            volume_zscore=vol_z,
            bias=bias,
            score_delta=delta,
            notes=notes,
        )

    def build_dynamic_levels(
        self,
        entry_price: float,
        atr: float,
    ) -> DynamicTradeLevels:
        """Compute ATR-based stop-loss and tiered take-profit targets."""
        safe_atr = atr if atr > 0 else entry_price * 0.03
        sl = max(entry_price * 0.05, entry_price - self.atr_sl_mult * safe_atr)
        tp1 = entry_price + self.atr_tp1_mult * safe_atr
        tp2 = entry_price + self.atr_tp2_mult * safe_atr
        risk_unit = max(1e-12, entry_price - sl)
        risk_pct = round((risk_unit / entry_price) * 100.0, 2)
        return DynamicTradeLevels(
            entry_price=round(entry_price, 8),
            stop_loss=round(sl, 8),
            take_profit_1=round(tp1, 8),
            take_profit_2=round(tp2, 8),
            atr_used=round(safe_atr, 8),
            risk_pct=risk_pct,
            rr_tp1=round((tp1 - entry_price) / risk_unit, 2),
            rr_tp2=round((tp2 - entry_price) / risk_unit, 2),
        )

    def evaluate(
        self,
        *,
        symbol: str,
        chain: str = "ethereum",
        candles_by_tf: dict[str, list[Candle]],
    ) -> MultiTimeframeReport:
        """Synthesize multi-timeframe technical alignment and ATR entry/exit levels."""
        if not candles_by_tf:
            raise ValueError("candles_by_tf must include at least one timeframe")

        sym = symbol.strip().upper()
        ch = chain.strip().lower()
        snapshots = [
            self.analyze_timeframe(tf, bars) for tf, bars in candles_by_tf.items() if bars
        ]
        if not snapshots:
            raise ValueError("All provided timeframes had empty candle lists")

        bullish_count = sum(
            1 for s in snapshots if s.bias in ("STRONG_BULLISH", "BULLISH")
        )
        bearish_count = sum(1 for s in snapshots if s.bias == "BEARISH")
        chase_warning = any(s.bias == "OVEREXTENDED" for s in snapshots)

        alignment_ratio = round(
            max(bullish_count, bearish_count) / len(snapshots), 2
        )
        avg_delta = sum(s.score_delta for s in snapshots) / len(snapshots)

        # Bonus when all timeframes agree in bullish alignment without overextension.
        if bullish_count == len(snapshots) and len(snapshots) >= 2 and not chase_warning:
            avg_delta += 3.0
        elif chase_warning:
            avg_delta -= 4.0

        conviction_adj = max(-15, min(15, round(avg_delta)))

        if chase_warning:
            overall_bias: TimeframeBias = "OVEREXTENDED"
        elif conviction_adj >= 9:
            overall_bias = "STRONG_BULLISH"
        elif conviction_adj >= 3:
            overall_bias = "BULLISH"
        elif conviction_adj <= -4:
            overall_bias = "BEARISH"
        else:
            overall_bias = "NEUTRAL"

        # Prefer 1h ATR when available, otherwise use the first timeframe snapshot.
        anchor = next((s for s in snapshots if s.timeframe == "1h"), snapshots[0])
        levels = self.build_dynamic_levels(anchor.last_close, anchor.atr_14)

        tf_labels = ", ".join(f"{s.timeframe}:{s.bias}" for s in snapshots)
        summary_en = (
            f"{sym} [{overall_bias} | adj {conviction_adj:+d}]: {tf_labels}. "
            f"ATR SL={levels.stop_loss:.6g} (-{levels.risk_pct:.1f}%), "
            f"TP1={levels.take_profit_1:.6g} ({levels.rr_tp1:.2f}R), "
            f"TP2={levels.take_profit_2:.6g} ({levels.rr_tp2:.2f}R)."
        )
        summary_bn = (
            f"{sym} [{overall_bias} | স্কোর {conviction_adj:+d}]: {tf_labels}। "
            f"ATR স্টপ-লস {levels.stop_loss:.6g} (-{levels.risk_pct:.1f}%), "
            f"TP1 {levels.take_profit_1:.6g} ({levels.rr_tp1:.2f}R), "
            f"TP2 {levels.take_profit_2:.6g} ({levels.rr_tp2:.2f}R)।"
        )

        return MultiTimeframeReport(
            symbol=sym,
            chain=ch,
            overall_bias=overall_bias,
            conviction_adjustment=conviction_adj,
            chase_warning=chase_warning,
            alignment_ratio=alignment_ratio,
            timeframes=snapshots,
            levels=levels,
            summary_bn=summary_bn,
            summary_en=summary_en,
        )

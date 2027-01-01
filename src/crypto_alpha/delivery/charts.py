"""Dark-theme candlestick & whale-flow PNG chart generator with 24h auto-cleanup."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

_BG_COLOR = "#0d1117"
_PANEL_COLOR = "#161b22"
_GRID_COLOR = "#30363d"
_TEXT_COLOR = "#e6edf3"
_UP_COLOR = "#26a641"
_DOWN_COLOR = "#f85149"
_ACCENT_COLOR = "#58a6ff"

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")


class CandlePoint(BaseModel):
    """Single OHLCV candle point for chart rendering."""

    timestamp: float
    open: float = Field(gt=0.0)
    high: float = Field(gt=0.0)
    low: float = Field(gt=0.0)
    close: float = Field(gt=0.0)
    volume: float = Field(default=0.0, ge=0.0)


class WhaleFlowBar(BaseModel):
    """Aggregated whale buy/sell flow bar for a wallet or timeframe bucket."""

    label: str
    buy_usd: float = Field(default=0.0, ge=0.0)
    sell_usd: float = Field(default=0.0, ge=0.0)


def _safe_slug(name: str) -> str:
    cleaned = _SAFE_NAME_RE.sub("_", name.strip().upper()).strip("_")
    return cleaned or "TOKEN"


def cleanup_old_charts(
    chart_dir: Path,
    *,
    max_age_hours: float = 24.0,
    now: float | None = None,
) -> int:
    """Remove `.png` chart files older than `max_age_hours` from `chart_dir`."""
    if not chart_dir.exists():
        return 0
    cutoff = (now if now is not None else time.time()) - (max_age_hours * 3600.0)
    removed = 0
    for png in chart_dir.glob("*.png"):
        try:
            if png.stat().st_mtime < cutoff:
                png.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def render_candle_chart(
    symbol: str,
    candles: Sequence[CandlePoint],
    *,
    output_dir: Path,
    subtitle: str = "",
    cleanup_age_hours: float = 24.0,
) -> Path:
    """Render a dark-theme OHLC candlestick + volume PNG chart and auto-clean old PNGs."""
    if not candles:
        msg = "candles sequence cannot be empty"
        raise ValueError(msg)

    output_dir.mkdir(parents=True, exist_ok=True)
    cleanup_old_charts(output_dir, max_age_hours=cleanup_age_hours)

    fig, (ax_price, ax_vol) = plt.subplots(
        2,
        1,
        figsize=(9, 5.4),
        dpi=130,
        gridspec_kw={"height_ratios": [3.2, 1.0]},
        sharex=True,
    )
    fig.patch.set_facecolor(_BG_COLOR)
    for ax in (ax_price, ax_vol):
        ax.set_facecolor(_PANEL_COLOR)
        ax.tick_params(colors=_TEXT_COLOR, labelsize=8)
        ax.grid(color=_GRID_COLOR, linestyle="--", linewidth=0.5, alpha=0.6)
        for spine in ax.spines.values():
            spine.set_color(_GRID_COLOR)

    xs = list(range(len(candles)))
    for idx, c in enumerate(candles):
        color = _UP_COLOR if c.close >= c.open else _DOWN_COLOR
        ax_price.plot([idx, idx], [c.low, c.high], color=color, linewidth=1.2)
        body_low = min(c.open, c.close)
        body_height = max(abs(c.close - c.open), (c.high - c.low) * 0.03, 1e-12)
        ax_price.bar(idx, body_height, bottom=body_low, width=0.55, color=color, edgecolor=color)
        ax_vol.bar(idx, c.volume, width=0.55, color=color, alpha=0.7)

    title_text = f"{symbol.upper()} — {subtitle}" if subtitle else f"{symbol.upper()} Price & Volume"
    ax_price.set_title(title_text, color=_TEXT_COLOR, fontsize=11, fontweight="bold", pad=10)
    ax_price.set_ylabel("Price (USD)", color=_TEXT_COLOR, fontsize=8)
    ax_vol.set_ylabel("Volume", color=_TEXT_COLOR, fontsize=8)
    ax_vol.set_xticks(xs[:: max(1, len(xs) // 6)])

    fig.tight_layout()
    out_path = output_dir / f"{_safe_slug(symbol)}_candles_{int(time.time() * 1000)}.png"
    fig.savefig(out_path, facecolor=_BG_COLOR)
    plt.close(fig)
    return out_path


def render_whale_flow_chart(
    symbol: str,
    flows: Sequence[WhaleFlowBar],
    *,
    output_dir: Path,
    subtitle: str = "",
    cleanup_age_hours: float = 24.0,
) -> Path:
    """Render a dark-theme whale buy/sell flow PNG chart and auto-clean old PNGs."""
    if not flows:
        msg = "flows sequence cannot be empty"
        raise ValueError(msg)

    output_dir.mkdir(parents=True, exist_ok=True)
    cleanup_old_charts(output_dir, max_age_hours=cleanup_age_hours)

    fig, ax = plt.subplots(figsize=(8.5, 4.4), dpi=130)
    fig.patch.set_facecolor(_BG_COLOR)
    ax.set_facecolor(_PANEL_COLOR)
    ax.tick_params(colors=_TEXT_COLOR, labelsize=8)
    ax.grid(axis="y", color=_GRID_COLOR, linestyle="--", linewidth=0.5, alpha=0.6)
    for spine in ax.spines.values():
        spine.set_color(_GRID_COLOR)

    xs = list(range(len(flows)))
    labels = [f.label for f in flows]
    buys = [f.buy_usd for f in flows]
    sells = [f.sell_usd for f in flows]

    width = 0.36
    ax.bar([x - width / 2 for x in xs], buys, width=width, color=_UP_COLOR, label="Whale Buy (USD)")
    ax.bar(
        [x + width / 2 for x in xs],
        sells,
        width=width,
        color=_DOWN_COLOR,
        label="Whale Sell (USD)",
    )
    ax.set_xticks(xs)
    ax.set_xticklabels(labels, rotation=15, ha="right", color=_TEXT_COLOR)
    ax.set_ylabel("USD Value", color=_TEXT_COLOR, fontsize=8)
    title_text = (
        f"{symbol.upper()} Smart-Money Flows — {subtitle}"
        if subtitle
        else f"{symbol.upper()} Smart-Money Flows"
    )
    ax.set_title(title_text, color=_TEXT_COLOR, fontsize=11, fontweight="bold", pad=10)
    legend = ax.legend(facecolor=_BG_COLOR, edgecolor=_GRID_COLOR, fontsize=8)
    for text in legend.get_texts():
        text.set_color(_TEXT_COLOR)

    fig.tight_layout()
    out_path = output_dir / f"{_safe_slug(symbol)}_whales_{int(time.time() * 1000)}.png"
    fig.savefig(out_path, facecolor=_BG_COLOR)
    plt.close(fig)
    return out_path

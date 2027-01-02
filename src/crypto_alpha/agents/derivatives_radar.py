"""Perpetual Futures Funding-Rate & Open-Interest Squeeze Radar."""

from __future__ import annotations

import time
from typing import Any, Literal

from pydantic import BaseModel, Field

SqueezeType = Literal["SHORT_SQUEEZE", "LONG_FLUSH", "NEUTRAL"]
CrowdBias = Literal["OVERLEVERAGED_SHORT", "OVERLEVERAGED_LONG", "BALANCED"]


class DerivativesSnapshot(BaseModel):
    """Normalized perpetual-futures positioning snapshot for a symbol."""

    symbol: str
    funding_rate_pct: float = Field(
        description="8-hour funding rate in percent (e.g., -0.05 means -0.05%)."
    )
    open_interest_usd: float = Field(ge=0.0)
    open_interest_change_1h_pct: float = 0.0
    open_interest_change_24h_pct: float = 0.0
    long_short_ratio: float = Field(default=1.0, gt=0.0)
    spot_price_change_1h_pct: float = 0.0
    spot_perp_basis_pct: float = 0.0
    timestamp: int = Field(default_factory=lambda: int(time.time()))


class DerivativesConfig(BaseModel):
    """Thresholds for detecting short-squeeze and long-flush setups."""

    min_open_interest_usd: float = Field(default=10_000_000.0, ge=0.0)
    neg_funding_warn_pct: float = Field(default=-0.02, le=0.0)
    neg_funding_extreme_pct: float = Field(default=-0.06, le=0.0)
    pos_funding_warn_pct: float = Field(default=0.05, ge=0.0)
    pos_funding_extreme_pct: float = Field(default=0.10, ge=0.0)
    oi_surge_1h_pct: float = Field(default=6.0, gt=0.0)
    oi_surge_24h_pct: float = Field(default=20.0, gt=0.0)
    short_crowded_ls_ratio: float = Field(default=0.85, gt=0.0)
    long_crowded_ls_ratio: float = Field(default=1.80, gt=0.0)
    min_actionable_score: int = Field(default=55, ge=0, le=100)


class SqueezeSignal(BaseModel):
    """Structured derivatives positioning and squeeze alert."""

    symbol: str
    squeeze_type: SqueezeType
    squeeze_score: int = Field(ge=0, le=100)
    conviction_boost: int = Field(ge=-15, le=15)
    crowd_bias: CrowdBias
    funding_rate_pct: float
    open_interest_usd: float
    open_interest_change_1h_pct: float
    long_short_ratio: float
    reasons: list[str] = Field(default_factory=list)
    summary_bn: str
    summary_en: str
    evaluated_at: int


def parse_binance_funding_and_oi(
    *,
    symbol: str,
    premium_index: dict[str, Any],
    open_interest_usd: float,
    oi_change_1h_pct: float = 0.0,
    oi_change_24h_pct: float = 0.0,
    long_short_ratio: float = 1.0,
    spot_price_change_1h_pct: float = 0.0,
) -> DerivativesSnapshot:
    """Parse raw Binance `/fapi/v1/premiumIndex` payload into a `DerivativesSnapshot`."""
    raw_funding = float(premium_index.get("lastFundingRate") or 0.0)
    mark_price = float(premium_index.get("markPrice") or 0.0)
    index_price = float(premium_index.get("indexPrice") or 0.0)
    basis_pct = (
        round(((mark_price - index_price) / index_price) * 100.0, 4)
        if mark_price > 0 and index_price > 0
        else 0.0
    )
    return DerivativesSnapshot(
        symbol=symbol.strip().upper(),
        funding_rate_pct=round(raw_funding * 100.0, 5),
        open_interest_usd=max(0.0, float(open_interest_usd)),
        open_interest_change_1h_pct=round(float(oi_change_1h_pct), 2),
        open_interest_change_24h_pct=round(float(oi_change_24h_pct), 2),
        long_short_ratio=max(0.05, float(long_short_ratio)),
        spot_price_change_1h_pct=round(float(spot_price_change_1h_pct), 2),
        spot_perp_basis_pct=basis_pct,
    )


class DerivativesRadar:
    """Detects perpetual-futures short squeezes and overleveraged long-flush risks."""

    def __init__(self, config: DerivativesConfig | None = None) -> None:
        self.config = config or DerivativesConfig()

    def evaluate(self, snap: DerivativesSnapshot) -> SqueezeSignal:
        """Score a perpetual-futures snapshot for short-squeeze or long-flush probability."""
        symbol = snap.symbol.strip().upper()
        if snap.open_interest_usd < self.config.min_open_interest_usd:
            return SqueezeSignal(
                symbol=symbol,
                squeeze_type="NEUTRAL",
                squeeze_score=0,
                conviction_boost=0,
                crowd_bias="BALANCED",
                funding_rate_pct=snap.funding_rate_pct,
                open_interest_usd=snap.open_interest_usd,
                open_interest_change_1h_pct=snap.open_interest_change_1h_pct,
                long_short_ratio=snap.long_short_ratio,
                reasons=["Open interest below liquidity threshold"],
                summary_bn=f"{symbol}: ওপেন ইন্টারেস্ট কম থাকায় ডেরিভেটিভস সিগন্যাল নিরপেক্ষ।",
                summary_en=f"{symbol}: Neutral derivatives signal (OI below threshold).",
                evaluated_at=snap.timestamp,
            )

        short_score = 0
        long_flush_score = 0
        short_reasons: list[str] = []
        long_reasons: list[str] = []

        # 1. Funding-rate extremity
        if snap.funding_rate_pct <= self.config.neg_funding_extreme_pct:
            short_score += 40
            short_reasons.append(f"Extreme negative funding ({snap.funding_rate_pct:.3f}%)")
        elif snap.funding_rate_pct <= self.config.neg_funding_warn_pct:
            short_score += 24
            short_reasons.append(f"Negative funding ({snap.funding_rate_pct:.3f}%)")
        elif snap.funding_rate_pct >= self.config.pos_funding_extreme_pct:
            long_flush_score += 40
            long_reasons.append(f"Extreme positive funding (+{snap.funding_rate_pct:.3f}%)")
        elif snap.funding_rate_pct >= self.config.pos_funding_warn_pct:
            long_flush_score += 24
            long_reasons.append(f"Elevated positive funding (+{snap.funding_rate_pct:.3f}%)")

        # 2. Open Interest expansion (fresh leverage entering)
        oi_surging = (
            snap.open_interest_change_1h_pct >= self.config.oi_surge_1h_pct
            or snap.open_interest_change_24h_pct >= self.config.oi_surge_24h_pct
        )
        if oi_surging:
            oi_note = (
                f"OI surge (+{snap.open_interest_change_1h_pct:.1f}% 1h / "
                f"+{snap.open_interest_change_24h_pct:.1f}% 24h)"
            )
            if short_score > 0:
                short_score += 25
                short_reasons.append(oi_note)
            if long_flush_score > 0:
                long_flush_score += 25
                long_reasons.append(oi_note)

        # 3. Account Long/Short crowding
        if snap.long_short_ratio <= self.config.short_crowded_ls_ratio:
            short_score += 20
            short_reasons.append(f"Crowded shorts (L/S ratio {snap.long_short_ratio:.2f})")
        elif snap.long_short_ratio >= self.config.long_crowded_ls_ratio:
            long_flush_score += 20
            long_reasons.append(f"Crowded longs (L/S ratio {snap.long_short_ratio:.2f})")

        # 4. Spot momentum & perp basis confirmation
        if snap.spot_price_change_1h_pct >= 2.0 and short_score > 0:
            short_score += 15
            short_reasons.append(
                f"Spot breakout squeezing shorts (+{snap.spot_price_change_1h_pct:.1f}% 1h)"
            )
        if snap.spot_perp_basis_pct <= -0.15 and short_score > 0:
            short_score += 10
            short_reasons.append(f"Perp discount to spot ({snap.spot_perp_basis_pct:.2f}%)")

        if snap.spot_price_change_1h_pct <= -1.5 and long_flush_score > 0:
            long_flush_score += 15
            long_reasons.append(
                f"Price slipping under crowded longs ({snap.spot_price_change_1h_pct:.1f}% 1h)"
            )

        short_score = min(100, short_score)
        long_flush_score = min(100, long_flush_score)

        if short_score >= long_flush_score and short_score >= self.config.min_actionable_score:
            squeeze_type: SqueezeType = "SHORT_SQUEEZE"
            score = short_score
            crowd: CrowdBias = "OVERLEVERAGED_SHORT"
            boost = min(15, max(5, round((score - 45) / 3.5)))
            reasons = short_reasons
            summary_en = (
                f"{symbol} SHORT SQUEEZE setup ({score}/100): {'; '.join(reasons[:3])}."
            )
            summary_bn = (
                f"{symbol}-এ শর্ট স্কুইজ সেটআপ ({score}/100): {', '.join(reasons[:2])}।"
            )
        elif long_flush_score > short_score and long_flush_score >= self.config.min_actionable_score:
            squeeze_type = "LONG_FLUSH"
            score = long_flush_score
            crowd = "OVERLEVERAGED_LONG"
            boost = -min(15, max(5, round((score - 45) / 3.5)))
            reasons = long_reasons
            summary_en = (
                f"{symbol} LONG FLUSH risk ({score}/100): {'; '.join(reasons[:3])}."
            )
            summary_bn = (
                f"{symbol}-এ ওভারলেভারেজড লং ফ্লাশ ঝুঁকি ({score}/100): {', '.join(reasons[:2])}।"
            )
        else:
            squeeze_type = "NEUTRAL"
            score = max(short_score, long_flush_score)
            crowd = "BALANCED"
            boost = 0
            reasons = short_reasons or long_reasons or ["Balanced funding and positioning"]
            summary_en = f"{symbol} derivatives positioning balanced ({score}/100)."
            summary_bn = f"{symbol}-এর ডেরিভেটিভস পজিশনিং স্বাভাবিক ({score}/100)।"

        return SqueezeSignal(
            symbol=symbol,
            squeeze_type=squeeze_type,
            squeeze_score=score,
            conviction_boost=boost,
            crowd_bias=crowd,
            funding_rate_pct=snap.funding_rate_pct,
            open_interest_usd=snap.open_interest_usd,
            open_interest_change_1h_pct=snap.open_interest_change_1h_pct,
            long_short_ratio=snap.long_short_ratio,
            reasons=reasons,
            summary_bn=summary_bn,
            summary_en=summary_en,
            evaluated_at=snap.timestamp,
        )

    def rank_top_squeeze_candidates(
        self,
        snapshots: list[DerivativesSnapshot],
        *,
        limit: int = 10,
    ) -> list[SqueezeSignal]:
        """Evaluate and return the highest-conviction non-neutral squeeze setups."""
        signals = [self.evaluate(snap) for snap in snapshots]
        actionable = [sig for sig in signals if sig.squeeze_type != "NEUTRAL"]
        actionable.sort(key=lambda s: s.squeeze_score, reverse=True)
        return actionable[: max(1, limit)]

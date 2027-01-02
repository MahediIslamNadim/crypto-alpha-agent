"""Macro Regime & Stablecoin Liquidity Flow Monitor.

Evaluates crypto-wide risk-on/risk-off regime using:
- Major stablecoin 7d/30d net mints & burns (dry-powder liquidity flow)
- BTC dominance (BTC.D) trend and ETH/BTC relative strength (Altseason Index)
- BTC & Total Market Cap 7d momentum
- Fear & Greed sentiment extremes (overheated euphoria vs. contrarian capitulation)

Outputs a deterministic macro regime label, position-size multiplier (0.25x-1.25x),
altcoin/BTC conviction deltas, and concise English/Bengali summaries for downstream
consumption by AlphaDecisionGate and PortfolioRiskManager.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

MacroRegimeLabel = Literal[
    "RISK_ON_ALTSEASON",
    "BTC_LED_BULL",
    "NEUTRAL_CHOP",
    "RISK_OFF_DEFENSIVE",
    "CAPITULATION_CONTRARIAN",
]

DEFAULT_TRACKED_STABLECOINS: tuple[str, ...] = (
    "USDT",
    "USDC",
    "USDE",
    "DAI",
    "FDUSD",
)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _format_usd_flow(amount_usd: float) -> str:
    sign = "+" if amount_usd >= 0 else "-"
    abs_val = abs(amount_usd)
    if abs_val >= 1_000_000_000:
        return f"{sign}${abs_val / 1_000_000_000:.2f}B"
    if abs_val >= 1_000_000:
        return f"{sign}${abs_val / 1_000_000:.1f}M"
    return f"{sign}${abs_val:,.0f}"


@dataclass(frozen=True)
class StablecoinSupplySnapshot:
    """Circulating supply snapshot for a single stablecoin."""

    symbol: str
    supply_usd: float
    supply_7d_ago_usd: float
    supply_30d_ago_usd: float

    @property
    def net_flow_7d_usd(self) -> float:
        return self.supply_usd - self.supply_7d_ago_usd

    @property
    def net_flow_30d_usd(self) -> float:
        return self.supply_usd - self.supply_30d_ago_usd

    @property
    def pct_change_7d(self) -> float:
        if self.supply_7d_ago_usd <= 0:
            return 0.0
        return ((self.supply_usd - self.supply_7d_ago_usd) / self.supply_7d_ago_usd) * 100.0

    @property
    def pct_change_30d(self) -> float:
        if self.supply_30d_ago_usd <= 0:
            return 0.0
        return ((self.supply_usd - self.supply_30d_ago_usd) / self.supply_30d_ago_usd) * 100.0


@dataclass(frozen=True)
class MacroMarketInputs:
    """Aggregated crypto-macro inputs for a single evaluation cycle."""

    stablecoins: list[StablecoinSupplySnapshot]
    btc_price_usd: float
    btc_change_7d_pct: float
    btc_dominance_pct: float
    btc_dominance_change_7d_pp: float
    eth_btc_change_7d_pct: float
    fear_and_greed_index: int
    total_mcap_change_7d_pct: float = 0.0


@dataclass
class MacroRegimeReport:
    """Structured macro regime evaluation with sizing & conviction adjustments."""

    regime: MacroRegimeLabel
    macro_score: float
    altseason_score: float
    stablecoin_total_usd: float
    stablecoin_net_flow_7d_usd: float
    stablecoin_net_flow_30d_usd: float
    stablecoin_growth_7d_pct: float
    stablecoin_growth_30d_pct: float
    position_size_multiplier: float
    alt_conviction_delta: int
    btc_conviction_delta: int
    contrarian_alert: bool = False
    euphoria_warning: bool = False
    warnings: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    summary_en: str = ""
    summary_bn: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "regime": self.regime,
            "macro_score": round(self.macro_score, 2),
            "altseason_score": round(self.altseason_score, 2),
            "stablecoin_total_usd": round(self.stablecoin_total_usd, 2),
            "stablecoin_net_flow_7d_usd": round(self.stablecoin_net_flow_7d_usd, 2),
            "stablecoin_net_flow_30d_usd": round(self.stablecoin_net_flow_30d_usd, 2),
            "stablecoin_growth_7d_pct": round(self.stablecoin_growth_7d_pct, 3),
            "stablecoin_growth_30d_pct": round(self.stablecoin_growth_30d_pct, 3),
            "position_size_multiplier": round(self.position_size_multiplier, 2),
            "alt_conviction_delta": self.alt_conviction_delta,
            "btc_conviction_delta": self.btc_conviction_delta,
            "contrarian_alert": self.contrarian_alert,
            "euphoria_warning": self.euphoria_warning,
            "warnings": list(self.warnings),
            "reasons": list(self.reasons),
            "summary_en": self.summary_en,
            "summary_bn": self.summary_bn,
        }


def parse_defillama_stablecoins(
    payload: dict[str, Any],
    tracked_symbols: tuple[str, ...] = DEFAULT_TRACKED_STABLECOINS,
) -> list[StablecoinSupplySnapshot]:
    """Parse DefiLlama /stablecoins payload into normalized supply snapshots."""
    assets = payload.get("peggedAssets")
    if not isinstance(assets, list):
        return []

    wanted = {sym.upper() for sym in tracked_symbols}
    snapshots: list[StablecoinSupplySnapshot] = []

    for item in assets:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "").strip().upper()
        if not symbol or (wanted and symbol not in wanted):
            continue

        cur = _extract_pegged_usd(item.get("circulating"))
        prev_7d = _extract_pegged_usd(item.get("circulatingPrevWeek"))
        prev_30d = _extract_pegged_usd(item.get("circulatingPrevMonth"))
        if cur <= 0:
            continue

        snapshots.append(
            StablecoinSupplySnapshot(
                symbol=symbol,
                supply_usd=cur,
                supply_7d_ago_usd=prev_7d if prev_7d > 0 else cur,
                supply_30d_ago_usd=prev_30d if prev_30d > 0 else cur,
            )
        )

    return snapshots


def _extract_pegged_usd(node: Any) -> float:
    if isinstance(node, (int, float)):
        return float(node)
    if isinstance(node, dict):
        val = node.get("peggedUSD")
        if isinstance(val, (int, float)):
            return float(val)
    return 0.0


class MacroRegimeMonitor:
    """Computes crypto-wide macro regime, altseason favorability, and sizing multiplier."""

    def evaluate(self, inputs: MacroMarketInputs) -> MacroRegimeReport:
        fng = int(_clamp(inputs.fear_and_greed_index, 0, 100))

        # 1. Aggregate stablecoin liquidity flows
        total_now = sum(max(0.0, s.supply_usd) for s in inputs.stablecoins)
        total_7d = sum(max(0.0, s.supply_7d_ago_usd) for s in inputs.stablecoins)
        total_30d = sum(max(0.0, s.supply_30d_ago_usd) for s in inputs.stablecoins)

        net_7d = total_now - total_7d
        net_30d = total_now - total_30d
        growth_7d_pct = ((net_7d / total_7d) * 100.0) if total_7d > 0 else 0.0
        growth_30d_pct = ((net_30d / total_30d) * 100.0) if total_30d > 0 else 0.0

        reasons: list[str] = []
        warnings: list[str] = []

        # 2. Stablecoin liquidity sub-score (0..40)
        if total_7d <= 0:
            liquidity_score = 20.0
            warnings.append("No stablecoin supply data provided; defaulting liquidity to neutral.")
        else:
            # +1.5% 7d growth -> ~38 pts; 0% -> 20 pts; -1.5% -> ~2 pts
            raw_liq = 20.0 + (growth_7d_pct * 11.0) + (growth_30d_pct * 1.5)
            liquidity_score = _clamp(raw_liq, 0.0, 40.0)
            if growth_7d_pct >= 0.75 or net_7d >= 1_500_000_000:
                reasons.append(
                    f"Strong stablecoin expansion ({_format_usd_flow(net_7d)} / {growth_7d_pct:+.2f}% 7d)"
                )
            elif growth_7d_pct <= -0.5 or net_7d <= -1_000_000_000:
                warnings.append(
                    f"Stablecoin liquidity contraction ({_format_usd_flow(net_7d)} / {growth_7d_pct:+.2f}% 7d)"
                )

        # 3. Broad market momentum sub-score (0..30)
        mcap_7d = (
            inputs.total_mcap_change_7d_pct
            if inputs.total_mcap_change_7d_pct != 0.0
            else inputs.btc_change_7d_pct
        )
        blended_trend = (0.6 * inputs.btc_change_7d_pct) + (0.4 * mcap_7d)
        trend_score = _clamp(15.0 + (blended_trend * 1.4), 0.0, 30.0)
        if blended_trend >= 5.0:
            reasons.append(f"Broad uptrend (BTC {inputs.btc_change_7d_pct:+.1f}% 7d)")
        elif blended_trend <= -6.0:
            warnings.append(f"Broad market drawdown (BTC {inputs.btc_change_7d_pct:+.1f}% 7d)")

        # 4. Sentiment / Fear & Greed sub-score (0..30)
        euphoria_warning = fng >= 82
        if fng >= 82:
            sentiment_score = 22.0
            warnings.append(f"Extreme Greed ({fng}/100): elevated blow-off & pullback risk.")
        elif fng >= 55:
            sentiment_score = _clamp(20.0 + ((fng - 55) * 0.32), 20.0, 29.0)
            reasons.append(f"Constructive risk sentiment (F&G {fng}/100)")
        elif fng >= 40:
            sentiment_score = 16.0
        elif fng >= 21:
            sentiment_score = _clamp(8.0 + ((fng - 20) * 0.4), 8.0, 16.0)
        else:
            sentiment_score = _clamp(fng * 0.35, 0.0, 7.0)
            warnings.append(f"Extreme Fear ({fng}/100): capitulation sentiment.")

        macro_score = _clamp(liquidity_score + trend_score + sentiment_score, 0.0, 100.0)

        # 5. Altseason / Rotation Score (0..100)
        # Falling BTC.D + rising ETH/BTC + expanding stablecoins = Altseason tailwind
        alt_base = 50.0
        alt_base += -inputs.btc_dominance_change_7d_pp * 10.0
        alt_base += inputs.eth_btc_change_7d_pct * 3.5
        alt_base += _clamp(growth_7d_pct * 6.0, -12.0, 12.0)
        if inputs.btc_dominance_pct >= 60.0 and inputs.btc_dominance_change_7d_pp > 0:
            alt_base -= 8.0
        altseason_score = _clamp(alt_base, 0.0, 100.0)

        if inputs.btc_dominance_change_7d_pp <= -0.8 and inputs.eth_btc_change_7d_pct >= 2.5:
            reasons.append(
                f"Altcoin rotation active (BTC.D {inputs.btc_dominance_change_7d_pp:+.2f}pp, "
                f"ETH/BTC {inputs.eth_btc_change_7d_pct:+.1f}%)"
            )
        elif inputs.btc_dominance_change_7d_pp >= 1.2 and inputs.eth_btc_change_7d_pct <= -2.0:
            warnings.append(
                f"BTC dominance vampire drain (BTC.D {inputs.btc_dominance_change_7d_pp:+.2f}pp)"
            )

        # 6. Regime classification & position sizing
        contrarian_alert = False
        if fng <= 20 and inputs.btc_change_7d_pct <= -6.0:
            regime: MacroRegimeLabel = "CAPITULATION_CONTRARIAN"
            if growth_7d_pct > 0.15 or net_7d > 250_000_000:
                contrarian_alert = True
                size_mult = 0.60
                alt_delta = -6
                btc_delta = 5
                reasons.append("Contrarian dry-powder divergence: Extreme Fear with net stablecoin inflows.")
            else:
                size_mult = 0.35
                alt_delta = -12
                btc_delta = 2
        elif macro_score < 38.0 or (growth_7d_pct <= -0.75 and inputs.btc_change_7d_pct <= -5.0):
            regime = "RISK_OFF_DEFENSIVE"
            size_mult = 0.25 if (growth_7d_pct <= -1.0 and inputs.btc_change_7d_pct <= -8.0) else 0.35
            alt_delta = -15
            btc_delta = -8
        elif macro_score >= 65.0 and altseason_score >= 65.0:
            regime = "RISK_ON_ALTSEASON"
            if euphoria_warning:
                size_mult = 0.90
                alt_delta = 6
                btc_delta = 3
            else:
                size_mult = 1.20 if macro_score >= 78.0 else 1.10
                alt_delta = 10
                btc_delta = 5
        elif macro_score >= 60.0:
            regime = "BTC_LED_BULL"
            size_mult = 0.90 if euphoria_warning else 1.00
            alt_delta = -2 if inputs.btc_dominance_change_7d_pp >= 1.5 else 2
            btc_delta = 8
        else:
            regime = "NEUTRAL_CHOP"
            size_mult = 0.75
            alt_delta = 0
            btc_delta = 0

        flow_str = _format_usd_flow(net_7d)
        summary_en = (
            f"Macro Regime: {regime} (Score {macro_score:.0f}/100, Altseason {altseason_score:.0f}/100) | "
            f"Stablecoin 7d Flow: {flow_str} ({growth_7d_pct:+.2f}%) | "
            f"Size Multiplier: {size_mult:.2f}x | Alt Delta: {alt_delta:+d}"
        )
        summary_bn = (
            f"ম্যাক্রো রেজিম: {regime} (স্কোর {macro_score:.0f}/100, অল্টসিজন {altseason_score:.0f}/100) | "
            f"স্টেবলকয়েন ৭-দিনের ফ্লো: {flow_str} ({growth_7d_pct:+.2f}%) | "
            f"পজিশন সাইজ মাল্টিপ্লায়ার: {size_mult:.2f}x | অল্ট কনভিকশন ডেল্টা: {alt_delta:+d}"
        )

        return MacroRegimeReport(
            regime=regime,
            macro_score=round(macro_score, 2),
            altseason_score=round(altseason_score, 2),
            stablecoin_total_usd=round(total_now, 2),
            stablecoin_net_flow_7d_usd=round(net_7d, 2),
            stablecoin_net_flow_30d_usd=round(net_30d, 2),
            stablecoin_growth_7d_pct=round(growth_7d_pct, 3),
            stablecoin_growth_30d_pct=round(growth_30d_pct, 3),
            position_size_multiplier=round(size_mult, 2),
            alt_conviction_delta=alt_delta,
            btc_conviction_delta=btc_delta,
            contrarian_alert=contrarian_alert,
            euphoria_warning=euphoria_warning,
            warnings=warnings,
            reasons=reasons,
            summary_en=summary_en,
            summary_bn=summary_bn,
        )

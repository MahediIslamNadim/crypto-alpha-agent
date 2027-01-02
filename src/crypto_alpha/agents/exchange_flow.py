"""Exchange Netflow, Whale Deposit/Withdrawal & Supply Shock Analyzer.

Tracks on-chain token transfers into and out of centralized exchanges (CEXs)
while filtering out noisy CEX-to-CEX internal wallet shuffles:
- Sustained net outflows from CEXs -> Bullish supply shock (+conviction)
- Sudden net inflows to CEXs (especially from team/VC/treasury/deployer wallets)
  -> Bearish dump warning or hard pre-trade block (-conviction / kill-switch)

Pure-Python, zero external runtime dependencies for Docker-free Ubuntu VPS.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

ExchangeFlowRegime = Literal[
    "SUPPLY_SHOCK_ACCUMULATION",
    "MODERATE_OUTFLOW",
    "BALANCED",
    "MODERATE_INFLOW",
    "WHALE_DUMP_IMMINENT",
]

KNOWN_CEX_KEYWORDS: tuple[str, ...] = (
    "binance",
    "coinbase",
    "okx",
    "bybit",
    "kraken",
    "upbit",
    "kucoin",
    "gate.io",
    "gate_",
    "mexc",
    "bitget",
    "htx",
    "huobi",
    "robinhood",
    "bitfinex",
    "gemini",
)

INSIDER_KEYWORDS: tuple[str, ...] = (
    "treasury",
    "team",
    "deployer",
    "foundation",
    "vesting",
    "vc_",
    "investor",
    "multisig",
)


def is_cex_label(label: str) -> bool:
    """Return True if a wallet label matches a known centralized exchange."""
    low = label.strip().lower()
    if not low:
        return False
    return any(kw in low for kw in KNOWN_CEX_KEYWORDS)


def is_insider_label(label: str) -> bool:
    """Return True if a wallet label indicates team, treasury, deployer, or VC."""
    low = label.strip().lower()
    if not low:
        return False
    return any(kw in low for kw in INSIDER_KEYWORDS)


def _format_usd(amount: float) -> str:
    sign = "+" if amount > 0 else ("-" if amount < 0 else "")
    val = abs(amount)
    if val >= 1_000_000_000:
        return f"{sign}${val / 1_000_000_000:.2f}B"
    if val >= 1_000_000:
        return f"{sign}${val / 1_000_000:.2f}M"
    if val >= 1_000:
        return f"{sign}${val / 1_000:.1f}K"
    return f"{sign}${val:,.0f}"


@dataclass(frozen=True)
class ExchangeTransferEvent:
    """Single large on-chain token transfer involving a CEX or whale wallet."""

    tx_hash: str
    from_address: str
    to_address: str
    amount_usd: float
    timestamp_sec: int
    from_label: str = ""
    to_label: str = ""
    is_from_cex: bool | None = None
    is_to_cex: bool | None = None
    is_insider_sender: bool | None = None


@dataclass
class ExchangeFlowReport:
    """Structured CEX netflow and supply-shock evaluation."""

    symbol: str
    regime: ExchangeFlowRegime
    total_inflow_usd: float
    total_outflow_usd: float
    ignored_internal_usd: float
    netflow_usd: float
    netflow_to_volume_pct: float
    reserve_change_pct: float
    insider_inflow_usd: float
    unique_depositors: int
    unique_withdrawers: int
    conviction_delta: int
    hard_block: bool = False
    warnings: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    summary_en: str = ""
    summary_bn: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "regime": self.regime,
            "total_inflow_usd": round(self.total_inflow_usd, 2),
            "total_outflow_usd": round(self.total_outflow_usd, 2),
            "ignored_internal_usd": round(self.ignored_internal_usd, 2),
            "netflow_usd": round(self.netflow_usd, 2),
            "netflow_to_volume_pct": round(self.netflow_to_volume_pct, 3),
            "reserve_change_pct": round(self.reserve_change_pct, 3),
            "insider_inflow_usd": round(self.insider_inflow_usd, 2),
            "unique_depositors": self.unique_depositors,
            "unique_withdrawers": self.unique_withdrawers,
            "conviction_delta": self.conviction_delta,
            "hard_block": self.hard_block,
            "warnings": list(self.warnings),
            "reasons": list(self.reasons),
            "summary_en": self.summary_en,
            "summary_bn": self.summary_bn,
        }


class ExchangeFlowAnalyzer:
    """Computes CEX netflow, supply-shock accumulation, and dump kill-switches."""

    def __init__(
        self,
        *,
        hard_block_inflow_vol_pct: float = 5.0,
        hard_block_insider_usd: float = 1_000_000.0,
        supply_shock_outflow_vol_pct: float = -3.0,
        supply_shock_reserve_drop_pct: float = -2.5,
    ) -> None:
        self.hard_block_inflow_vol_pct = hard_block_inflow_vol_pct
        self.hard_block_insider_usd = hard_block_insider_usd
        self.supply_shock_outflow_vol_pct = supply_shock_outflow_vol_pct
        self.supply_shock_reserve_drop_pct = supply_shock_reserve_drop_pct

    def analyze(
        self,
        *,
        symbol: str,
        transfers: list[ExchangeTransferEvent],
        volume_24h_usd: float,
        exchange_reserve_usd: float = 0.0,
    ) -> ExchangeFlowReport:
        inflow_usd = 0.0
        outflow_usd = 0.0
        ignored_internal_usd = 0.0
        insider_inflow_usd = 0.0
        depositors: set[str] = set()
        withdrawers: set[str] = set()

        for tx in transfers:
            amt = max(0.0, float(tx.amount_usd))
            if amt <= 0:
                continue

            from_cex = (
                tx.is_from_cex if tx.is_from_cex is not None else is_cex_label(tx.from_label)
            )
            to_cex = tx.is_to_cex if tx.is_to_cex is not None else is_cex_label(tx.to_label)

            # Filter out CEX <-> CEX internal shuffles
            if from_cex and to_cex:
                ignored_internal_usd += amt
                continue

            if to_cex and not from_cex:
                inflow_usd += amt
                depositors.add(tx.from_address.lower())
                insider = (
                    tx.is_insider_sender
                    if tx.is_insider_sender is not None
                    else is_insider_label(tx.from_label)
                )
                if insider:
                    insider_inflow_usd += amt
            elif from_cex and not to_cex:
                outflow_usd += amt
                withdrawers.add(tx.to_address.lower())

        netflow_usd = inflow_usd - outflow_usd
        vol = max(1.0, float(volume_24h_usd))
        netflow_vol_pct = (netflow_usd / vol) * 100.0
        reserve_change_pct = (
            (netflow_usd / exchange_reserve_usd) * 100.0 if exchange_reserve_usd > 0 else 0.0
        )

        warnings: list[str] = []
        reasons: list[str] = []
        hard_block = False

        if ignored_internal_usd > 0:
            reasons.append(
                f"Filtered {_format_usd(ignored_internal_usd)} in CEX-to-CEX internal shuffles."
            )

        # Regime classification
        if (
            insider_inflow_usd >= self.hard_block_insider_usd
            or netflow_vol_pct >= self.hard_block_inflow_vol_pct
        ):
            regime: ExchangeFlowRegime = "WHALE_DUMP_IMMINENT"
            hard_block = True
            conviction_delta = -20
            if insider_inflow_usd >= self.hard_block_insider_usd:
                warnings.append(
                    f"Insider/treasury CEX deposit detected: {_format_usd(insider_inflow_usd)}."
                )
            if netflow_vol_pct >= self.hard_block_inflow_vol_pct:
                warnings.append(
                    f"Heavy CEX net inflow ({_format_usd(netflow_usd)}, {netflow_vol_pct:+.1f}% of 24h vol)."
                )
        elif netflow_vol_pct >= 1.5 or insider_inflow_usd >= 250_000.0:
            regime = "MODERATE_INFLOW"
            conviction_delta = -8
            warnings.append(
                f"Elevated CEX deposits ({_format_usd(netflow_usd)}, {netflow_vol_pct:+.1f}% of 24h vol)."
            )
        elif (
            netflow_vol_pct <= self.supply_shock_outflow_vol_pct
            or reserve_change_pct <= self.supply_shock_reserve_drop_pct
        ):
            regime = "SUPPLY_SHOCK_ACCUMULATION"
            conviction_delta = 12 if len(withdrawers) >= 3 else 8
            reasons.append(
                f"Strong CEX supply drain ({_format_usd(netflow_usd)}, "
                f"{len(withdrawers)} unique withdrawers)."
            )
        elif netflow_vol_pct <= -1.0:
            regime = "MODERATE_OUTFLOW"
            conviction_delta = 5
            reasons.append(
                f"Healthy CEX net outflow ({_format_usd(netflow_usd)}, {netflow_vol_pct:+.1f}% of 24h vol)."
            )
        else:
            regime = "BALANCED"
            conviction_delta = 0

        net_str = _format_usd(netflow_usd)
        summary_en = (
            f"{symbol} Exchange Flow: {regime} | Netflow: {net_str} ({netflow_vol_pct:+.1f}% 24h vol) | "
            f"Delta: {conviction_delta:+d}" + (" | HARD BLOCK" if hard_block else "")
        )
        summary_bn = (
            f"{symbol} এক্সচেঞ্জ ফ্লো: {regime} | নেটফ্লো: {net_str} (২৪ঘণ্টা ভলিউমের {netflow_vol_pct:+.1f}%) | "
            f"কনভিকশন ডেল্টা: {conviction_delta:+d}" + (" | হার্ড ব্লক" if hard_block else "")
        )

        return ExchangeFlowReport(
            symbol=symbol,
            regime=regime,
            total_inflow_usd=round(inflow_usd, 2),
            total_outflow_usd=round(outflow_usd, 2),
            ignored_internal_usd=round(ignored_internal_usd, 2),
            netflow_usd=round(netflow_usd, 2),
            netflow_to_volume_pct=round(netflow_vol_pct, 3),
            reserve_change_pct=round(reserve_change_pct, 3),
            insider_inflow_usd=round(insider_inflow_usd, 2),
            unique_depositors=len(depositors),
            unique_withdrawers=len(withdrawers),
            conviction_delta=conviction_delta,
            hard_block=hard_block,
            warnings=warnings,
            reasons=reasons,
            summary_en=summary_en,
            summary_bn=summary_bn,
        )

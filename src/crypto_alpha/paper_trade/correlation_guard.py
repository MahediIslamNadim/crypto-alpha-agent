"""Portfolio Correlation, Chain/Sector Concentration & BTC-Beta Risk Guard.

Prevents hidden "fake diversification" in crypto portfolios where multiple
open altcoin positions move together (high pairwise correlation), pile into
one ecosystem/narrative, or accumulate excessive BTC-beta exposure.

Pure-Python implementation (no NumPy/SciPy required) for lightweight,
Docker-free Ubuntu VPS deployment.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def pearson_correlation(series_a: list[float], series_b: list[float]) -> float:
    """Compute Pearson correlation coefficient in [-1.0, 1.0] for aligned return series."""
    n = min(len(series_a), len(series_b))
    if n < 3:
        return 0.0
    a = series_a[-n:]
    b = series_b[-n:]
    mean_a = sum(a) / n
    mean_b = sum(b) / n

    cov = sum((x - mean_a) * (y - mean_b) for x, y in zip(a, b, strict=True))
    var_a = sum((x - mean_a) ** 2 for x in a)
    var_b = sum((y - mean_b) ** 2 for y in b)
    denom = math.sqrt(var_a * var_b)
    if denom <= 1e-12:
        return 0.0
    return _clamp(cov / denom, -1.0, 1.0)


def compute_beta(asset_returns: list[float], benchmark_returns: list[float]) -> float:
    """Compute asset beta relative to a benchmark (e.g., BTC)."""
    n = min(len(asset_returns), len(benchmark_returns))
    if n < 3:
        return 1.0
    a = asset_returns[-n:]
    b = benchmark_returns[-n:]
    mean_a = sum(a) / n
    mean_b = sum(b) / n

    cov = sum((x - mean_a) * (y - mean_b) for x, y in zip(a, b, strict=True))
    var_b = sum((y - mean_b) ** 2 for y in b)
    if var_b <= 1e-12:
        return 1.0
    return _clamp(cov / var_b, -3.0, 5.0)


@dataclass(frozen=True)
class OpenPositionSnapshot:
    """Open portfolio position with recent periodic returns (e.g. hourly/daily %)."""

    symbol: str
    chain: str
    sector: str
    notional_usd: float
    returns_series: list[float] = field(default_factory=list)
    side: str = "LONG"


@dataclass(frozen=True)
class ProposedTradeSnapshot:
    """Candidate trade to evaluate against the current open portfolio."""

    symbol: str
    chain: str
    sector: str
    notional_usd: float
    returns_series: list[float] = field(default_factory=list)
    side: str = "LONG"


@dataclass
class CorrelationGuardReport:
    """Structured pre-trade portfolio correlation and concentration decision."""

    symbol: str
    approved: bool
    hard_block: bool
    size_haircut_multiplier: float
    adjusted_notional_usd: float
    max_pairwise_correlation: float
    most_correlated_symbol: str | None
    avg_portfolio_correlation: float
    projected_sector_exposure_pct: float
    projected_chain_exposure_pct: float
    current_portfolio_btc_beta: float
    projected_portfolio_btc_beta: float
    recommended_btc_hedge_usd: float
    pairwise_correlations: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    summary_en: str = ""
    summary_bn: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "approved": self.approved,
            "hard_block": self.hard_block,
            "size_haircut_multiplier": round(self.size_haircut_multiplier, 2),
            "adjusted_notional_usd": round(self.adjusted_notional_usd, 2),
            "max_pairwise_correlation": round(self.max_pairwise_correlation, 3),
            "most_correlated_symbol": self.most_correlated_symbol,
            "avg_portfolio_correlation": round(self.avg_portfolio_correlation, 3),
            "projected_sector_exposure_pct": round(self.projected_sector_exposure_pct, 2),
            "projected_chain_exposure_pct": round(self.projected_chain_exposure_pct, 2),
            "current_portfolio_btc_beta": round(self.current_portfolio_btc_beta, 3),
            "projected_portfolio_btc_beta": round(self.projected_portfolio_btc_beta, 3),
            "recommended_btc_hedge_usd": round(self.recommended_btc_hedge_usd, 2),
            "pairwise_correlations": {
                k: round(v, 3) for k, v in self.pairwise_correlations.items()
            },
            "warnings": list(self.warnings),
            "reasons": list(self.reasons),
            "summary_en": self.summary_en,
            "summary_bn": self.summary_bn,
        }


class PortfolioCorrelationGuard:
    """Evaluates correlation overlap, sector/chain concentration, and BTC beta."""

    def __init__(
        self,
        *,
        warn_correlation: float = 0.78,
        block_correlation: float = 0.92,
        warn_sector_pct: float = 35.0,
        block_sector_pct: float = 55.0,
        warn_chain_pct: float = 45.0,
        block_chain_pct: float = 65.0,
        target_max_btc_beta: float = 1.65,
    ) -> None:
        self.warn_correlation = warn_correlation
        self.block_correlation = block_correlation
        self.warn_sector_pct = warn_sector_pct
        self.block_sector_pct = block_sector_pct
        self.warn_chain_pct = warn_chain_pct
        self.block_chain_pct = block_chain_pct
        self.target_max_btc_beta = target_max_btc_beta

    def evaluate(
        self,
        *,
        portfolio_equity_usd: float,
        open_positions: list[OpenPositionSnapshot],
        proposed: ProposedTradeSnapshot,
        btc_returns_series: list[float] | None = None,
    ) -> CorrelationGuardReport:
        equity = max(1.0, float(portfolio_equity_usd))
        warnings: list[str] = []
        reasons: list[str] = []
        hard_block = False
        haircut = 1.0

        # 1. Pairwise correlations against open same-direction positions
        pairwise: dict[str, float] = {}
        max_corr = 0.0
        most_corr_sym: str | None = None

        for pos in open_positions:
            if pos.symbol.upper() == proposed.symbol.upper():
                continue
            corr = pearson_correlation(proposed.returns_series, pos.returns_series)
            # Only penalize positive correlation on same-side positions
            effective_corr = corr if pos.side.upper() == proposed.side.upper() else -corr
            pairwise[pos.symbol] = effective_corr
            if effective_corr > max_corr:
                max_corr = effective_corr
                most_corr_sym = pos.symbol

        avg_corr = (sum(pairwise.values()) / len(pairwise)) if pairwise else 0.0

        if max_corr >= self.block_correlation and most_corr_sym is not None:
            hard_block = True
            warnings.append(
                f"Extreme correlation overlap ({max_corr:.2f}) with open position {most_corr_sym}."
            )
        elif max_corr >= self.warn_correlation and most_corr_sym is not None:
            haircut *= 0.60
            warnings.append(
                f"High correlation ({max_corr:.2f}) with {most_corr_sym}: applying 40% size haircut."
            )
        elif open_positions and max_corr <= 0.45:
            reasons.append(f"Good diversification (max correlation {max_corr:.2f}).")

        # 2. Sector & Chain concentration (as % of total portfolio equity)
        sector_key = proposed.sector.strip().lower()
        chain_key = proposed.chain.strip().lower()

        cur_sector_usd = sum(
            max(0.0, p.notional_usd)
            for p in open_positions
            if p.sector.strip().lower() == sector_key
        )
        cur_chain_usd = sum(
            max(0.0, p.notional_usd)
            for p in open_positions
            if p.chain.strip().lower() == chain_key
        )

        proj_sector_pct = ((cur_sector_usd + max(0.0, proposed.notional_usd)) / equity) * 100.0
        proj_chain_pct = ((cur_chain_usd + max(0.0, proposed.notional_usd)) / equity) * 100.0

        if proj_sector_pct > self.block_sector_pct:
            hard_block = True
            warnings.append(
                f"Sector '{proposed.sector}' exposure would hit {proj_sector_pct:.1f}% "
                f"(cap {self.block_sector_pct:.0f}%)."
            )
        elif proj_sector_pct > self.warn_sector_pct:
            haircut *= 0.75
            warnings.append(
                f"Elevated '{proposed.sector}' sector exposure ({proj_sector_pct:.1f}%): 25% haircut."
            )

        if proj_chain_pct > self.block_chain_pct:
            hard_block = True
            warnings.append(
                f"Chain '{proposed.chain}' exposure would hit {proj_chain_pct:.1f}% "
                f"(cap {self.block_chain_pct:.0f}%)."
            )
        elif proj_chain_pct > self.warn_chain_pct:
            haircut *= 0.80
            warnings.append(
                f"Elevated '{proposed.chain}' chain exposure ({proj_chain_pct:.1f}%): 20% haircut."
            )

        # 3. Portfolio BTC-Beta & recommended hedge notional
        btc_series = btc_returns_series or []
        cur_beta_notional = 0.0
        for pos in open_positions:
            sign = 1.0 if pos.side.upper() == "LONG" else -1.0
            beta = compute_beta(pos.returns_series, btc_series) if btc_series else 1.0
            cur_beta_notional += sign * max(0.0, pos.notional_usd) * beta

        prop_sign = 1.0 if proposed.side.upper() == "LONG" else -1.0
        prop_beta = compute_beta(proposed.returns_series, btc_series) if btc_series else 1.0

        current_btc_beta = cur_beta_notional / equity
        projected_btc_beta = (cur_beta_notional + prop_sign * max(0.0, proposed.notional_usd) * prop_beta) / equity

        hedge_usd = 0.0
        if projected_btc_beta > self.target_max_btc_beta:
            excess_beta = projected_btc_beta - self.target_max_btc_beta
            hedge_usd = excess_beta * equity
            haircut *= 0.75
            warnings.append(
                f"Projected portfolio BTC-beta {projected_btc_beta:.2f}x exceeds "
                f"{self.target_max_btc_beta:.2f}x (suggested BTC hedge: ${hedge_usd:,.0f})."
            )

        if hard_block:
            final_mult = 0.0
            approved = False
        else:
            final_mult = round(_clamp(haircut, 0.30, 1.0), 2)
            approved = True

        adjusted_notional = round(max(0.0, proposed.notional_usd) * final_mult, 2)

        status_en = "BLOCKED" if hard_block else ("APPROVED (HAIRCUT)" if final_mult < 1.0 else "APPROVED")
        status_bn = "ব্লকড" if hard_block else ("অনুমোদিত (সাইজ কমানো)" if final_mult < 1.0 else "অনুমোদিত")

        summary_en = (
            f"{proposed.symbol} Correlation Guard: {status_en} | "
            f"Max Corr: {max_corr:.2f} | Sector: {proj_sector_pct:.1f}% | "
            f"BTC-Beta: {projected_btc_beta:.2f}x | Adjusted Size: ${adjusted_notional:,.0f}"
        )
        summary_bn = (
            f"{proposed.symbol} কোরিলেশন গার্ড: {status_bn} | "
            f"সর্বোচ্চ কোরিলেশন: {max_corr:.2f} | সেক্টর এক্সপোজার: {proj_sector_pct:.1f}% | "
            f"BTC-বেটা: {projected_btc_beta:.2f}x | সমন্বিত সাইজ: ${adjusted_notional:,.0f}"
        )

        return CorrelationGuardReport(
            symbol=proposed.symbol,
            approved=approved,
            hard_block=hard_block,
            size_haircut_multiplier=final_mult,
            adjusted_notional_usd=adjusted_notional,
            max_pairwise_correlation=round(max_corr, 3),
            most_correlated_symbol=most_corr_sym,
            avg_portfolio_correlation=round(avg_corr, 3),
            projected_sector_exposure_pct=round(proj_sector_pct, 2),
            projected_chain_exposure_pct=round(proj_chain_pct, 2),
            current_portfolio_btc_beta=round(current_btc_beta, 3),
            projected_portfolio_btc_beta=round(projected_btc_beta, 3),
            recommended_btc_hedge_usd=round(hedge_usd, 2),
            pairwise_correlations=pairwise,
            warnings=warnings,
            reasons=reasons,
            summary_en=summary_en,
            summary_bn=summary_bn,
        )

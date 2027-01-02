"""CEX/DEX Slippage Execution Planner & Cross-Venue Arbitrage Estimator.

Evaluates optimal order routing across CEX orderbooks and DEX AMM pools by
modeling constant-product price impact, trading fees, gas overhead, MEV
sandwich exposure, TWAP slicing, and net cross-venue arbitrage edges.
"""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, Field

VenueType = Literal["CEX", "DEX"]
OrderSide = Literal["BUY", "SELL"]
MevRiskLevel = Literal["LOW", "MEDIUM", "HIGH"]


class VenueQuote(BaseModel):
    """Live price, liquidity/depth, and fee quote from a CEX or DEX venue."""

    venue: str
    venue_type: VenueType
    chain: str = "ethereum"
    price_usd: float = Field(gt=0.0)
    liquidity_usd: float = Field(gt=0.0)
    fee_bps: float = Field(default=30.0, ge=0.0)
    gas_usd: float = Field(default=0.0, ge=0.0)
    spread_bps: float = Field(default=10.0, ge=0.0)


class VenueExecutionEstimate(BaseModel):
    """All-in execution cost, slippage, and MEV risk estimate for one venue."""

    venue: str
    venue_type: VenueType
    chain: str
    quoted_price_usd: float = Field(gt=0.0)
    estimated_slippage_bps: float = Field(ge=0.0)
    fee_bps: float = Field(ge=0.0)
    gas_bps: float = Field(ge=0.0)
    total_cost_bps: float = Field(ge=0.0)
    effective_price_usd: float = Field(gt=0.0)
    net_cost_usd: float = Field(ge=0.0)
    mev_sandwich_risk: MevRiskLevel
    recommended_chunks: int = Field(ge=1, le=5)


class ExecutionPlan(BaseModel):
    """Optimal routing recommendation and cross-venue arbitrage assessment."""

    symbol: str
    side: OrderSide
    order_size_usd: float = Field(gt=0.0)
    best_venue: VenueExecutionEstimate
    all_venues: list[VenueExecutionEstimate] = Field(default_factory=list)
    cross_venue_spread_bps: float = Field(ge=0.0)
    net_arb_edge_bps: float
    arb_opportunity: bool = False
    execution_warning: bool = False
    summary_bn: str
    summary_en: str


class ExecutionAndSlippagePlanner:
    """Models AMM/orderbook slippage, MEV risk, TWAP splits, and CEX/DEX arb edges."""

    def __init__(
        self,
        *,
        max_single_clip_slippage_bps: float = 80.0,
        min_net_arb_bps: float = 35.0,
        high_cost_warning_bps: float = 150.0,
    ) -> None:
        self.max_single_clip_slippage_bps = max_single_clip_slippage_bps
        self.min_net_arb_bps = min_net_arb_bps
        self.high_cost_warning_bps = high_cost_warning_bps

    def estimate_venue(
        self,
        quote: VenueQuote,
        *,
        side: OrderSide,
        order_size_usd: float,
    ) -> VenueExecutionEstimate:
        """Compute all-in slippage, fees, gas, MEV risk, and TWAP chunks for one venue."""
        if order_size_usd <= 0:
            raise ValueError("order_size_usd must be > 0")

        if quote.venue_type == "DEX":
            # Constant-product AMM price impact: reserve ≈ liquidity_usd / 2
            one_side_reserve = max(1.0, quote.liquidity_usd / 2.0)
            impact_frac = order_size_usd / (one_side_reserve + order_size_usd)
            slippage_bps = impact_frac * 10_000.0
        else:
            # CEX orderbook impact: half-spread + linear depth impact
            depth_impact_bps = (order_size_usd / max(1.0, quote.liquidity_usd)) * 100.0
            slippage_bps = (quote.spread_bps / 2.0) + depth_impact_bps

        gas_bps = (quote.gas_usd / order_size_usd) * 10_000.0
        total_cost_bps = slippage_bps + quote.fee_bps + gas_bps
        cost_frac = total_cost_bps / 10_000.0

        if side == "BUY":
            effective_price = quote.price_usd * (1.0 + cost_frac)
        else:
            effective_price = max(1e-12, quote.price_usd * (1.0 - cost_frac))

        if quote.venue_type == "CEX":
            mev_risk: MevRiskLevel = "LOW"
        elif slippage_bps >= 120.0 or (quote.chain.lower() in ("ethereum", "solana") and order_size_usd >= 5_000.0 and slippage_bps >= 50.0):
            mev_risk = "HIGH"
        elif slippage_bps >= 45.0:
            mev_risk = "MEDIUM"
        else:
            mev_risk = "LOW"

        chunks = 1
        if slippage_bps > self.max_single_clip_slippage_bps:
            chunks = min(5, max(2, math.ceil(slippage_bps / self.max_single_clip_slippage_bps)))

        return VenueExecutionEstimate(
            venue=quote.venue.strip().lower(),
            venue_type=quote.venue_type,
            chain=quote.chain.strip().lower(),
            quoted_price_usd=round(quote.price_usd, 8),
            estimated_slippage_bps=round(slippage_bps, 2),
            fee_bps=round(quote.fee_bps, 2),
            gas_bps=round(gas_bps, 2),
            total_cost_bps=round(total_cost_bps, 2),
            effective_price_usd=round(effective_price, 8),
            net_cost_usd=round(order_size_usd * cost_frac, 2),
            mev_sandwich_risk=mev_risk,
            recommended_chunks=chunks,
        )

    def plan(
        self,
        *,
        symbol: str,
        side: OrderSide,
        order_size_usd: float,
        quotes: list[VenueQuote],
    ) -> ExecutionPlan:
        """Select optimal execution venue and detect net CEX/DEX arbitrage opportunities."""
        if not quotes:
            raise ValueError("quotes must contain at least one VenueQuote")
        if order_size_usd <= 0:
            raise ValueError("order_size_usd must be > 0")

        sym = symbol.strip().upper()
        estimates = [
            self.estimate_venue(q, side=side, order_size_usd=order_size_usd)
            for q in quotes
        ]

        if side == "BUY":
            estimates.sort(key=lambda e: e.effective_price_usd)
        else:
            estimates.sort(key=lambda e: e.effective_price_usd, reverse=True)

        best = estimates[0]

        # Cross-venue arbitrage check (buy cheapest quote, sell richest quote)
        buy_estimates = sorted(
            (self.estimate_venue(q, side="BUY", order_size_usd=order_size_usd) for q in quotes),
            key=lambda e: e.effective_price_usd,
        )
        sell_estimates = sorted(
            (self.estimate_venue(q, side="SELL", order_size_usd=order_size_usd) for q in quotes),
            key=lambda e: e.effective_price_usd,
            reverse=True,
        )

        min_quoted = min(q.price_usd for q in quotes)
        max_quoted = max(q.price_usd for q in quotes)
        gross_spread_bps = round(((max_quoted - min_quoted) / min_quoted) * 10_000.0, 2)

        best_buy_eff = buy_estimates[0].effective_price_usd
        best_sell_eff = sell_estimates[0].effective_price_usd
        net_arb_bps = round(((best_sell_eff - best_buy_eff) / best_buy_eff) * 10_000.0, 2)
        arb_opp = len(quotes) >= 2 and net_arb_bps >= self.min_net_arb_bps

        exec_warn = (
            best.total_cost_bps >= self.high_cost_warning_bps
            or best.mev_sandwich_risk == "HIGH"
        )

        chunk_note_en = (
            f" Split into {best.recommended_chunks} TWAP slices."
            if best.recommended_chunks > 1
            else ""
        )
        chunk_note_bn = (
            f" {best.recommended_chunks}টি TWAP স্লাইসে ভাগ করে ট্রেড করুন।"
            if best.recommended_chunks > 1
            else ""
        )

        summary_en = (
            f"{sym} {side} ${order_size_usd:,.0f}: Best venue {best.venue} ({best.venue_type}), "
            f"all-in cost {best.total_cost_bps:.1f} bps (${best.net_cost_usd:.2f}), "
            f"MEV risk {best.mev_sandwich_risk}.{chunk_note_en}"
        )
        summary_bn = (
            f"{sym} {side} ${order_size_usd:,.0f}: সেরা ভেন্যু {best.venue} ({best.venue_type}), "
            f"মোট খরচ {best.total_cost_bps:.1f} bps (${best.net_cost_usd:.2f}), "
            f"MEV ঝুঁকি {best.mev_sandwich_risk}।{chunk_note_bn}"
        )

        return ExecutionPlan(
            symbol=sym,
            side=side,
            order_size_usd=round(order_size_usd, 2),
            best_venue=best,
            all_venues=estimates,
            cross_venue_spread_bps=gross_spread_bps,
            net_arb_edge_bps=net_arb_bps,
            arb_opportunity=arb_opp,
            execution_warning=exec_warn,
            summary_bn=summary_bn,
            summary_en=summary_en,
        )

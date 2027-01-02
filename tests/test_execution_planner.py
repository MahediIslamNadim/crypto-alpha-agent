"""Tests for CEX/DEX ExecutionAndSlippagePlanner and arbitrage detection."""

from __future__ import annotations

import pytest

from crypto_alpha.paper_trade.execution_planner import (
    ExecutionAndSlippagePlanner,
    VenueQuote,
)


def test_routes_to_cheapest_all_in_cex_over_thin_dex() -> None:
    planner = ExecutionAndSlippagePlanner()
    quotes = [
        VenueQuote(
            venue="Uniswap_V3",
            venue_type="DEX",
            chain="ethereum",
            price_usd=1.00,
            liquidity_usd=60_000.0,
            fee_bps=30.0,
            gas_usd=8.0,
        ),
        VenueQuote(
            venue="Binance",
            venue_type="CEX",
            chain="cex",
            price_usd=1.005,
            liquidity_usd=2_500_000.0,
            fee_bps=10.0,
            gas_usd=0.0,
            spread_bps=8.0,
        ),
    ]
    plan = planner.plan(symbol="aero", side="BUY", order_size_usd=3_000.0, quotes=quotes)
    assert plan.symbol == "AERO"
    assert plan.best_venue.venue == "binance"
    assert plan.best_venue.mev_sandwich_risk == "LOW"
    assert plan.best_venue.recommended_chunks == 1
    assert plan.execution_warning is False
    assert "সেরা ভেন্যু binance" in plan.summary_bn


def test_thin_dex_triggers_high_mev_warning_and_twap_slicing() -> None:
    planner = ExecutionAndSlippagePlanner()
    thin_pool = VenueQuote(
        venue="raydium",
        venue_type="DEX",
        chain="solana",
        price_usd=0.50,
        liquidity_usd=40_000.0,
        fee_bps=25.0,
        gas_usd=0.02,
    )
    plan = planner.plan(symbol="MEME", side="BUY", order_size_usd=2_500.0, quotes=[thin_pool])
    assert plan.execution_warning is True
    assert plan.best_venue.mev_sandwich_risk == "HIGH"
    assert plan.best_venue.recommended_chunks >= 2
    assert "TWAP" in plan.summary_bn


def test_cross_venue_arbitrage_dislocation_detected() -> None:
    planner = ExecutionAndSlippagePlanner()
    quotes = [
        VenueQuote(
            venue="aerodrome",
            venue_type="DEX",
            chain="base",
            price_usd=1.00,
            liquidity_usd=2_000_000.0,
            fee_bps=20.0,
            gas_usd=0.05,
        ),
        VenueQuote(
            venue="mexc",
            venue_type="CEX",
            chain="cex",
            price_usd=1.022,
            liquidity_usd=1_000_000.0,
            fee_bps=10.0,
            gas_usd=0.0,
            spread_bps=10.0,
        ),
    ]
    plan = planner.plan(symbol="VIRTUAL", side="BUY", order_size_usd=2_000.0, quotes=quotes)
    assert plan.cross_venue_spread_bps == 220.0
    assert plan.arb_opportunity is True
    assert plan.net_arb_edge_bps >= 150.0


def test_validation_rejects_empty_quotes_or_non_positive_order() -> None:
    planner = ExecutionAndSlippagePlanner()
    with pytest.raises(ValueError, match="at least one"):
        planner.plan(symbol="BTC", side="BUY", order_size_usd=1000.0, quotes=[])
    with pytest.raises(ValueError, match="order_size_usd"):
        planner.plan(
            symbol="BTC",
            side="SELL",
            order_size_usd=0.0,
            quotes=[VenueQuote(venue="binance", venue_type="CEX", price_usd=100.0, liquidity_usd=1e6)],
        )

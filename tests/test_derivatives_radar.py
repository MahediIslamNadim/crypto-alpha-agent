"""Tests for DerivativesRadar perpetual-futures squeeze and long-flush detector."""

from __future__ import annotations

from crypto_alpha.agents.derivatives_radar import (
    DerivativesRadar,
    DerivativesSnapshot,
    parse_binance_funding_and_oi,
)


def test_short_squeeze_setup_and_binance_parser() -> None:
    snap = parse_binance_funding_and_oi(
        symbol="solusdt",
        premium_index={
            "lastFundingRate": "-0.0008",
            "markPrice": "184.50",
            "indexPrice": "185.00",
        },
        open_interest_usd=350_000_000.0,
        oi_change_1h_pct=9.5,
        oi_change_24h_pct=28.0,
        long_short_ratio=0.72,
        spot_price_change_1h_pct=3.8,
    )
    assert snap.symbol == "SOLUSDT"
    assert snap.funding_rate_pct == -0.08
    assert snap.spot_perp_basis_pct < -0.2

    signal = DerivativesRadar().evaluate(snap)
    assert signal.squeeze_type == "SHORT_SQUEEZE"
    assert signal.crowd_bias == "OVERLEVERAGED_SHORT"
    assert signal.squeeze_score >= 90
    assert signal.conviction_boost > 0
    assert "শর্ট স্কুইজ" in signal.summary_bn


def test_overleveraged_long_flush_warning_reduces_conviction() -> None:
    snap = DerivativesSnapshot(
        symbol="PEPEUSDT",
        funding_rate_pct=0.12,
        open_interest_usd=180_000_000.0,
        open_interest_change_1h_pct=11.0,
        long_short_ratio=2.35,
        spot_price_change_1h_pct=-2.4,
    )
    signal = DerivativesRadar().evaluate(snap)
    assert signal.squeeze_type == "LONG_FLUSH"
    assert signal.crowd_bias == "OVERLEVERAGED_LONG"
    assert signal.squeeze_score >= 85
    assert signal.conviction_boost < 0
    assert "লং ফ্লাশ" in signal.summary_bn


def test_low_oi_and_neutral_filtering_in_ranking() -> None:
    radar = DerivativesRadar()
    candidates = [
        DerivativesSnapshot(
            symbol="TINYUSDT",
            funding_rate_pct=-0.10,
            open_interest_usd=1_500_000.0,  # Below $10M floor
            open_interest_change_1h_pct=15.0,
            long_short_ratio=0.60,
        ),
        DerivativesSnapshot(
            symbol="BTCUSDT",
            funding_rate_pct=0.01,
            open_interest_usd=9_000_000_000.0,
            open_interest_change_1h_pct=1.0,
            long_short_ratio=1.05,
        ),
        DerivativesSnapshot(
            symbol="SUIUSDT",
            funding_rate_pct=-0.07,
            open_interest_usd=120_000_000.0,
            open_interest_change_1h_pct=8.0,
            long_short_ratio=0.78,
            spot_price_change_1h_pct=2.5,
        ),
    ]
    ranked = radar.rank_top_squeeze_candidates(candidates, limit=5)
    assert len(ranked) == 1
    assert ranked[0].symbol == "SUIUSDT"
    assert ranked[0].squeeze_type == "SHORT_SQUEEZE"

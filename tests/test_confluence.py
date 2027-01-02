"""Tests for Smart-Money Cluster & Cross-Agent Alpha Confluence Detector."""

from __future__ import annotations

from crypto_alpha.scoring.confluence import (
    ConfluenceDetector,
    ConfluenceInput,
    WalletBuyEvent,
)


def test_confluence_detector_cluster_boost_and_grade_a_plus() -> None:
    now = 1_700_000_000
    detector = ConfluenceDetector(cluster_window_sec=1800, min_cluster_wallets=2)

    result = detector.evaluate(
        ConfluenceInput(
            chain="base",
            symbol="aero",
            base_conviction=74,
            security_score=92,
            cex_volume_spike_x=3.5,
            has_official_catalyst=True,
            tvl_change_24h_pct=22.0,
            wallet_buys=[
                WalletBuyEvent(
                    chain="base",
                    symbol="AERO",
                    wallet_address="0xAAA",
                    usd_value=15_000.0,
                    tier=1,
                    timestamp=now - 300,
                ),
                WalletBuyEvent(
                    chain="base",
                    symbol="AERO",
                    wallet_address="0xBBB",
                    usd_value=12_000.0,
                    tier=2,
                    timestamp=now - 120,
                ),
                # Excluded MEV/CEX router must be ignored.
                WalletBuyEvent(
                    chain="base",
                    symbol="AERO",
                    wallet_address="0xCCC",
                    usd_value=500_000.0,
                    tier=1,
                    timestamp=now - 60,
                    is_excluded=True,
                ),
                # Stale buy outside 30m window must be ignored.
                WalletBuyEvent(
                    chain="base",
                    symbol="AERO",
                    wallet_address="0xDDD",
                    usd_value=50_000.0,
                    tier=1,
                    timestamp=now - 5000,
                ),
            ],
        ),
        now=now,
    )

    assert not result.vetoed
    assert result.distinct_smart_wallets == 2
    assert result.tier1_wallets == 1
    assert result.cluster_usd_total == 27_000.0
    assert result.bonus_points == 20  # Capped at +20
    assert result.final_conviction == 94
    assert result.grade == "A+"
    assert "smart_money_cluster" in result.signals_matched
    assert "tier1_wallet_confirmation" in result.signals_matched
    assert "official_catalyst" in result.signals_matched
    assert "AERO" in result.summary_bn


def test_confluence_detector_hard_security_veto() -> None:
    detector = ConfluenceDetector()

    honeypot = detector.evaluate(
        ConfluenceInput(
            chain="solana",
            symbol="SCAM",
            base_conviction=88,
            security_score=95,
            is_honeypot=True,
            has_official_catalyst=True,
        )
    )
    assert honeypot.vetoed is True
    assert honeypot.final_conviction == 0
    assert honeypot.grade == "REJECT"

    low_sec = detector.evaluate(
        ConfluenceInput(
            chain="bsc",
            symbol="RUG",
            base_conviction=85,
            security_score=35,
            is_honeypot=False,
        )
    )
    assert low_sec.vetoed is True
    assert low_sec.grade == "REJECT"

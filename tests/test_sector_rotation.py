"""Tests for Narrative Sector Rotation & Relative Strength Leader Engine."""

from __future__ import annotations

import pytest

from crypto_alpha.scoring.sector_rotation import (
    SectorRotationEngine,
    TokenMarketSnapshot,
)


def test_sector_rotation_ranks_hot_narrative_and_finds_catchup_laggard() -> None:
    engine = SectorRotationEngine()
    snapshots = [
        # Hot AI_AGENTS sector
        TokenMarketSnapshot(
            symbol="virtual",
            chain="base",
            sector="ai agents",
            price_change_24h_pct=24.0,
            price_change_7d_pct=48.0,
            volume_24h_usd=80_000_000,
            volume_change_24h_pct=140.0,
            liquidity_usd=5_000_000,
        ),
        TokenMarketSnapshot(
            symbol="aixbt",
            chain="base",
            sector="AI_AGENTS",
            price_change_24h_pct=4.5,
            price_change_7d_pct=12.0,
            volume_24h_usd=25_000_000,
            volume_change_24h_pct=85.0,
            liquidity_usd=1_500_000,
        ),
        # Illiquid micro-cap in hot sector should be excluded from picks (< $25K LP)
        TokenMarketSnapshot(
            symbol="microai",
            chain="base",
            sector="AI_AGENTS",
            price_change_24h_pct=3.0,
            volume_24h_usd=50_000,
            volume_change_24h_pct=200.0,
            liquidity_usd=8_000,
        ),
        # Bleeding GAMING sector
        TokenMarketSnapshot(
            symbol="gala",
            chain="ethereum",
            sector="GAMING",
            price_change_24h_pct=-9.5,
            price_change_7d_pct=-18.0,
            volume_24h_usd=15_000_000,
            volume_change_24h_pct=-25.0,
            liquidity_usd=4_000_000,
        ),
        TokenMarketSnapshot(
            symbol="imx",
            chain="ethereum",
            sector="gaming",
            price_change_24h_pct=-7.0,
            price_change_7d_pct=-12.0,
            volume_24h_usd=10_000_000,
            volume_change_24h_pct=-15.0,
            liquidity_usd=6_000_000,
        ),
    ]

    report = engine.analyze(snapshots, btc_return_24h_pct=1.0)
    assert report.hottest_sector == "AI_AGENTS"
    assert report.coldest_sector == "GAMING"
    assert report.sectors[0].regime == "LEADING"
    assert report.sectors[-1].regime == "BLEEDING"
    assert report.sectors[0].leader_symbol == "VIRTUAL"
    assert "ক্যাপিটাল রোটেশন" in report.summary_bn

    pick_map = {(p.symbol, p.role): p for p in report.alpha_picks}
    assert ("VIRTUAL", "SECTOR_LEADER") in pick_map
    assert ("AIXBT", "CATCHUP_LAGGARD") in pick_map
    assert all(p.symbol != "MICROAI" for p in report.alpha_picks)

    assert engine.get_token_sector_boost(report, "ai agents") == 10
    assert engine.get_token_sector_boost(report, "gaming") == -10
    assert engine.get_token_sector_boost(report, "unknown_sector") == 0


def test_sector_rotation_empty_snapshots_raises() -> None:
    engine = SectorRotationEngine()
    with pytest.raises(ValueError, match="at least one"):
        engine.analyze([])

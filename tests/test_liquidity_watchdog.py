"""Tests for post-entry LiquidityWatchdog LP drain and stealth-dump detection."""

from __future__ import annotations

from crypto_alpha.agents.liquidity_watchdog import (
    LiquidityWatchdog,
    PoolLiquiditySnapshot,
    WatchdogConfig,
)


def test_healthy_pool_stays_safe() -> None:
    dog = LiquidityWatchdog()
    s1 = dog.evaluate_snapshot(
        PoolLiquiditySnapshot(
            chain="base",
            symbol="AERO",
            token_address="0x1111",
            price_usd=1.20,
            liquidity_usd=250_000.0,
            fdv_usd=5_000_000.0,
            buy_volume_15m_usd=40_000.0,
            sell_volume_15m_usd=25_000.0,
            timestamp=1000,
        )
    )
    assert s1.severity == "SAFE"
    assert s1.recommended_action == "HOLD"

    s2 = dog.evaluate_snapshot(
        PoolLiquiditySnapshot(
            chain="base",
            symbol="AERO",
            token_address="0x1111",
            price_usd=1.26,
            liquidity_usd=260_000.0,
            fdv_usd=5_200_000.0,
            buy_volume_15m_usd=50_000.0,
            sell_volume_15m_usd=30_000.0,
            timestamp=1300,
        )
    )
    assert s2.severity == "SAFE"
    assert s2.lp_change_pct == 4.0
    assert s2.rug_risk_score == 0


def test_severe_lp_drain_and_whale_exit_triggers_emergency_exit() -> None:
    dog = LiquidityWatchdog(WatchdogConfig(min_liquidity_floor_usd=25_000.0))
    dog.evaluate_snapshot(
        PoolLiquiditySnapshot(
            chain="solana",
            symbol="RUGX",
            token_address="So111111",
            price_usd=0.05,
            liquidity_usd=120_000.0,
            fdv_usd=3_000_000.0,
            buy_volume_15m_usd=20_000.0,
            sell_volume_15m_usd=15_000.0,
            timestamp=2000,
        )
    )

    alert = dog.evaluate_snapshot(
        PoolLiquiditySnapshot(
            chain="solana",
            symbol="RUGX",
            token_address="So111111",
            price_usd=0.032,
            liquidity_usd=18_000.0,
            fdv_usd=2_000_000.0,
            buy_volume_15m_usd=5_000.0,
            sell_volume_15m_usd=30_000.0,
            smart_wallets_exiting=3,
            timestamp=2400,
        )
    )
    assert alert.severity == "EMERGENCY_EXIT"
    assert alert.recommended_action == "EXIT_NOW"
    assert alert.rug_risk_score == 100
    assert alert.lp_change_pct == -85.0
    assert alert.sell_to_buy_ratio == 6.0
    assert "রাগ-রিস্ক" in alert.alert_bn
    assert len(alert.reasons) >= 4


def test_moderate_lp_withdrawal_and_sell_imbalance_triggers_warning() -> None:
    dog = LiquidityWatchdog()
    dog.evaluate_snapshot(
        PoolLiquiditySnapshot(
            chain="bsc",
            symbol="MEME",
            token_address="0x2222",
            price_usd=0.10,
            liquidity_usd=100_000.0,
            timestamp=3000,
        )
    )
    warn = dog.evaluate_snapshot(
        PoolLiquiditySnapshot(
            chain="bsc",
            symbol="MEME",
            token_address="0x2222",
            price_usd=0.095,
            liquidity_usd=80_000.0,
            buy_volume_15m_usd=10_000.0,
            sell_volume_15m_usd=35_000.0,
            timestamp=3600,
        )
    )
    assert warn.severity == "WARNING"
    assert warn.recommended_action == "TIGHTEN_STOP"
    assert 30 <= warn.rug_risk_score < 65

    dog.clear_token("bsc", "0x2222")
    fresh = dog.evaluate_snapshot(
        PoolLiquiditySnapshot(
            chain="bsc",
            symbol="MEME",
            token_address="0x2222",
            price_usd=0.095,
            liquidity_usd=80_000.0,
            timestamp=3900,
        )
    )
    assert fresh.severity == "SAFE"
    assert fresh.lp_change_pct == 0.0

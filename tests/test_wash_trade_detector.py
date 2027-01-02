"""Tests for WashTradeAndBundleDetector forensics."""

from __future__ import annotations

from crypto_alpha.agents.wash_trade_detector import (
    OnChainTradeEvent,
    WashTradeAndBundleDetector,
)


def test_organic_diverse_flow_passes_cleanly() -> None:
    detector = WashTradeAndBundleDetector()
    trades = [
        OnChainTradeEvent(
            tx_hash=f"0xtx{i}",
            block_number=100 + i * 4,
            timestamp=1_750_000_000.0 + i * 45,
            wallet=f"0xwallet_{i}",
            side="BUY" if i % 3 != 0 else "SELL",
            amount_usd=250.0 + i * 175.0,
            token_pct_of_supply=0.25,
        )
        for i in range(12)
    ]
    report = detector.analyze(symbol="aero", chain="Base", trades=trades, launch_block=10)
    assert report.symbol == "AERO"
    assert report.chain == "base"
    assert report.verdict == "ORGANIC"
    assert report.hard_block is False
    assert report.conviction_penalty == 0
    assert report.wash_volume_pct == 0.0
    assert "অর্গানিক" in report.summary_bn


def test_ping_pong_wash_trading_triggers_hard_block() -> None:
    detector = WashTradeAndBundleDetector()
    ts = 1_750_000_000.0
    trades: list[OnChainTradeEvent] = []
    # Two wash wallets flipping $5,000 back and forth 5 times each within 60s
    for i in range(5):
        for w in ("0xwashA", "0xwashB"):
            trades.append(
                OnChainTradeEvent(
                    tx_hash=f"buy_{w}_{i}",
                    block_number=500 + i * 5,
                    timestamp=ts + i * 120,
                    wallet=w,
                    side="BUY",
                    amount_usd=5000.0,
                )
            )
            trades.append(
                OnChainTradeEvent(
                    tx_hash=f"sell_{w}_{i}",
                    block_number=501 + i * 5,
                    timestamp=ts + i * 120 + 30,
                    wallet=w,
                    side="SELL",
                    amount_usd=5000.0,
                )
            )
    report = detector.analyze(symbol="FAKEVOL", chain="solana", trades=trades, launch_block=100)
    assert report.verdict == "MANIPULATED"
    assert report.hard_block is True
    assert report.wash_volume_pct >= 90.0
    assert report.conviction_penalty <= -20
    assert report.unique_trader_ratio < 0.25


def test_same_block_snipe_bundle_and_sybil_funder_detected() -> None:
    detector = WashTradeAndBundleDetector()
    ts = 1_750_000_000.0
    trades = [
        OnChainTradeEvent(
            tx_hash=f"snipe_{i}",
            block_number=1000 + (i % 2),
            timestamp=ts + i,
            wallet=f"0xsniper_{i}",
            side="BUY",
            amount_usd=2000.0 + i * 100.0,
            token_pct_of_supply=5.5,
            funder_wallet="0xmaster_deployer_funder",
        )
        for i in range(6)
    ]
    report = detector.analyze(
        symbol="RUGBUN",
        chain="solana",
        trades=trades,
        launch_block=1000,
    )
    assert report.verdict == "BUNDLE_TRAP"
    assert report.hard_block is True
    assert report.snipe_bundle_wallets == 6
    assert report.snipe_bundle_supply_pct == 33.0
    assert report.common_funder_clusters == 1
    assert "BUNDLE_TRAP" in report.summary_bn


def test_empty_trades_returns_safe_default() -> None:
    detector = WashTradeAndBundleDetector()
    report = detector.analyze(symbol="NEW", chain="base", trades=[])
    assert report.verdict == "ORGANIC"
    assert report.total_trades == 0
    assert report.hard_block is False

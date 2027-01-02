"""Unit tests for ExchangeFlowAnalyzer."""

from __future__ import annotations

from crypto_alpha.agents.exchange_flow import (
    ExchangeFlowAnalyzer,
    ExchangeTransferEvent,
)


def test_supply_shock_accumulation_boosts_conviction() -> None:
    analyzer = ExchangeFlowAnalyzer()
    transfers = [
        ExchangeTransferEvent(
            tx_hash="0x1",
            from_address="0xbinance",
            to_address="0xwhale1",
            amount_usd=900_000,
            timestamp_sec=1_700_000_000,
            from_label="Binance Hot Wallet 14",
            to_label="smart_whale_1",
        ),
        ExchangeTransferEvent(
            tx_hash="0x2",
            from_address="0xcoinbase",
            to_address="0xwhale2",
            amount_usd=800_000,
            timestamp_sec=1_700_000_100,
            from_label="Coinbase Prime",
            to_label="smart_whale_2",
        ),
        ExchangeTransferEvent(
            tx_hash="0x3",
            from_address="0xokx",
            to_address="0xwhale3",
            amount_usd=700_000,
            timestamp_sec=1_700_000_200,
            from_label="OKX Hot",
            to_label="smart_whale_3",
        ),
    ]
    report = analyzer.analyze(
        symbol="ARB",
        transfers=transfers,
        volume_24h_usd=50_000_000,
        exchange_reserve_usd=80_000_000,
    )

    assert report.regime == "SUPPLY_SHOCK_ACCUMULATION"
    assert report.hard_block is False
    assert report.conviction_delta == 12
    assert report.unique_withdrawers == 3
    assert report.netflow_usd == -2_400_000
    assert "এক্সচেঞ্জ ফ্লো" in report.summary_bn
    assert report.to_dict()["regime"] == "SUPPLY_SHOCK_ACCUMULATION"


def test_cex_to_cex_internal_shuffles_are_filtered_out() -> None:
    analyzer = ExchangeFlowAnalyzer()
    transfers = [
        ExchangeTransferEvent(
            tx_hash="0xinternal",
            from_address="0xbin1",
            to_address="0xbin2",
            amount_usd=25_000_000,
            timestamp_sec=1_700_000_000,
            from_label="Binance Hot 1",
            to_label="Binance Cold Storage",
        )
    ]
    report = analyzer.analyze(
        symbol="ETH",
        transfers=transfers,
        volume_24h_usd=100_000_000,
    )

    assert report.regime == "BALANCED"
    assert report.hard_block is False
    assert report.total_inflow_usd == 0.0
    assert report.total_outflow_usd == 0.0
    assert report.ignored_internal_usd == 25_000_000.0
    assert report.conviction_delta == 0


def test_insider_treasury_cex_deposit_triggers_hard_block() -> None:
    analyzer = ExchangeFlowAnalyzer()
    transfers = [
        ExchangeTransferEvent(
            tx_hash="0xdump",
            from_address="0xtreasury",
            to_address="0xbinance_dep",
            amount_usd=1_500_000,
            timestamp_sec=1_700_000_000,
            from_label="Project Team Treasury Multisig",
            to_label="Binance Deposit",
        )
    ]
    report = analyzer.analyze(
        symbol="XYZ",
        transfers=transfers,
        volume_24h_usd=60_000_000,
    )

    assert report.regime == "WHALE_DUMP_IMMINENT"
    assert report.hard_block is True
    assert report.insider_inflow_usd == 1_500_000.0
    assert report.conviction_delta == -20
    assert "হার্ড ব্লক" in report.summary_bn


def test_heavy_whale_inflow_relative_to_volume_triggers_hard_block() -> None:
    analyzer = ExchangeFlowAnalyzer()
    transfers = [
        ExchangeTransferEvent(
            tx_hash="0xw1",
            from_address="0xwhale_a",
            to_address="0xbybit",
            amount_usd=1_200_000,
            timestamp_sec=1_700_000_000,
            from_label="early_whale",
            to_label="Bybit Hot Wallet",
        )
    ]
    report = analyzer.analyze(
        symbol="MIDCAP",
        transfers=transfers,
        volume_24h_usd=15_000_000,
    )

    assert report.regime == "WHALE_DUMP_IMMINENT"
    assert report.hard_block is True
    assert report.netflow_to_volume_pct == 8.0
    assert report.conviction_delta == -20

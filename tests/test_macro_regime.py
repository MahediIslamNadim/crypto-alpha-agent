"""Unit tests for MacroRegimeMonitor and DefiLlama stablecoin parser."""

from __future__ import annotations

from crypto_alpha.agents.macro_regime import (
    MacroMarketInputs,
    MacroRegimeMonitor,
    StablecoinSupplySnapshot,
    parse_defillama_stablecoins,
)


def _sample_expanding_stablecoins() -> list[StablecoinSupplySnapshot]:
    return [
        StablecoinSupplySnapshot(
            symbol="USDT",
            supply_usd=142_000_000_000,
            supply_7d_ago_usd=140_000_000_000,
            supply_30d_ago_usd=136_000_000_000,
        ),
        StablecoinSupplySnapshot(
            symbol="USDC",
            supply_usd=52_000_000_000,
            supply_7d_ago_usd=50_800_000_000,
            supply_30d_ago_usd=48_500_000_000,
        ),
    ]


def test_risk_on_altseason_regime() -> None:
    monitor = MacroRegimeMonitor()
    report = monitor.evaluate(
        MacroMarketInputs(
            stablecoins=_sample_expanding_stablecoins(),
            btc_price_usd=98_500.0,
            btc_change_7d_pct=6.5,
            btc_dominance_pct=53.2,
            btc_dominance_change_7d_pp=-1.6,
            eth_btc_change_7d_pct=5.4,
            fear_and_greed_index=68,
            total_mcap_change_7d_pct=9.2,
        )
    )

    assert report.regime == "RISK_ON_ALTSEASON"
    assert report.macro_score >= 78.0
    assert report.altseason_score >= 75.0
    assert report.position_size_multiplier == 1.2
    assert report.alt_conviction_delta == 10
    assert not report.euphoria_warning
    assert "ম্যাক্রো রেজিম" in report.summary_bn
    assert report.to_dict()["regime"] == "RISK_ON_ALTSEASON"


def test_risk_on_extreme_greed_caps_sizing() -> None:
    monitor = MacroRegimeMonitor()
    report = monitor.evaluate(
        MacroMarketInputs(
            stablecoins=_sample_expanding_stablecoins(),
            btc_price_usd=112_000.0,
            btc_change_7d_pct=11.0,
            btc_dominance_pct=52.0,
            btc_dominance_change_7d_pp=-1.2,
            eth_btc_change_7d_pct=4.0,
            fear_and_greed_index=88,
            total_mcap_change_7d_pct=13.5,
        )
    )

    assert report.regime == "RISK_ON_ALTSEASON"
    assert report.euphoria_warning is True
    assert report.position_size_multiplier == 0.9
    assert report.alt_conviction_delta == 6
    assert any("Extreme Greed" in w for w in report.warnings)


def test_btc_led_bull_with_dominance_drain() -> None:
    monitor = MacroRegimeMonitor()
    report = monitor.evaluate(
        MacroMarketInputs(
            stablecoins=_sample_expanding_stablecoins(),
            btc_price_usd=95_000.0,
            btc_change_7d_pct=7.2,
            btc_dominance_pct=61.5,
            btc_dominance_change_7d_pp=1.8,
            eth_btc_change_7d_pct=-4.2,
            fear_and_greed_index=64,
            total_mcap_change_7d_pct=5.5,
        )
    )

    assert report.regime == "BTC_LED_BULL"
    assert report.btc_conviction_delta == 8
    assert report.alt_conviction_delta == -2
    assert any("vampire drain" in w for w in report.warnings)


def test_risk_off_defensive_on_stablecoin_burns() -> None:
    monitor = MacroRegimeMonitor()
    shrinking = [
        StablecoinSupplySnapshot(
            symbol="USDT",
            supply_usd=135_000_000_000,
            supply_7d_ago_usd=137_500_000_000,
            supply_30d_ago_usd=140_000_000_000,
        ),
        StablecoinSupplySnapshot(
            symbol="USDC",
            supply_usd=48_000_000_000,
            supply_7d_ago_usd=49_000_000_000,
            supply_30d_ago_usd=50_000_000_000,
        ),
    ]
    report = monitor.evaluate(
        MacroMarketInputs(
            stablecoins=shrinking,
            btc_price_usd=78_000.0,
            btc_change_7d_pct=-9.5,
            btc_dominance_pct=59.0,
            btc_dominance_change_7d_pp=1.1,
            eth_btc_change_7d_pct=-5.0,
            fear_and_greed_index=28,
            total_mcap_change_7d_pct=-11.2,
        )
    )

    assert report.regime == "RISK_OFF_DEFENSIVE"
    assert report.position_size_multiplier == 0.25
    assert report.alt_conviction_delta == -15
    assert report.btc_conviction_delta == -8
    assert report.stablecoin_net_flow_7d_usd < 0


def test_capitulation_contrarian_with_dry_powder_inflows() -> None:
    monitor = MacroRegimeMonitor()
    report = monitor.evaluate(
        MacroMarketInputs(
            stablecoins=_sample_expanding_stablecoins(),
            btc_price_usd=74_000.0,
            btc_change_7d_pct=-10.5,
            btc_dominance_pct=58.0,
            btc_dominance_change_7d_pp=0.9,
            eth_btc_change_7d_pct=-3.5,
            fear_and_greed_index=14,
            total_mcap_change_7d_pct=-12.0,
        )
    )

    assert report.regime == "CAPITULATION_CONTRARIAN"
    assert report.contrarian_alert is True
    assert report.position_size_multiplier == 0.6
    assert report.btc_conviction_delta == 5
    assert report.alt_conviction_delta == -6


def test_parse_defillama_stablecoins_filters_and_normalizes() -> None:
    payload = {
        "peggedAssets": [
            {
                "symbol": "USDT",
                "circulating": {"peggedUSD": 140_000_000_000},
                "circulatingPrevWeek": {"peggedUSD": 139_000_000_000},
                "circulatingPrevMonth": {"peggedUSD": 135_000_000_000},
            },
            {
                "symbol": "OBSCUREUSD",
                "circulating": {"peggedUSD": 10_000_000},
                "circulatingPrevWeek": {"peggedUSD": 9_000_000},
                "circulatingPrevMonth": {"peggedUSD": 8_000_000},
            },
            {
                "symbol": "USDC",
                "circulating": {"peggedUSD": 50_000_000_000},
                "circulatingPrevWeek": {"peggedUSD": 49_500_000_000},
                "circulatingPrevMonth": {"peggedUSD": 48_000_000_000},
            },
            {
                "symbol": "DAI",
                "circulating": {"peggedUSD": 0},
            },
        ]
    }
    snaps = parse_defillama_stablecoins(payload)
    assert [s.symbol for s in snaps] == ["USDT", "USDC"]
    assert snaps[0].net_flow_7d_usd == 1_000_000_000
    assert snaps[1].net_flow_30d_usd == 2_000_000_000

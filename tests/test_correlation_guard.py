"""Unit tests for PortfolioCorrelationGuard."""

from __future__ import annotations

from crypto_alpha.paper_trade.correlation_guard import (
    OpenPositionSnapshot,
    PortfolioCorrelationGuard,
    ProposedTradeSnapshot,
    compute_beta,
    pearson_correlation,
)


def test_pearson_and_beta_math() -> None:
    btc = [1.0, -2.0, 3.0, 0.5, -1.5, 2.5]
    high_beta = [2.0, -4.0, 6.0, 1.0, -3.0, 5.0]
    assert pearson_correlation(btc, high_beta) > 0.99
    assert abs(compute_beta(high_beta, btc) - 2.0) < 1e-6


def test_diversified_trade_is_approved_full_size() -> None:
    guard = PortfolioCorrelationGuard()
    btc = [1.0, -1.2, 0.8, 1.5, -0.7, 0.9]
    open_pos = [
        OpenPositionSnapshot(
            symbol="SOL",
            chain="solana",
            sector="L1",
            notional_usd=1_500.0,
            returns_series=[2.0, -2.5, 1.4, 2.8, -1.2, 1.6],
        )
    ]
    proposed = ProposedTradeSnapshot(
        symbol="ONDO",
        chain="ethereum",
        sector="RWA",
        notional_usd=1_000.0,
        returns_series=[-0.5, 1.8, 0.2, -0.4, 1.5, 0.1],
    )
    report = guard.evaluate(
        portfolio_equity_usd=10_000.0,
        open_positions=open_pos,
        proposed=proposed,
        btc_returns_series=btc,
    )

    assert report.approved is True
    assert report.hard_block is False
    assert report.size_haircut_multiplier == 1.0
    assert report.adjusted_notional_usd == 1_000.0
    assert "অনুমোদিত" in report.summary_bn
    assert report.to_dict()["approved"] is True


def test_extreme_correlation_hard_blocks_duplicate_beta_trade() -> None:
    guard = PortfolioCorrelationGuard()
    open_pos = [
        OpenPositionSnapshot(
            symbol="WIF",
            chain="solana",
            sector="Meme",
            notional_usd=2_000.0,
            returns_series=[5.0, -3.0, 8.0, 2.0, -6.0, 4.0],
        )
    ]
    proposed = ProposedTradeSnapshot(
        symbol="BONK",
        chain="solana",
        sector="Meme",
        notional_usd=1_500.0,
        returns_series=[5.2, -2.9, 8.1, 2.1, -5.8, 4.1],
    )
    report = guard.evaluate(
        portfolio_equity_usd=10_000.0,
        open_positions=open_pos,
        proposed=proposed,
    )

    assert report.approved is False
    assert report.hard_block is True
    assert report.size_haircut_multiplier == 0.0
    assert report.adjusted_notional_usd == 0.0
    assert report.most_correlated_symbol == "WIF"
    assert "ব্লকড" in report.summary_bn


def test_high_sector_concentration_and_btc_beta_triggers_hedge_and_haircut() -> None:
    guard = PortfolioCorrelationGuard(
        warn_sector_pct=35.0,
        block_sector_pct=60.0,
        target_max_btc_beta=1.5,
    )
    btc = [1.0, -2.0, 3.0, -1.0, 2.0, 1.5]
    open_pos = [
        OpenPositionSnapshot(
            symbol="FET",
            chain="ethereum",
            sector="AI",
            notional_usd=3_000.0,
            returns_series=[2.2, -4.1, 6.2, -1.9, 4.0, 3.1],
        ),
        OpenPositionSnapshot(
            symbol="RNDR",
            chain="solana",
            sector="DePIN",
            notional_usd=4_500.0,
            returns_series=[1.8, -3.5, 5.1, -2.1, 3.6, 2.4],
        ),
    ]
    proposed = ProposedTradeSnapshot(
        symbol="TAO",
        chain="bittensor",
        sector="AI",
        notional_usd=2_000.0,
        returns_series=[0.5, -3.0, 4.5, 1.0, 2.5, 3.0],
    )
    report = guard.evaluate(
        portfolio_equity_usd=10_000.0,
        open_positions=open_pos,
        proposed=proposed,
        btc_returns_series=btc,
    )

    assert report.approved is True
    assert report.projected_sector_exposure_pct == 50.0
    assert report.projected_portfolio_btc_beta > 1.5
    assert report.recommended_btc_hedge_usd > 0.0
    assert report.size_haircut_multiplier < 1.0
    assert report.adjusted_notional_usd < 2_000.0

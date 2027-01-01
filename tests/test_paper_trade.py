"""Tests for Step 12: Paper-Trading Sandbox, Backtester, and VPS updater script."""

from __future__ import annotations

from pathlib import Path

import pytest

from crypto_alpha.paper_trade.simulator import PaperTradeConfig, PaperTradingSimulator
from crypto_alpha.storage.db import Database


@pytest.mark.asyncio
async def test_paper_trade_trailing_stop_tp_and_backtest_report(tmp_path: Path) -> None:
    cfg = PaperTradeConfig(
        starting_equity_usd=10_000.0,
        position_size_usd=1_000.0,
        min_conviction_score=85,
        stop_loss_pct=10.0,
        trailing_stop_pct=5.0,
        take_profit_pct=25.0,
        max_open_positions=2,
    )
    async with Database(tmp_path / "paper.db") as db:
        sim = PaperTradingSimulator(db, config=cfg)

        # Low-conviction signal must be skipped.
        skipped = await sim.maybe_open_position(
            chain="base",
            symbol="LOW",
            entry_price=1.0,
            conviction_score=70,
            verdict="WATCH",
        )
        assert skipped is None

        # Grade A+ trade #1: ratchets trailing stop upward, exits at trailing stop with profit.
        t1 = await sim.maybe_open_position(
            chain="base",
            symbol="AERO",
            entry_price=1.00,
            conviction_score=92,
            verdict="BUY_ALPHA",
            timestamp=1_700_000_000,
        )
        assert t1 is not None

        # Duplicate open position on same chain/symbol is blocked.
        dup = await sim.maybe_open_position(
            chain="base",
            symbol="AERO",
            entry_price=1.05,
            conviction_score=95,
            verdict="BUY_ALPHA",
        )
        assert dup is None

        # Move price up to 1.20 -> trailing stop ratchets to 1.14 (above entry).
        res = await sim.update_price(
            chain="base",
            symbol="AERO",
            current_price=1.20,
            timestamp=1_700_000_600,
        )
        assert res[0].status == "OPEN"
        assert res[0].stop_loss_price == pytest.approx(1.14)

        # Pullback to 1.13 triggers TRAILING_STOP exit (+13% = +$130).
        res = await sim.update_price(
            chain="base",
            symbol="AERO",
            current_price=1.13,
            timestamp=1_700_001_200,
        )
        assert res[0].status == "CLOSED"
        assert res[0].exit_reason == "TRAILING_STOP"
        assert res[0].pnl_usd == pytest.approx(130.0)

        # Grade A+ trade #2: hits initial stop loss (-10% = -$100).
        t2 = await sim.maybe_open_position(
            chain="solana",
            symbol="JUP",
            entry_price=2.00,
            conviction_score=88,
            verdict="GRADE_A_PLUS",
            timestamp=1_700_002_000,
        )
        assert t2 is not None
        res2 = await sim.update_price(
            chain="solana",
            symbol="JUP",
            current_price=1.80,
            timestamp=1_700_002_600,
        )
        assert res2[0].status == "CLOSED"
        assert res2[0].exit_reason == "STOP_LOSS"
        assert res2[0].pnl_usd == pytest.approx(-100.0)

        # Grade A+ trade #3: hits take profit (+25% = +$250).
        t3 = await sim.maybe_open_position(
            chain="ethereum",
            symbol="PENDLE",
            entry_price=4.00,
            conviction_score=90,
            verdict="BUY_ALPHA",
            timestamp=1_700_003_000,
        )
        assert t3 is not None
        res3 = await sim.update_price(
            chain="ethereum",
            symbol="PENDLE",
            current_price=5.00,
            timestamp=1_700_003_600,
        )
        assert res3[0].status == "CLOSED"
        assert res3[0].exit_reason == "TAKE_PROFIT"
        assert res3[0].pnl_usd == pytest.approx(250.0)

        report = await sim.compute_backtest_report()
        assert report.closed_trades == 3
        assert report.winning_trades == 2
        assert report.losing_trades == 1
        assert report.win_rate_pct == pytest.approx(66.67, abs=0.01)
        assert report.gross_profit_usd == pytest.approx(380.0)
        assert report.gross_loss_usd == pytest.approx(100.0)
        assert report.profit_factor == pytest.approx(3.8)
        assert report.ending_equity_usd == pytest.approx(10_280.0)
        assert report.max_drawdown_pct < 0
        assert len(report.equity_curve) == 3

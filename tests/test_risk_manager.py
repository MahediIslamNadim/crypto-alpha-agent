"""Tests for PortfolioRiskManager (Half-Kelly, volatility scaling, drawdown guard) & API."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from crypto_alpha.api.server import create_app
from crypto_alpha.paper_trade import (
    OpenPositionExposure,
    PaperTradingSimulator,
    PortfolioRiskManager,
    PositionSizingRequest,
    RiskLimits,
)
from crypto_alpha.storage.db import Database

if TYPE_CHECKING:
    from pathlib import Path


def test_half_kelly_and_volatility_scaling_sizing() -> None:
    mgr = PortfolioRiskManager(
        RiskLimits(
            max_risk_per_trade_pct=2.0,
            max_position_pct=15.0,
            kelly_fraction=0.5,
            target_volatility_pct=10.0,
        )
    )
    # 10% SL, 30% TP -> R:R = 3.0, win_rate = 55% -> raw Kelly = 0.55 - 0.45/3 = 0.40 (Half = 20%)
    # Capped by max_position_pct (15% of 10k = $1500), then scaled 0.5x for 20% volatility -> $750
    decision = mgr.evaluate(
        PositionSizingRequest(
            equity_usd=10_000.0,
            chain="solana",
            symbol="SOL",
            entry_price=100.0,
            stop_loss_price=90.0,
            take_profit_price=130.0,
            win_rate_pct=55.0,
            volatility_24h_pct=20.0,
        )
    )
    assert decision.approved is True
    assert decision.reward_risk_ratio == 3.0
    assert decision.volatility_scale == 0.5
    assert decision.recommended_size_usd == 750.0
    assert decision.recommended_qty == 7.5
    assert decision.risk_amount_usd == 75.0


def test_drawdown_breaker_duplicate_and_negative_expectancy_blocks() -> None:
    mgr = PortfolioRiskManager(RiskLimits(daily_drawdown_halt_pct=5.0, max_chain_exposure_pct=20.0))

    halted = mgr.evaluate(
        PositionSizingRequest(
            equity_usd=10_000.0,
            chain="base",
            symbol="AERO",
            entry_price=1.0,
            stop_loss_price=0.92,
            take_profit_price=1.24,
            win_rate_pct=60.0,
            realized_pnl_24h_usd=-550.0,
        )
    )
    assert halted.approved is False
    assert any("drawdown" in msg.lower() for msg in halted.blocked_by)

    dup_and_capped = mgr.evaluate(
        PositionSizingRequest(
            equity_usd=10_000.0,
            chain="base",
            symbol="AERO",
            entry_price=1.0,
            stop_loss_price=0.92,
            take_profit_price=1.24,
            win_rate_pct=60.0,
            open_positions=[
                OpenPositionExposure(chain="base", symbol="AERO", position_size_usd=2_000.0)
            ],
        )
    )
    assert dup_and_capped.approved is False
    assert len(dup_and_capped.blocked_by) >= 2

    neg_ev = mgr.evaluate(
        PositionSizingRequest(
            equity_usd=10_000.0,
            chain="bsc",
            symbol="CAKE",
            entry_price=2.0,
            stop_loss_price=1.8,
            take_profit_price=2.3,
            win_rate_pct=25.0,
        )
    )
    assert neg_ev.approved is False
    assert any("kelly" in msg.lower() for msg in neg_ev.blocked_by)


@pytest.mark.asyncio
async def test_risk_size_position_api_reads_live_open_positions(tmp_path: Path) -> None:
    async with Database(tmp_path / "risk.db") as db:
        sim = PaperTradingSimulator(db)
        await sim.maybe_open_position(
            chain="solana",
            symbol="BONK",
            entry_price=0.00002,
            conviction_score=90,
            verdict="WATCH_HIGH",
        )

        app = create_app(db=db, auth_token="risk-token", session_secret="risk-secret")
        headers = {"Authorization": "Bearer risk-token"}

        with TestClient(app) as client:
            payload = {
                "equity_usd": 10_000.0,
                "chain": "solana",
                "symbol": "JUP",
                "entry_price": 1.0,
                "stop_loss_price": 0.92,
                "take_profit_price": 1.25,
                "conviction_score": 88,
                "win_rate_pct": 58.0,
            }
            assert client.post("/api/risk/size-position", json=payload).status_code == 401

            resp = client.post("/api/risk/size-position", json=payload, headers=headers)
            assert resp.status_code == 200
            data = resp.json()
            assert data["approved"] is True
            assert data["recommended_size_usd"] > 0.0
            # BONK took $1,000 of the $3,500 (35%) solana chain cap -> $2,500 remaining
            assert data["remaining_chain_capacity_usd"] == 2500.0

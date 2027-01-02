"""Authenticated FastAPI routes for portfolio risk checks and Kelly position sizing."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from crypto_alpha.agents.token_unlocks import (
    TokenSupplyProfile,
    TokenUnlockAnalyzer,
    UnlockEvent,
)
from crypto_alpha.api.auth import require_auth
from crypto_alpha.paper_trade.risk_manager import (
    OpenPositionExposure,
    PortfolioRiskManager,
    PositionSizingRequest,
)
from crypto_alpha.paper_trade.simulator import PaperTradingSimulator


class RiskSizePayload(BaseModel):
    """Request body for `POST /api/risk/size-position`."""

    equity_usd: float = Field(default=10_000.0, gt=0.0)
    chain: str
    symbol: str
    entry_price: float = Field(gt=0.0)
    stop_loss_price: float = Field(gt=0.0)
    take_profit_price: float = Field(gt=0.0)
    conviction_score: int = Field(default=85, ge=0, le=100)
    win_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    volatility_24h_pct: float | None = Field(default=None, ge=0.0)
    realized_pnl_24h_usd: float | None = None


class TokenUnlockRiskPayload(BaseModel):
    """Request body for `POST /api/risk/token-unlock`."""

    profile: TokenSupplyProfile
    events: list[UnlockEvent] = Field(default_factory=list)


def build_risk_router() -> APIRouter:
    """Create the `/api/risk` router for portfolio sizing and drawdown gating."""
    router = APIRouter(prefix="/api/risk", tags=["risk"])

    @router.post("/size-position")
    async def size_position(
        payload: RiskSizePayload,
        request: Request,
        _auth: str = Depends(require_auth),
    ) -> dict[str, Any]:
        db = request.app.state.db
        manager: PortfolioRiskManager = getattr(
            request.app.state, "risk_manager", None
        ) or PortfolioRiskManager()

        sim = PaperTradingSimulator(db)
        await sim.ensure_schema()
        open_trades = await sim.list_trades(status="OPEN")
        exposures = [
            OpenPositionExposure(
                chain=t.chain,
                symbol=t.symbol,
                position_size_usd=t.position_size_usd,
            )
            for t in open_trades
        ]

        realized_24h = payload.realized_pnl_24h_usd
        if realized_24h is None:
            cutoff = int(time.time()) - 86_400
            closed_trades = await sim.list_trades(status="CLOSED")
            realized_24h = sum(
                t.pnl_usd for t in closed_trades if (t.closed_at or 0) >= cutoff
            )

        decision = manager.evaluate(
            PositionSizingRequest(
                equity_usd=payload.equity_usd,
                chain=payload.chain,
                symbol=payload.symbol,
                entry_price=payload.entry_price,
                stop_loss_price=payload.stop_loss_price,
                take_profit_price=payload.take_profit_price,
                conviction_score=payload.conviction_score,
                win_rate_pct=payload.win_rate_pct,
                volatility_24h_pct=payload.volatility_24h_pct,
                realized_pnl_24h_usd=realized_24h,
                open_positions=exposures,
            )
        )
        return decision.model_dump(mode="json")

    @router.post("/token-unlock")
    async def evaluate_token_unlock_risk(
        payload: TokenUnlockRiskPayload,
        _auth: str = Depends(require_auth),
    ) -> dict[str, Any]:
        analyzer = TokenUnlockAnalyzer()
        report = analyzer.evaluate(payload.profile, payload.events)
        return report.model_dump(mode="json")

    return router

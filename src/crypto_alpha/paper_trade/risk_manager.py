"""Portfolio Risk Manager with Half-Kelly, volatility scaling, and drawdown circuit breaker."""

from __future__ import annotations

from pydantic import BaseModel, Field


class RiskLimits(BaseModel):
    """Portfolio-wide risk guardrails and sizing constraints."""

    max_risk_per_trade_pct: float = Field(default=2.0, gt=0.0, le=20.0)
    max_position_pct: float = Field(default=15.0, gt=0.0, le=100.0)
    kelly_fraction: float = Field(default=0.5, gt=0.0, le=1.0)
    daily_drawdown_halt_pct: float = Field(default=6.0, gt=0.0, le=50.0)
    max_chain_exposure_pct: float = Field(default=35.0, gt=0.0, le=100.0)
    max_open_positions: int = Field(default=5, ge=1)
    min_reward_risk_ratio: float = Field(default=1.2, gt=0.0)
    target_volatility_pct: float = Field(default=12.0, gt=0.0)


class OpenPositionExposure(BaseModel):
    """Minimal snapshot of an active position used for concentration checks."""

    chain: str
    symbol: str
    position_size_usd: float = Field(ge=0.0)


class PositionSizingRequest(BaseModel):
    """Inputs required to evaluate and size a proposed trade."""

    equity_usd: float = Field(gt=0.0)
    chain: str
    symbol: str
    entry_price: float = Field(gt=0.0)
    stop_loss_price: float = Field(gt=0.0)
    take_profit_price: float = Field(gt=0.0)
    conviction_score: int = Field(default=80, ge=0, le=100)
    win_rate_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    volatility_24h_pct: float | None = Field(default=None, ge=0.0)
    realized_pnl_24h_usd: float = 0.0
    open_positions: list[OpenPositionExposure] = Field(default_factory=list)


class PositionSizingDecision(BaseModel):
    """Structured risk-gate decision and recommended position sizing."""

    approved: bool
    symbol: str
    chain: str
    recommended_size_usd: float = Field(ge=0.0)
    recommended_qty: float = Field(ge=0.0)
    risk_amount_usd: float = Field(ge=0.0)
    reward_risk_ratio: float = Field(ge=0.0)
    kelly_raw_pct: float
    kelly_adjusted_pct: float = Field(ge=0.0)
    volatility_scale: float = Field(ge=0.0, le=1.0)
    remaining_chain_capacity_usd: float = Field(ge=0.0)
    reasons: list[str] = Field(default_factory=list)
    blocked_by: list[str] = Field(default_factory=list)


class PortfolioRiskManager:
    """Evaluates trade expectancy, concentration limits, and drawdown circuit breakers."""

    def __init__(self, limits: RiskLimits | None = None) -> None:
        self.limits = limits or RiskLimits()

    @staticmethod
    def _estimate_win_probability(conviction_score: int, win_rate_pct: float | None) -> float:
        if win_rate_pct is not None:
            return max(0.05, min(0.95, win_rate_pct / 100.0))
        # Conservative prior mapped from 0-100 conviction score (0.35 at 50 -> 0.65 at 100)
        return max(0.20, min(0.70, 0.35 + ((conviction_score - 50) / 50.0) * 0.30))

    def evaluate(self, req: PositionSizingRequest) -> PositionSizingDecision:
        """Run all portfolio risk checks and compute volatility-adjusted Half-Kelly sizing."""
        chain = req.chain.strip().lower()
        symbol = req.symbol.strip().upper()
        blocked: list[str] = []
        reasons: list[str] = []

        # 1. Price geometry & R:R check
        if req.stop_loss_price >= req.entry_price:
            blocked.append("Stop-loss price must be strictly below entry price")
        if req.take_profit_price <= req.entry_price:
            blocked.append("Take-profit price must be strictly above entry price")

        stop_dist_pct = (
            (req.entry_price - req.stop_loss_price) / req.entry_price
            if req.stop_loss_price < req.entry_price
            else 0.0
        )
        tp_dist_pct = (
            (req.take_profit_price - req.entry_price) / req.entry_price
            if req.take_profit_price > req.entry_price
            else 0.0
        )
        rr_ratio = round(tp_dist_pct / stop_dist_pct, 3) if stop_dist_pct > 0 else 0.0
        if stop_dist_pct > 0 and rr_ratio < self.limits.min_reward_risk_ratio:
            blocked.append(
                f"Reward/Risk {rr_ratio:.2f} below minimum {self.limits.min_reward_risk_ratio:.2f}"
            )

        # 2. Daily drawdown circuit breaker
        daily_loss_limit = req.equity_usd * (self.limits.daily_drawdown_halt_pct / 100.0)
        if req.realized_pnl_24h_usd <= -daily_loss_limit:
            blocked.append(
                f"Daily drawdown circuit breaker triggered "
                f"(24h PnL ${req.realized_pnl_24h_usd:.2f} <= -${daily_loss_limit:.2f})"
            )

        # 3. Open position & duplicate symbol guard
        if len(req.open_positions) >= self.limits.max_open_positions:
            blocked.append(
                f"Max open positions reached ({len(req.open_positions)}/{self.limits.max_open_positions})"
            )
        if any(
            pos.chain.strip().lower() == chain and pos.symbol.strip().upper() == symbol
            for pos in req.open_positions
        ):
            blocked.append(f"Duplicate open position for {symbol} on {chain}")

        # 4. Chain concentration capacity
        max_chain_usd = req.equity_usd * (self.limits.max_chain_exposure_pct / 100.0)
        current_chain_usd = sum(
            pos.position_size_usd
            for pos in req.open_positions
            if pos.chain.strip().lower() == chain
        )
        remaining_chain_usd = round(max(0.0, max_chain_usd - current_chain_usd), 2)
        if remaining_chain_usd <= 0.0:
            blocked.append(
                f"Chain exposure cap reached on {chain} "
                f"(${current_chain_usd:.2f}/${max_chain_usd:.2f})"
            )

        # 5. Fractional Kelly expectancy check
        win_prob = self._estimate_win_probability(req.conviction_score, req.win_rate_pct)
        kelly_raw = (win_prob - ((1.0 - win_prob) / rr_ratio)) if rr_ratio > 0 else -1.0
        kelly_raw_pct = round(kelly_raw * 100.0, 2)
        if kelly_raw <= 0.0:
            blocked.append(
                f"Negative/zero Kelly expectancy ({kelly_raw_pct:.2f}% at p={win_prob:.2f}, R:R={rr_ratio:.2f})"
            )

        vol_scale = 1.0
        if req.volatility_24h_pct is not None and req.volatility_24h_pct > 0:
            vol_scale = round(min(1.0, self.limits.target_volatility_pct / req.volatility_24h_pct), 4)
            if vol_scale < 1.0:
                reasons.append(
                    f"Volatility scaling applied ({vol_scale:.2f}x for {req.volatility_24h_pct:.1f}% 24h vol)"
                )

        if blocked:
            return PositionSizingDecision(
                approved=False,
                symbol=symbol,
                chain=chain,
                recommended_size_usd=0.0,
                recommended_qty=0.0,
                risk_amount_usd=0.0,
                reward_risk_ratio=rr_ratio,
                kelly_raw_pct=kelly_raw_pct,
                kelly_adjusted_pct=0.0,
                volatility_scale=vol_scale,
                remaining_chain_capacity_usd=remaining_chain_usd,
                reasons=reasons,
                blocked_by=blocked,
            )

        # 6. Compute bounded position size: min(Half-Kelly, SL risk budget, single-position cap, chain cap)
        kelly_adj_fraction = kelly_raw * self.limits.kelly_fraction
        kelly_size_usd = req.equity_usd * kelly_adj_fraction
        risk_budget_usd = req.equity_usd * (self.limits.max_risk_per_trade_pct / 100.0)
        sl_budget_size_usd = risk_budget_usd / stop_dist_pct
        max_single_pos_usd = req.equity_usd * (self.limits.max_position_pct / 100.0)

        base_size_usd = min(kelly_size_usd, sl_budget_size_usd, max_single_pos_usd, remaining_chain_usd)
        final_size_usd = round(max(0.0, base_size_usd * vol_scale), 2)
        final_qty = round(final_size_usd / req.entry_price, 6) if req.entry_price > 0 else 0.0
        actual_risk_usd = round(final_size_usd * stop_dist_pct, 2)

        reasons.append(
            f"Half-Kelly={kelly_adj_fraction * 100:.2f}%, R:R={rr_ratio:.2f}, "
            f"SL risk=${actual_risk_usd:.2f} ({(actual_risk_usd / req.equity_usd) * 100:.2f}% equity)"
        )

        return PositionSizingDecision(
            approved=final_size_usd > 0.0,
            symbol=symbol,
            chain=chain,
            recommended_size_usd=final_size_usd,
            recommended_qty=final_qty,
            risk_amount_usd=actual_risk_usd,
            reward_risk_ratio=rr_ratio,
            kelly_raw_pct=kelly_raw_pct,
            kelly_adjusted_pct=round(kelly_adj_fraction * 100.0, 2),
            volatility_scale=vol_scale,
            remaining_chain_capacity_usd=remaining_chain_usd,
            reasons=reasons,
            blocked_by=[],
        )

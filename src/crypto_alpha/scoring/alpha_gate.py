"""Unified Pre-Trade Alpha Decision Gate.

Fuses base conviction scores with signals, boosts, penalties, and hard kill-switches
from all specialized intelligence layers (TokenUnlockAnalyzer, WashTradeAndBundleDetector,
MultiTimeframeTechnicals, DerivativesRadar, SectorRotationEngine, LiquidityWatchdog,
ExecutionAndSlippagePlanner, and PortfolioRiskManager) into one final execution verdict.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

AlphaGrade = Literal["A+", "A", "B", "C", "BLOCKED"]
AlphaAction = Literal["EXECUTE_NOW", "SCALE_IN_TWAP", "WATCHLIST_ONLY", "REJECT"]


class AlphaGateInputs(BaseModel):
    """Aggregated signal deltas and safety flags from specialized agent modules."""

    symbol: str
    chain: str = "base"
    base_conviction_score: int = Field(ge=0, le=100)

    # Anti-rug, dilution & manipulation kill-switches
    unlock_penalty: int = Field(default=0, ge=-30, le=0)
    unlock_hard_block: bool = False
    manipulation_penalty: int = Field(default=0, ge=-30, le=0)
    manipulation_hard_block: bool = False
    liquidity_emergency: bool = False

    # Alpha & structure adjustments
    technicals_adjustment: int = Field(default=0, ge=-15, le=15)
    chase_warning: bool = False
    derivatives_boost: int = Field(default=0, ge=-15, le=15)
    sector_boost: int = Field(default=0, ge=-10, le=12)

    # Execution & portfolio risk guardrails
    execution_warning: bool = False
    recommended_chunks: int = Field(default=1, ge=1, le=5)
    all_in_cost_bps: float = Field(default=0.0, ge=0.0)
    portfolio_risk_approved: bool = True
    recommended_size_usd: float = Field(default=0.0, ge=0.0)


class AlphaGateDecision(BaseModel):
    """Final unified pre-trade conviction grade, action, and attribution report."""

    symbol: str
    chain: str
    base_conviction_score: int = Field(ge=0, le=100)
    final_conviction_score: int = Field(ge=0, le=100)
    grade: AlphaGrade
    action: AlphaAction
    recommended_size_usd: float = Field(ge=0.0)
    recommended_chunks: int = Field(ge=1, le=5)
    component_deltas: dict[str, int] = Field(default_factory=dict)
    hard_block_reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    summary_bn: str
    summary_en: str


class AlphaDecisionGate:
    """Combines multi-agent alpha deltas and hard kill-switches into one final verdict."""

    def __init__(
        self,
        *,
        grade_a_plus_min: int = 85,
        grade_a_min: int = 75,
        grade_b_min: int = 62,
        max_acceptable_cost_bps: float = 250.0,
    ) -> None:
        self.grade_a_plus_min = grade_a_plus_min
        self.grade_a_min = grade_a_min
        self.grade_b_min = grade_b_min
        self.max_acceptable_cost_bps = max_acceptable_cost_bps

    def evaluate(self, inp: AlphaGateInputs) -> AlphaGateDecision:
        """Compute final conviction score, hard-block gating, and execution action."""
        sym = inp.symbol.strip().upper()
        ch = inp.chain.strip().lower()

        deltas: dict[str, int] = {
            "token_unlock": inp.unlock_penalty,
            "wash_and_bundle": inp.manipulation_penalty,
            "technicals": inp.technicals_adjustment,
            "derivatives": inp.derivatives_boost,
            "sector_rotation": inp.sector_boost,
        }

        hard_blocks: list[str] = []
        warnings: list[str] = []

        if inp.unlock_hard_block:
            hard_blocks.append("Imminent token unlock cliff / severe volume overhang")
        if inp.manipulation_hard_block:
            hard_blocks.append("Wash-trading or launch snipe-bundle trap detected")
        if inp.liquidity_emergency:
            hard_blocks.append("Post-entry liquidity watchdog emergency (LP drain / whale exit)")
        if not inp.portfolio_risk_approved:
            hard_blocks.append("Blocked by PortfolioRiskManager (drawdown/concentration/R:R limit)")
        if inp.all_in_cost_bps > self.max_acceptable_cost_bps:
            hard_blocks.append(
                f"Excessive execution cost ({inp.all_in_cost_bps:.0f} bps > {self.max_acceptable_cost_bps:.0f} bps)"
            )

        if inp.chase_warning:
            warnings.append("Overextended RSI blow-off risk — avoid market-chasing green candles")
        if inp.execution_warning:
            warnings.append(
                f"Elevated slippage/MEV risk ({inp.all_in_cost_bps:.0f} bps) — prefer TWAP slicing"
            )

        raw_final = inp.base_conviction_score + sum(deltas.values())
        final_score = max(0, min(100, raw_final))

        if hard_blocks:
            grade: AlphaGrade = "BLOCKED"
            action: AlphaAction = "REJECT"
            size_usd = 0.0
        else:
            if final_score >= self.grade_a_plus_min:
                grade = "A+"
            elif final_score >= self.grade_a_min:
                grade = "A"
            elif final_score >= self.grade_b_min:
                grade = "B"
            else:
                grade = "C"

            if grade in ("A+", "A"):
                if inp.chase_warning or inp.execution_warning or inp.recommended_chunks > 1:
                    action = "SCALE_IN_TWAP"
                else:
                    action = "EXECUTE_NOW"
                size_usd = round(inp.recommended_size_usd, 2)
            elif grade == "B":
                action = "WATCHLIST_ONLY"
                size_usd = 0.0
            else:
                action = "REJECT"
                size_usd = 0.0

        if grade == "BLOCKED":
            reason_txt = "; ".join(hard_blocks)
            summary_en = f"{sym} [BLOCKED -> REJECT]: {reason_txt} (score {final_score}/100)."
            summary_bn = f"{sym} [BLOCKED -> বাতিল]: {reason_txt} (চূড়ান্ত স্কোর {final_score}/100)।"
        else:
            summary_en = (
                f"{sym} [Grade {grade} -> {action}]: Score {inp.base_conviction_score} -> "
                f"{final_score}/100, size=${size_usd:,.2f}, chunks={inp.recommended_chunks}."
            )
            summary_bn = (
                f"{sym} [গ্রেড {grade} -> {action}]: স্কোর {inp.base_conviction_score} -> "
                f"{final_score}/100, পজিশন=${size_usd:,.2f}, স্লাইস={inp.recommended_chunks}।"
            )

        return AlphaGateDecision(
            symbol=sym,
            chain=ch,
            base_conviction_score=inp.base_conviction_score,
            final_conviction_score=final_score,
            grade=grade,
            action=action,
            recommended_size_usd=size_usd,
            recommended_chunks=inp.recommended_chunks,
            component_deltas=deltas,
            hard_block_reasons=hard_blocks,
            warnings=warnings,
            summary_bn=summary_bn,
            summary_en=summary_en,
        )

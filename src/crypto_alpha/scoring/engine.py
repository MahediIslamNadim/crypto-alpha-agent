"""5-factor 0-100 conviction scoring engine with security kill-switch override."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from crypto_alpha.storage.models import VerdictType

ConvictionGrade = Literal["A+", "A", "B", "C", "F"]
SignalDirection = Literal["PUMP", "DUMP", "ACCUMULATION"]
RegimeType = Literal["BULLISH", "NEUTRAL", "BEARISH"]
PolarityType = Literal["BULLISH", "BEARISH", "NEUTRAL"]


class FactorBreakdown(BaseModel):
    """Weighted contribution (in score points) of each of the 5 conviction factors."""

    security: float = Field(ge=0.0, le=25.0)
    smart_money: float = Field(ge=0.0, le=25.0)
    price_volume: float = Field(ge=0.0, le=20.0)
    catalyst: float = Field(ge=0.0, le=20.0)
    regime: float = Field(ge=0.0, le=10.0)


class ConvictionInput(BaseModel):
    """Normalized inputs from Security, Smart-Money, Scout, Catalyst, and Regime layers."""

    security_passed: bool = True
    security_score: float = Field(default=0.0, ge=0.0, le=100.0)
    security_kill_reasons: list[str] = Field(default_factory=list)
    smart_money_score: float = Field(default=0.0, ge=0.0, le=100.0)
    price_volume_score: float = Field(default=0.0, ge=0.0, le=100.0)
    catalyst_score: float = Field(default=0.0, ge=0.0, le=100.0)
    catalyst_polarity: PolarityType = "NEUTRAL"
    direction: SignalDirection = "ACCUMULATION"
    market_regime: RegimeType = "NEUTRAL"


class ConvictionResult(BaseModel):
    """Final 0-100 conviction score, grade, verdict, and LLM gating decision."""

    score: int = Field(ge=0, le=100)
    grade: ConvictionGrade
    verdict: VerdictType
    should_alert: bool
    should_invoke_llm: bool
    breakdown: FactorBreakdown
    reasons: list[str] = Field(default_factory=list)


class ConvictionScoringEngine:
    """Deterministic 5-factor 0-100 conviction engine (25/25/20/20/10 weights)."""

    WEIGHT_SECURITY = 0.25
    WEIGHT_SMART_MONEY = 0.25
    WEIGHT_PRICE_VOLUME = 0.20
    WEIGHT_CATALYST = 0.20
    WEIGHT_REGIME = 0.10

    def __init__(
        self,
        *,
        alert_threshold: int = 60,
        high_conviction_threshold: int = 75,
        llm_threshold: int = 60,
    ) -> None:
        self.alert_threshold = alert_threshold
        self.high_conviction_threshold = high_conviction_threshold
        self.llm_threshold = llm_threshold

    @staticmethod
    def _regime_subscore(direction: SignalDirection, regime: RegimeType) -> float:
        if direction == "DUMP":
            if regime == "BEARISH":
                return 80.0
            if regime == "NEUTRAL":
                return 60.0
            return 30.0
        # PUMP or ACCUMULATION
        if regime == "BULLISH":
            return 100.0
        if regime == "NEUTRAL":
            return 60.0
        return 20.0

    @staticmethod
    def _grade_for_score(score: int) -> ConvictionGrade:
        if score >= 85:
            return "A+"
        if score >= 75:
            return "A"
        if score >= 60:
            return "B"
        if score >= 45:
            return "C"
        return "F"

    def score(self, data: ConvictionInput) -> ConvictionResult:
        """Compute 5-factor conviction score; hard-zero on security kill-switch."""
        if not data.security_passed:
            reasons = list(data.security_kill_reasons) or ["Failed Security & Anti-Rug gate"]
            return ConvictionResult(
                score=0,
                grade="F",
                verdict="IGNORE",
                should_alert=False,
                should_invoke_llm=False,
                breakdown=FactorBreakdown(
                    security=0.0,
                    smart_money=0.0,
                    price_volume=0.0,
                    catalyst=0.0,
                    regime=0.0,
                ),
                reasons=reasons,
            )

        sec_pts = round(data.security_score * self.WEIGHT_SECURITY, 2)
        sm_pts = round(data.smart_money_score * self.WEIGHT_SMART_MONEY, 2)
        pv_pts = round(data.price_volume_score * self.WEIGHT_PRICE_VOLUME, 2)
        cat_pts = round(data.catalyst_score * self.WEIGHT_CATALYST, 2)
        reg_sub = self._regime_subscore(data.direction, data.market_regime)
        reg_pts = round(reg_sub * self.WEIGHT_REGIME, 2)

        raw_total = sec_pts + sm_pts + pv_pts + cat_pts + reg_pts
        reasons: list[str] = []

        if data.catalyst_polarity == "BEARISH":
            raw_total -= 25.0
            reasons.append("Bearish catalyst / risk alert penalty (-25)")

        final_score = max(0, min(100, round(raw_total)))
        grade = self._grade_for_score(final_score)

        if final_score >= self.high_conviction_threshold:
            verdict: VerdictType = "WATCH_HIGH"
        elif final_score >= self.alert_threshold:
            verdict = "WATCH_MEDIUM"
        else:
            verdict = "IGNORE"

        if sec_pts >= 20.0:
            reasons.append(f"Strong security audit ({data.security_score:.0f}/100)")
        if sm_pts >= 15.0:
            reasons.append(f"Smart-money confluence ({data.smart_money_score:.0f}/100)")
        if pv_pts >= 12.0:
            reasons.append(f"Price+volume breakout ({data.price_volume_score:.0f}/100)")
        if cat_pts >= 10.0:
            reasons.append(f"Verified catalyst/TVL boost ({data.catalyst_score:.0f}/100)")

        return ConvictionResult(
            score=final_score,
            grade=grade,
            verdict=verdict,
            should_alert=final_score >= self.alert_threshold,
            should_invoke_llm=final_score >= self.llm_threshold,
            breakdown=FactorBreakdown(
                security=sec_pts,
                smart_money=sm_pts,
                price_volume=pv_pts,
                catalyst=cat_pts,
                regime=reg_pts,
            ),
            reasons=reasons,
        )

"""Self-Calibrating Signal Weight Optimizer & Strategy Performance Attribution.

Closes the self-learning loop on top of OutcomeTracker by analyzing historical
signal outcomes to:
1. Measure per-strategy win rate, expectancy, profit factor, and calibration gap.
2. Flag degraded strategies for auto-pause using Bayesian shrinkage so small
   sample sizes never cause overreaction.
3. Compute predictive lift for each conviction scoring factor and output
   bounded, re-normalized weight recommendations (sum == 1.0).
4. Produce concise English & Bengali calibration summaries.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Literal

StrategyHealthGrade = Literal[
    "ELITE",
    "HEALTHY",
    "WATCH",
    "DEGRADED",
    "INSUFFICIENT_DATA",
]

DEFAULT_FACTOR_WEIGHTS: dict[str, float] = {
    "smart_money": 0.25,
    "security": 0.20,
    "catalyst": 0.20,
    "technicals": 0.20,
    "derivatives": 0.15,
}


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _profit_factor(returns: list[float]) -> float:
    gains = sum(r for r in returns if r > 0)
    losses = abs(sum(r for r in returns if r < 0))
    if gains <= 0:
        return 0.0
    if losses <= 0:
        return 10.0
    return min(10.0, gains / losses)


@dataclass(frozen=True)
class OutcomeRecord:
    """Single closed or matured signal outcome used for calibration."""

    signal_id: str
    strategy: str
    predicted_conviction: float
    realized_return_pct: float
    max_gain_pct: float = 0.0
    max_drawdown_pct: float = 0.0
    factor_scores: dict[str, float] = field(default_factory=dict)


@dataclass
class StrategyCalibrationStats:
    """Aggregated performance & health metrics for one alpha strategy."""

    strategy: str
    sample_count: int
    win_rate_pct: float
    avg_return_pct: float
    profit_factor: float
    expectancy_pct: float
    calibration_gap_pct: float
    health: StrategyHealthGrade
    recommended_multiplier: float
    auto_pause_recommended: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy,
            "sample_count": self.sample_count,
            "win_rate_pct": round(self.win_rate_pct, 2),
            "avg_return_pct": round(self.avg_return_pct, 2),
            "profit_factor": round(self.profit_factor, 2),
            "expectancy_pct": round(self.expectancy_pct, 2),
            "calibration_gap_pct": round(self.calibration_gap_pct, 2),
            "health": self.health,
            "recommended_multiplier": round(self.recommended_multiplier, 2),
            "auto_pause_recommended": self.auto_pause_recommended,
        }


@dataclass
class FactorWeightRecommendation:
    """Calibration output for a single conviction scoring factor."""

    factor: str
    current_weight: float
    recommended_weight: float
    weight_delta: float
    hit_rate_high_score_pct: float
    hit_rate_low_score_pct: float
    predictive_lift_pct: float
    sample_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "factor": self.factor,
            "current_weight": round(self.current_weight, 4),
            "recommended_weight": round(self.recommended_weight, 4),
            "weight_delta": round(self.weight_delta, 4),
            "hit_rate_high_score_pct": round(self.hit_rate_high_score_pct, 2),
            "hit_rate_low_score_pct": round(self.hit_rate_low_score_pct, 2),
            "predictive_lift_pct": round(self.predictive_lift_pct, 2),
            "sample_count": self.sample_count,
        }


@dataclass
class CalibrationReport:
    """Full self-calibration report across strategies and scoring factors."""

    total_outcomes: int
    overall_win_rate_pct: float
    overall_expectancy_pct: float
    overall_profit_factor: float
    brier_score: float
    strategy_stats: list[StrategyCalibrationStats]
    factor_weights: list[FactorWeightRecommendation]
    recommended_weights_map: dict[str, float]
    paused_strategies: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    summary_en: str = ""
    summary_bn: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_outcomes": self.total_outcomes,
            "overall_win_rate_pct": round(self.overall_win_rate_pct, 2),
            "overall_expectancy_pct": round(self.overall_expectancy_pct, 2),
            "overall_profit_factor": round(self.overall_profit_factor, 2),
            "brier_score": round(self.brier_score, 4),
            "strategy_stats": [s.to_dict() for s in self.strategy_stats],
            "factor_weights": [f.to_dict() for f in self.factor_weights],
            "recommended_weights_map": {
                k: round(v, 4) for k, v in self.recommended_weights_map.items()
            },
            "paused_strategies": list(self.paused_strategies),
            "warnings": list(self.warnings),
            "summary_en": self.summary_en,
            "summary_bn": self.summary_bn,
        }


class SignalWeightCalibrator:
    """Bayesian-smoothed self-calibrator for strategies and factor weights."""

    def __init__(
        self,
        *,
        win_threshold_pct: float = 3.0,
        min_samples_strategy: int = 6,
        min_samples_factor: int = 8,
        prior_strength: float = 6.0,
        max_weight_shift: float = 0.08,
        min_factor_weight: float = 0.05,
        max_factor_weight: float = 0.45,
    ) -> None:
        self.win_threshold_pct = win_threshold_pct
        self.min_samples_strategy = min_samples_strategy
        self.min_samples_factor = min_samples_factor
        self.prior_strength = prior_strength
        self.max_weight_shift = max_weight_shift
        self.min_factor_weight = min_factor_weight
        self.max_factor_weight = max_factor_weight

    def calibrate(
        self,
        outcomes: list[OutcomeRecord],
        current_weights: dict[str, float] | None = None,
    ) -> CalibrationReport:
        base_weights = self._normalize_weights(current_weights or DEFAULT_FACTOR_WEIGHTS)
        warnings: list[str] = []

        if not outcomes:
            factor_recs = [
                FactorWeightRecommendation(
                    factor=name,
                    current_weight=w,
                    recommended_weight=w,
                    weight_delta=0.0,
                    hit_rate_high_score_pct=0.0,
                    hit_rate_low_score_pct=0.0,
                    predictive_lift_pct=0.0,
                    sample_count=0,
                )
                for name, w in base_weights.items()
            ]
            warnings.append("No closed signal outcomes available for calibration.")
            return CalibrationReport(
                total_outcomes=0,
                overall_win_rate_pct=0.0,
                overall_expectancy_pct=0.0,
                overall_profit_factor=0.0,
                brier_score=0.0,
                strategy_stats=[],
                factor_weights=factor_recs,
                recommended_weights_map=dict(base_weights),
                paused_strategies=[],
                warnings=warnings,
                summary_en="Calibration skipped: 0 closed outcomes available.",
                summary_bn="ক্যালিব্রেশন স্কিপ করা হয়েছে: কোনো ক্লোজড সিগন্যাল আউটকাম নেই।",
            )

        returns = [o.realized_return_pct for o in outcomes]
        wins = [1.0 if r >= self.win_threshold_pct else 0.0 for r in returns]
        overall_win_rate = (sum(wins) / len(wins)) * 100.0
        overall_expectancy = sum(returns) / len(returns)
        overall_pf = _profit_factor(returns)

        brier_terms = [
            (_clamp(o.predicted_conviction / 100.0, 0.0, 1.0) - w) ** 2
            for o, w in zip(outcomes, wins, strict=True)
        ]
        brier_score = sum(brier_terms) / len(brier_terms)
        if brier_score >= 0.30:
            warnings.append(
                f"High conviction calibration error (Brier {brier_score:.3f}): "
                "predicted scores diverge from realized win rate."
            )

        # 1. Per-strategy attribution & auto-pause evaluation
        by_strategy: dict[str, list[OutcomeRecord]] = defaultdict(list)
        for rec in outcomes:
            by_strategy[rec.strategy].append(rec)

        strategy_stats: list[StrategyCalibrationStats] = []
        paused_strategies: list[str] = []

        for strat, recs in sorted(by_strategy.items()):
            stats = self._evaluate_strategy(strat, recs)
            strategy_stats.append(stats)
            if stats.auto_pause_recommended:
                paused_strategies.append(strat)
                warnings.append(
                    f"Strategy '{strat}' degraded (WR {stats.win_rate_pct:.1f}%, "
                    f"PF {stats.profit_factor:.2f}) — auto-pause recommended."
                )

        # 2. Per-factor predictive lift & bounded weight update
        factor_recs, new_weights = self._calibrate_factors(outcomes, base_weights)

        summary_en = (
            f"Calibrated on {len(outcomes)} outcomes | WR: {overall_win_rate:.1f}% | "
            f"Expectancy: {overall_expectancy:+.2f}% | PF: {overall_pf:.2f} | "
            f"Brier: {brier_score:.3f} | Auto-Pause: {len(paused_strategies)}"
        )
        summary_bn = (
            f"{len(outcomes)}টি সিগন্যাল আউটকামে ক্যালিব্রেশন সম্পন্ন | "
            f"উইন-রেট: {overall_win_rate:.1f}% | এক্সপেক্ট্যান্সি: {overall_expectancy:+.2f}% | "
            f"প্রফিট ফ্যাক্টর: {overall_pf:.2f} | অটো-পজ সুপারিশ: {len(paused_strategies)}টি স্ট্র্যাটেজি"
        )

        return CalibrationReport(
            total_outcomes=len(outcomes),
            overall_win_rate_pct=round(overall_win_rate, 2),
            overall_expectancy_pct=round(overall_expectancy, 2),
            overall_profit_factor=round(overall_pf, 2),
            brier_score=round(brier_score, 4),
            strategy_stats=strategy_stats,
            factor_weights=factor_recs,
            recommended_weights_map=new_weights,
            paused_strategies=paused_strategies,
            warnings=warnings,
            summary_en=summary_en,
            summary_bn=summary_bn,
        )

    def _evaluate_strategy(
        self,
        strategy: str,
        recs: list[OutcomeRecord],
    ) -> StrategyCalibrationStats:
        n = len(recs)
        returns = [r.realized_return_pct for r in recs]
        win_flags = [1.0 if r >= self.win_threshold_pct else 0.0 for r in returns]
        win_rate_pct = (sum(win_flags) / n) * 100.0
        avg_ret = sum(returns) / n
        pf = _profit_factor(returns)
        avg_pred_pct = sum(_clamp(r.predicted_conviction, 0.0, 100.0) for r in recs) / n
        calibration_gap = win_rate_pct - avg_pred_pct

        if n < self.min_samples_strategy:
            return StrategyCalibrationStats(
                strategy=strategy,
                sample_count=n,
                win_rate_pct=round(win_rate_pct, 2),
                avg_return_pct=round(avg_ret, 2),
                profit_factor=round(pf, 2),
                expectancy_pct=round(avg_ret, 2),
                calibration_gap_pct=round(calibration_gap, 2),
                health="INSUFFICIENT_DATA",
                recommended_multiplier=1.0,
                auto_pause_recommended=False,
            )

        shrink = n / (n + self.prior_strength)
        auto_pause = False

        if win_rate_pct >= 60.0 and pf >= 1.8 and avg_ret >= 2.0:
            health: StrategyHealthGrade = "ELITE"
            raw_mult = 1.0 + _clamp((pf - 1.5) * 0.15 + (avg_ret * 0.015), 0.15, 0.40)
        elif win_rate_pct >= 48.0 and pf >= 1.2 and avg_ret > 0.0:
            health = "HEALTHY"
            raw_mult = 1.0 + _clamp((pf - 1.1) * 0.10, 0.0, 0.15)
        elif avg_ret > -1.5 and pf >= 0.85:
            health = "WATCH"
            raw_mult = 0.85
        else:
            health = "DEGRADED"
            raw_mult = 0.55
            auto_pause = pf < 0.75 or win_rate_pct < 32.0

        shrunk_mult = 1.0 + (raw_mult - 1.0) * shrink
        final_mult = _clamp(shrunk_mult, 0.50, 1.40)

        return StrategyCalibrationStats(
            strategy=strategy,
            sample_count=n,
            win_rate_pct=round(win_rate_pct, 2),
            avg_return_pct=round(avg_ret, 2),
            profit_factor=round(pf, 2),
            expectancy_pct=round(avg_ret, 2),
            calibration_gap_pct=round(calibration_gap, 2),
            health=health,
            recommended_multiplier=round(final_mult, 2),
            auto_pause_recommended=auto_pause,
        )

    def _calibrate_factors(
        self,
        outcomes: list[OutcomeRecord],
        base_weights: dict[str, float],
    ) -> tuple[list[FactorWeightRecommendation], dict[str, float]]:
        raw_proposed: dict[str, float] = {}
        meta: dict[str, tuple[float, float, float, int]] = {}

        for factor, cur_w in base_weights.items():
            pairs = [
                (o.factor_scores[factor], o.realized_return_pct)
                for o in outcomes
                if factor in o.factor_scores
            ]
            n = len(pairs)
            if n < self.min_samples_factor:
                raw_proposed[factor] = cur_w
                meta[factor] = (0.0, 0.0, 0.0, n)
                continue

            high_bucket = [ret for score, ret in pairs if score >= 70.0]
            low_bucket = [ret for score, ret in pairs if score < 50.0]

            hr_high = (
                (sum(1 for r in high_bucket if r >= self.win_threshold_pct) / len(high_bucket))
                * 100.0
                if high_bucket
                else 0.0
            )
            hr_low = (
                (sum(1 for r in low_bucket if r >= self.win_threshold_pct) / len(low_bucket))
                * 100.0
                if low_bucket
                else 0.0
            )

            if high_bucket and low_bucket:
                lift = hr_high - hr_low
            else:
                # Fallback: compare above-median vs below-median factor scores
                sorted_scores = sorted(s for s, _ in pairs)
                median_s = sorted_scores[n // 2]
                above = [r for s, r in pairs if s >= median_s]
                below = [r for s, r in pairs if s < median_s]
                if above and below:
                    hr_high = (
                        sum(1 for r in above if r >= self.win_threshold_pct) / len(above)
                    ) * 100.0
                    hr_low = (
                        sum(1 for r in below if r >= self.win_threshold_pct) / len(below)
                    ) * 100.0
                    lift = hr_high - hr_low
                else:
                    lift = 0.0

            shrink = n / (n + self.prior_strength)
            # +30% lift -> ~+0.045 weight shift (before shrinkage & normalization)
            shift = _clamp((lift / 100.0) * 0.15 * shrink, -self.max_weight_shift, self.max_weight_shift)
            proposed = _clamp(cur_w + shift, self.min_factor_weight, self.max_factor_weight)
            raw_proposed[factor] = proposed
            meta[factor] = (hr_high, hr_low, lift, n)

        normalized = self._normalize_weights(raw_proposed)
        recs: list[FactorWeightRecommendation] = []
        for factor, cur_w in base_weights.items():
            new_w = normalized[factor]
            hr_high, hr_low, lift, n = meta[factor]
            recs.append(
                FactorWeightRecommendation(
                    factor=factor,
                    current_weight=round(cur_w, 4),
                    recommended_weight=round(new_w, 4),
                    weight_delta=round(new_w - cur_w, 4),
                    hit_rate_high_score_pct=round(hr_high, 2),
                    hit_rate_low_score_pct=round(hr_low, 2),
                    predictive_lift_pct=round(lift, 2),
                    sample_count=n,
                )
            )
        return recs, normalized

    @staticmethod
    def _normalize_weights(weights: dict[str, float]) -> dict[str, float]:
        clean = {k: max(0.0, float(v)) for k, v in weights.items()}
        total = sum(clean.values())
        if total <= 0:
            n = max(1, len(clean))
            return {k: round(1.0 / n, 4) for k in clean}
        return {k: v / total for k, v in clean.items()}

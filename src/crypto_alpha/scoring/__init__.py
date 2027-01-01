"""Conviction scoring and self-learning outcome evaluation modules."""

from crypto_alpha.scoring.engine import (
    ConvictionGrade,
    ConvictionInput,
    ConvictionResult,
    ConvictionScoringEngine,
    FactorBreakdown,
)
from crypto_alpha.scoring.outcome_tracker import (
    HORIZON_SECONDS,
    EvaluationBatchResult,
    OutcomeSummaryReport,
    OutcomeTracker,
    StrategyPerformance,
    compute_extrema_pct,
    compute_return_pct,
)

__all__ = [
    "HORIZON_SECONDS",
    "ConvictionGrade",
    "ConvictionInput",
    "ConvictionResult",
    "ConvictionScoringEngine",
    "EvaluationBatchResult",
    "FactorBreakdown",
    "OutcomeSummaryReport",
    "OutcomeTracker",
    "StrategyPerformance",
    "compute_extrema_pct",
    "compute_return_pct",
]

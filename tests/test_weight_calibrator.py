"""Unit tests for SignalWeightCalibrator self-learning feedback engine."""

from __future__ import annotations

import math

from crypto_alpha.scoring.weight_calibrator import (
    DEFAULT_FACTOR_WEIGHTS,
    OutcomeRecord,
    SignalWeightCalibrator,
)


def test_empty_outcomes_returns_neutral_weights() -> None:
    cal = SignalWeightCalibrator()
    report = cal.calibrate([])

    assert report.total_outcomes == 0
    assert report.paused_strategies == []
    assert math.isclose(sum(report.recommended_weights_map.values()), 1.0, rel_tol=1e-4)
    assert "ক্যালিব্রেশন স্কিপ" in report.summary_bn


def test_elite_vs_degraded_strategy_classification_and_autopause() -> None:
    outcomes: list[OutcomeRecord] = []
    # 8 strong wins + 2 small losses for elite strategy
    for i in range(8):
        outcomes.append(
            OutcomeRecord(
                signal_id=f"e-win-{i}",
                strategy="smart_money_confluence",
                predicted_conviction=82.0,
                realized_return_pct=14.0,
            )
        )
    for i in range(2):
        outcomes.append(
            OutcomeRecord(
                signal_id=f"e-loss-{i}",
                strategy="smart_money_confluence",
                predicted_conviction=72.0,
                realized_return_pct=-4.0,
            )
        )

    # 8 losses + 2 tiny wins for degraded strategy
    for i in range(8):
        outcomes.append(
            OutcomeRecord(
                signal_id=f"d-loss-{i}",
                strategy="hype_chase",
                predicted_conviction=75.0,
                realized_return_pct=-9.5,
            )
        )
    for i in range(2):
        outcomes.append(
            OutcomeRecord(
                signal_id=f"d-win-{i}",
                strategy="hype_chase",
                predicted_conviction=70.0,
                realized_return_pct=4.0,
            )
        )

    cal = SignalWeightCalibrator()
    report = cal.calibrate(outcomes)

    by_name = {s.strategy: s for s in report.strategy_stats}
    assert by_name["smart_money_confluence"].health == "ELITE"
    assert by_name["smart_money_confluence"].recommended_multiplier > 1.1
    assert by_name["smart_money_confluence"].auto_pause_recommended is False

    assert by_name["hype_chase"].health == "DEGRADED"
    assert by_name["hype_chase"].recommended_multiplier < 0.85
    assert by_name["hype_chase"].auto_pause_recommended is True
    assert "hype_chase" in report.paused_strategies


def test_small_sample_strategy_stays_insufficient_data() -> None:
    outcomes = [
        OutcomeRecord(
            signal_id=f"s-{i}",
            strategy="new_experimental",
            predicted_conviction=80.0,
            realized_return_pct=-12.0,
        )
        for i in range(3)
    ]
    cal = SignalWeightCalibrator(min_samples_strategy=6)
    report = cal.calibrate(outcomes)

    assert len(report.strategy_stats) == 1
    assert report.strategy_stats[0].health == "INSUFFICIENT_DATA"
    assert report.strategy_stats[0].recommended_multiplier == 1.0
    assert report.strategy_stats[0].auto_pause_recommended is False


def test_factor_weight_calibration_boosts_predictive_factor() -> None:
    outcomes: list[OutcomeRecord] = []
    # smart_money high -> win, low -> loss (strong positive lift)
    # derivatives high -> loss, low -> win (negative lift)
    for i in range(10):
        outcomes.append(
            OutcomeRecord(
                signal_id=f"win-{i}",
                strategy="core",
                predicted_conviction=80.0,
                realized_return_pct=15.0,
                factor_scores={
                    "smart_money": 88.0,
                    "security": 80.0,
                    "catalyst": 65.0,
                    "technicals": 70.0,
                    "derivatives": 30.0,
                },
            )
        )
        outcomes.append(
            OutcomeRecord(
                signal_id=f"loss-{i}",
                strategy="core",
                predicted_conviction=60.0,
                realized_return_pct=-8.0,
                factor_scores={
                    "smart_money": 32.0,
                    "security": 80.0,
                    "catalyst": 65.0,
                    "technicals": 70.0,
                    "derivatives": 85.0,
                },
            )
        )

    cal = SignalWeightCalibrator()
    report = cal.calibrate(outcomes, current_weights=DEFAULT_FACTOR_WEIGHTS)

    assert math.isclose(sum(report.recommended_weights_map.values()), 1.0, rel_tol=1e-4)
    assert report.recommended_weights_map["smart_money"] > DEFAULT_FACTOR_WEIGHTS["smart_money"]
    assert report.recommended_weights_map["derivatives"] < DEFAULT_FACTOR_WEIGHTS["derivatives"]
    assert "উইন-রেট" in report.summary_bn
    assert report.to_dict()["total_outcomes"] == 20

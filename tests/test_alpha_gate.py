"""Tests for unified Pre-Trade AlphaDecisionGate."""

from __future__ import annotations

from crypto_alpha.scoring.alpha_gate import AlphaDecisionGate, AlphaGateInputs


def test_clean_high_confluence_signal_gets_grade_a_plus_execute_now() -> None:
    gate = AlphaDecisionGate()
    decision = gate.evaluate(
        AlphaGateInputs(
            symbol="aero",
            chain="Base",
            base_conviction_score=74,
            technicals_adjustment=8,
            derivatives_boost=7,
            sector_boost=6,
            all_in_cost_bps=28.0,
            portfolio_risk_approved=True,
            recommended_size_usd=850.0,
        )
    )
    assert decision.symbol == "AERO"
    assert decision.chain == "base"
    assert decision.final_conviction_score == 95
    assert decision.grade == "A+"
    assert decision.action == "EXECUTE_NOW"
    assert decision.recommended_size_usd == 850.0
    assert decision.hard_block_reasons == []
    assert "গ্রেড A+" in decision.summary_bn


def test_chase_or_execution_warning_downgrades_action_to_scale_in_twap() -> None:
    gate = AlphaDecisionGate()
    decision = gate.evaluate(
        AlphaGateInputs(
            symbol="VIRTUAL",
            chain="base",
            base_conviction_score=84,
            technicals_adjustment=2,
            chase_warning=True,
            execution_warning=True,
            recommended_chunks=3,
            all_in_cost_bps=165.0,
            recommended_size_usd=600.0,
        )
    )
    assert decision.grade == "A+"
    assert decision.action == "SCALE_IN_TWAP"
    assert decision.recommended_chunks == 3
    assert len(decision.warnings) == 2


def test_hard_kill_switch_overrides_high_base_score() -> None:
    gate = AlphaDecisionGate()
    decision = gate.evaluate(
        AlphaGateInputs(
            symbol="RUGTRAP",
            chain="solana",
            base_conviction_score=96,
            unlock_hard_block=True,
            unlock_penalty=-20,
            manipulation_hard_block=True,
            manipulation_penalty=-25,
            recommended_size_usd=1000.0,
        )
    )
    assert decision.grade == "BLOCKED"
    assert decision.action == "REJECT"
    assert decision.recommended_size_usd == 0.0
    assert len(decision.hard_block_reasons) == 2
    assert "BLOCKED" in decision.summary_bn


def test_moderate_score_routes_to_watchlist_only_and_excessive_cost_blocks() -> None:
    gate = AlphaDecisionGate()
    watch = gate.evaluate(
        AlphaGateInputs(
            symbol="MID",
            base_conviction_score=68,
            recommended_size_usd=500.0,
        )
    )
    assert watch.grade == "B"
    assert watch.action == "WATCHLIST_ONLY"
    assert watch.recommended_size_usd == 0.0

    cost_blocked = gate.evaluate(
        AlphaGateInputs(
            symbol="ILLIQUID",
            base_conviction_score=90,
            all_in_cost_bps=320.0,
            recommended_size_usd=500.0,
        )
    )
    assert cost_blocked.grade == "BLOCKED"
    assert cost_blocked.action == "REJECT"

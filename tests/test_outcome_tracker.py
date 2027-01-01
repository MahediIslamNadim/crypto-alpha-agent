"""Tests for Step 8: Self-Learning Outcome Tracker (+1h/+4h/+24h/+7d & win-rates)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from crypto_alpha.scoring.outcome_tracker import (
    OutcomeTracker,
    compute_extrema_pct,
    compute_return_pct,
)
from crypto_alpha.storage.db import Database
from crypto_alpha.storage.models import SignalRecord

if TYPE_CHECKING:
    from pathlib import Path


def test_return_and_extrema_calculations() -> None:
    assert compute_return_pct(1.0, 1.25) == pytest.approx(25.0)
    assert compute_return_pct(2.0, 1.50) == pytest.approx(-25.0)
    assert compute_return_pct(0.0, 1.0) == 0.0

    max_gain, max_dd = compute_extrema_pct(
        10.0,
        [12.0, 8.5, 14.0],
        prev_max_gain=15.0,
        prev_max_drawdown=-5.0,
    )
    assert max_gain == pytest.approx(40.0)
    assert max_dd == pytest.approx(-15.0)


@pytest.mark.asyncio
async def test_outcome_tracker_progressive_horizons_and_max_drawdown(tmp_path: Path) -> None:
    t0 = 1_700_000_000
    async with Database(tmp_path / "outcomes.db") as db:
        sig_id = await db.insert_signal(
            SignalRecord(
                created_at=t0,
                chain="base",
                symbol="AERO",
                token_address="0xtoken1",
                signal_type="SMART_MONEY_CLUSTER",
                entry_price=1.00,
                conviction_score=88,
                verdict="WATCH_HIGH",
            )
        )
        sig = SignalRecord(
            id=sig_id,
            created_at=t0,
            chain="base",
            symbol="AERO",
            token_address="0xtoken1",
            signal_type="SMART_MONEY_CLUSTER",
            entry_price=1.00,
            conviction_score=88,
            verdict="WATCH_HIGH",
        )

        price_calls = 0

        async def fetch_price(chain: str, symbol: str, addr: str | None) -> float | None:
            nonlocal price_calls
            _ = (chain, symbol, addr)
            price_calls += 1
            return 1.15

        tracker = OutcomeTracker(db, price_fetcher=fetch_price, win_threshold_pct=5.0)

        # At +30m: no horizon is due yet -> should NOT invoke price_fetcher.
        early, filled_early = await tracker.evaluate_signal(sig, now=t0 + 1_800)
        assert early is None
        assert filled_early == []
        assert price_calls == 0

        # At +1h: fills price_1h (+15% gain).
        out_1h, filled_1h = await tracker.evaluate_signal(sig, now=t0 + 3_600)
        assert out_1h is not None
        assert filled_1h == ["price_1h"]
        assert out_1h.price_1h == pytest.approx(1.15)
        assert out_1h.max_gain_pct == pytest.approx(15.0)

        # At +4h: price dips to 0.90 (-10% drawdown), max_gain stays +15%.
        out_4h, filled_4h = await tracker.evaluate_signal(
            sig,
            current_price=0.90,
            now=t0 + 14_400,
        )
        assert out_4h is not None
        assert filled_4h == ["price_4h"]
        assert out_4h.price_4h == pytest.approx(0.90)
        assert out_4h.max_gain_pct == pytest.approx(15.0)
        assert out_4h.max_drawdown_pct == pytest.approx(-10.0)

        # At +24h and +7d: rallies to 1.40 (+40% gain).
        out_7d, filled_7d = await tracker.evaluate_signal(
            sig,
            current_price=1.40,
            now=t0 + 604_800,
        )
        assert out_7d is not None
        assert set(filled_7d) == {"price_24h", "price_7d"}
        assert out_7d.price_24h == pytest.approx(1.40)
        assert out_7d.price_7d == pytest.approx(1.40)
        assert out_7d.max_gain_pct == pytest.approx(40.0)
        assert out_7d.max_drawdown_pct == pytest.approx(-10.0)


@pytest.mark.asyncio
async def test_outcome_tracker_batch_and_strategy_win_rates(tmp_path: Path) -> None:
    t0 = 1_700_000_000
    async with Database(tmp_path / "stats.db") as db:
        # Insert 3 signals across 2 strategies:
        # SMART_MONEY_CLUSTER: 2 signals, both win (+20%, +10%) -> 100% win-rate.
        # CEX_PUMP: 1 signal, loses (-8%) -> 0% win-rate.
        await db.insert_signal(
            SignalRecord(
                created_at=t0,
                chain="base",
                symbol="WIN1",
                signal_type="SMART_MONEY_CLUSTER",
                entry_price=1.0,
                conviction_score=86,
                verdict="WATCH_HIGH",
            )
        )
        await db.insert_signal(
            SignalRecord(
                created_at=t0,
                chain="solana",
                symbol="WIN2",
                signal_type="SMART_MONEY_CLUSTER",
                entry_price=2.0,
                conviction_score=80,
                verdict="WATCH_HIGH",
            )
        )
        await db.insert_signal(
            SignalRecord(
                created_at=t0,
                chain="cex:binance",
                symbol="LOSS1",
                signal_type="CEX_PUMP",
                entry_price=10.0,
                conviction_score=65,
                verdict="WATCH_MEDIUM",
            )
        )

        price_map = {
            "WIN1": 1.20,
            "WIN2": 2.20,
            "LOSS1": 9.20,
        }

        async def mock_fetcher(chain: str, symbol: str, addr: str | None) -> float | None:
            _ = (chain, addr)
            return price_map.get(symbol)

        tracker = OutcomeTracker(db, price_fetcher=mock_fetcher, win_threshold_pct=5.0)

        # Evaluate at +24h after t0 -> fills 1h, 4h, 24h for all 3 signals.
        batch = await tracker.evaluate_pending_signals(now=t0 + 86_400)
        assert batch.signals_checked == 3
        assert batch.outcomes_updated == 3
        assert batch.horizons_filled["price_24h"] == 3

        report = await tracker.compute_strategy_stats(now=t0 + 86_400)
        assert report.total_signals == 3
        assert report.evaluated_24h == 3
        assert report.overall_win_rate_24h_pct == pytest.approx(66.67)
        assert report.best_strategy == "SMART_MONEY_CLUSTER"

        by_type = {s.signal_type: s for s in report.strategies}
        assert by_type["SMART_MONEY_CLUSTER"].win_rate_24h_pct == pytest.approx(100.0)
        assert by_type["SMART_MONEY_CLUSTER"].avg_return_24h_pct == pytest.approx(15.0)
        assert by_type["CEX_PUMP"].win_rate_24h_pct == pytest.approx(0.0)
        assert by_type["CEX_PUMP"].avg_return_24h_pct == pytest.approx(-8.0)

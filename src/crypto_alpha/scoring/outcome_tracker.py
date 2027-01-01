"""Self-learning post-alert outcome tracker (+1h, +4h, +24h, +7d & strategy win-rates)."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from crypto_alpha.storage.models import AlertOutcomeRecord, SignalRecord

if TYPE_CHECKING:
    from crypto_alpha.storage.db import Database

HORIZON_SECONDS: dict[str, int] = {
    "price_1h": 3_600,
    "price_4h": 14_400,
    "price_24h": 86_400,
    "price_7d": 604_800,
}

PriceFetchFn = Callable[[str, str, str | None], Awaitable[float | None]]


class StrategyPerformance(BaseModel):
    """Aggregated post-alert performance metrics for one signal strategy."""

    signal_type: str
    total_signals: int
    evaluated_24h: int
    wins_24h: int
    win_rate_24h_pct: float = Field(ge=0.0, le=100.0)
    avg_return_1h_pct: float | None = None
    avg_return_4h_pct: float | None = None
    avg_return_24h_pct: float | None = None
    avg_return_7d_pct: float | None = None
    avg_max_gain_pct: float | None = None
    avg_max_drawdown_pct: float | None = None


class OutcomeSummaryReport(BaseModel):
    """Portfolio-wide and per-strategy win-rate report from SQLite outcomes."""

    total_signals: int
    evaluated_24h: int
    overall_win_rate_24h_pct: float = Field(ge=0.0, le=100.0)
    best_strategy: str | None = None
    strategies: list[StrategyPerformance] = Field(default_factory=list)
    generated_at: int = Field(default_factory=lambda: int(time.time()))


class EvaluationBatchResult(BaseModel):
    """Summary counters returned by `OutcomeTracker.evaluate_pending_signals`."""

    signals_checked: int = 0
    outcomes_updated: int = 0
    horizons_filled: dict[str, int] = Field(
        default_factory=lambda: {
            "price_1h": 0,
            "price_4h": 0,
            "price_24h": 0,
            "price_7d": 0,
        }
    )


def compute_return_pct(entry_price: float, current_price: float) -> float:
    """Return percentage price change from `entry_price` to `current_price`."""
    if entry_price <= 0.0:
        return 0.0
    return round(((current_price - entry_price) / entry_price) * 100.0, 2)


def compute_extrema_pct(
    entry_price: float,
    observed_prices: Sequence[float],
    *,
    prev_max_gain: float | None = None,
    prev_max_drawdown: float | None = None,
) -> tuple[float | None, float | None]:
    """Compute running `(max_gain_pct, max_drawdown_pct)` from observed prices."""
    if entry_price <= 0.0:
        return prev_max_gain, prev_max_drawdown

    returns = [compute_return_pct(entry_price, p) for p in observed_prices if p > 0.0]
    if not returns:
        return prev_max_gain, prev_max_drawdown

    gain_candidates = list(returns)
    if prev_max_gain is not None:
        gain_candidates.append(prev_max_gain)
    max_gain = round(max(gain_candidates), 2)

    dd_candidates = list(returns)
    if prev_max_drawdown is not None:
        dd_candidates.append(prev_max_drawdown)
    max_drawdown = round(min(dd_candidates), 2)

    return max_gain, max_drawdown


def _avg_or_none(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), 2)


class OutcomeTracker:
    """Tracks +1h/+4h/+24h/+7d post-alert prices, max gain/drawdown, and win-rates."""

    def __init__(
        self,
        db: Database,
        *,
        price_fetcher: PriceFetchFn | None = None,
        win_threshold_pct: float = 5.0,
    ) -> None:
        self.db = db
        self.price_fetcher = price_fetcher
        self.win_threshold_pct = win_threshold_pct

    async def evaluate_signal(
        self,
        signal: SignalRecord,
        *,
        current_price: float | None = None,
        now: int | None = None,
    ) -> tuple[AlertOutcomeRecord | None, list[str]]:
        """Update any due horizon checkpoints for `signal`; returns `(outcome, filled_fields)`."""
        if signal.id is None or signal.entry_price <= 0.0:
            return None, []

        ts = now if now is not None else int(time.time())
        elapsed = ts - signal.created_at
        if elapsed < 0:
            return None, []

        existing = await self.db.get_alert_outcome(signal.id)
        outcome = (
            existing.model_copy()
            if existing is not None
            else AlertOutcomeRecord(signal_id=signal.id)
        )

        due_fields = [
            field
            for field, min_sec in HORIZON_SECONDS.items()
            if elapsed >= min_sec and getattr(outcome, field) is None
        ]

        # Skip external price fetch if no horizon is due and no explicit price was supplied.
        if not due_fields and current_price is None:
            return existing, []

        price = current_price
        if price is None:
            if self.price_fetcher is None:
                return existing, []
            price = await self.price_fetcher(signal.chain, signal.symbol, signal.token_address)

        if price is None or price <= 0.0:
            return existing, []

        for field in due_fields:
            setattr(outcome, field, price)

        observed = [
            val
            for val in (
                outcome.price_1h,
                outcome.price_4h,
                outcome.price_24h,
                outcome.price_7d,
                price,
            )
            if val is not None and val > 0.0
        ]
        max_gain, max_dd = compute_extrema_pct(
            signal.entry_price,
            observed,
            prev_max_gain=outcome.max_gain_pct,
            prev_max_drawdown=outcome.max_drawdown_pct,
        )
        outcome.max_gain_pct = max_gain
        outcome.max_drawdown_pct = max_dd
        outcome.evaluated_at = ts

        await self.db.upsert_alert_outcome(outcome)
        return outcome, due_fields

    async def evaluate_pending_signals(
        self,
        *,
        lookback_days: int = 8,
        limit: int = 200,
        now: int | None = None,
    ) -> EvaluationBatchResult:
        """Evaluate all signals within `lookback_days` that have due horizons."""
        ts = now if now is not None else int(time.time())
        since_ts = ts - (lookback_days * 86_400)

        cur = await self.db.conn.execute(
            """
            SELECT id, created_at, chain, symbol, token_address, signal_type,
                   entry_price, volume_24h, liquidity_usd, conviction_score, verdict
            FROM signals
            WHERE created_at >= ? AND entry_price > 0
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (since_ts, limit),
        )
        rows = await cur.fetchall()

        result = EvaluationBatchResult()
        for row in rows:
            signal = SignalRecord(
                id=int(row["id"]),
                created_at=int(row["created_at"]),
                chain=str(row["chain"]),
                symbol=str(row["symbol"]),
                token_address=row["token_address"],
                signal_type=str(row["signal_type"]),
                entry_price=float(row["entry_price"]),
                volume_24h=row["volume_24h"],
                liquidity_usd=row["liquidity_usd"],
                conviction_score=int(row["conviction_score"]),
                verdict=row["verdict"],
            )
            result.signals_checked += 1
            _, filled = await self.evaluate_signal(signal, now=ts)
            if filled:
                result.outcomes_updated += 1
                for field in filled:
                    result.horizons_filled[field] = result.horizons_filled.get(field, 0) + 1

        return result

    async def compute_strategy_stats(
        self,
        *,
        lookback_days: int | None = None,
        now: int | None = None,
    ) -> OutcomeSummaryReport:
        """Compute per-strategy and overall win-rates, average returns, and drawdowns."""
        ts = now if now is not None else int(time.time())
        params: list[Any] = []
        where_clause = ""
        if lookback_days is not None:
            where_clause = "WHERE s.created_at >= ?"
            params.append(ts - (lookback_days * 86_400))

        cur = await self.db.conn.execute(
            f"""
            SELECT
                s.signal_type,
                s.entry_price,
                o.price_1h,
                o.price_4h,
                o.price_24h,
                o.price_7d,
                o.max_gain_pct,
                o.max_drawdown_pct
            FROM signals s
            LEFT JOIN alert_outcomes o ON o.signal_id = s.id
            {where_clause}
            ORDER BY s.created_at DESC
            """,
            params,
        )
        rows = await cur.fetchall()

        buckets: dict[str, dict[str, Any]] = {}
        for row in rows:
            stype = str(row["signal_type"])
            entry = float(row["entry_price"])
            b = buckets.setdefault(
                stype,
                {
                    "total": 0,
                    "eval_24h": 0,
                    "wins_24h": 0,
                    "r1h": [],
                    "r4h": [],
                    "r24h": [],
                    "r7d": [],
                    "max_gain": [],
                    "max_dd": [],
                },
            )
            b["total"] += 1
            if entry <= 0.0:
                continue

            if row["price_1h"] is not None:
                b["r1h"].append(compute_return_pct(entry, float(row["price_1h"])))
            if row["price_4h"] is not None:
                b["r4h"].append(compute_return_pct(entry, float(row["price_4h"])))
            if row["price_24h"] is not None:
                ret24 = compute_return_pct(entry, float(row["price_24h"]))
                b["r24h"].append(ret24)
                b["eval_24h"] += 1
                if ret24 >= self.win_threshold_pct:
                    b["wins_24h"] += 1
            if row["price_7d"] is not None:
                b["r7d"].append(compute_return_pct(entry, float(row["price_7d"])))
            if row["max_gain_pct"] is not None:
                b["max_gain"].append(float(row["max_gain_pct"]))
            if row["max_drawdown_pct"] is not None:
                b["max_dd"].append(float(row["max_drawdown_pct"]))

        strategies: list[StrategyPerformance] = []
        total_signals = 0
        total_eval_24h = 0
        total_wins_24h = 0

        for stype, b in sorted(buckets.items()):
            eval_24h = int(b["eval_24h"])
            wins_24h = int(b["wins_24h"])
            wr = round((wins_24h / eval_24h) * 100.0, 2) if eval_24h > 0 else 0.0
            total_signals += int(b["total"])
            total_eval_24h += eval_24h
            total_wins_24h += wins_24h
            strategies.append(
                StrategyPerformance(
                    signal_type=stype,
                    total_signals=int(b["total"]),
                    evaluated_24h=eval_24h,
                    wins_24h=wins_24h,
                    win_rate_24h_pct=wr,
                    avg_return_1h_pct=_avg_or_none(b["r1h"]),
                    avg_return_4h_pct=_avg_or_none(b["r4h"]),
                    avg_return_24h_pct=_avg_or_none(b["r24h"]),
                    avg_return_7d_pct=_avg_or_none(b["r7d"]),
                    avg_max_gain_pct=_avg_or_none(b["max_gain"]),
                    avg_max_drawdown_pct=_avg_or_none(b["max_dd"]),
                )
            )

        strategies.sort(key=lambda s: (s.win_rate_24h_pct, s.evaluated_24h), reverse=True)
        overall_wr = (
            round((total_wins_24h / total_eval_24h) * 100.0, 2) if total_eval_24h > 0 else 0.0
        )
        best = next((s.signal_type for s in strategies if s.evaluated_24h > 0), None)

        return OutcomeSummaryReport(
            total_signals=total_signals,
            evaluated_24h=total_eval_24h,
            overall_win_rate_24h_pct=overall_wr,
            best_strategy=best,
            strategies=strategies,
            generated_at=ts,
        )

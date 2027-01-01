"""Async 5-agent bounded-concurrency orchestrator connecting all investigation layers."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from crypto_alpha.agents.analyst import AnalystThesis
from crypto_alpha.agents.catalyst import (
    AnnouncementEvent,
    CatalystAgent,
    CatalystAssessment,
    ProtocolTvlSnapshot,
)
from crypto_alpha.agents.smart_money import SmartMoneyAgent, WalletActivityEvent
from crypto_alpha.delivery.charts import CandlePoint, render_candle_chart
from crypto_alpha.scoring.engine import (
    ConvictionInput,
    ConvictionResult,
    ConvictionScoringEngine,
    RegimeType,
    SignalDirection,
)
from crypto_alpha.storage.models import SignalRecord

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from crypto_alpha.agents.analyst import ChiefAnalystAgent
    from crypto_alpha.delivery.ntfy_client import NtfyClient
    from crypto_alpha.storage.db import Database

SecurityCheckFn = Callable[[str, str], Awaitable[tuple[bool, float, list[str]]]]


class InvestigationTask(BaseModel):
    """Input bundle for a single token investigation through the 5-agent pipeline."""

    symbol: str
    chain: str
    token_address: str = ""
    entry_price: float = 0.0
    volume_24h: float | None = None
    liquidity_usd: float | None = None
    price_volume_score: float = Field(default=0.0, ge=0.0, le=100.0)
    direction: SignalDirection = "ACCUMULATION"
    market_regime: RegimeType = "NEUTRAL"
    wallet_events: list[WalletActivityEvent] = Field(default_factory=list)
    announcements: list[AnnouncementEvent] = Field(default_factory=list)
    tvl_snapshots: list[ProtocolTvlSnapshot] = Field(default_factory=list)
    candles: list[CandlePoint] = Field(default_factory=list)
    security_passed_override: bool | None = None
    security_score_override: float | None = None
    security_kill_reasons_override: list[str] = Field(default_factory=list)


class PipelineOutcome(BaseModel):
    """End-to-end result emitted by `AlphaOrchestrator` for one investigation task."""

    symbol: str
    chain: str
    conviction: ConvictionResult
    catalyst: CatalystAssessment
    smart_money_score: float
    thesis: AnalystThesis | None = None
    signal_id: int | None = None
    alert_sent: bool = False
    chart_path: str | None = None
    duration_ms: float = 0.0


class AlphaOrchestrator:
    """Bounded-concurrency async orchestrator for the 5-agent CryptoAlpha pipeline."""

    def __init__(
        self,
        *,
        smart_money: SmartMoneyAgent | None = None,
        catalyst: CatalystAgent | None = None,
        scoring: ConvictionScoringEngine | None = None,
        analyst: ChiefAnalystAgent | None = None,
        security_check: SecurityCheckFn | None = None,
        db: Database | None = None,
        ntfy: NtfyClient | None = None,
        chart_dir: Path | None = None,
        max_concurrency: int = 5,
    ) -> None:
        self.smart_money = smart_money or SmartMoneyAgent(db=db)
        self.catalyst = catalyst or CatalystAgent()
        self.scoring = scoring or ConvictionScoringEngine()
        self.analyst = analyst
        self.security_check = security_check
        self.db = db
        self.ntfy = ntfy
        self.chart_dir = chart_dir
        self._sem = asyncio.Semaphore(max(1, max_concurrency))

    async def _run_security_gate(
        self,
        task: InvestigationTask,
    ) -> tuple[bool, float, list[str]]:
        if task.security_passed_override is not None:
            score = (
                task.security_score_override
                if task.security_score_override is not None
                else (85.0 if task.security_passed_override else 0.0)
            )
            return task.security_passed_override, score, list(task.security_kill_reasons_override)

        if self.security_check is not None and task.token_address:
            return await self.security_check(task.chain, task.token_address)

        # CEX-only or no-contract signals default to neutral-pass (70) unless audited.
        return True, 70.0, []

    async def investigate_one(self, task: InvestigationTask) -> PipelineOutcome:
        """Run Security -> Smart-Money -> Catalyst -> Scoring -> Analyst -> Delivery."""
        started = time.perf_counter()
        async with self._sem:
            sec_passed, sec_score, kill_reasons = await self._run_security_gate(task)

            sm_signals = (
                await self.smart_money.analyze_token_flows(task.wallet_events)
                if task.wallet_events
                else []
            )
            sm_score = float(sm_signals[0].cluster_score) if sm_signals else 0.0

            cat_res = self.catalyst.evaluate(
                task.symbol,
                announcements=task.announcements,
                tvl_snapshots=task.tvl_snapshots,
            )

            conviction = self.scoring.score(
                ConvictionInput(
                    security_passed=sec_passed,
                    security_score=sec_score,
                    security_kill_reasons=kill_reasons,
                    smart_money_score=sm_score,
                    price_volume_score=task.price_volume_score,
                    catalyst_score=float(cat_res.catalyst_score),
                    catalyst_polarity=cat_res.polarity,
                    direction=task.direction,
                    market_regime=task.market_regime,
                )
            )

            evidence: dict[str, Any] = {
                "security_passed": sec_passed,
                "security_score": sec_score,
                "kill_reasons": kill_reasons,
                "smart_money_score": sm_score,
                "catalyst_tier": cat_res.tier,
                "catalyst_reasons": cat_res.reasons,
                "market_regime": task.market_regime,
            }

            thesis: AnalystThesis | None = None
            if self.analyst is not None and conviction.should_invoke_llm:
                thesis = await self.analyst.analyze(
                    symbol=task.symbol,
                    chain=task.chain,
                    conviction=conviction,
                    evidence=evidence,
                )

            signal_id: int | None = None
            if self.db is not None and conviction.should_alert:
                signal_id = await self.db.insert_signal(
                    SignalRecord(
                        chain=task.chain,
                        symbol=task.symbol.upper(),
                        token_address=task.token_address or None,
                        signal_type=f"ALPHA_{task.direction}",
                        entry_price=task.entry_price,
                        volume_24h=task.volume_24h,
                        liquidity_usd=task.liquidity_usd,
                        conviction_score=conviction.score,
                        verdict=conviction.verdict,
                        ai_summary_bn=thesis.summary_bn if thesis is not None else None,
                        raw_evidence=evidence,
                    )
                )

            chart_file: Path | None = None
            if conviction.should_alert and self.chart_dir is not None and task.candles:
                chart_file = render_candle_chart(
                    task.symbol,
                    task.candles,
                    output_dir=self.chart_dir,
                    subtitle=f"Grade {conviction.grade} ({conviction.score}/100)",
                )

            alert_sent = False
            if conviction.should_alert and self.ntfy is not None:
                title = (
                    f"[{conviction.grade}] {task.symbol.upper()} "
                    f"({conviction.score}/100) — {conviction.verdict}"
                )
                body = (
                    thesis.summary_bn
                    if thesis is not None
                    else "; ".join(conviction.reasons) or "High conviction alpha signal"
                )
                priority = 5 if conviction.grade == "A+" else 4
                alert_sent = await self.ntfy.send_alert(
                    title=title,
                    message=body,
                    priority=priority,
                    tags=["chart_with_upwards_trend", task.chain.lower()],
                    chart_path=chart_file,
                )

            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
            return PipelineOutcome(
                symbol=task.symbol.upper(),
                chain=task.chain,
                conviction=conviction,
                catalyst=cat_res,
                smart_money_score=sm_score,
                thesis=thesis,
                signal_id=signal_id,
                alert_sent=alert_sent,
                chart_path=str(chart_file) if chart_file is not None else None,
                duration_ms=elapsed_ms,
            )

    async def run_batch(
        self,
        tasks: Sequence[InvestigationTask],
    ) -> list[PipelineOutcome]:
        """Investigate all tasks concurrently under the bounded semaphore limit."""
        if not tasks:
            return []
        return list(await asyncio.gather(*(self.investigate_one(t) for t in tasks)))

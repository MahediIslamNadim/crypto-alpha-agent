"""Adaptive alert fatigue guard and multi-channel signal priority router."""

from __future__ import annotations

import json
import time
from collections import deque
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from crypto_alpha.storage.db import Database

_MUTES_KV_KEY = "muted_tokens"


class AlertRouterConfig(BaseModel):
    """Thresholds controlling alert volume, cooldowns, and channel routing."""

    cooldown_min: int = Field(default=60, ge=0, le=10_080)
    max_alerts_per_hour: int = Field(default=12, ge=1, le=500)
    high_priority_score: int = Field(default=85, ge=0, le=100)
    critical_override_score: int = Field(default=92, ge=0, le=100)
    min_notify_score: int = Field(default=60, ge=0, le=100)


class RoutingDecision(BaseModel):
    """Structured decision indicating whether and where to deliver a signal."""

    allow: bool
    priority: str  # "critical" | "high" | "normal" | "suppressed"
    channels: list[str] = Field(default_factory=list)
    reason: str
    bypassed_budget: bool = False


class AlertPriorityRouter:
    """Routes signals across Telegram, ntfy, and WebSocket while preventing alert fatigue."""

    def __init__(
        self,
        db: Database | None = None,
        config: AlertRouterConfig | None = None,
    ) -> None:
        self.db = db
        self.config = config or AlertRouterConfig()
        self._last_sent_by_token: dict[str, int] = {}
        self._hourly_window: deque[int] = deque()

    async def is_muted(self, chain: str, symbol: str, *, now: int | None = None) -> bool:
        """Check whether `chain:symbol` is actively muted in SQLite `kv_state`."""
        if self.db is None:
            return False
        ts = now if now is not None else int(time.time())
        try:
            cur = await self.db.conn.execute(
                "SELECT value_json FROM kv_state WHERE key = ?",
                (_MUTES_KV_KEY,),
            )
            row = await cur.fetchone()
        except Exception:  # noqa: BLE001
            return False
        if row is None:
            return False
        try:
            raw: Any = json.loads(str(row[0]))
        except json.JSONDecodeError:
            return False
        if not isinstance(raw, dict):
            return False
        key = f"{chain.strip().lower()}:{symbol.strip().upper()}"
        entry = raw.get(key)
        return isinstance(entry, dict) and int(entry.get("expires_at", 0)) > ts

    def _prune_hourly(self, now: int) -> None:
        cutoff = now - 3600
        while self._hourly_window and self._hourly_window[0] <= cutoff:
            self._hourly_window.popleft()

    def _select_channels(self, conviction_score: int, verdict: str) -> tuple[str, list[str]]:
        v = verdict.strip().upper()
        if conviction_score >= self.config.critical_override_score or v == "BUY_ALPHA":
            return "critical", ["telegram", "ntfy", "websocket"]
        if conviction_score >= self.config.high_priority_score or v == "WATCH_HIGH":
            return "high", ["telegram", "ntfy", "websocket"]
        return "normal", ["ntfy", "websocket"]

    async def evaluate(
        self,
        *,
        chain: str,
        symbol: str,
        conviction_score: int,
        verdict: str,
        now: int | None = None,
        record_delivery: bool = True,
    ) -> RoutingDecision:
        """Evaluate mute status, cooldown, hourly budget, and priority channel routing."""
        ts = now if now is not None else int(time.time())
        token_key = f"{chain.strip().lower()}:{symbol.strip().upper()}"

        if verdict.strip().upper() == "IGNORE" or conviction_score < self.config.min_notify_score:
            return RoutingDecision(
                allow=False,
                priority="suppressed",
                reason="below_min_conviction",
            )

        if await self.is_muted(chain, symbol, now=ts):
            return RoutingDecision(
                allow=False,
                priority="suppressed",
                reason="token_muted",
            )

        priority, channels = self._select_channels(conviction_score, verdict)
        is_critical = priority == "critical"

        # Per-token cooldown check (critical signals require at least half cooldown).
        last_sent = self._last_sent_by_token.get(token_key)
        cooldown_sec = self.config.cooldown_min * 60
        if last_sent is not None and cooldown_sec > 0:
            effective_cd = cooldown_sec // 2 if is_critical else cooldown_sec
            if (ts - last_sent) < effective_cd:
                return RoutingDecision(
                    allow=False,
                    priority="suppressed",
                    reason="token_cooldown_active",
                )

        # Global hourly alert budget check (critical Grade A+ signals may bypass cap).
        self._prune_hourly(ts)
        bypassed = False
        if len(self._hourly_window) >= self.config.max_alerts_per_hour:
            if not is_critical:
                return RoutingDecision(
                    allow=False,
                    priority="suppressed",
                    reason="hourly_budget_exceeded",
                )
            bypassed = True

        if record_delivery:
            self._last_sent_by_token[token_key] = ts
            self._hourly_window.append(ts)

        return RoutingDecision(
            allow=True,
            priority=priority,
            channels=channels,
            reason="ok",
            bypassed_budget=bypassed,
        )

"""Tests for Adaptive Alert Fatigue Guard and Signal Priority Router."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from crypto_alpha.delivery.alert_router import AlertPriorityRouter, AlertRouterConfig
from crypto_alpha.storage.db import Database

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_alert_priority_router_mutes_cooldown_budget_and_override(tmp_path: Path) -> None:
    async with Database(tmp_path / "router.db") as db:
        # Seed kv_state with an active mute on base:NOISY.
        await db.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS kv_state (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            )
            """
        )
        now = 1_700_000_000
        mutes = {
            "base:NOISY": {
                "chain": "base",
                "symbol": "NOISY",
                "expires_at": now + 3600,
            }
        }
        await db.conn.execute(
            "INSERT INTO kv_state (key, value_json, updated_at) VALUES (?, ?, ?)",
            ("muted_tokens", json.dumps(mutes), now),
        )
        await db.conn.commit()

        router = AlertPriorityRouter(
            db=db,
            config=AlertRouterConfig(
                cooldown_min=60,
                max_alerts_per_hour=2,
                high_priority_score=85,
                critical_override_score=92,
                min_notify_score=60,
            ),
        )

        # 1. Low conviction suppressed.
        low = await router.evaluate(
            chain="base",
            symbol="WEAK",
            conviction_score=45,
            verdict="WATCH",
            now=now,
        )
        assert not low.allow
        assert low.reason == "below_min_conviction"

        # 2. Muted token suppressed even at high score.
        muted = await router.evaluate(
            chain="base",
            symbol="NOISY",
            conviction_score=96,
            verdict="BUY_ALPHA",
            now=now,
        )
        assert not muted.allow
        assert muted.reason == "token_muted"

        # 3. Normal & high signals allowed and routed to appropriate channels.
        d1 = await router.evaluate(
            chain="base",
            symbol="AERO",
            conviction_score=72,
            verdict="WATCH",
            now=now,
        )
        assert d1.allow
        assert d1.priority == "normal"
        assert d1.channels == ["ntfy", "websocket"]

        # Same token inside cooldown is suppressed.
        d1_dup = await router.evaluate(
            chain="base",
            symbol="AERO",
            conviction_score=78,
            verdict="WATCH",
            now=now + 600,
        )
        assert not d1_dup.allow
        assert d1_dup.reason == "token_cooldown_active"

        # Second alert fills hourly budget (2/2).
        d2 = await router.evaluate(
            chain="solana",
            symbol="JUP",
            conviction_score=86,
            verdict="WATCH_HIGH",
            now=now + 60,
        )
        assert d2.allow
        assert d2.priority == "high"
        assert "telegram" in d2.channels

        # Third normal alert blocked by hourly budget.
        d3 = await router.evaluate(
            chain="ethereum",
            symbol="LDO",
            conviction_score=75,
            verdict="WATCH",
            now=now + 120,
        )
        assert not d3.allow
        assert d3.reason == "hourly_budget_exceeded"

        # Critical Grade A+ signal bypasses hourly budget!
        crit = await router.evaluate(
            chain="ethereum",
            symbol="PENDLE",
            conviction_score=95,
            verdict="BUY_ALPHA",
            now=now + 180,
        )
        assert crit.allow
        assert crit.priority == "critical"
        assert crit.bypassed_budget is True
        assert crit.channels == ["telegram", "ntfy", "websocket"]

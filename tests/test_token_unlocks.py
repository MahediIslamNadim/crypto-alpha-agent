"""Tests for TokenUnlockAnalyzer, DefiLlama schedule parser, and /api/risk/token-unlock."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from crypto_alpha.agents.token_unlocks import (
    TokenSupplyProfile,
    TokenUnlockAnalyzer,
    UnlockEvent,
    parse_defillama_unlocks,
)
from crypto_alpha.api.server import create_app
from crypto_alpha.storage.db import Database


def test_clean_token_returns_low_risk_and_zero_penalty() -> None:
    now = 1_750_000_000.0
    analyzer = TokenUnlockAnalyzer()
    profile = TokenSupplyProfile(
        symbol="aero",
        chain="Base",
        circulating_supply=500_000_000,
        total_supply=600_000_000,
        market_cap_usd=400_000_000,
        fdv_usd=480_000_000,
        daily_volume_24h_usd=45_000_000,
    )
    # Past event should be ignored completely.
    past_event = UnlockEvent(
        symbol="AERO",
        chain="base",
        unlock_timestamp=now - 3600,
        unlock_tokens=80_000_000,
        unlock_usd=64_000_000,
        pct_of_circulating_supply=16.0,
        category="INVESTOR_VC",
    )
    report = analyzer.evaluate(profile, [past_event], now=now)
    assert report.symbol == "AERO"
    assert report.chain == "base"
    assert report.risk_level == "LOW"
    assert report.conviction_penalty == 0
    assert report.hard_block is False
    assert report.upcoming_event_count == 0
    assert report.next_unlock_hours is None
    assert "আনলক ঝুঁকি কম" in report.summary_bn


def test_imminent_vc_cliff_and_volume_overhang_triggers_hard_block() -> None:
    now = 1_750_000_000.0
    analyzer = TokenUnlockAnalyzer()
    profile = TokenSupplyProfile(
        symbol="VCBAG",
        chain="ethereum",
        circulating_supply=100_000_000,
        total_supply=1_000_000_000,
        market_cap_usd=100_000_000,
        fdv_usd=1_000_000_000,
        daily_volume_24h_usd=3_000_000,
    )
    cliff = UnlockEvent(
        symbol="VCBAG",
        chain="ethereum",
        unlock_timestamp=now + 24 * 3600,
        unlock_tokens=12_000_000,
        unlock_usd=12_000_000,
        pct_of_circulating_supply=12.0,
        category="INVESTOR_VC",
    )
    report = analyzer.evaluate(profile, [cliff], now=now)
    assert report.risk_level == "CRITICAL"
    assert report.hard_block is True
    assert report.conviction_penalty <= -25
    assert report.next_unlock_hours == 24.0
    assert report.unlock_to_daily_vol_ratio == 4.0
    assert report.fdv_to_mcap_ratio == 10.0
    assert len(report.red_flags) >= 3
    assert "CRITICAL" in report.summary_bn


def test_parse_defillama_unlocks_and_risk_ranking() -> None:
    now = 1_750_000_000.0
    payload = {
        "events": [
            {
                "timestamp": now + 48 * 3600,
                "noOfTokens": [4_000_000, 1_000_000],
                "description": "Core Team & Founders cliff",
            },
            {
                "timestamp": now + 14 * 86_400,
                "noOfTokens": 10_000_000,
                "category": "Series A VC Investor",
            },
            {"timestamp": -1, "noOfTokens": 500},
        ]
    }
    events = parse_defillama_unlocks(
        payload,
        symbol="arb",
        chain="arbitrum",
        token_price_usd=1.0,
        circulating_supply=100_000_000,
        total_supply=500_000_000,
    )
    assert len(events) == 2
    assert events[0].category == "TEAM"
    assert events[0].pct_of_circulating_supply == 5.0
    assert events[1].category == "INVESTOR_VC"

    analyzer = TokenUnlockAnalyzer()
    high_report = analyzer.evaluate(
        TokenSupplyProfile(
            symbol="ARB",
            chain="arbitrum",
            circulating_supply=100_000_000,
            total_supply=500_000_000,
            market_cap_usd=100_000_000,
            fdv_usd=500_000_000,
            daily_volume_24h_usd=10_000_000,
        ),
        events,
        now=now,
    )
    low_report = analyzer.evaluate(
        TokenSupplyProfile(
            symbol="BTC",
            chain="ethereum",
            market_cap_usd=1_000_000_000,
            fdv_usd=1_050_000_000,
            daily_volume_24h_usd=500_000_000,
        ),
        [],
        now=now,
    )
    ranked = analyzer.rank_highest_risk([low_report, high_report])
    assert [r.symbol for r in ranked] == ["ARB", "BTC"]
    assert high_report.risk_level in ("HIGH", "CRITICAL")


@pytest.mark.asyncio
async def test_token_unlock_api_endpoint_auth_and_evaluation(tmp_path: Path) -> None:
    async with Database(tmp_path / "unlock_api.db") as db:
        app = create_app(
            db=db,
            auth_token="unlock-secret",
            session_secret="unlock-session-secret",
        )
        with TestClient(app) as client:
            unauth = client.post(
                "/api/risk/token-unlock",
                json={"profile": {"symbol": "TEST", "chain": "base"}, "events": []},
            )
            assert unauth.status_code == 401

            assert client.post("/api/auth/login", json={"token": "unlock-secret"}).status_code == 200

            future_ts = time.time() + 36 * 3600
            resp = client.post(
                "/api/risk/token-unlock",
                json={
                    "profile": {
                        "symbol": "CLIFF",
                        "chain": "solana",
                        "circulating_supply": 50_000_000,
                        "total_supply": 500_000_000,
                        "market_cap_usd": 25_000_000,
                        "fdv_usd": 250_000_000,
                        "daily_volume_24h_usd": 1_000_000,
                    },
                    "events": [
                        {
                            "symbol": "CLIFF",
                            "chain": "solana",
                            "unlock_timestamp": future_ts,
                            "unlock_tokens": 6_000_000,
                            "unlock_usd": 3_500_000,
                            "pct_of_circulating_supply": 12.0,
                            "category": "INVESTOR_VC",
                        }
                    ],
                },
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["risk_level"] == "CRITICAL"
            assert body["hard_block"] is True
            assert body["conviction_penalty"] <= -25

"""Tests for Security & Anti-Rug Agent (Step 3)."""

from pathlib import Path
from typing import Any

import pytest

from crypto_alpha.agents import SecurityAgent
from crypto_alpha.config import Settings
from crypto_alpha.ingestion.http_client import AsyncHTTPClient
from crypto_alpha.storage import Database


class _StubHTTP(AsyncHTTPClient):
    """Offline HTTP stub that counts calls per URL."""

    def __init__(self, responses: dict[str, Any]) -> None:
        super().__init__()
        self.responses = responses
        self.calls: list[str] = []

    async def get_json(self, url: str, params=None, headers=None, retries=None, timeout_sec=None):
        self.calls.append(url)
        return self.responses.get(url)


@pytest.mark.asyncio
async def test_clean_evm_token_passes_and_uses_sqlite_cache(tmp_path: Path):
    addr = "0x1234567890abcdef1234567890abcdef12345678"
    http = _StubHTTP(
        {
            "https://api.gopluslabs.io/api/v1/token_security/56": {
                "result": {
                    addr: {
                        "is_honeypot": "0",
                        "cannot_sell_all": "0",
                        "buy_tax": "0.01",
                        "sell_tax": "0.02",
                        "is_mintable": "0",
                        "owner_change_balance": "0",
                        "is_open_source": "1",
                        "lp_holders": [{"is_locked": 1, "percent": "0.95"}],
                        "holders": [{"is_contract": 0, "is_locked": 0, "percent": "0.12"}],
                    }
                }
            },
            "https://api.honeypot.is/v2/IsHoneypot": {
                "honeypotResult": {"isHoneypot": False},
                "simulationResult": {"buyTax": 1.0, "sellTax": 2.0},
            },
        }
    )
    agent = SecurityAgent(http, settings=Settings(_env_file=None), cache_ttl_sec=1800)

    async with Database(tmp_path / "sec.db") as db:
        first = await agent.audit_token("bsc", addr, db=db, liquidity_usd=120_000.0)
        assert first.passed is True
        assert first.from_cache is False
        assert first.security_score == 100
        assert first.reject_reasons == []
        assert len(http.calls) == 2

        # Second call hits SQLite cache -> zero extra HTTP calls
        second = await agent.audit_token("bsc", addr, db=db, liquidity_usd=120_000.0)
        assert second.passed is True
        assert second.from_cache is True
        assert len(http.calls) == 2


@pytest.mark.asyncio
async def test_honeypot_and_high_tax_trigger_hard_kill_switch():
    addr = "0xdeadbeef00000000000000000000000000000001"
    http = _StubHTTP(
        {
            "https://api.gopluslabs.io/api/v1/token_security/56": {
                "result": {
                    addr: {
                        "is_honeypot": "0",
                        "buy_tax": "0.15",
                        "sell_tax": "0.25",
                        "is_mintable": "0",
                    }
                }
            },
            "https://api.honeypot.is/v2/IsHoneypot": {
                "honeypotResult": {"isHoneypot": True},
                "simulationResult": {"buyTax": 15.0, "sellTax": 25.0},
            },
        }
    )
    agent = SecurityAgent(http, settings=Settings(_env_file=None))
    decision = await agent.audit_token("bsc", addr, liquidity_usd=80_000.0)
    assert decision.passed is False
    assert decision.security_score == 0
    assert "honeypot_or_rugged" in decision.reject_reasons
    assert any(r.startswith("high_buy_tax") for r in decision.reject_reasons)
    assert any(r.startswith("high_sell_tax") for r in decision.reject_reasons)


@pytest.mark.asyncio
async def test_low_liquidity_and_mintable_unlocked_lp_rejected():
    addr = "0xdeadbeef00000000000000000000000000000002"
    http = _StubHTTP(
        {
            "https://api.gopluslabs.io/api/v1/token_security/8453": {
                "result": {
                    addr: {
                        "is_honeypot": "0",
                        "buy_tax": "0.02",
                        "sell_tax": "0.02",
                        "is_mintable": "1",
                        "lp_holders": [{"is_locked": 0, "percent": "0.90"}],
                        "holders": [{"is_contract": 0, "is_locked": 0, "percent": "0.60"}],
                    }
                }
            },
            "https://api.honeypot.is/v2/IsHoneypot": {
                "honeypotResult": {"isHoneypot": False},
                "simulationResult": {"buyTax": 2.0, "sellTax": 2.0},
            },
        }
    )
    agent = SecurityAgent(http, settings=Settings(_env_file=None))
    decision = await agent.audit_token("base", addr, liquidity_usd=8_000.0, is_new_pool=True)
    assert decision.passed is False
    assert decision.security_score <= 15
    assert any(r.startswith("low_liquidity") for r in decision.reject_reasons)
    assert "mintable_with_unlocked_lp" in decision.reject_reasons
    assert any(r.startswith("concentrated_holders") for r in decision.reject_reasons)


@pytest.mark.asyncio
async def test_solana_rugcheck_pass_and_reject():
    good_mint = "So11111111111111111111111111111111111111112"
    bad_mint = "Rug1111111111111111111111111111111111111111"
    http = _StubHTTP(
        {
            f"https://api.rugcheck.xyz/v1/tokens/{good_mint}/report/summary": {
                "rugged": False,
                "mintAuthority": None,
                "freezeAuthority": None,
                "lpLockedPct": 98.0,
                "topHolders": [{"pct": 8.5}, {"pct": 5.0}],
                "risks": [],
            },
            f"https://api.rugcheck.xyz/v1/tokens/{bad_mint}/report/summary": {
                "rugged": False,
                "mintAuthority": "DevAuth123",
                "freezeAuthority": "DevAuth123",
                "lpLockedPct": 10.0,
                "topHolders": [{"pct": 55.0}],
                "risks": [{"name": "Mintable", "level": "danger"}],
            },
        }
    )
    agent = SecurityAgent(http, settings=Settings(_env_file=None))

    good = await agent.audit_token("solana", good_mint, liquidity_usd=90_000.0)
    assert good.passed is True
    assert good.security_score == 100

    bad = await agent.audit_token("solana", bad_mint, liquidity_usd=90_000.0, is_new_pool=True)
    assert bad.passed is False
    assert "mintable_with_unlocked_lp" in bad.reject_reasons
    assert any(r.startswith("concentrated_holders") for r in bad.reject_reasons)

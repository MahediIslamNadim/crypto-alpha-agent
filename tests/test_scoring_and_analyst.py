"""Tests for Step 6: CatalystAgent, 0-100 ConvictionScoringEngine, and ChiefAnalystAgent."""

from __future__ import annotations

import json
from typing import Any

import aiohttp
import pytest

from crypto_alpha.agents.analyst import (
    ChiefAnalystAgent,
    MultiLLMRouter,
    extract_json_object,
)
from crypto_alpha.agents.catalyst import (
    AnnouncementEvent,
    CatalystAgent,
    parse_defillama_protocols,
)
from crypto_alpha.scoring.engine import ConvictionInput, ConvictionScoringEngine


class _FakeLLMHTTPClient:
    def __init__(self, responses: list[dict[str, Any] | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[str] = []

    async def get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        _ = (url, params, headers)
        return []

    async def post_json(
        self,
        url: str,
        payload: dict[str, Any],
        *,
        headers: dict[str, str] | None = None,
    ) -> Any:
        _ = (payload, headers)
        self.calls.append(url)
        outcome = self._responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_catalyst_agent_listing_and_tvl_breakout_correlation() -> None:
    snapshots = parse_defillama_protocols(
        [
            {
                "name": "Aerodrome",
                "symbol": "AERO",
                "chain": "Base",
                "tvl": 450_000_000,
                "change_1d": 22.5,
                "change_7d": 48.0,
            },
            {
                "name": "TinyDex",
                "symbol": "TINY",
                "tvl": 200_000,
                "change_1d": 50.0,
            },
        ],
        min_tvl_usd=5_000_000.0,
    )
    assert len(snapshots) == 1
    assert snapshots[0].symbol == "AERO"

    announcements = [
        AnnouncementEvent(
            title="Binance Will List AERO (Aerodrome) with Seed Tag",
            url="https://www.binance.com/en/support/announcement/123",
            source="binance_official",
            symbols=["AERO"],
            flags=["listing"],
            is_official=True,
        ),
    ]

    agent = CatalystAgent()
    result = agent.evaluate(
        "AEROUSDT",
        announcements=announcements,
        tvl_snapshots=snapshots,
    )
    assert result.symbol == "AERO"
    assert result.polarity == "BULLISH"
    assert result.tier == "TIER_1_LISTING"
    assert result.catalyst_score == 100
    assert result.tvl_snapshot is not None
    assert len(result.reasons) == 2


def test_catalyst_agent_detects_bearish_risk_and_discounts_unofficial_rumor() -> None:
    agent = CatalystAgent()

    rumor = AnnouncementEvent(
        title="Random blog says RMR will list soon",
        source="unknown_blog",
        symbols=["RMR"],
        flags=["listing"],
        is_official=False,
    )
    rumor_res = agent.evaluate("RMRUSDT", announcements=[rumor])
    assert rumor_res.catalyst_score == 10
    assert rumor_res.tier == "NONE"

    hack = AnnouncementEvent(
        title="Bybit Notice of Delisting and Exploit Investigation for BAD",
        source="bybit_official",
        symbols=["BAD"],
        flags=["delist", "exploit"],
        is_official=True,
    )
    risk_res = agent.evaluate("BADUSDT", announcements=[hack])
    assert risk_res.polarity == "BEARISH"
    assert risk_res.tier == "RISK_ALERT"
    assert risk_res.catalyst_score == 0


def test_conviction_scoring_engine_weights_and_security_kill_switch() -> None:
    engine = ConvictionScoringEngine(alert_threshold=60, high_conviction_threshold=75)

    # Hard kill-switch: security_passed=False always zeroes out conviction.
    killed = engine.score(
        ConvictionInput(
            security_passed=False,
            security_score=0.0,
            security_kill_reasons=["Honeypot detected"],
            smart_money_score=95.0,
            price_volume_score=90.0,
            catalyst_score=100.0,
            market_regime="BULLISH",
        )
    )
    assert killed.score == 0
    assert killed.grade == "F"
    assert killed.verdict == "IGNORE"
    assert killed.should_alert is False
    assert killed.should_invoke_llm is False

    # Grade A+ high-conviction setup across all 5 factors.
    top = engine.score(
        ConvictionInput(
            security_passed=True,
            security_score=92.0,
            smart_money_score=88.0,
            price_volume_score=85.0,
            catalyst_score=90.0,
            catalyst_polarity="BULLISH",
            direction="PUMP",
            market_regime="BULLISH",
        )
    )
    assert top.score == 90
    assert top.grade == "A+"
    assert top.verdict == "WATCH_HIGH"
    assert top.should_alert is True
    assert top.should_invoke_llm is True

    # Bearish catalyst penalty downgrades an otherwise decent signal.
    penalized = engine.score(
        ConvictionInput(
            security_passed=True,
            security_score=80.0,
            smart_money_score=60.0,
            price_volume_score=70.0,
            catalyst_score=0.0,
            catalyst_polarity="BEARISH",
            direction="PUMP",
            market_regime="NEUTRAL",
        )
    )
    assert penalized.score == 30
    assert penalized.verdict == "IGNORE"


def test_extract_json_object_handles_fenced_and_wrapped_output() -> None:
    raw = 'Here is the analysis:\n```json\n{"verdict": "WATCH_HIGH", "summary_bn": "ভালো"}\n```'
    parsed = extract_json_object(raw)
    assert parsed is not None
    assert parsed["verdict"] == "WATCH_HIGH"
    assert extract_json_object("not valid json at all") is None


@pytest.mark.asyncio
async def test_chief_analyst_multi_llm_fallback_to_gemini_and_deterministic() -> None:
    engine = ConvictionScoringEngine()
    conviction = engine.score(
        ConvictionInput(
            security_passed=True,
            security_score=90.0,
            smart_money_score=85.0,
            price_volume_score=80.0,
            catalyst_score=80.0,
            market_regime="BULLISH",
        )
    )

    gemini_json = json.dumps(
        {
            "verdict": "WATCH_HIGH",
            "summary_bn": "AERO টোকেনে স্মার্ট-মানি ও লিস্টিং কনফ্লুয়েন্স শক্তিশালী।",
            "summary_en": "Strong smart-money and listing confluence on AERO.",
            "bull_case": ["Tier-1 wallets accumulating", "Official Binance listing"],
            "bear_case": ["Post-listing volatility"],
            "red_flags": [],
            "entry_plan": "Scale in on pullback near VWAP.",
            "invalidation_level": "Close below breakout base.",
        },
        ensure_ascii=False,
    )

    # Primary OpenAI-compat fails -> auto-fallback to Gemini succeeds.
    fake_http = _FakeLLMHTTPClient(
        [
            aiohttp.ClientError("local vllm timeout"),
            {
                "candidates": [
                    {"content": {"parts": [{"text": gemini_json}]}}
                ]
            },
        ]
    )
    router = MultiLLMRouter(
        fake_http,  # type: ignore[arg-type]
        openai_base_url="http://127.0.0.1:8000/v1",
        openai_models=["qwen2.5-14b"],
        gemini_api_key="test-key",
        gemini_model="gemini-2.5-flash",
    )
    analyst = ChiefAnalystAgent(router)
    thesis = await analyst.analyze(
        symbol="AERO",
        chain="base",
        conviction=conviction,
        evidence={"tvl_usd": 450_000_000},
    )
    assert thesis.provider_used == "gemini:gemini-2.5-flash"
    assert thesis.verdict == "WATCH_HIGH"
    assert "AERO" in thesis.summary_bn
    assert len(thesis.bull_case) == 2
    assert len(fake_http.calls) == 2

    # When all providers fail -> deterministic Bengali/English fallback without crashing.
    dead_http = _FakeLLMHTTPClient([aiohttp.ClientError("down"), TimeoutError("down")])
    dead_router = MultiLLMRouter(
        dead_http,  # type: ignore[arg-type]
        openai_base_url="http://127.0.0.1:8000/v1",
        openai_models=["qwen2.5-14b"],
        gemini_api_key="test-key",
    )
    fallback_thesis = await ChiefAnalystAgent(dead_router).analyze(
        symbol="AERO",
        chain="base",
        conviction=conviction,
        evidence={"tvl_usd": 450_000_000},
    )
    assert fallback_thesis.provider_used == "deterministic_fallback"
    assert "কনভিকশন স্কোর" in fallback_thesis.summary_bn
    assert fallback_thesis.conviction_score == conviction.score


@pytest.mark.asyncio
async def test_chief_analyst_from_settings_supports_freellmapi_and_gemini() -> None:
    from crypto_alpha.config import Settings

    freellm_cfg = Settings(
        _env_file=None,
        llm_api_base="http://127.0.0.1:3001/v1/",
        llm_api_key="freellmapi-unified-test",
        llm_models="auto,auto:fast",
    )
    fake_http = _FakeLLMHTTPClient(
        [
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "verdict": "WATCH_HIGH",
                                    "summary_bn": "FreeLLMAPI থেকে সফল বিশ্লেষণ।",
                                    "summary_en": "Successful analysis via FreeLLMAPI.",
                                    "bull_case": ["Strong smart-money inflow"],
                                    "bear_case": ["Short-term volatility"],
                                    "red_flags": [],
                                    "entry_plan": "Scale in gradually.",
                                    "invalidation_level": "Below support.",
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }
        ]
    )
    analyst = ChiefAnalystAgent.from_settings(fake_http, freellm_cfg)  # type: ignore[arg-type]
    assert analyst.router.openai_base_url == "http://127.0.0.1:3001/v1"
    assert analyst.router.openai_api_key == "freellmapi-unified-test"
    assert analyst.router.openai_models == ["auto", "auto:fast"]
    assert analyst.router.gemini_api_key == ""

    conviction = ConvictionScoringEngine().score(
        ConvictionInput(
            security_passed=True,
            security_score=90.0,
            smart_money_score=85.0,
            price_volume_score=80.0,
            catalyst_score=80.0,
            market_regime="BULLISH",
        )
    )
    thesis = await analyst.analyze(
        symbol="SOL",
        chain="solana",
        conviction=conviction,
        evidence={"source": "freellmapi_test"},
    )
    assert thesis.provider_used == "openai_compat:auto"
    assert thesis.verdict == "WATCH_HIGH"
    assert fake_http.calls == ["http://127.0.0.1:3001/v1/chat/completions"]

    gemini_cfg = Settings(
        _env_file=None,
        llm_api_base="https://generativelanguage.googleapis.com/v1beta",
        llm_api_key="gemini-test-key",
        llm_models="gemini-2.5-flash-lite,gemini-2.5-flash",
    )
    gemini_analyst = ChiefAnalystAgent.from_settings(fake_http, gemini_cfg)  # type: ignore[arg-type]
    assert gemini_analyst.router.openai_base_url == ""
    assert gemini_analyst.router.gemini_api_key == "gemini-test-key"
    assert gemini_analyst.router.gemini_model == "gemini-2.5-flash-lite"

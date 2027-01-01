"""Tests for Step 7: Async 5-Agent Orchestrator, Delivery Layer, Charts, and CLI."""

from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING, Any

import pytest

from crypto_alpha.agents.analyst import ChiefAnalystAgent, MultiLLMRouter
from crypto_alpha.agents.catalyst import AnnouncementEvent, ProtocolTvlSnapshot
from crypto_alpha.agents.orchestrator import AlphaOrchestrator, InvestigationTask
from crypto_alpha.delivery.charts import (
    CandlePoint,
    WhaleFlowBar,
    cleanup_old_charts,
    render_candle_chart,
    render_whale_flow_chart,
)
from crypto_alpha.delivery.ntfy_client import (
    NtfyClient,
    sanitize_header_value,
    truncate_utf8_safe,
)
from crypto_alpha.main import main as cli_main
from crypto_alpha.storage.db import Database

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Self


class _FakeResp:
    def __init__(self, status: int = 200) -> None:
        self.status = status

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


class _FakeNtfySession:
    def __init__(self) -> None:
        self.posts: list[dict[str, Any]] = []
        self.puts: list[dict[str, Any]] = []
        self.closed = False

    def post(self, url: str, *, json: Any = None, headers: Any = None, timeout: Any = None) -> _FakeResp:
        _ = timeout
        self.posts.append({"url": url, "json": json, "headers": headers})
        return _FakeResp(200)

    def put(self, url: str, *, data: bytes = b"", headers: Any = None, timeout: Any = None) -> _FakeResp:
        _ = timeout
        self.puts.append({"url": url, "size": len(data), "headers": headers})
        return _FakeResp(200)


class _FakeAnalystHTTP:
    def __init__(self) -> None:
        self.calls = 0

    async def post_json(self, url: str, payload: dict[str, Any], *, headers: Any = None) -> Any:
        _ = (url, payload, headers)
        self.calls += 1
        return {
            "choices": [
                {
                    "message": {
                        "content": (
                            '{"verdict":"WATCH_HIGH","summary_bn":"শক্তিশালী আলফা সিগন্যাল।",'
                            '"summary_en":"Strong alpha signal.","bull_case":["Listing"],'
                            '"bear_case":["Volatility"],"red_flags":[]}'
                        )
                    }
                }
            ]
        }


def test_utf8_safe_truncation_and_header_sanitization() -> None:
    bengali = "ক্রিপ্টো আলফা সিগন্যাল " * 20
    truncated = truncate_utf8_safe(bengali, max_bytes=45)
    encoded = truncated.encode("utf-8")
    assert len(encoded) <= 45
    assert encoded.decode("utf-8") == truncated

    sanitized = sanitize_header_value("বাংলা অ্যালার্ট\r\nInjected: yes")
    assert "\r" not in sanitized
    assert "\n" not in sanitized
    sanitized.encode("ascii")


def test_dark_theme_charts_and_24h_cleanup(tmp_path: Path) -> None:
    old_png = tmp_path / "stale_chart.png"
    old_png.write_bytes(b"old")
    old_ts = time.time() - (26 * 3600)
    os.utime(old_png, (old_ts, old_ts))

    candles = [
        CandlePoint(
            timestamp=1_700_000_000 + i * 60,
            open=1.0 + i * 0.05,
            high=1.1 + i * 0.05,
            low=0.95 + i * 0.05,
            close=1.04 + i * 0.05,
            volume=10_000 + i * 2_000,
        )
        for i in range(5)
    ]
    candle_path = render_candle_chart("AERO", candles, output_dir=tmp_path, subtitle="Grade A+")
    assert candle_path.is_file()
    assert candle_path.read_bytes().startswith(b"\x89PNG")
    assert not old_png.exists()

    whale_path = render_whale_flow_chart(
        "AERO",
        [WhaleFlowBar(label="Tier-1 A", buy_usd=45_000, sell_usd=5_000)],
        output_dir=tmp_path,
    )
    assert whale_path.is_file()
    assert cleanup_old_charts(tmp_path, max_age_hours=24.0) == 0


@pytest.mark.asyncio
async def test_ntfy_client_sends_utf8_json_and_chart_attachment(tmp_path: Path) -> None:
    chart_file = tmp_path / "chart.png"
    chart_file.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    fake_session = _FakeNtfySession()
    client = NtfyClient(
        base_url="https://ntfy.example.com",
        topic="crypto-alpha-alerts",
        token="secret-tok",
        session=fake_session,  # type: ignore[arg-type]
    )

    ok = await client.send_alert(
        title="বাংলা অ্যালার্ট: AERO",
        message="কনভিকশন স্কোর ৯০/১০০",
        priority=5,
        tags=["rocket"],
        chart_path=chart_file,
    )
    assert ok is True
    assert len(fake_session.posts) == 1
    assert fake_session.posts[0]["json"]["topic"] == "crypto-alpha-alerts"
    assert fake_session.posts[0]["headers"]["Authorization"] == "Bearer secret-tok"
    assert len(fake_session.puts) == 1
    assert fake_session.puts[0]["headers"]["Filename"] == "chart.png"


@pytest.mark.asyncio
async def test_orchestrator_bounded_pipeline_alerts_alpha_and_blocks_rug(tmp_path: Path) -> None:
    fake_llm_http = _FakeAnalystHTTP()
    router = MultiLLMRouter(
        fake_llm_http,  # type: ignore[arg-type]
        openai_base_url="http://127.0.0.1:8000/v1",
        openai_models=["qwen2.5"],
    )
    analyst = ChiefAnalystAgent(router)

    fake_ntfy_session = _FakeNtfySession()
    ntfy = NtfyClient(
        base_url="https://ntfy.example.com",
        topic="alpha-test",
        session=fake_ntfy_session,  # type: ignore[arg-type]
    )

    candles = [
        CandlePoint(
            timestamp=1_700_000_000 + i * 60,
            open=2.0 + i * 0.1,
            high=2.2 + i * 0.1,
            low=1.9 + i * 0.1,
            close=2.15 + i * 0.1,
            volume=30_000 + i * 5_000,
        )
        for i in range(4)
    ]

    async with Database(tmp_path / "orch.db") as db:
        orch = AlphaOrchestrator(
            analyst=analyst,
            db=db,
            ntfy=ntfy,
            chart_dir=tmp_path / "charts",
            max_concurrency=2,
        )
        tasks = [
            InvestigationTask(
                symbol="AERO",
                chain="base",
                entry_price=2.45,
                price_volume_score=85.0,
                direction="PUMP",
                market_regime="BULLISH",
                security_passed_override=True,
                security_score_override=95.0,
                announcements=[
                    AnnouncementEvent(
                        title="Binance Will List AERO",
                        source="binance_official",
                        symbols=["AERO"],
                        flags=["listing"],
                        is_official=True,
                    )
                ],
                tvl_snapshots=[
                    ProtocolTvlSnapshot(
                        protocol="Aerodrome",
                        symbol="AERO",
                        tvl_usd=450_000_000,
                        change_1d_pct=20.0,
                    )
                ],
                candles=candles,
            ),
            InvestigationTask(
                symbol="HONEYPOT",
                chain="bsc",
                entry_price=0.0001,
                price_volume_score=99.0,
                security_passed_override=False,
                security_kill_reasons_override=["Honeypot detected"],
            ),
        ]

        outcomes = await orch.run_batch(tasks)
        assert len(outcomes) == 2

        good, bad = outcomes
        assert good.conviction.should_alert is True
        assert good.thesis is not None
        assert good.thesis.provider_used == "openai_compat:qwen2.5"
        assert good.signal_id is not None and good.signal_id > 0
        assert good.alert_sent is True
        assert good.chart_path is not None

        # Honeypot is blocked at security gate -> zero LLM calls, zero alerts.
        assert bad.conviction.score == 0
        assert bad.conviction.grade == "F"
        assert bad.thesis is None
        assert bad.signal_id is None
        assert bad.alert_sent is False
        assert fake_llm_http.calls == 1


def test_cli_selftest_exits_zero() -> None:
    assert cli_main(["selftest"]) == 0

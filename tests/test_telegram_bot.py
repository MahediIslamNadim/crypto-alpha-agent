"""Tests for Step 9: Interactive Telegram Bot (Bengali cards, inline buttons, commands)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from crypto_alpha.delivery.telegram_bot import (
    TelegramBotClient,
    TelegramBotHandler,
    build_alert_keyboard,
    format_alert_card_bn,
    parse_command,
)
from crypto_alpha.storage.db import Database
from crypto_alpha.storage.models import AlertOutcomeRecord, SignalRecord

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


class _FakeTelegramSession:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    def post(
        self,
        url: str,
        *,
        json: Any = None,
        data: Any = None,
        timeout: Any = None,
    ) -> _FakeResp:
        _ = timeout
        self.calls.append({"url": url, "json": json, "data": data})
        return _FakeResp(200)


def test_bengali_alert_card_escaping_and_keyboard_limits() -> None:
    card = format_alert_card_bn(
        symbol="aero",
        chain="base",
        score=91,
        grade="A+",
        verdict="WATCH_HIGH",
        entry_price=1.25,
        summary_bn="স্মার্ট-মানি <বাই> & লিস্টিং",
        reasons=["Binance listing", "Tier-1 whale buy"],
        liquidity_usd=450_000.0,
        volume_24h=2_500_000.0,
    )
    assert "AERO" in card
    assert "91/100" in card
    assert "&lt;বাই&gt; &amp; লিস্টিং" in card
    assert "আর্থিক পরামর্শ নয়" in card

    kb = build_alert_keyboard(
        chain="solana",
        symbol="BONK2",
        wallet_or_token="7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU",
    )
    rows = kb["inline_keyboard"]
    assert len(rows) == 2
    labels = [btn["text"] for row in rows for btn in row]
    assert "🔍 Deep Audit" in labels
    assert "🐋 Track Wallet" in labels
    assert "🔇 Mute 24h" in labels
    assert "📉 Show Chart" in labels
    for row in rows:
        for btn in row:
            assert len(btn["callback_data"].encode("utf-8")) <= 64

    assert parse_command("/audit@CryptoAlphaBot aero base") == ("/audit", ["aero", "base"])
    assert parse_command("hello world") == ("", [])


@pytest.mark.asyncio
async def test_telegram_commands_audit_top_and_stats(tmp_path: Path) -> None:
    async with Database(tmp_path / "tg.db") as db:
        s1 = await db.insert_signal(
            SignalRecord(
                chain="base",
                symbol="AERO",
                signal_type="SMART_MONEY_CLUSTER",
                entry_price=1.0,
                conviction_score=90,
                verdict="WATCH_HIGH",
                ai_summary_bn="শক্তিশালী লিস্টিং ও স্মার্ট-মানি সিগন্যাল।",
            )
        )
        await db.insert_signal(
            SignalRecord(
                chain="solana",
                symbol="WIF",
                signal_type="CEX_PUMP",
                entry_price=2.5,
                conviction_score=76,
                verdict="WATCH_HIGH",
            )
        )
        await db.upsert_alert_outcome(
            AlertOutcomeRecord(
                signal_id=s1,
                price_24h=1.20,
                max_gain_pct=25.0,
                max_drawdown_pct=-3.0,
            )
        )

        handler = TelegramBotHandler(db=db)

        help_text = await handler.handle_command("/help")
        assert "/audit" in help_text
        assert "/top" in help_text
        assert "/stats" in help_text

        audit_text = await handler.handle_command("/audit AERO base")
        assert "AERO" in audit_text
        assert "90/100" in audit_text
        assert "শক্তিশালী লিস্টিং" in audit_text

        top_text = await handler.handle_command("/top 2")
        assert top_text.index("AERO") < top_text.index("WIF")

        stats_text = await handler.handle_command("/stats")
        assert "100.00%" in stats_text
        assert "SMART_MONEY_CLUSTER" in stats_text


@pytest.mark.asyncio
async def test_telegram_inline_callbacks_and_mute_24h(tmp_path: Path) -> None:
    fake_chart = tmp_path / "aero.png"
    fake_chart.write_bytes(b"\x89PNG\r\n\x1a\n")

    async def on_chart(chain: str, symbol: str) -> Path | None:
        _ = (chain, symbol)
        return fake_chart

    async with Database(tmp_path / "tg_cb.db") as db:
        handler = TelegramBotHandler(db=db, chart_callback=on_chart)

        track_msg, _ = await handler.handle_callback_query("track:base:0xAbC123")
        assert "ওয়াচলিস্টে" in track_msg
        wallet = await db.get_smart_wallet("base", "0xabc123")
        assert wallet is not None
        assert wallet.label == "tg_watchlist"

        mute_msg, _ = await handler.handle_callback_query("mute:base:AERO", now=1_000.0)
        assert "২৪ ঘণ্টার জন্য মিউট" in mute_msg
        assert await handler.is_muted("base", "AERO", now=1_500.0) is True
        assert await handler.is_muted("base", "AERO", now=1_000.0 + 90_000.0) is False

        chart_msg, chart_path = await handler.handle_callback_query("chart:base:AERO")
        assert "চার্ট" in chart_msg
        assert chart_path == fake_chart


@pytest.mark.asyncio
async def test_telegram_bot_client_send_alert_card_and_photo(tmp_path: Path) -> None:
    chart_file = tmp_path / "chart.png"
    chart_file.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    fake_session = _FakeTelegramSession()
    client = TelegramBotClient(
        bot_token="123:test-token",
        chat_id="999888",
        session=fake_session,  # type: ignore[arg-type]
    )

    ok_card = await client.send_alert_card(
        symbol="AERO",
        chain="base",
        score=89,
        grade="A+",
        verdict="WATCH_HIGH",
        entry_price=1.42,
        summary_bn="ব্রেকআউট নিশ্চিত",
    )
    assert ok_card is True
    assert fake_session.calls[0]["url"].endswith("/sendMessage")
    assert fake_session.calls[0]["json"]["chat_id"] == "999888"
    assert fake_session.calls[0]["json"]["reply_markup"]["inline_keyboard"]

    ok_photo = await client.send_photo(chart_file, caption="AERO Chart")
    assert ok_photo is True
    assert fake_session.calls[1]["url"].endswith("/sendPhoto")
    assert fake_session.calls[1]["data"] is not None

    ok_cb = await client.answer_callback_query("cb_1", text="Done")
    assert ok_cb is True
    assert fake_session.calls[2]["url"].endswith("/answerCallbackQuery")

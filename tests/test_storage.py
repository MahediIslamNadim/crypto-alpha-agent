"""Tests for async SQLite (WAL) storage, FIFO deduplication, and CRUD."""

from pathlib import Path

import pytest

from crypto_alpha.storage import (
    AlertOutcomeRecord,
    Database,
    PaperTradeRecord,
    SignalRecord,
    SmartWalletRecord,
    TokenAuditRecord,
)


@pytest.mark.asyncio
async def test_wal_mode_and_foreign_keys_enabled(tmp_path: Path):
    db_path = tmp_path / "nested" / "alpha.db"
    async with Database(db_path) as db:
        async with db.conn.execute("PRAGMA journal_mode;") as cur:
            mode = (await cur.fetchone())[0]
        async with db.conn.execute("PRAGMA foreign_keys;") as cur:
            fk = (await cur.fetchone())[0]

    assert mode.lower() == "wal"
    assert fk == 1
    assert db_path.exists()


@pytest.mark.asyncio
async def test_fifo_deduplication_evicts_strictly_oldest(tmp_path: Path):
    async with Database(tmp_path / "dedup.db") as db:
        # Insert 5 pool IDs with max_items=3 -> oldest 2 must be evicted, newest 3 kept.
        for i in range(5):
            inserted = await db.mark_seen_if_new("pools", f"pool_{i}", max_items=3, now=1000 + i)
            assert inserted is True

        # Duplicate check on newest item returns False
        assert await db.mark_seen_if_new("pools", "pool_4", max_items=3, now=1010) is False

        # Strictly oldest evicted, strictly newest retained
        assert await db.is_seen("pools", "pool_0") is False
        assert await db.is_seen("pools", "pool_1") is False
        assert await db.is_seen("pools", "pool_2") is True
        assert await db.is_seen("pools", "pool_3") is True
        assert await db.is_seen("pools", "pool_4") is True

        # Namespace isolation: 'news' kind is independent of 'pools'
        assert await db.mark_seen_if_new("news", "pool_4", max_items=3, now=2000) is True
        assert await db.is_seen("news", "pool_4") is True


@pytest.mark.asyncio
async def test_cooldown_and_kv_state(tmp_path: Path):
    async with Database(tmp_path / "kv.db") as db:
        assert await db.get_kv("blocks:bsc") is None
        await db.set_kv("blocks:bsc", 42_000_000, now=1000)
        assert await db.get_kv("blocks:bsc") == 42_000_000

        # Cooldown window = 10 min (600s)
        assert await db.cooldown_ok("move:BTCUSDT:up", minutes=10, now=1000.0) is True
        assert await db.cooldown_ok("move:BTCUSDT:up", minutes=10, now=1599.0) is False
        assert await db.cooldown_ok("move:BTCUSDT:up", minutes=10, now=1600.0) is True


@pytest.mark.asyncio
async def test_signals_outcomes_and_paper_trades_lifecycle(tmp_path: Path):
    async with Database(tmp_path / "signals.db") as db:
        sig_id = await db.insert_signal(
            SignalRecord(
                created_at=1_700_000_000,
                chain="BSC",
                symbol="alpha",
                token_address="0xAbCd",
                signal_type="pump",
                entry_price=1.25,
                volume_24h=500_000.0,
                liquidity_usd=120_000.0,
                conviction_score=88,
                verdict="WATCH_HIGH",
                ai_summary_bn="উচ্চ কনভিকশন সিগন্যাল",
                raw_evidence={"vol_ratio": 4.2},
            )
        )
        recent = await db.get_recent_signals(limit=10, min_score=80)
        assert len(recent) == 1
        assert recent[0].id == sig_id
        assert recent[0].chain == "bsc"
        assert recent[0].symbol == "ALPHA"
        assert recent[0].token_address == "0xabcd"
        assert recent[0].raw_evidence == {"vol_ratio": 4.2}

        await db.upsert_alert_outcome(
            AlertOutcomeRecord(
                signal_id=sig_id,
                price_1h=1.40,
                price_4h=1.50,
                max_gain_pct=20.0,
                max_drawdown_pct=-3.5,
                evaluated_at=1_700_014_400,
            )
        )
        outcome = await db.get_alert_outcome(sig_id)
        assert outcome is not None
        assert outcome.price_4h == 1.50
        assert outcome.max_gain_pct == 20.0

        trade_id = await db.insert_paper_trade(
            PaperTradeRecord(
                signal_id=sig_id,
                symbol="alpha",
                entry_price=1.25,
                stop_loss=1.10,
                take_profit=1.60,
                opened_at=1_700_000_000,
            )
        )
        open_trades = await db.list_open_paper_trades()
        assert len(open_trades) == 1
        assert open_trades[0].id == trade_id

        pnl = await db.close_paper_trade(trade_id, exit_price=1.50, status="TP_HIT", closed_at=1_700_003_600)
        assert pnl == pytest.approx(20.0)
        assert await db.list_open_paper_trades() == []


@pytest.mark.asyncio
async def test_token_audit_cache_ttl_and_smart_wallets(tmp_path: Path):
    async with Database(tmp_path / "audit.db") as db:
        await db.upsert_token_audit(
            TokenAuditRecord(
                chain="BSC",
                token_address="0x1111",
                audited_at=1000,
                is_honeypot=False,
                buy_tax=1.0,
                sell_tax=2.0,
                lp_locked_pct=95.0,
                top10_holder_pct=18.5,
                security_score=92,
                raw_audit={"provider": "goplus"},
            )
        )
        fresh = await db.get_token_audit("bsc", "0x1111", max_age_sec=600, now=1500)
        assert fresh is not None
        assert fresh.security_score == 92
        assert fresh.is_honeypot is False

        stale = await db.get_token_audit("bsc", "0x1111", max_age_sec=600, now=1601)
        assert stale is None

        await db.upsert_smart_wallet(
            SmartWalletRecord(
                chain="bsc",
                wallet_address="0xAAA",
                label="tier1_smart",
                win_rate_24h=0.72,
                total_tracked_buys=14,
                is_excluded=False,
                updated_at=1000,
            )
        )
        await db.upsert_smart_wallet(
            SmartWalletRecord(
                chain="bsc",
                wallet_address="0xBBB",
                label="cex_hot",
                win_rate_24h=0.0,
                total_tracked_buys=500,
                is_excluded=True,
                updated_at=1000,
            )
        )
        active = await db.list_smart_wallets(chain="bsc", include_excluded=False)
        assert [w.wallet_address for w in active] == ["0xaaa"]
        all_wallets = await db.list_smart_wallets(chain="bsc", include_excluded=True)
        assert len(all_wallets) == 2

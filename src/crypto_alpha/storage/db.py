"""Async SQLite (WAL) database manager with ordered FIFO deduplication."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from typing import Self

import aiosqlite

from crypto_alpha.storage.models import (
    SCHEMA_DDL,
    AlertOutcomeRecord,
    PaperTradeRecord,
    SignalRecord,
    SmartWalletRecord,
    TokenAuditRecord,
    TradeStatusType,
)


class Database:
    """Async SQLite database wrapper with WAL mode, FIFO dedup, and typed CRUD."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._conn: aiosqlite.Connection | None = None

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected. Call await db.connect() first.")
        return self._conn

    async def connect(self) -> None:
        """Open SQLite connection, enable WAL mode, and apply schema DDL."""
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA synchronous=NORMAL;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")
        await self._conn.execute("PRAGMA busy_timeout=5000;")
        for stmt in SCHEMA_DDL:
            await self._conn.execute(stmt)
        await self._conn.commit()

    async def close(self) -> None:
        """Close the active SQLite connection."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    # ---------------- Key-Value State ----------------

    async def get_kv(self, key: str, default: Any = None) -> Any:
        """Fetch a JSON-decoded value from `kv_state`."""
        async with self.conn.execute(
            "SELECT value_json FROM kv_state WHERE key = ?", (key,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return default
        return json.loads(row["value_json"])

    async def set_kv(self, key: str, value: Any, now: int | None = None) -> None:
        """Upsert a JSON-serializable value in `kv_state`."""
        ts = int(time.time()) if now is None else int(now)
        payload = json.dumps(value, ensure_ascii=False)
        await self.conn.execute(
            """
            INSERT INTO kv_state (key, value_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (key, payload, ts),
        )
        await self.conn.commit()

    # ---------------- Ordered FIFO Deduplication ----------------

    async def is_seen(self, kind: str, item_key: str) -> bool:
        """Return True if `(kind, item_key)` already exists in `seen_items`."""
        async with self.conn.execute(
            "SELECT 1 FROM seen_items WHERE kind = ? AND item_key = ? LIMIT 1",
            (kind, item_key),
        ) as cursor:
            return (await cursor.fetchone()) is not None

    async def mark_seen_if_new(
        self,
        kind: str,
        item_key: str,
        max_items: int = 1500,
        now: int | None = None,
    ) -> bool:
        """Atomically record `(kind, item_key)` if unseen and enforce FIFO cap.

        Returns True if the item was newly inserted, False if it was already seen.
        """
        ts = int(time.time()) if now is None else int(now)
        cursor = await self.conn.execute(
            """
            INSERT OR IGNORE INTO seen_items (kind, item_key, seen_at)
            VALUES (?, ?, ?)
            """,
            (kind, item_key, ts),
        )
        inserted = cursor.rowcount > 0
        if inserted and max_items > 0:
            await self.prune_seen(kind, max_items, commit=False)
        await self.conn.commit()
        return inserted

    async def prune_seen(self, kind: str, max_items: int, commit: bool = True) -> int:
        """Keep only the newest `max_items` rows for `kind`, evicting oldest strictly FIFO."""
        cursor = await self.conn.execute(
            """
            DELETE FROM seen_items
            WHERE kind = ?
              AND id NOT IN (
                  SELECT id FROM seen_items
                  WHERE kind = ?
                  ORDER BY seen_at DESC, id DESC
                  LIMIT ?
              )
            """,
            (kind, kind, max_items),
        )
        if commit:
            await self.conn.commit()
        return cursor.rowcount

    # ---------------- Cooldown Gate ----------------

    async def cooldown_ok(self, key: str, minutes: int, now: float | None = None) -> bool:
        """Return True if `key` is outside cooldown window, recording current timestamp."""
        ts = time.time() if now is None else float(now)
        kv_key = f"cooldown:{key}"
        last = await self.get_kv(kv_key, 0.0)
        if ts - float(last) < minutes * 60:
            return False
        await self.set_kv(kv_key, ts, now=int(ts))
        return True

    # ---------------- Signals ----------------

    async def insert_signal(self, signal: SignalRecord) -> int:
        """Insert a signal record and return its primary key ID."""
        cursor = await self.conn.execute(
            """
            INSERT INTO signals (
                created_at, chain, symbol, token_address, signal_type,
                entry_price, volume_24h, liquidity_usd, conviction_score,
                verdict, ai_summary_bn, raw_evidence_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                signal.created_at,
                signal.chain.lower(),
                signal.symbol.upper(),
                signal.token_address.lower() if signal.token_address else None,
                signal.signal_type,
                signal.entry_price,
                signal.volume_24h,
                signal.liquidity_usd,
                signal.conviction_score,
                signal.verdict,
                signal.ai_summary_bn,
                json.dumps(signal.raw_evidence, ensure_ascii=False),
            ),
        )
        await self.conn.commit()
        return int(cursor.lastrowid)

    async def get_recent_signals(
        self,
        limit: int = 50,
        min_score: int = 0,
    ) -> list[SignalRecord]:
        """Return recent signals ordered newest-first, optionally filtered by score."""
        async with self.conn.execute(
            """
            SELECT * FROM signals
            WHERE conviction_score >= ?
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (min_score, limit),
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            SignalRecord(
                id=row["id"],
                created_at=row["created_at"],
                chain=row["chain"],
                symbol=row["symbol"],
                token_address=row["token_address"],
                signal_type=row["signal_type"],
                entry_price=row["entry_price"],
                volume_24h=row["volume_24h"],
                liquidity_usd=row["liquidity_usd"],
                conviction_score=row["conviction_score"],
                verdict=row["verdict"],
                ai_summary_bn=row["ai_summary_bn"],
                raw_evidence=json.loads(row["raw_evidence_json"]),
            )
            for row in rows
        ]

    # ---------------- Token Audits ----------------

    async def upsert_token_audit(self, audit: TokenAuditRecord) -> None:
        """Insert or update a cached token security audit."""
        await self.conn.execute(
            """
            INSERT INTO token_audits (
                chain, token_address, audited_at, is_honeypot, buy_tax,
                sell_tax, lp_locked_pct, top10_holder_pct, security_score, raw_audit_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chain, token_address) DO UPDATE SET
                audited_at = excluded.audited_at,
                is_honeypot = excluded.is_honeypot,
                buy_tax = excluded.buy_tax,
                sell_tax = excluded.sell_tax,
                lp_locked_pct = excluded.lp_locked_pct,
                top10_holder_pct = excluded.top10_holder_pct,
                security_score = excluded.security_score,
                raw_audit_json = excluded.raw_audit_json
            """,
            (
                audit.chain.lower(),
                audit.token_address.lower(),
                audit.audited_at,
                int(audit.is_honeypot),
                audit.buy_tax,
                audit.sell_tax,
                audit.lp_locked_pct,
                audit.top10_holder_pct,
                audit.security_score,
                json.dumps(audit.raw_audit, ensure_ascii=False),
            ),
        )
        await self.conn.commit()

    async def get_token_audit(
        self,
        chain: str,
        token_address: str,
        max_age_sec: int | None = None,
        now: int | None = None,
    ) -> TokenAuditRecord | None:
        """Return cached token audit if present and within `max_age_sec`."""
        async with self.conn.execute(
            """
            SELECT * FROM token_audits
            WHERE chain = ? AND token_address = ?
            """,
            (chain.lower(), token_address.lower()),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        if max_age_sec is not None:
            current_ts = int(time.time()) if now is None else int(now)
            if current_ts - int(row["audited_at"]) > max_age_sec:
                return None
        return TokenAuditRecord(
            chain=row["chain"],
            token_address=row["token_address"],
            audited_at=row["audited_at"],
            is_honeypot=bool(row["is_honeypot"]),
            buy_tax=row["buy_tax"],
            sell_tax=row["sell_tax"],
            lp_locked_pct=row["lp_locked_pct"],
            top10_holder_pct=row["top10_holder_pct"],
            security_score=row["security_score"],
            raw_audit=json.loads(row["raw_audit_json"] or "{}"),
        )

    # ---------------- Smart Wallets ----------------

    async def upsert_smart_wallet(self, wallet: SmartWalletRecord) -> None:
        """Insert or update a smart-money wallet record."""
        await self.conn.execute(
            """
            INSERT INTO smart_wallets (
                chain, wallet_address, label, win_rate_24h,
                total_tracked_buys, is_excluded, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chain, wallet_address) DO UPDATE SET
                label = excluded.label,
                win_rate_24h = excluded.win_rate_24h,
                total_tracked_buys = excluded.total_tracked_buys,
                is_excluded = excluded.is_excluded,
                updated_at = excluded.updated_at
            """,
            (
                wallet.chain.lower(),
                wallet.wallet_address.lower(),
                wallet.label,
                wallet.win_rate_24h,
                wallet.total_tracked_buys,
                int(wallet.is_excluded),
                wallet.updated_at,
            ),
        )
        await self.conn.commit()

    async def get_smart_wallet(
        self, chain: str, wallet_address: str
    ) -> SmartWalletRecord | None:
        """Fetch a single smart wallet by chain and address."""
        async with self.conn.execute(
            """
            SELECT * FROM smart_wallets
            WHERE chain = ? AND wallet_address = ?
            """,
            (chain.lower(), wallet_address.lower()),
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return SmartWalletRecord(
            chain=row["chain"],
            wallet_address=row["wallet_address"],
            label=row["label"],
            win_rate_24h=row["win_rate_24h"],
            total_tracked_buys=row["total_tracked_buys"],
            is_excluded=bool(row["is_excluded"]),
            updated_at=row["updated_at"],
        )

    async def list_smart_wallets(
        self,
        chain: str | None = None,
        include_excluded: bool = False,
    ) -> list[SmartWalletRecord]:
        """List smart wallets ordered by 24h win rate descending."""
        clauses: list[str] = []
        params: list[Any] = []
        if chain is not None:
            clauses.append("chain = ?")
            params.append(chain.lower())
        if not include_excluded:
            clauses.append("is_excluded = 0")
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        async with self.conn.execute(
            f"""
            SELECT * FROM smart_wallets
            {where_sql}
            ORDER BY win_rate_24h DESC, total_tracked_buys DESC
            """,
            tuple(params),
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            SmartWalletRecord(
                chain=row["chain"],
                wallet_address=row["wallet_address"],
                label=row["label"],
                win_rate_24h=row["win_rate_24h"],
                total_tracked_buys=row["total_tracked_buys"],
                is_excluded=bool(row["is_excluded"]),
                updated_at=row["updated_at"],
            )
            for row in rows
        ]

    # ---------------- Alert Outcomes ----------------

    async def upsert_alert_outcome(self, outcome: AlertOutcomeRecord) -> None:
        """Insert or update post-alert performance metrics."""
        await self.conn.execute(
            """
            INSERT INTO alert_outcomes (
                signal_id, price_1h, price_4h, price_24h, price_7d,
                max_gain_pct, max_drawdown_pct, evaluated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(signal_id) DO UPDATE SET
                price_1h = excluded.price_1h,
                price_4h = excluded.price_4h,
                price_24h = excluded.price_24h,
                price_7d = excluded.price_7d,
                max_gain_pct = excluded.max_gain_pct,
                max_drawdown_pct = excluded.max_drawdown_pct,
                evaluated_at = excluded.evaluated_at
            """,
            (
                outcome.signal_id,
                outcome.price_1h,
                outcome.price_4h,
                outcome.price_24h,
                outcome.price_7d,
                outcome.max_gain_pct,
                outcome.max_drawdown_pct,
                outcome.evaluated_at,
            ),
        )
        await self.conn.commit()

    async def get_alert_outcome(self, signal_id: int) -> AlertOutcomeRecord | None:
        """Fetch outcome record for a signal ID."""
        async with self.conn.execute(
            "SELECT * FROM alert_outcomes WHERE signal_id = ?", (signal_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        return AlertOutcomeRecord(
            signal_id=row["signal_id"],
            price_1h=row["price_1h"],
            price_4h=row["price_4h"],
            price_24h=row["price_24h"],
            price_7d=row["price_7d"],
            max_gain_pct=row["max_gain_pct"],
            max_drawdown_pct=row["max_drawdown_pct"],
            evaluated_at=row["evaluated_at"],
        )

    # ---------------- Paper Trades ----------------

    async def insert_paper_trade(self, trade: PaperTradeRecord) -> int:
        """Open a paper trade and return its ID."""
        cursor = await self.conn.execute(
            """
            INSERT INTO paper_trades (
                signal_id, symbol, entry_price, stop_loss, take_profit,
                exit_price, pnl_pct, status, opened_at, closed_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trade.signal_id,
                trade.symbol.upper(),
                trade.entry_price,
                trade.stop_loss,
                trade.take_profit,
                trade.exit_price,
                trade.pnl_pct,
                trade.status,
                trade.opened_at,
                trade.closed_at,
            ),
        )
        await self.conn.commit()
        return int(cursor.lastrowid)

    async def close_paper_trade(
        self,
        trade_id: int,
        exit_price: float,
        status: TradeStatusType,
        closed_at: int | None = None,
    ) -> float | None:
        """Close an open paper trade, compute PnL %, and return the PnL %."""
        async with self.conn.execute(
            "SELECT entry_price FROM paper_trades WHERE id = ?", (trade_id,)
        ) as cursor:
            row = await cursor.fetchone()
        if row is None:
            return None
        entry = float(row["entry_price"])
        pnl_pct = ((exit_price / entry) - 1.0) * 100.0 if entry > 0 else 0.0
        ts = int(time.time()) if closed_at is None else int(closed_at)
        await self.conn.execute(
            """
            UPDATE paper_trades
            SET exit_price = ?, pnl_pct = ?, status = ?, closed_at = ?
            WHERE id = ?
            """,
            (exit_price, pnl_pct, status, ts, trade_id),
        )
        await self.conn.commit()
        return pnl_pct

    async def list_open_paper_trades(self) -> list[PaperTradeRecord]:
        """Return all currently open paper trades."""
        async with self.conn.execute(
            "SELECT * FROM paper_trades WHERE status = 'OPEN' ORDER BY opened_at DESC"
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            PaperTradeRecord(
                id=row["id"],
                signal_id=row["signal_id"],
                symbol=row["symbol"],
                entry_price=row["entry_price"],
                stop_loss=row["stop_loss"],
                take_profit=row["take_profit"],
                exit_price=row["exit_price"],
                pnl_pct=row["pnl_pct"],
                status=row["status"],
                opened_at=row["opened_at"],
                closed_at=row["closed_at"],
            )
            for row in rows
        ]

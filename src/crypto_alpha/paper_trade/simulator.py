"""Grade A+ paper-trading sandbox with trailing SL/TP and backtest reporting."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from crypto_alpha.storage.db import Database


class PaperTradeConfig(BaseModel):
    """Risk and execution parameters for virtual paper-trading."""

    starting_equity_usd: float = Field(default=10_000.0, gt=0)
    position_size_usd: float = Field(default=1_000.0, gt=0)
    min_conviction_score: int = Field(default=85, ge=0, le=100)
    allowed_verdicts: tuple[str, ...] = ("BUY_ALPHA", "GRADE_A_PLUS", "WATCH_HIGH")
    stop_loss_pct: float = Field(default=8.0, gt=0, lt=100)
    trailing_stop_pct: float = Field(default=6.0, gt=0, lt=100)
    take_profit_pct: float = Field(default=25.0, gt=0)
    max_open_positions: int = Field(default=5, ge=1)


class PaperTradeState(BaseModel):
    """Represents a single open or closed simulated trade."""

    id: int | None = None
    signal_id: int | None = None
    chain: str
    symbol: str
    token_address: str | None = None
    status: str = "OPEN"
    entry_price: float
    exit_price: float | None = None
    highest_price: float
    stop_loss_price: float
    take_profit_price: float
    position_size_usd: float
    pnl_usd: float = 0.0
    pnl_pct: float = 0.0
    exit_reason: str | None = None
    opened_at: int
    closed_at: int | None = None


class EquityPoint(BaseModel):
    """Point along the simulated portfolio equity curve."""

    timestamp: int
    trade_id: int
    symbol: str
    equity_usd: float
    drawdown_pct: float


class BacktestReport(BaseModel):
    """Aggregated portfolio performance summary for closed paper trades."""

    starting_equity_usd: float
    ending_equity_usd: float
    total_return_pct: float
    total_trades: int
    open_trades: int
    closed_trades: int
    winning_trades: int
    losing_trades: int
    win_rate_pct: float
    gross_profit_usd: float
    gross_loss_usd: float
    profit_factor: float | None
    max_drawdown_pct: float
    equity_curve: list[EquityPoint] = Field(default_factory=list)


class PaperTradingSimulator:
    """Async SQLite-backed paper-trading engine for Grade A+ alpha signals."""

    def __init__(self, db: Database, config: PaperTradeConfig | None = None) -> None:
        self.db = db
        self.config = config or PaperTradeConfig()

    async def ensure_schema(self) -> None:
        """Ensure the `paper_trade_positions` table exists without altering legacy tables."""
        await self.db.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS paper_trade_positions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                signal_id INTEGER,
                chain TEXT NOT NULL,
                symbol TEXT NOT NULL,
                token_address TEXT,
                status TEXT NOT NULL,
                entry_price REAL NOT NULL,
                exit_price REAL,
                highest_price REAL NOT NULL,
                stop_loss_price REAL NOT NULL,
                take_profit_price REAL NOT NULL,
                position_size_usd REAL NOT NULL,
                pnl_usd REAL NOT NULL DEFAULT 0.0,
                pnl_pct REAL NOT NULL DEFAULT 0.0,
                exit_reason TEXT,
                opened_at INTEGER NOT NULL,
                closed_at INTEGER
            )
            """
        )
        await self.db.conn.commit()

    def _row_to_trade(self, row: Any) -> PaperTradeState:
        return PaperTradeState(
            id=int(row["id"]),
            signal_id=int(row["signal_id"]) if row["signal_id"] is not None else None,
            chain=str(row["chain"]),
            symbol=str(row["symbol"]),
            token_address=str(row["token_address"]) if row["token_address"] is not None else None,
            status=str(row["status"]),
            entry_price=float(row["entry_price"]),
            exit_price=float(row["exit_price"]) if row["exit_price"] is not None else None,
            highest_price=float(row["highest_price"]),
            stop_loss_price=float(row["stop_loss_price"]),
            take_profit_price=float(row["take_profit_price"]),
            position_size_usd=float(row["position_size_usd"]),
            pnl_usd=float(row["pnl_usd"]),
            pnl_pct=float(row["pnl_pct"]),
            exit_reason=str(row["exit_reason"]) if row["exit_reason"] is not None else None,
            opened_at=int(row["opened_at"]),
            closed_at=int(row["closed_at"]) if row["closed_at"] is not None else None,
        )

    def qualifies_for_entry(self, conviction_score: int, verdict: str) -> bool:
        """Return True when a signal meets Grade A+ virtual entry criteria."""
        return (
            conviction_score >= self.config.min_conviction_score
            and verdict.strip().upper() in {v.upper() for v in self.config.allowed_verdicts}
        )

    async def list_trades(self, *, status: str | None = None) -> list[PaperTradeState]:
        """List simulated trades ordered chronologically."""
        await self.ensure_schema()
        if status:
            cur = await self.db.conn.execute(
                """
                SELECT * FROM paper_trade_positions
                WHERE UPPER(status) = ?
                ORDER BY opened_at ASC, id ASC
                """,
                (status.strip().upper(),),
            )
        else:
            cur = await self.db.conn.execute(
                "SELECT * FROM paper_trade_positions ORDER BY opened_at ASC, id ASC"
            )
        rows = await cur.fetchall()
        return [self._row_to_trade(row) for row in rows]

    async def maybe_open_position(
        self,
        *,
        chain: str,
        symbol: str,
        entry_price: float,
        conviction_score: int,
        verdict: str,
        signal_id: int | None = None,
        token_address: str | None = None,
        timestamp: int | None = None,
    ) -> PaperTradeState | None:
        """Open a virtual position if the signal qualifies as Grade A+ and capacity allows."""
        await self.ensure_schema()
        if entry_price <= 0 or not self.qualifies_for_entry(conviction_score, verdict):
            return None

        open_trades = await self.list_trades(status="OPEN")
        if len(open_trades) >= self.config.max_open_positions:
            return None

        sym = symbol.strip().upper()
        c_key = chain.strip().lower()
        # Avoid duplicate simultaneous open positions on the same chain/symbol.
        if any(t.chain == c_key and t.symbol == sym for t in open_trades):
            return None

        ts = timestamp if timestamp is not None else int(time.time())
        sl_price = entry_price * (1.0 - self.config.stop_loss_pct / 100.0)
        tp_price = entry_price * (1.0 + self.config.take_profit_pct / 100.0)

        cur = await self.db.conn.execute(
            """
            INSERT INTO paper_trade_positions (
                signal_id, chain, symbol, token_address, status,
                entry_price, highest_price, stop_loss_price, take_profit_price,
                position_size_usd, opened_at
            ) VALUES (?, ?, ?, ?, 'OPEN', ?, ?, ?, ?, ?, ?)
            """,
            (
                signal_id,
                c_key,
                sym,
                token_address,
                entry_price,
                entry_price,
                sl_price,
                tp_price,
                self.config.position_size_usd,
                ts,
            ),
        )
        await self.db.conn.commit()
        trade_id = int(cur.lastrowid)
        return PaperTradeState(
            id=trade_id,
            signal_id=signal_id,
            chain=c_key,
            symbol=sym,
            token_address=token_address,
            status="OPEN",
            entry_price=entry_price,
            highest_price=entry_price,
            stop_loss_price=sl_price,
            take_profit_price=tp_price,
            position_size_usd=self.config.position_size_usd,
            opened_at=ts,
        )

    async def update_price(
        self,
        *,
        chain: str,
        symbol: str,
        current_price: float,
        timestamp: int | None = None,
    ) -> list[PaperTradeState]:
        """Update trailing stops and close any positions hitting TP or SL/trailing stop."""
        await self.ensure_schema()
        if current_price <= 0:
            return []

        ts = timestamp if timestamp is not None else int(time.time())
        sym = symbol.strip().upper()
        c_key = chain.strip().lower()
        updated: list[PaperTradeState] = []

        for trade in await self.list_trades(status="OPEN"):
            if trade.chain != c_key or trade.symbol != sym or trade.id is None:
                continue

            new_high = max(trade.highest_price, current_price)
            # Ratchet trailing stop upward as price sets new highs; never lower it.
            trailing_candidate = new_high * (1.0 - self.config.trailing_stop_pct / 100.0)
            new_sl = max(trade.stop_loss_price, trailing_candidate)

            exit_reason: str | None = None
            if current_price >= trade.take_profit_price:
                exit_reason = "TAKE_PROFIT"
            elif current_price <= new_sl:
                exit_reason = "TRAILING_STOP" if new_sl > trade.entry_price else "STOP_LOSS"

            if exit_reason is not None:
                pnl_pct = ((current_price - trade.entry_price) / trade.entry_price) * 100.0
                pnl_usd = trade.position_size_usd * (pnl_pct / 100.0)
                await self.db.conn.execute(
                    """
                    UPDATE paper_trade_positions
                    SET status = 'CLOSED',
                        exit_price = ?,
                        highest_price = ?,
                        stop_loss_price = ?,
                        pnl_usd = ?,
                        pnl_pct = ?,
                        exit_reason = ?,
                        closed_at = ?
                    WHERE id = ?
                    """,
                    (current_price, new_high, new_sl, pnl_usd, pnl_pct, exit_reason, ts, trade.id),
                )
                trade.status = "CLOSED"
                trade.exit_price = current_price
                trade.highest_price = new_high
                trade.stop_loss_price = new_sl
                trade.pnl_usd = pnl_usd
                trade.pnl_pct = pnl_pct
                trade.exit_reason = exit_reason
                trade.closed_at = ts
            else:
                await self.db.conn.execute(
                    """
                    UPDATE paper_trade_positions
                    SET highest_price = ?, stop_loss_price = ?
                    WHERE id = ?
                    """,
                    (new_high, new_sl, trade.id),
                )
                trade.highest_price = new_high
                trade.stop_loss_price = new_sl

            updated.append(trade)

        if updated:
            await self.db.conn.commit()
        return updated

    async def compute_backtest_report(self) -> BacktestReport:
        """Compute Equity Curve, Profit Factor, Win Rate, and Max Drawdown."""
        await self.ensure_schema()
        all_trades = await self.list_trades()
        open_count = sum(1 for t in all_trades if t.status == "OPEN")
        closed = sorted(
            [t for t in all_trades if t.status == "CLOSED"],
            key=lambda t: (t.closed_at or t.opened_at, t.id or 0),
        )

        equity = self.config.starting_equity_usd
        peak_equity = equity
        max_dd_pct = 0.0
        gross_profit = 0.0
        gross_loss = 0.0
        wins = 0
        losses = 0
        curve: list[EquityPoint] = []

        for t in closed:
            equity += t.pnl_usd
            if t.pnl_usd > 0:
                wins += 1
                gross_profit += t.pnl_usd
            elif t.pnl_usd < 0:
                losses += 1
                gross_loss += abs(t.pnl_usd)

            peak_equity = max(peak_equity, equity)
            dd_pct = ((equity - peak_equity) / peak_equity) * 100.0 if peak_equity > 0 else 0.0
            max_dd_pct = min(max_dd_pct, dd_pct)
            curve.append(
                EquityPoint(
                    timestamp=t.closed_at or t.opened_at,
                    trade_id=t.id or 0,
                    symbol=t.symbol,
                    equity_usd=round(equity, 2),
                    drawdown_pct=round(dd_pct, 2),
                )
            )

        closed_count = len(closed)
        win_rate = (wins / closed_count) * 100.0 if closed_count > 0 else 0.0
        total_ret = (
            ((equity - self.config.starting_equity_usd) / self.config.starting_equity_usd) * 100.0
        )
        profit_factor: float | None
        if gross_loss > 0:
            profit_factor = round(gross_profit / gross_loss, 3)
        elif gross_profit > 0:
            profit_factor = None  # Infinite (no losing trades yet).
        else:
            profit_factor = 0.0

        return BacktestReport(
            starting_equity_usd=round(self.config.starting_equity_usd, 2),
            ending_equity_usd=round(equity, 2),
            total_return_pct=round(total_ret, 2),
            total_trades=len(all_trades),
            open_trades=open_count,
            closed_trades=closed_count,
            winning_trades=wins,
            losing_trades=losses,
            win_rate_pct=round(win_rate, 2),
            gross_profit_usd=round(gross_profit, 2),
            gross_loss_usd=round(gross_loss, 2),
            profit_factor=profit_factor,
            max_drawdown_pct=round(max_dd_pct, 2),
            equity_curve=curve,
        )

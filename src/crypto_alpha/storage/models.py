"""Domain models and SQLite (WAL) schema definitions."""

from __future__ import annotations

import time
from typing import Any, Literal

from pydantic import BaseModel, Field

VerdictType = Literal["WATCH_HIGH", "WATCH_MEDIUM", "IGNORE"]
TradeStatusType = Literal["OPEN", "TP_HIT", "SL_HIT", "CLOSED_TIME"]


SCHEMA_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS signals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at INTEGER NOT NULL,
        chain TEXT NOT NULL,
        symbol TEXT NOT NULL,
        token_address TEXT,
        signal_type TEXT NOT NULL,
        entry_price REAL NOT NULL,
        volume_24h REAL,
        liquidity_usd REAL,
        conviction_score INTEGER NOT NULL,
        verdict TEXT NOT NULL,
        ai_summary_bn TEXT,
        raw_evidence_json TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_signals_created_at ON signals (created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_signals_symbol_chain ON signals (chain, symbol)",
    """
    CREATE TABLE IF NOT EXISTS token_audits (
        chain TEXT NOT NULL,
        token_address TEXT NOT NULL,
        audited_at INTEGER NOT NULL,
        is_honeypot INTEGER NOT NULL,
        buy_tax REAL,
        sell_tax REAL,
        lp_locked_pct REAL,
        top10_holder_pct REAL,
        security_score INTEGER NOT NULL,
        raw_audit_json TEXT,
        PRIMARY KEY (chain, token_address)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS smart_wallets (
        chain TEXT NOT NULL,
        wallet_address TEXT NOT NULL,
        label TEXT,
        win_rate_24h REAL DEFAULT 0.0,
        total_tracked_buys INTEGER DEFAULT 0,
        is_excluded INTEGER DEFAULT 0,
        updated_at INTEGER NOT NULL,
        PRIMARY KEY (chain, wallet_address)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_smart_wallets_label ON smart_wallets (chain, is_excluded, label)",
    """
    CREATE TABLE IF NOT EXISTS alert_outcomes (
        signal_id INTEGER PRIMARY KEY REFERENCES signals(id) ON DELETE CASCADE,
        price_1h REAL,
        price_4h REAL,
        price_24h REAL,
        price_7d REAL,
        max_gain_pct REAL,
        max_drawdown_pct REAL,
        evaluated_at INTEGER
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS paper_trades (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        signal_id INTEGER REFERENCES signals(id) ON DELETE SET NULL,
        symbol TEXT NOT NULL,
        entry_price REAL NOT NULL,
        stop_loss REAL NOT NULL,
        take_profit REAL NOT NULL,
        exit_price REAL,
        pnl_pct REAL,
        status TEXT NOT NULL,
        opened_at INTEGER NOT NULL,
        closed_at INTEGER
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_paper_trades_status ON paper_trades (status, opened_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS seen_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,
        item_key TEXT NOT NULL,
        seen_at INTEGER NOT NULL,
        UNIQUE(kind, item_key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_seen_items_kind_order ON seen_items (kind, seen_at DESC, id DESC)",
    """
    CREATE TABLE IF NOT EXISTS kv_state (
        key TEXT PRIMARY KEY,
        value_json TEXT NOT NULL,
        updated_at INTEGER NOT NULL
    )
    """,
)


class SignalRecord(BaseModel):
    """Persisted alpha or anomaly signal."""

    id: int | None = None
    created_at: int = Field(default_factory=lambda: int(time.time()))
    chain: str
    symbol: str
    token_address: str | None = None
    signal_type: str
    entry_price: float
    volume_24h: float | None = None
    liquidity_usd: float | None = None
    conviction_score: int = Field(ge=0, le=100)
    verdict: VerdictType = "IGNORE"
    ai_summary_bn: str | None = None
    raw_evidence: dict[str, Any] = Field(default_factory=dict)


class TokenAuditRecord(BaseModel):
    """Cached on-chain anti-rug security audit result."""

    chain: str
    token_address: str
    audited_at: int = Field(default_factory=lambda: int(time.time()))
    is_honeypot: bool
    buy_tax: float | None = None
    sell_tax: float | None = None
    lp_locked_pct: float | None = None
    top10_holder_pct: float | None = None
    security_score: int = Field(ge=0, le=100)
    raw_audit: dict[str, Any] = Field(default_factory=dict)


class SmartWalletRecord(BaseModel):
    """Tracked whale or smart-money wallet profile."""

    chain: str
    wallet_address: str
    label: str = "unknown"
    win_rate_24h: float = 0.0
    total_tracked_buys: int = 0
    is_excluded: bool = False
    updated_at: int = Field(default_factory=lambda: int(time.time()))


class AlertOutcomeRecord(BaseModel):
    """Post-alert performance tracking record."""

    signal_id: int
    price_1h: float | None = None
    price_4h: float | None = None
    price_24h: float | None = None
    price_7d: float | None = None
    max_gain_pct: float | None = None
    max_drawdown_pct: float | None = None
    evaluated_at: int | None = None


class PaperTradeRecord(BaseModel):
    """Virtual paper-trade entry and lifecycle record."""

    id: int | None = None
    signal_id: int | None = None
    symbol: str
    entry_price: float
    stop_loss: float
    take_profit: float
    exit_price: float | None = None
    pnl_pct: float | None = None
    status: TradeStatusType = "OPEN"
    opened_at: int = Field(default_factory=lambda: int(time.time()))
    closed_at: int | None = None

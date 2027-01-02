"""CSV/JSON export endpoints and persistent token mute-list APIs."""

from __future__ import annotations

import csv
import io
import json
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from crypto_alpha.api.auth import require_auth
from crypto_alpha.paper_trade.simulator import PaperTradingSimulator

_MUTES_KV_KEY = "muted_tokens"
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


class MuteCreateRequest(BaseModel):
    chain: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    duration_hours: int = Field(default=24, ge=1, le=720)
    reason: str = ""


def sanitize_csv_cell(value: Any) -> str:
    """Escape values that could trigger CSV/Excel formula injection."""
    text = "" if value is None else str(value)
    if text and text[0] in _FORMULA_PREFIXES:
        return "'" + text
    return text


def _rows_to_csv(columns: list[str], rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([sanitize_csv_cell(row.get(col, "")) for col in columns])
    return buf.getvalue()


async def _ensure_kv_table(conn: Any) -> None:
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS kv_state (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL,
            updated_at INTEGER NOT NULL
        )
        """
    )


async def _load_active_mutes(conn: Any, *, now: int) -> dict[str, dict[str, Any]]:
    await _ensure_kv_table(conn)
    cur = await conn.execute("SELECT value_json FROM kv_state WHERE key = ?", (_MUTES_KV_KEY,))
    row = await cur.fetchone()
    raw = json.loads(str(row[0])) if row is not None else {}
    if not isinstance(raw, dict):
        return {}
    return {
        k: v
        for k, v in raw.items()
        if isinstance(v, dict) and int(v.get("expires_at", 0)) > now
    }


async def _save_mutes(conn: Any, mutes: dict[str, dict[str, Any]], *, now: int) -> None:
    await conn.execute(
        """
        INSERT INTO kv_state (key, value_json, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value_json = excluded.value_json,
            updated_at = excluded.updated_at
        """,
        (_MUTES_KV_KEY, json.dumps(mutes), now),
    )
    await conn.commit()


def build_exports_router() -> APIRouter:
    """Construct CSV/JSON export and persistent mute-list endpoints."""
    router = APIRouter()

    @router.get("/api/exports/signals", dependencies=[Depends(require_auth)])
    async def export_signals(
        request: Request,
        fmt: str = Query(default="csv", alias="format", pattern="^(csv|json)$"),
        chain: str | None = None,
        verdict: str | None = None,
        min_score: int = Query(default=0, ge=0, le=100),
        limit: int = Query(default=500, ge=1, le=5000),
    ) -> Response:
        db = request.app.state.db
        clauses: list[str] = ["conviction_score >= ?"]
        params: list[Any] = [min_score]
        if chain:
            clauses.append("LOWER(chain) = ?")
            params.append(chain.strip().lower())
        if verdict:
            clauses.append("UPPER(verdict) = ?")
            params.append(verdict.strip().upper())
        params.append(limit)
        where_sql = " AND ".join(clauses)
        cur = await db.conn.execute(
            f"""
            SELECT id, created_at, chain, symbol, token_address, signal_type,
                   entry_price, volume_24h, liquidity_usd, conviction_score,
                   verdict, ai_summary_bn
            FROM signals
            WHERE {where_sql}
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            params,
        )
        rows = [dict(row) for row in await cur.fetchall()]
        if fmt == "json":
            return Response(
                content=json.dumps({"count": len(rows), "signals": rows}, ensure_ascii=False),
                media_type="application/json",
                headers={"Content-Disposition": 'attachment; filename="crypto_alpha_signals.json"'},
            )
        cols = [
            "id",
            "created_at",
            "chain",
            "symbol",
            "token_address",
            "signal_type",
            "entry_price",
            "volume_24h",
            "liquidity_usd",
            "conviction_score",
            "verdict",
            "ai_summary_bn",
        ]
        csv_body = _rows_to_csv(cols, rows)
        return Response(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="crypto_alpha_signals.csv"'},
        )

    @router.get("/api/exports/paper-trades", dependencies=[Depends(require_auth)])
    async def export_paper_trades(
        request: Request,
        fmt: str = Query(default="csv", alias="format", pattern="^(csv|json)$"),
        trade_status: str | None = Query(default=None, alias="status"),
    ) -> Response:
        sim = PaperTradingSimulator(request.app.state.db)
        trades = [t.model_dump() for t in await sim.list_trades(status=trade_status)]
        if fmt == "json":
            return Response(
                content=json.dumps({"count": len(trades), "trades": trades}, ensure_ascii=False),
                media_type="application/json",
                headers={"Content-Disposition": 'attachment; filename="paper_trades.json"'},
            )
        cols = [
            "id",
            "chain",
            "symbol",
            "status",
            "entry_price",
            "exit_price",
            "highest_price",
            "stop_loss_price",
            "take_profit_price",
            "position_size_usd",
            "pnl_usd",
            "pnl_pct",
            "exit_reason",
            "opened_at",
            "closed_at",
        ]
        csv_body = _rows_to_csv(cols, trades)
        return Response(
            content=csv_body,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="paper_trades.csv"'},
        )

    @router.get("/api/mutes", dependencies=[Depends(require_auth)])
    async def list_mutes(request: Request) -> dict[str, Any]:
        now = int(time.time())
        active = await _load_active_mutes(request.app.state.db.conn, now=now)
        items = sorted(active.values(), key=lambda x: int(x.get("expires_at", 0)))
        return {"count": len(items), "mutes": items}

    @router.post("/api/mutes", status_code=201, dependencies=[Depends(require_auth)])
    async def add_mute(body: MuteCreateRequest, request: Request) -> dict[str, Any]:
        now = int(time.time())
        conn = request.app.state.db.conn
        active = await _load_active_mutes(conn, now=now)
        chain_key = body.chain.strip().lower()
        sym = body.symbol.strip().upper()
        key = f"{chain_key}:{sym}"
        entry = {
            "chain": chain_key,
            "symbol": sym,
            "reason": body.reason.strip(),
            "muted_at": now,
            "expires_at": now + body.duration_hours * 3600,
        }
        active[key] = entry
        await _save_mutes(conn, active, now=now)
        return {"status": "muted", "mute": entry}

    @router.delete("/api/mutes/{chain}/{symbol}", dependencies=[Depends(require_auth)])
    async def remove_mute(chain: str, symbol: str, request: Request) -> dict[str, Any]:
        now = int(time.time())
        conn = request.app.state.db.conn
        active = await _load_active_mutes(conn, now=now)
        key = f"{chain.strip().lower()}:{symbol.strip().upper()}"
        if key not in active:
            raise HTTPException(status_code=404, detail="Mute entry not found")
        removed = active.pop(key)
        await _save_mutes(conn, active, now=now)
        return {"status": "unmuted", "mute": removed}

    return router

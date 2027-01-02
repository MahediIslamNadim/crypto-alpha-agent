"""FastAPI REST routes and live WebSocket broadcast hub for CryptoAlpha."""

from __future__ import annotations

import json
import time
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from pydantic import BaseModel, Field

from crypto_alpha import __version__
from crypto_alpha.api.auth import AuthConfig, require_auth
from crypto_alpha.api.security import LoginRateLimiter, extract_client_ip
from crypto_alpha.paper_trade.simulator import PaperTradingSimulator
from crypto_alpha.scoring.outcome_tracker import OutcomeTracker
from crypto_alpha.storage.models import SmartWalletRecord

# Keys that must always be redacted when returned from browser-facing settings API.
_SECRET_KEY_MARKERS = ("key", "token", "secret", "password")
_SETTINGS_KV_KEY = "dashboard_settings"


class LoginRequest(BaseModel):
    token: str = Field(min_length=1)


class WalletCreateRequest(BaseModel):
    chain: str = Field(min_length=1)
    wallet_address: str = Field(min_length=4)
    label: str = "watchlist"
    is_excluded: bool = False


class SettingsUpdateRequest(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)


class PaperTradeEntryRequest(BaseModel):
    chain: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    entry_price: float = Field(gt=0)
    conviction_score: int = Field(ge=0, le=100)
    verdict: str = Field(min_length=1)
    signal_id: int | None = None
    token_address: str | None = None


class SignalBroadcaster:
    """Async in-memory pub/sub manager for live `/ws/signals` clients."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections.add(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        self._connections.discard(websocket)

    @property
    def active_count(self) -> int:
        return len(self._connections)

    async def broadcast(self, event: dict[str, Any]) -> int:
        """Broadcast JSON payload to all active clients; prune disconnected sockets."""
        delivered = 0
        stale: list[WebSocket] = []
        for ws in list(self._connections):
            try:
                await ws.send_json(event)
                delivered += 1
            except Exception:  # noqa: BLE001
                stale.append(ws)
        for ws in stale:
            self._connections.discard(ws)
        return delivered


def _mask_secrets(data: dict[str, Any]) -> dict[str, Any]:
    masked: dict[str, Any] = {}
    for key, val in data.items():
        lower_k = key.lower()
        if any(marker in lower_k for marker in _SECRET_KEY_MARKERS) and val:
            masked[key] = "***configured***"
        else:
            masked[key] = val
    return masked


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


def build_api_router() -> APIRouter:
    """Construct the `/api` REST router and `/ws/signals` WebSocket route."""
    router = APIRouter()

    @router.get("/api/health")
    async def health_check(request: Request) -> dict[str, Any]:
        broadcaster: SignalBroadcaster = request.app.state.broadcaster
        return {
            "status": "ok",
            "version": __version__,
            "ws_clients": broadcaster.active_count,
            "timestamp": int(time.time()),
        }

    @router.post("/api/auth/login")
    async def login(body: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
        auth: AuthConfig = request.app.state.auth
        limiter: LoginRateLimiter | None = getattr(request.app.state, "login_limiter", None)
        client_ip = extract_client_ip(request)
        if limiter is not None:
            retry_after = limiter.retry_after_seconds(client_ip)
            if retry_after > 0:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many failed login attempts. Try again later.",
                    headers={"Retry-After": str(retry_after)},
                )
        if not auth.verify_api_token(body.token):
            if limiter is not None:
                limiter.record_failure(client_ip)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid access token",
            )
        if limiter is not None:
            limiter.record_success(client_ip)
        auth.set_cookie(response, secure=request.url.scheme == "https")
        return {"status": "authenticated"}

    @router.post("/api/auth/logout")
    async def logout(request: Request, response: Response) -> dict[str, Any]:
        auth: AuthConfig = request.app.state.auth
        auth.clear_cookie(response)
        return {"status": "logged_out"}

    @router.get("/api/signals", dependencies=[Depends(require_auth)])
    async def list_signals(
        request: Request,
        chain: str | None = None,
        verdict: str | None = None,
        min_score: int = Query(default=0, ge=0, le=100),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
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
                   verdict, ai_summary_bn, raw_evidence_json
            FROM signals
            WHERE {where_sql}
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            params,
        )
        rows = await cur.fetchall()
        items: list[dict[str, Any]] = []
        for row in rows:
            evidence = {}
            if row["raw_evidence_json"]:
                try:
                    evidence = json.loads(str(row["raw_evidence_json"]))
                except json.JSONDecodeError:
                    evidence = {}
            items.append(
                {
                    "id": int(row["id"]),
                    "created_at": int(row["created_at"]),
                    "chain": str(row["chain"]),
                    "symbol": str(row["symbol"]),
                    "token_address": row["token_address"],
                    "signal_type": str(row["signal_type"]),
                    "entry_price": float(row["entry_price"]),
                    "volume_24h": row["volume_24h"],
                    "liquidity_usd": row["liquidity_usd"],
                    "conviction_score": int(row["conviction_score"]),
                    "verdict": str(row["verdict"]),
                    "ai_summary_bn": row["ai_summary_bn"],
                    "raw_evidence": evidence,
                }
            )
        return {"count": len(items), "signals": items}

    @router.get("/api/signals/{signal_id}", dependencies=[Depends(require_auth)])
    async def get_signal_detail(signal_id: int, request: Request) -> dict[str, Any]:
        db = request.app.state.db
        cur = await db.conn.execute(
            "SELECT * FROM signals WHERE id = ?",
            (signal_id,),
        )
        row = await cur.fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Signal not found")
        outcome = await db.get_alert_outcome(signal_id)
        return {
            "id": int(row["id"]),
            "created_at": int(row["created_at"]),
            "chain": str(row["chain"]),
            "symbol": str(row["symbol"]),
            "token_address": row["token_address"],
            "signal_type": str(row["signal_type"]),
            "entry_price": float(row["entry_price"]),
            "conviction_score": int(row["conviction_score"]),
            "verdict": str(row["verdict"]),
            "ai_summary_bn": row["ai_summary_bn"],
            "raw_evidence": json.loads(str(row["raw_evidence_json"] or "{}")),
            "outcome": outcome.model_dump() if outcome is not None else None,
        }

    @router.get("/api/audit/{chain}/{token_or_symbol}", dependencies=[Depends(require_auth)])
    async def get_token_audit_drawer(
        chain: str,
        token_or_symbol: str,
        request: Request,
    ) -> dict[str, Any]:
        db = request.app.state.db
        c_key = chain.strip().lower()
        target = token_or_symbol.strip()

        # Check token_audits table first (available in full main-branch schema).
        audit_row = None
        try:
            cur = await db.conn.execute(
                """
                SELECT * FROM token_audits
                WHERE LOWER(chain) = ? AND LOWER(token_address) = ?
                LIMIT 1
                """,
                (c_key, target.lower()),
            )
            audit_row = await cur.fetchone()
        except Exception:  # noqa: BLE001
            audit_row = None

        if audit_row is not None:
            return {
                "source": "token_audits",
                "chain": str(audit_row["chain"]),
                "token_address": str(audit_row["token_address"]),
                "audited_at": int(audit_row["audited_at"]),
                "is_honeypot": bool(audit_row["is_honeypot"]),
                "buy_tax": audit_row["buy_tax"],
                "sell_tax": audit_row["sell_tax"],
                "lp_locked_pct": audit_row["lp_locked_pct"],
                "top10_holder_pct": audit_row["top10_holder_pct"],
                "security_score": int(audit_row["security_score"]),
            }

        cur = await db.conn.execute(
            """
            SELECT id, chain, symbol, token_address, entry_price, conviction_score,
                   verdict, ai_summary_bn, raw_evidence_json, created_at
            FROM signals
            WHERE LOWER(chain) = ? AND (UPPER(symbol) = ? OR LOWER(COALESCE(token_address, '')) = ?)
            ORDER BY created_at DESC LIMIT 1
            """,
            (c_key, target.upper(), target.lower()),
        )
        sig_row = await cur.fetchone()
        if sig_row is None:
            raise HTTPException(status_code=404, detail="Token audit not found")

        return {
            "source": "signals",
            "signal_id": int(sig_row["id"]),
            "chain": str(sig_row["chain"]),
            "symbol": str(sig_row["symbol"]),
            "token_address": sig_row["token_address"],
            "entry_price": float(sig_row["entry_price"]),
            "conviction_score": int(sig_row["conviction_score"]),
            "verdict": str(sig_row["verdict"]),
            "ai_summary_bn": sig_row["ai_summary_bn"],
            "raw_evidence": json.loads(str(sig_row["raw_evidence_json"] or "{}")),
            "created_at": int(sig_row["created_at"]),
        }

    @router.get("/api/wallets", dependencies=[Depends(require_auth)])
    async def list_wallets(
        request: Request,
        chain: str | None = None,
        include_excluded: bool = False,
    ) -> dict[str, Any]:
        db = request.app.state.db
        wallets = await db.list_smart_wallets(
            chain=chain.strip().lower() if chain else None,
            include_excluded=include_excluded,
        )
        return {"count": len(wallets), "wallets": [w.model_dump() for w in wallets]}

    @router.post("/api/wallets", status_code=201, dependencies=[Depends(require_auth)])
    async def add_wallet(body: WalletCreateRequest, request: Request) -> dict[str, Any]:
        db = request.app.state.db
        chain_key = body.chain.strip().lower()
        addr = body.wallet_address.strip()
        if chain_key != "solana":
            addr = addr.lower()
        record = SmartWalletRecord(
            chain=chain_key,
            wallet_address=addr,
            label=body.label.strip() or "watchlist",
            is_excluded=body.is_excluded,
            updated_at=int(time.time()),
        )
        await db.upsert_smart_wallet(record)
        return {"status": "saved", "wallet": record.model_dump()}

    @router.delete(
        "/api/wallets/{chain}/{wallet_address}",
        dependencies=[Depends(require_auth)],
    )
    async def delete_wallet(
        chain: str,
        wallet_address: str,
        request: Request,
    ) -> dict[str, Any]:
        db = request.app.state.db
        chain_key = chain.strip().lower()
        addr = wallet_address.strip()
        if chain_key != "solana":
            addr = addr.lower()
        cur = await db.conn.execute(
            "DELETE FROM smart_wallets WHERE LOWER(chain) = ? AND wallet_address = ?",
            (chain_key, addr),
        )
        await db.conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Wallet not found")
        return {"status": "deleted", "chain": chain_key, "wallet_address": addr}

    @router.get("/api/stats", dependencies=[Depends(require_auth)])
    async def get_stats(
        request: Request,
        lookback_days: int | None = Query(default=None, ge=1, le=365),
    ) -> dict[str, Any]:
        db = request.app.state.db
        tracker = OutcomeTracker(db)
        report = await tracker.compute_strategy_stats(lookback_days=lookback_days)
        return report.model_dump()

    @router.get("/api/settings", dependencies=[Depends(require_auth)])
    async def get_browser_settings(request: Request) -> dict[str, Any]:
        db = request.app.state.db
        await _ensure_kv_table(db.conn)
        cur = await db.conn.execute(
            "SELECT value_json FROM kv_state WHERE key = ?",
            (_SETTINGS_KV_KEY,),
        )
        row = await cur.fetchone()
        stored = json.loads(str(row[0])) if row is not None else {}
        settings = request.app.state.settings
        defaults = {
            "pump_pct": getattr(settings, "pump_pct", 8.0),
            "dump_pct": getattr(settings, "dump_pct", 8.0),
            "pump_window_min": getattr(settings, "pump_window_min", 15),
            "min_quote_vol": getattr(settings, "min_quote_vol", 100_000.0),
            "min_liquidity_usd": getattr(settings, "min_liquidity_usd", 25_000.0),
            "cooldown_min": getattr(settings, "cooldown_min", 120),
        }
        merged = {**defaults, **(stored if isinstance(stored, dict) else {})}
        return {"settings": _mask_secrets(merged)}

    @router.put("/api/settings", dependencies=[Depends(require_auth)])
    async def update_browser_settings(
        body: SettingsUpdateRequest,
        request: Request,
    ) -> dict[str, Any]:
        db = request.app.state.db
        await _ensure_kv_table(db.conn)
        cur = await db.conn.execute(
            "SELECT value_json FROM kv_state WHERE key = ?",
            (_SETTINGS_KV_KEY,),
        )
        row = await cur.fetchone()
        current = json.loads(str(row[0])) if row is not None else {}
        if not isinstance(current, dict):
            current = {}
        current.update(body.values)
        await db.conn.execute(
            """
            INSERT INTO kv_state (key, value_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (_SETTINGS_KV_KEY, json.dumps(current), int(time.time())),
        )
        await db.conn.commit()
        return {"status": "updated", "settings": _mask_secrets(current)}

    @router.get("/api/paper-trades", dependencies=[Depends(require_auth)])
    async def list_paper_trades(
        request: Request,
        trade_status: str | None = Query(default=None, alias="status"),
    ) -> dict[str, Any]:
        sim = PaperTradingSimulator(request.app.state.db)
        trades = await sim.list_trades(status=trade_status)
        return {"count": len(trades), "trades": [t.model_dump() for t in trades]}

    @router.get("/api/paper-trades/report", dependencies=[Depends(require_auth)])
    async def get_paper_trade_report(request: Request) -> dict[str, Any]:
        sim = PaperTradingSimulator(request.app.state.db)
        report = await sim.compute_backtest_report()
        return report.model_dump()

    @router.post("/api/paper-trades/simulate", dependencies=[Depends(require_auth)])
    async def simulate_paper_trade(
        body: PaperTradeEntryRequest,
        request: Request,
    ) -> dict[str, Any]:
        sim = PaperTradingSimulator(request.app.state.db)
        trade = await sim.maybe_open_position(
            chain=body.chain,
            symbol=body.symbol,
            entry_price=body.entry_price,
            conviction_score=body.conviction_score,
            verdict=body.verdict,
            signal_id=body.signal_id,
            token_address=body.token_address,
        )
        if trade is None:
            return {"opened": False, "trade": None}
        return {"opened": True, "trade": trade.model_dump()}

    @router.websocket("/ws/signals")
    async def websocket_signals(websocket: WebSocket) -> None:
        auth: AuthConfig = websocket.app.state.auth
        if not auth.is_websocket_authorized(websocket):
            await websocket.close(code=1008)
            return

        broadcaster: SignalBroadcaster = websocket.app.state.broadcaster
        await broadcaster.connect(websocket)
        try:
            await websocket.send_json(
                {"type": "connected", "timestamp": int(time.time())}
            )
            while True:
                data = await websocket.receive_text()
                if data.strip().lower() == "ping":
                    await websocket.send_json({"type": "pong", "timestamp": int(time.time())})
        except WebSocketDisconnect:
            broadcaster.disconnect(websocket)

    return router

"""Tests for Step 10: FastAPI Backend, Auth, CRUD, Settings, and Live WebSocket Feed."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from crypto_alpha.api.routes import SignalBroadcaster
from crypto_alpha.api.server import create_app
from crypto_alpha.storage.db import Database
from crypto_alpha.storage.models import AlertOutcomeRecord, SignalRecord

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_api_auth_signals_audit_wallets_settings_and_ws(tmp_path: Path) -> None:
    async with Database(tmp_path / "api.db") as db:
        sig_id = await db.insert_signal(
            SignalRecord(
                chain="base",
                symbol="AERO",
                token_address="0x940181a94a35a4569e4529a3cdfb74e38fd98631",
                signal_type="SMART_MONEY_CLUSTER",
                entry_price=1.25,
                volume_24h=2_500_000.0,
                liquidity_usd=450_000.0,
                conviction_score=91,
                verdict="WATCH_HIGH",
                ai_summary_bn="স্মার্ট-মানি কনফ্লুয়েন্স শক্তিশালী।",
            )
        )
        await db.upsert_alert_outcome(
            AlertOutcomeRecord(
                signal_id=sig_id,
                price_24h=1.50,
                max_gain_pct=25.0,
                max_drawdown_pct=-4.0,
            )
        )

        broadcaster = SignalBroadcaster()
        app = create_app(
            db=db,
            auth_token="super-secret-dashboard-token",
            session_secret="test-signing-secret",
            broadcaster=broadcaster,
        )

        with TestClient(app) as client:
            # Public health endpoint works without auth.
            health = client.get("/api/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"

            # Protected endpoints reject unauthenticated requests.
            assert client.get("/api/signals").status_code == 401
            assert client.get("/api/wallets").status_code == 401

            # Login sets signed HttpOnly cookie.
            bad_login = client.post("/api/auth/login", json={"token": "wrong"})
            assert bad_login.status_code == 401

            good_login = client.post(
                "/api/auth/login",
                json={"token": "super-secret-dashboard-token"},
            )
            assert good_login.status_code == 200
            assert good_login.json()["status"] == "authenticated"

            # Signals list & detail work using the session cookie.
            sigs_resp = client.get("/api/signals?chain=base&min_score=80")
            assert sigs_resp.status_code == 200
            assert sigs_resp.json()["count"] == 1
            assert sigs_resp.json()["signals"][0]["symbol"] == "AERO"

            detail = client.get(f"/api/signals/{sig_id}")
            assert detail.status_code == 200
            assert detail.json()["outcome"]["max_gain_pct"] == pytest.approx(25.0)

            # Audit drawer API falls back cleanly to latest signal record.
            audit = client.get("/api/audit/base/AERO")
            assert audit.status_code == 200
            assert audit.json()["symbol"] == "AERO"

            # Smart-money watchlist CRUD.
            create_w = client.post(
                "/api/wallets",
                json={
                    "chain": "base",
                    "wallet_address": "0xAbCdEf1234567890",
                    "label": "tier1_manual",
                },
            )
            assert create_w.status_code == 201
            assert create_w.json()["wallet"]["wallet_address"] == "0xabcdef1234567890"

            list_w = client.get("/api/wallets?chain=base")
            assert list_w.status_code == 200
            assert list_w.json()["count"] == 1

            del_w = client.delete("/api/wallets/base/0xAbCdEf1234567890")
            assert del_w.status_code == 200
            assert client.get("/api/wallets?chain=base").json()["count"] == 0

            # Browser settings API persists values and masks secret keys.
            put_cfg = client.put(
                "/api/settings",
                json={"values": {"pump_pct": 10.5, "gemini_api_key": "AIza-secret"}},
            )
            assert put_cfg.status_code == 200
            returned = put_cfg.json()["settings"]
            assert returned["pump_pct"] == pytest.approx(10.5)
            assert returned["gemini_api_key"] == "***configured***"

            # Stats endpoint returns 100% win rate from seeded outcome.
            stats = client.get("/api/stats")
            assert stats.status_code == 200
            assert stats.json()["overall_win_rate_24h_pct"] == pytest.approx(100.0)

            # Clear cookie before verifying unauthorized WebSocket rejection.
            assert client.post("/api/auth/logout").status_code == 200

            # WebSocket live signal feed rejects missing auth and delivers broadcasts.
            with (
                pytest.raises(Exception),  # noqa: B017
                client.websocket_connect("/ws/signals") as ws,
            ):
                ws.receive_json()

            with client.websocket_connect(
                "/ws/signals?token=super-secret-dashboard-token"
            ) as ws:
                hello = ws.receive_json()
                assert hello["type"] == "connected"
                ws.send_text("ping")
                pong = ws.receive_json()
                assert pong["type"] == "pong"
                await broadcaster.broadcast(
                    {"type": "signal", "symbol": "AERO", "score": 91}
                )
                msg = ws.receive_json()
                assert msg["symbol"] == "AERO"
                assert msg["score"] == 91

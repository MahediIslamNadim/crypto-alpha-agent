"""Tests for Step 11: Pro Dark-Mode Web Control Panel static serving and API integration."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from crypto_alpha.api.server import create_app
from crypto_alpha.storage.db import Database

WEB_DIR = Path(__file__).resolve().parents[1] / "web"


@pytest.mark.asyncio
async def test_web_control_panel_static_assets_and_api_mount(tmp_path: Path) -> None:
    assert (WEB_DIR / "index.html").is_file()
    assert (WEB_DIR / "styles.css").is_file()
    assert (WEB_DIR / "app.js").is_file()

    async with Database(tmp_path / "web_panel.db") as db:
        app = create_app(
            db=db,
            auth_token="panel-test-token",
            session_secret="panel-session-secret",
            web_dir=WEB_DIR,
        )

        with TestClient(app) as client:
            # Root serves Pro Dark-Mode HTML control panel.
            index_resp = client.get("/")
            assert index_resp.status_code == 200
            html = index_resp.text
            assert 'data-theme="dark"' in html
            assert "lightweight-charts" in html
            assert "Live Conviction Signal Feed" in html
            assert "Token Security Audit Drawer" in html
            assert "Win-Rate Analytics" in html
            assert "Paper-Trading Equity Curve" in html
            assert "Smart-Money Watchlist" in html
            assert "Risk, Health &amp; Exports" in html
            assert "Upstream Source Health &amp; Circuit Breakers" in html
            assert "Half-Kelly Position Sizer &amp; Risk Gate" in html
            assert "Persistent Token Mute-List" in html
            assert "One-Click Data Exports" in html
            assert "Settings &amp; API Keys" in html

            # Stylesheet and JS client are served cleanly.
            css_resp = client.get("/styles.css")
            assert css_resp.status_code == 200
            assert "--bg:" in css_resp.text
            assert ".risk-result-box" in css_resp.text

            js_resp = client.get("/app.js")
            assert js_resp.status_code == 200
            js = js_resp.text
            for endpoint in (
                "/api/auth/login",
                "/api/signals",
                "/api/audit/",
                "/api/wallets",
                "/api/stats",
                "/api/settings",
                "/api/paper-trades",
                "/api/paper-trades/report",
                "/api/paper-trades/simulate",
                "/api/monitoring/sources",
                "/api/risk/size-position",
                "/api/mutes",
                "/ws/signals",
            ):
                assert endpoint in js

            for export_url in (
                "/api/exports/signals?format=csv",
                "/api/exports/signals?format=json",
                "/api/exports/paper-trades?format=csv",
                "/api/exports/paper-trades?format=json",
            ):
                assert export_url in html

            # API routes remain active alongside the static mount.
            assert client.get("/api/health").status_code == 200
            assert client.get("/api/signals").status_code == 401

            # Authenticated smoke check for Ops/Risk/Exports routes mounted alongside static UI.
            login_resp = client.post("/api/auth/login", json={"token": "panel-test-token"})
            assert login_resp.status_code == 200

            mon_resp = client.get("/api/monitoring/sources")
            assert mon_resp.status_code == 200
            assert mon_resp.json()["status"] == "HEALTHY"

            risk_resp = client.post(
                "/api/risk/size-position",
                json={
                    "equity_usd": 10000.0,
                    "chain": "base",
                    "symbol": "AERO",
                    "entry_price": 1.0,
                    "stop_loss_price": 0.9,
                    "take_profit_price": 1.35,
                    "conviction_score": 88,
                },
            )
            assert risk_resp.status_code == 200
            assert risk_resp.json()["approved"] is True

            mute_resp = client.post(
                "/api/mutes",
                json={"chain": "base", "symbol": "NOISY", "duration_hours": 12, "reason": "spam"},
            )
            assert mute_resp.status_code == 201
            assert client.get("/api/mutes").json()["count"] == 1
            assert client.delete("/api/mutes/base/NOISY").status_code == 200

            export_resp = client.get("/api/exports/signals?format=csv")
            assert export_resp.status_code == 200
            assert "text/csv" in export_resp.headers["content-type"]

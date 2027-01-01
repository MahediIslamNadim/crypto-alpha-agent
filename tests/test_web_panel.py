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
            assert "Settings &amp; API Keys" in html

            # Stylesheet and JS client are served cleanly.
            css_resp = client.get("/styles.css")
            assert css_resp.status_code == 200
            assert "--bg:" in css_resp.text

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
                "/ws/signals",
            ):
                assert endpoint in js

            # API routes remain active alongside the static mount.
            assert client.get("/api/health").status_code == 200
            assert client.get("/api/signals").status_code == 401

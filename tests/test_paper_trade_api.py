"""Tests for Step 13: Paper-Trading REST API endpoints and Nginx production config."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from crypto_alpha.api.server import create_app
from crypto_alpha.paper_trade.simulator import PaperTradingSimulator
from crypto_alpha.storage.db import Database

NGINX_CONF = Path(__file__).resolve().parents[1] / "deploy" / "nginx-crypto-alpha.conf"


@pytest.mark.asyncio
async def test_paper_trade_api_endpoints_and_report(tmp_path: Path) -> None:
    async with Database(tmp_path / "pt_api.db") as db:
        app = create_app(
            db=db,
            auth_token="pt-secret-token",
            session_secret="pt-session-secret",
        )
        headers = {"Authorization": "Bearer pt-secret-token"}

        with TestClient(app) as client:
            # Protected endpoints require auth.
            assert client.get("/api/paper-trades").status_code == 401
            assert client.get("/api/paper-trades/report").status_code == 401

            # Low conviction trade does not open.
            low = client.post(
                "/api/paper-trades/simulate",
                headers=headers,
                json={
                    "chain": "base",
                    "symbol": "SKIP",
                    "entry_price": 1.0,
                    "conviction_score": 65,
                    "verdict": "WATCH",
                },
            )
            assert low.status_code == 200
            assert low.json()["opened"] is False

            # Grade A+ trade opens cleanly.
            opened = client.post(
                "/api/paper-trades/simulate",
                headers=headers,
                json={
                    "chain": "base",
                    "symbol": "AERO",
                    "entry_price": 1.0,
                    "conviction_score": 91,
                    "verdict": "BUY_ALPHA",
                },
            )
            assert opened.status_code == 200
            assert opened.json()["opened"] is True
            assert opened.json()["trade"]["symbol"] == "AERO"

            listed = client.get("/api/paper-trades?status=OPEN", headers=headers)
            assert listed.status_code == 200
            assert listed.json()["count"] == 1

            # Close via simulator TP and verify report endpoint.
            sim = PaperTradingSimulator(db)
            await sim.update_price(chain="base", symbol="AERO", current_price=1.30)

            report = client.get("/api/paper-trades/report", headers=headers)
            assert report.status_code == 200
            data = report.json()
            assert data["closed_trades"] == 1
            assert data["winning_trades"] == 1
            assert data["win_rate_pct"] == pytest.approx(100.0)


def test_nginx_production_config_directives() -> None:
    assert NGINX_CONF.is_file()
    text = NGINX_CONF.read_text(encoding="utf-8")
    assert "location /ws/" in text
    assert "Upgrade $http_upgrade" in text
    assert "X-Content-Type-Options" in text
    assert "X-Frame-Options" in text
    assert "proxy_pass http://127.0.0.1:8000" in text

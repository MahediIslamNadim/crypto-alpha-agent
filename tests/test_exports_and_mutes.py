"""Tests for CSV/JSON export endpoints (with formula sanitization) and mute-list APIs."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from crypto_alpha.api.exports import sanitize_csv_cell
from crypto_alpha.api.server import create_app
from crypto_alpha.paper_trade.simulator import PaperTradingSimulator
from crypto_alpha.storage.db import Database
from crypto_alpha.storage.models import SignalRecord

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.asyncio
async def test_exports_csv_json_and_persistent_mutes(tmp_path: Path) -> None:
    assert sanitize_csv_cell("=CMD|' /C calc'!A0") == "'=CMD|' /C calc'!A0"
    assert sanitize_csv_cell("AERO") == "AERO"

    async with Database(tmp_path / "exp.db") as db:
        await db.insert_signal(
            SignalRecord(
                chain="base",
                symbol="AERO",
                signal_type="SMART_MONEY_CLUSTER",
                entry_price=1.25,
                conviction_score=91,
                verdict="WATCH_HIGH",
                ai_summary_bn="=HYPERLINK(\"http://bad\")",
            )
        )
        sim = PaperTradingSimulator(db)
        await sim.maybe_open_position(
            chain="base",
            symbol="AERO",
            entry_price=1.25,
            conviction_score=91,
            verdict="WATCH_HIGH",
        )

        app = create_app(
            db=db,
            auth_token="exp-token",
            session_secret="exp-secret",
        )
        headers = {"Authorization": "Bearer exp-token"}

        with TestClient(app) as client:
            assert client.get("/api/exports/signals").status_code == 401

            csv_resp = client.get("/api/exports/signals?format=csv&chain=base", headers=headers)
            assert csv_resp.status_code == 200
            assert "text/csv" in csv_resp.headers["content-type"]
            assert "'=HYPERLINK" in csv_resp.text
            assert "AERO" in csv_resp.text

            json_resp = client.get("/api/exports/signals?format=json", headers=headers)
            assert json_resp.status_code == 200
            assert json_resp.json()["count"] == 1

            pt_csv = client.get("/api/exports/paper-trades?format=csv", headers=headers)
            assert pt_csv.status_code == 200
            assert "AERO" in pt_csv.text

            # Persistent mute-list CRUD
            created = client.post(
                "/api/mutes",
                headers=headers,
                json={"chain": "base", "symbol": "aero", "duration_hours": 24, "reason": "noisy"},
            )
            assert created.status_code == 201
            assert created.json()["mute"]["symbol"] == "AERO"

            listed = client.get("/api/mutes", headers=headers)
            assert listed.status_code == 200
            assert listed.json()["count"] == 1

            deleted = client.delete("/api/mutes/base/AERO", headers=headers)
            assert deleted.status_code == 200
            assert client.get("/api/mutes", headers=headers).json()["count"] == 0

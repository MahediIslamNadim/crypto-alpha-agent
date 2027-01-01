"""CLI entrypoint for CryptoAlpha AI Agent (`run`, `once`, `selftest`)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import signal
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from crypto_alpha.agents.catalyst import AnnouncementEvent, ProtocolTvlSnapshot
from crypto_alpha.agents.orchestrator import AlphaOrchestrator, InvestigationTask
from crypto_alpha.config import Settings
from crypto_alpha.delivery.charts import CandlePoint
from crypto_alpha.delivery.ntfy_client import sanitize_header_value, truncate_utf8_safe
from crypto_alpha.storage.db import Database

if TYPE_CHECKING:
    from collections.abc import Sequence

logger = logging.getLogger("crypto_alpha")


async def run_selftest() -> dict[str, Any]:
    """Execute offline end-to-end verification of Storage, Orchestrator, Charts, and UTF-8."""
    settings = Settings()
    with tempfile.TemporaryDirectory(prefix="crypto_alpha_selftest_") as tmp:
        tmp_path = Path(tmp)
        db_path = tmp_path / "selftest.db"
        chart_dir = tmp_path / "charts"

        async with Database(db_path) as db:
            orchestrator = AlphaOrchestrator(
                db=db,
                chart_dir=chart_dir,
                max_concurrency=3,
            )
            candles = [
                CandlePoint(
                    timestamp=1_700_000_000 + i * 300,
                    open=1.0 + i * 0.02,
                    high=1.05 + i * 0.02,
                    low=0.98 + i * 0.02,
                    close=1.03 + i * 0.02,
                    volume=50_000 + i * 10_000,
                )
                for i in range(6)
            ]
            tasks = [
                InvestigationTask(
                    symbol="AERO",
                    chain="base",
                    entry_price=1.13,
                    price_volume_score=85.0,
                    direction="PUMP",
                    market_regime="BULLISH",
                    security_passed_override=True,
                    security_score_override=92.0,
                    announcements=[
                        AnnouncementEvent(
                            title="Binance Will List AERO",
                            source="binance_official",
                            symbols=["AERO"],
                            flags=["listing"],
                            is_official=True,
                        )
                    ],
                    tvl_snapshots=[
                        ProtocolTvlSnapshot(
                            protocol="Aerodrome",
                            symbol="AERO",
                            chain="base",
                            tvl_usd=450_000_000.0,
                            change_1d_pct=20.0,
                            change_7d_pct=45.0,
                        )
                    ],
                    candles=candles,
                ),
                InvestigationTask(
                    symbol="RUGX",
                    chain="bsc",
                    entry_price=0.001,
                    price_volume_score=95.0,
                    security_passed_override=False,
                    security_kill_reasons_override=["Honeypot detected"],
                ),
            ]
            outcomes = await orchestrator.run_batch(tasks)

    header_ok = bool(sanitize_header_value("বাংলা অ্যালার্ট\r\nTEST"))
    utf8_ok = len(truncate_utf8_safe("বাংলা " * 100, max_bytes=40).encode("utf-8")) <= 40

    passed = (
        len(outcomes) == 2
        and outcomes[0].conviction.should_alert is True
        and outcomes[0].signal_id is not None
        and outcomes[0].chart_path is not None
        and outcomes[1].conviction.score == 0
        and outcomes[1].conviction.grade == "F"
        and header_ok
        and utf8_ok
    )
    return {
        "status": "PASS" if passed else "FAIL",
        "pump_pct": settings.pump_pct,
        "tasks_checked": len(outcomes),
        "alpha_score": outcomes[0].conviction.score,
        "rug_score": outcomes[1].conviction.score,
        "utf8_safe": utf8_ok and header_ok,
    }


async def run_once() -> dict[str, Any]:
    """Run a single orchestration cycle and return cycle telemetry."""
    settings = Settings()
    db_path = Path(getattr(settings, "sqlite_path", "data/crypto_alpha.db"))
    async with Database(db_path) as db:
        orchestrator = AlphaOrchestrator(db=db, max_concurrency=5)
        outcomes = await orchestrator.run_batch([])
    return {
        "status": "OK",
        "processed": len(outcomes),
        "db_path": str(db_path),
    }


async def run_daemon(*, interval_sec: int = 60, max_cycles: int | None = None) -> int:
    """Run continuous polling cycles with graceful SIGINT/SIGTERM shutdown."""
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    cycles = 0
    while not stop_event.is_set():
        await run_once()
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            break
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop_event.wait(), timeout=max(1, interval_sec))
    return cycles


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for `run`, `once`, and `selftest`."""
    parser = argparse.ArgumentParser(
        prog="crypto-alpha",
        description="CryptoAlpha AI Agent — autonomous multi-agent crypto intelligence CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("selftest", help="Run offline end-to-end pipeline self-test")
    sub.add_parser("once", help="Run a single orchestration cycle and exit")

    run_p = sub.add_parser("run", help="Run continuous daemon loop (for systemd)")
    run_p.add_argument(
        "--interval",
        type=int,
        default=60,
        help="Polling interval in seconds (default: 60)",
    )
    run_p.add_argument(
        "--max-cycles",
        type=int,
        default=None,
        help="Optional cycle limit before exiting cleanly",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning process exit code."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "selftest":
        report = asyncio.run(run_selftest())
        print(json.dumps(report, ensure_ascii=False))
        return 0 if report["status"] == "PASS" else 1

    if args.command == "once":
        report = asyncio.run(run_once())
        print(json.dumps(report, ensure_ascii=False))
        return 0

    if args.command == "run":
        cycles = asyncio.run(
            run_daemon(interval_sec=args.interval, max_cycles=args.max_cycles)
        )
        print(json.dumps({"status": "STOPPED", "cycles": cycles}))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())

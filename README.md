# CryptoAlpha AI Agent

Autonomous multi-agent crypto research, anti-rug security auditing, smart-money wallet tracking, and alpha intelligence platform.

> **Disclaimer:** Research, on-chain security auditing, and paper-trading validation platform. Not financial advice.

## Core Architecture

- **Real-Time Async Engine:** `asyncio` + `aiohttp` + WebSockets (MEXC/Binance) + Multi-Chain RPCs (BSC, Ethereum, Base, Solana).
- **5-Agent Investigation Pipeline:**
  1. **Scout Agent** — Zero-LLM anomaly & confluence detection.
  2. **Security & Anti-Rug Agent** — Mandatory GoPlus / Honeypot.is / RugCheck kill-switch gate.
  3. **Smart-Money Agent** — Labeled profitable wallet graph (excludes CEX hot wallets & MEV bots).
  4. **Catalyst & Narrative Agent** — Official exchange announcements, DefiLlama TVL inflows, and news correlation.
  5. **Chief Analyst Agent** — Structured LLM reasoning with 0–100 Conviction Score (Bengali & English briefs).
- **Self-Learning Outcome Tracker:** Automatic `+1h / +4h / +24h / +7d` ROI & win-rate evaluation stored in SQLite (WAL mode).
- **Control & Delivery:** Dark-mode FastAPI Web Control Panel (with TradingView Lightweight Charts & browser-based settings) + Interactive Telegram Bot + `ntfy` fallback.

## Documentation

- Full Architecture & 5-Phase Build Plan: [`docs/BLUEPRINT.md`](docs/BLUEPRINT.md)

## Quick Start (Ubuntu VPS / Local)

```bash
python3 -m venv venv
source venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
pytest
```

For 24/7 Ubuntu VPS deployment without Docker, see `deploy/crypto-alpha.service`.

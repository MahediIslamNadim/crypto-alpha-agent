# CryptoAlpha AI Agent

An autonomous multi-agent crypto research, anti-rug security auditing, smart-money wallet tracking, and alpha intelligence platform built for **Docker-free Ubuntu VPS deployment** (`venv` + `systemd` + Nginx).

## Roadmap Status (12 / 12 Complete)

| Step | Module | Status |
| --- | --- | --- |
| 1 | Core Config, SQLite (WAL) Storage & FIFO Deduplication (`config.py`, `storage/`) | Done |
| 2 | Async Ingestion Core & Legacy Bug Fixes (`ingestion/defi_sources.py`, `evm_watcher.py`, `news_feeds.py`) | Done |
| 3 | Security & Anti-Rug Agent (`agents/security.py` — GoPlus, Honeypot.is, RugCheck) | Done |
| 4 | Real-Time CEX WebSocket & Scout Agent (`ingestion/cex_ws.py`, `agents/scout.py`) | Done |
| 5 | Smart-Money Wallet Graph & Solana Watcher (`agents/smart_money.py`, `ingestion/solana_watcher.py`) | Done |
| 6 | Catalyst Agent, 0–100 Conviction Engine & Multi-LLM Chief Analyst (`agents/catalyst.py`, `scoring/engine.py`, `agents/analyst.py`) | Done |
| 7 | Async 5-Agent Orchestrator, UTF-8 ntfy, Dark Charts & CLI (`agents/orchestrator.py`, `delivery/`, `main.py`) | Done |
| 8 | Self-Learning Outcome Tracker (`scoring/outcome_tracker.py` — +1h/+4h/+24h/+7d & Win-Rate) | Done |
| 9 | Interactive Telegram Bot (`delivery/telegram_bot.py` — Bengali cards, inline actions, `/audit`, `/top`, `/stats`) | Done |
| 10 | FastAPI Backend & Live WebSocket Feed (`api/auth.py`, `api/routes.py`, `api/server.py`) | Done |
| 11 | Pro Dark-Mode Web Control Panel (`web/` — TradingView Lightweight Charts, Audit Drawer, Analytics, Settings UI) | Done |
| 12 | Paper-Trading Sandbox, Backtester & VPS Updater (`paper_trade/simulator.py`, `deploy/update-vps.sh`) | Done |

## Local Quickstart

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
# Edit .env with your API keys (never commit secrets)
ruff check src tests
pytest -v
```

## Ubuntu VPS Deployment (No Docker)

```bash
sudo mkdir -p /opt/crypto-alpha-agent
sudo chown "$USER:$USER" /opt/crypto-alpha-agent
git clone https://github.com/MahediIslamNadim/crypto-alpha-agent.git /opt/crypto-alpha-agent
cd /opt/crypto-alpha-agent
chmod +x deploy/update-vps.sh
./deploy/update-vps.sh
```

The updater script handles:
1. Fast-forward pull from `main`
2. Python `.venv` creation & dependency updates
3. `ruff check` and `pytest` verification (pass `--skip-tests` to bypass)
4. `systemd` daemon reload and `crypto-alpha.service` restart
5. `nginx -t` validation and reload (when Nginx is installed)
6. `/api/health` readiness check

## Web Control Panel & Security

- Mount the zero-build `web/` directory via `create_app(..., web_dir=Path("web"))` or serve behind Nginx reverse-proxying `/api` and `/ws/signals`.
- Authentication supports `Bearer` token, `X-API-Key`, and HMAC-SHA256 signed `HttpOnly` session cookies (`crypto_alpha_session`).
- Secret keys (`*key*`, `*token*`, `*secret*`, `*password*`) are automatically masked as `***configured***` when returned by `/api/settings`.

## Paper-Trading Sandbox

`PaperTradingSimulator` (`src/crypto_alpha/paper_trade/simulator.py`) automatically opens simulated positions on Grade A+ signals, ratchets trailing stop-losses upward on new highs, closes positions on take-profit or stop-loss/trailing-stop triggers, and computes Equity Curve, Profit Factor, Win Rate, and Max Drawdown reports.

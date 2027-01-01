# CryptoAlpha AI Agent — Full GitHub Architecture & Build Blueprint

একটি সাধারণ পোলিং ডেমো (`crypto_agent`) থেকে **World-Top Autonomous Crypto Research & Alpha AI Agent**-এ রূপান্তরের পূর্ণাঙ্গ ইঞ্জিনিয়ারিং ব্লুপ্রিন্ট।

> **নিরাপত্তা ও নীতিমালা:** এই সিস্টেমটি মূলত **রিসার্চ, অন-চেইন অডিট, স্মার্ট-মানি ট্র্যাকিং এবং পেপার-ট্রেডিং ভ্যালিডেশনের** জন্য ডিজাইন করা। আসল ক্যাপিটাল অটো-ট্রেডিং ডিফল্টভাবে বন্ধ থাকবে।

## ১. প্রজেক্টের মূল লক্ষ্য ও রূপান্তর (Demo → World-Top Agent)

| স্তর | বর্তমান ডেমো (`crypto_agent`) | নতুন আর্কিটেকচার (`CryptoAlpha Agent`) |
|---|---|---|
| **ইঞ্জিন** | ব্লকিং `requests`, ৫ মিনিট পোলিং | `asyncio` + `aiohttp` + WebSocket (সাব-সেকেন্ড) |
| **মেমোরি ও স্টোরেজ** | `state.json` (হিস্ট্রি বা ব্যাকটেস্ট নেই) | SQLite (WAL mode) → PostgreSQL স্কেল-রেডি |
| **সিগন্যাল মান** | একক শর্তে হাই-নয়েজ অ্যালার্ট | মাল্টি-সিগন্যাল কনফ্লুয়েন্স + ০–১০০ Conviction Score |
| **স্ক্যাম প্রতিরোধ** | নেই (শুধু টেক্সট ওয়ার্নিং) | অটোমেটিক GoPlus / Honeypot.is / RugCheck গেট |
| **AI রিজনিং** | ৩০ মিনিটে একবার সাধারণ সামারি | ৫-এজেন্ট তদন্ত পাইপলাইন (Bull/Bear/Red-Flag থিসিস) |
| **কন্ট্রোল ও UX** | শুধু `ntfy` পুশ | FastAPI + Web Control Panel + ইন্টারেক্টিভ Telegram Bot |
| **সেলফ-লার্নিং** | নেই | +1h / +4h / +24h / +7d অটোমেটিক Win-Rate ট্র্যাকার |

## ২. সিস্টেম আর্কিটেকচার ডায়াগ্রাম

```mermaid
flowchart TD
    subgraph Ingestion["1. Real-Time Data Ingestion (Async + WS)"]
        WS["MEXC & Binance WebSockets (Price / Volume / Orderbook)"]
        RPC["Multi-Chain RPCs (BSC / ETH / Base / Solana)"]
        EXT["DefiLlama / DexScreener / Official Exchange Feeds"]
    end

    subgraph Bus["2. Async Event Bus & Deduplication"]
        Q["In-Memory Asyncio Queue + SQLite FIFO Dedup"]
    end

    subgraph Pipeline["3. Five-Agent Investigation Pipeline"]
        A1["Scout Agent (Anomaly & Confluence Filter)"]
        A2["Security & Anti-Rug Agent (GoPlus / Honeypot / RugCheck)"]
        A3["Smart-Money Agent (Labeled Wallet Graph)"]
        A4["Catalyst & Narrative Agent (Official News & TVL)"]
        A5["Chief Analyst Agent (LLM Reasoning & 0-100 Score)"]
    end

    subgraph Storage["4. Persistence & Self-Learning"]
        DB["SQLite WAL / PostgreSQL"]
        OT["Outcome Tracker (+1h / +4h / +24h / +7d)"]
        PT["Paper-Trading Sandbox"]
    end

    subgraph Delivery["5. User Interfaces"]
        WEB["Pro Web Dashboard (FastAPI + Lightweight Charts)"]
        TG["Interactive Telegram Bot (Deep Audit / Mute / Track)"]
        NTFY["ntfy Push Alerts (Fallback / High-Priority)"]
    end

    WS --> Q
    RPC --> Q
    EXT --> Q
    Q --> A1
    A1 --> A2
    A2 -->|Pass Security Gate| A3
    A2 -->|Scam or Honeypot| DB
    A3 --> A4
    A4 --> A5
    A5 --> DB
    A5 -->|Score >= 70| WEB
    A5 -->|Score >= 70| TG
    A5 -->|Score >= 85| NTFY
    DB --> OT
    DB --> PT
    OT -->|Threshold Auto-Tuning| A1
```

## ৩. পুরনো ডেমো (`crypto_agent`) থেকে বাধ্যতামূলক বাগ-ফিক্স লিস্ট

1. **অর্ডার্ড FIFO ডিডুপ্লিকেশন:** `set` স্লাইস করার বদলে SQLite-এ `seen_items (kind, key, seen_at)` টেবিল ব্যবহার।
2. **নিরাপদ RPC ব্লক কার্সর:** `get_logs()` সফল হলেই কেবল `blocks[chain] = latest` আপডেট হবে।
3. **নিরাপদ UTF-8 ও ntfy হেডার:** র-বাইট স্লাইস (`[:4000]`) বাদ দিয়ে ক্যারেক্টার-সেফ ট্রাঙ্কেশন এবং URL query string-এ লম্বা বাংলা মেসেজ না পাঠানো।
4. **হোয়েল বাই লিকুইডিটি ফিল্টার:** DexScreener-এর `liq` ভ্যালুতে হার্ড ফিল্টার (`liq >= $25,000`)।
5. **অফিসিয়াল এক্সচেঞ্জ অ্যানাউন্সমেন্ট ফিড:** Binance, MEXC, OKX, Bybit ও Upbit-এর অফিসিয়াল অ্যানাউন্সমেন্ট সোর্স সরাসরি যুক্ত করা।
6. **চেইন-স্পেসিফিক ব্লক টাইম ও RPC অপ্টিমাইজেশন:** Ethereum (~12s), BSC (~0.75s–3s) ও Base (~2s)-এর জন্য আলাদা ব্লক-টাইম ও চাঙ্ক সাইজ।

## ৪. ৫-এজেন্ট তদন্ত পাইপলাইন স্পেসিফিকেশন

- **Scout Agent (Zero-LLM):** স্পট `+8%/-8%` (১৫মি) + `3x` ভলিউম স্পাইক, নতুন CEX লিস্টিং, স্মার্ট-মানি `>= $25K` অ্যাকুমুলেশন, বা স্টেবলকয়েন ডিপেগ/সাপ্লাই মুভ শনাক্ত করে।
- **Security & Anti-Rug Agent (Kill-Switch):** GoPlus + Honeypot.is + RugCheck চেক। Honeypot, `>10%` buy/sell tax, `<$25K` লিকুইডিটি, বা মাইক্রো-ক্যাপে আনলকড LP + mintable হলে সাথে সাথে রিজেক্ট।
- **Smart-Money Agent:** CEX হট ওয়ালেট, রাউটার ও MEV বট বাদ দিয়ে `+24h` উইন-রেট `>= 55%` ওয়ালেটগুলোকে `Tier-1 Smart Money` হিসেবে ট্র্যাক করে।
- **Catalyst & Narrative Agent:** অফিসিয়াল এক্সচেঞ্জ অ্যানাউন্সমেন্ট, DefiLlama TVL স্পাইক ও ক্রিপ্টো নিউজ কোরিলেট করে।
- **Chief Analyst Agent (LLM):** স্ট্রাকচার্ড JSON প্রমাণ থেকে `conviction_score` (0–100), বাংলা/ইংরেজি সারসংক্ষেপ, `bull_case`, `red_flags` এবং `verdict` তৈরি করে।

## ৫. কনভিকশন স্কোরিং মডেল (০–১০০)

| ফ্যাক্টর | সর্বোচ্চ পয়েন্ট | শর্তাবলি |
|---|---|---|
| **মার্কেট মোমেন্টাম ও ভলিউম** | ২৫ | প্রাইস মুভ + `3x+` ভলিউম স্পাইক + অর্ডারবুক ডেপথ |
| **সিকিউরিটি ও কন্ট্রাক্ট সেফটি** | ২৫ | ক্লিন GoPlus/Honeypot অডিট, লকড LP, সুষম হোল্ডার |
| **স্মার্ট-মানি ও অন-চেইন ফ্লো** | ২০ | Tier-1 স্মার্ট ওয়ালেট এন্ট্রি বা নেট ইনফ্লো |
| **ভেরিফায়েড ক্যাটালিস্ট** | ২০ | অফিসিয়াল এক্সচেঞ্জ নিউজ (`+20`), TVL স্পাইক (`+12`), রিউমার (`+5`) |
| **মার্কেট রেজিম অ্যালাইনমেন্ট** | ১০ | BTC/ETH স্টেবল বা বুলিশ ট্রেন্ড |

**থ্রেশহোল্ড:** `85–100` (Grade A+: হাই-প্রায়োরিটি + পেপার-ট্রেড), `70–84` (Grade A: স্ট্যান্ডার্ড অ্যালার্ট), `50–69` (Grade B: শুধু Web UI লগ), `<50` (ডিসকার্ড)।

## ৬. ডাটাবেস স্কিমা (SQLite WAL → PostgreSQL)

```sql
CREATE TABLE signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at INTEGER NOT NULL,
    chain TEXT NOT NULL,
    symbol TEXT NOT NULL,
    token_address TEXT,
    signal_type TEXT NOT NULL,
    entry_price REAL NOT NULL,
    volume_24h REAL,
    liquidity_usd REAL,
    conviction_score INTEGER NOT NULL,
    verdict TEXT NOT NULL,
    ai_summary_bn TEXT,
    raw_evidence_json TEXT NOT NULL
);

CREATE TABLE token_audits (
    chain TEXT NOT NULL,
    token_address TEXT NOT NULL,
    audited_at INTEGER NOT NULL,
    is_honeypot INTEGER NOT NULL,
    buy_tax REAL,
    sell_tax REAL,
    lp_locked_pct REAL,
    top10_holder_pct REAL,
    security_score INTEGER NOT NULL,
    raw_audit_json TEXT,
    PRIMARY KEY (chain, token_address)
);

CREATE TABLE smart_wallets (
    chain TEXT NOT NULL,
    wallet_address TEXT NOT NULL,
    label TEXT,
    win_rate_24h REAL DEFAULT 0.0,
    total_tracked_buys INTEGER DEFAULT 0,
    is_excluded INTEGER DEFAULT 0,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (chain, wallet_address)
);

CREATE TABLE alert_outcomes (
    signal_id INTEGER PRIMARY KEY REFERENCES signals(id),
    price_1h REAL,
    price_4h REAL,
    price_24h REAL,
    price_7d REAL,
    max_gain_pct REAL,
    max_drawdown_pct REAL,
    evaluated_at INTEGER
);

CREATE TABLE paper_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_id INTEGER REFERENCES signals(id),
    symbol TEXT NOT NULL,
    entry_price REAL NOT NULL,
    stop_loss REAL NOT NULL,
    take_profit REAL NOT NULL,
    exit_price REAL,
    pnl_pct REAL,
    status TEXT NOT NULL,
    opened_at INTEGER NOT NULL,
    closed_at INTEGER
);
```

## ৭. ৫-ফেজ GitHub মাইলস্টোন রোডম্যাপ

- **Milestone 1 (সপ্তাহ ১):** Core Async Engine (`asyncio` + `aiohttp` + SQLite WAL), পুরনো ৬টি বাগ ফিক্স, GoPlus/Honeypot.is সিকিউরিটি গেট, Ubuntu VPS `systemd` ডিপ্লয়মেন্ট।
- **Milestone 2 (সপ্তাহ ২–৩):** MEXC/Binance WebSocket, অফিসিয়াল এক্সচেঞ্জ অ্যানাউন্সমেন্ট সোর্স, ০–১০০ কনভিকশন স্কোরিং, Chief Analyst LLM।
- **Milestone 3 (সপ্তাহ ৩–৪):** Smart-Money Wallet Graph, Base + Solana সাপোর্ট, `+1h/+4h/+24h/+7d` Outcome Tracker।
- **Milestone 4 (সপ্তাহ ৪–৫):** FastAPI + ডার্ক-মোড Web Control Panel (TradingView Lightweight Charts + Web-based Settings UI) + ইন্টারেক্টিভ Telegram Bot।
- **Milestone 5 (সপ্তাহ ৬+):** Paper-Trading Simulator, Equity Curve ড্যাশবোর্ড ও অটোমেটিক স্কোর ওয়েট টিউনিং।

## ৮. Ubuntu VPS ডিপ্লয়মেন্ট নীতি (Docker ছাড়া)

- **সরাসরি রান:** Python `venv` + `systemd` সার্ভিস (`deploy/crypto-alpha.service`) + Nginx রিভার্স প্রক্সি (SSL ও Auth সহ)।
- **ওয়েব-বেসড কনফিগারেশন:** API key, থ্রেশহোল্ড ও ওয়াচলিস্ট ব্রাউজার থেকেই সেট/আপডেট করা যাবে—বারবার SSH করে `.env` এডিট করার প্রয়োজন নেই।
- **লগ ও ডিস্ক কন্ট্রোল:** `journald` / `RotatingFileHandler` এবং ২৪ ঘণ্টার পুরনো চার্ট PNG অটো-ক্লিনআপ।

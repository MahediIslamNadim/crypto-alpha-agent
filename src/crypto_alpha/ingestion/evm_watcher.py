"""Async EVM whale & wallet-flow watcher (BSC, Ethereum, Base) with safe block cursors."""

from __future__ import annotations

from typing import Any

from crypto_alpha.ingestion.defi_sources import DeFiSources
from crypto_alpha.ingestion.http_client import AsyncHTTPClient
from crypto_alpha.storage.db import Database

TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
MAX_LOG_CALLS = 60

CHAINS: dict[str, dict[str, Any]] = {
    "bsc": {
        "rpcs": [
            "https://bsc-dataseed.binance.org",
            "https://bsc-rpc.publicnode.com",
            "https://bsc-dataseed1.defibit.io",
            "https://1rpc.io/bnb",
        ],
        "tokens": {
            "USDT": ("0x55d398326f99059fF775485246999027B3197955", 18),
            "USDC": ("0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d", 18),
        },
        "chunk": 300,
        "wallet_chunk": 1000,
        "max_span": 4000,
        "default_block_time_sec": 0.75,
        "explorer": "https://bscscan.com",
        "dex": "bsc",
        "ignore": {
            "0x55d398326f99059ff775485246999027b3197955",
            "0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d",
            "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c",  # WBNB
            "0xe9e7cea3dedca5984780bafc599bd69add087d56",  # BUSD
            "0x1af3f329e8be154074d8769d1ffa4ee058b1dbc3",  # DAI
        },
    },
    "eth": {
        "rpcs": [
            "https://ethereum-rpc.publicnode.com",
            "https://eth.llamarpc.com",
            "https://1rpc.io/eth",
            "https://cloudflare-eth.com",
        ],
        "tokens": {
            "USDT": ("0xdAC17F958D2ee523a2206206994597C13D831ec7", 6),
            "USDC": ("0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48", 6),
        },
        "chunk": 300,
        "wallet_chunk": 1000,
        "max_span": 1200,
        "default_block_time_sec": 12.0,
        "explorer": "https://etherscan.io",
        "dex": "ethereum",
        "ignore": {
            "0xdac17f958d2ee523a2206206994597c13d831ec7",
            "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
            "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2",  # WETH
            "0x6b175474e89094c727c1d3a1e5e3a8bd4c2a2e87",  # DAI
        },
    },
    "base": {
        "rpcs": [
            "https://base-rpc.publicnode.com",
            "https://mainnet.base.org",
            "https://1rpc.io/base",
        ],
        "tokens": {
            "USDC": ("0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", 6),
        },
        "chunk": 400,
        "wallet_chunk": 1000,
        "max_span": 2000,
        "default_block_time_sec": 2.0,
        "explorer": "https://basescan.org",
        "dex": "base",
        "ignore": {
            "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",  # USDC
            "0x4200000000000000000000000000000000000006",  # WETH
        },
    },
}


def topic_to_addr(topic: str) -> str:
    return "0x" + topic[-40:].lower()


def pad_address(addr: str) -> str:
    return "0x" + "0" * 24 + addr[2:].lower()


def parse_transfer_log(log: dict[str, Any]) -> dict[str, Any] | None:
    """Parse an ERC-20 Transfer log entry into a normalized dict."""
    topics = log.get("topics") or []
    if len(topics) < 3:
        return None
    try:
        return {
            "from": topic_to_addr(topics[1]),
            "to": topic_to_addr(topics[2]),
            "raw": int(log.get("data") or "0x0", 16),
            "tx": log.get("transactionHash"),
            "block": int(log["blockNumber"], 16),
            "token": (log.get("address") or "").lower(),
        }
    except (KeyError, TypeError, ValueError):
        return None


def decode_abi_string(hex_str: str) -> str:
    """Decode both ABI-encoded dynamic string and bytes32 symbol responses."""
    try:
        raw = hex_str.removeprefix("0x")
        if len(raw) == 64:
            return bytes.fromhex(raw).rstrip(b"\x00").decode(errors="ignore").strip() or "?"
        offset = int(raw[:64], 16) * 2
        length = int(raw[offset : offset + 64], 16)
        data = raw[offset + 64 : offset + 64 + length * 2]
        return bytes.fromhex(data).decode(errors="ignore").strip() or "?"
    except (ValueError, TypeError, IndexError):
        return "?"


class EvmWatcher:
    """Keyless async EVM RPC watcher with safe cursors and liquidity-filtered flows."""

    def __init__(self, http: AsyncHTTPClient, defi: DeFiSources) -> None:
        self.http = http
        self.defi = defi
        self._token_meta_cache: dict[tuple[str, str], tuple[str, int]] = {}

    async def rpc(
        self, chain: str, method: str, params: list[Any], timeout_sec: float = 20.0
    ) -> tuple[Any | None, str | None]:
        """Call JSON-RPC across fallback endpoints for `chain`."""
        last_err: str | None = None
        for url in CHAINS[chain]["rpcs"]:
            res = await self.http.post_json(
                url,
                {"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                timeout_sec=timeout_sec,
            )
            if not isinstance(res, dict):
                last_err = f"empty/failed response from {url}"
                continue
            if "error" in res:
                last_err = str(res["error"])
                continue
            return res.get("result"), None
        return None, last_err

    async def block_number(self, chain: str) -> int | None:
        res, _ = await self.rpc(chain, "eth_blockNumber", [])
        return int(res, 16) if isinstance(res, str) else None

    async def block_timestamp(self, chain: str, block_num: int) -> int | None:
        res, _ = await self.rpc(chain, "eth_getBlockByNumber", [hex(block_num), False])
        if isinstance(res, dict) and isinstance(res.get("timestamp"), str):
            return int(res["timestamp"], 16)
        return None

    async def is_contract(self, chain: str, address: str) -> bool:
        res, _ = await self.rpc(chain, "eth_getCode", [address, "latest"])
        return bool(res) and res != "0x"

    async def get_logs(
        self,
        chain: str,
        from_block: int,
        to_block: int,
        flt: dict[str, Any],
        calls: list[int],
        depth: int = 0,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Fetch logs with recursive block-range bisection.

        Returns `(logs, ok)` where `ok` is False if any sub-range failed completely.
        """
        if calls[0] >= MAX_LOG_CALLS:
            return [], False
        calls[0] += 1
        res, _ = await self.rpc(
            chain,
            "eth_getLogs",
            [{**flt, "fromBlock": hex(from_block), "toBlock": hex(to_block)}],
        )
        if isinstance(res, list):
            return res, True
        if to_block - from_block < 20 or depth >= 7:
            return [], False
        mid = (from_block + to_block) // 2
        left_logs, left_ok = await self.get_logs(chain, from_block, mid, flt, calls, depth + 1)
        right_logs, right_ok = await self.get_logs(
            chain, mid + 1, to_block, flt, calls, depth + 1
        )
        return left_logs + right_logs, (left_ok and right_ok)

    async def scan_whales(
        self,
        chain: str,
        db: Database,
        min_usd: float = 1_000_000.0,
    ) -> list[dict[str, Any]]:
        """Scan new blocks for large stablecoin transfers with safe cursor advancement.

        Fixes legacy bug: block cursor in `kv_state` advances ONLY if all token scans succeed.
        """
        cfg = CHAINS[chain]
        latest = await self.block_number(chain)
        if latest is None:
            return []

        cursor_key = f"blocks:{chain}"
        last_block = await db.get_kv(cursor_key)
        if last_block is None:
            await db.set_kv(cursor_key, latest)
            return []

        if latest <= int(last_block):
            return []

        start = max(int(last_block) + 1, latest - cfg["max_span"] + 1)
        events: list[dict[str, Any]] = []
        all_ok = True

        for sym, (token_addr, decimals) in cfg["tokens"].items():
            calls = [0]
            for a in range(start, latest + 1, cfg["chunk"]):
                b = min(a + cfg["chunk"] - 1, latest)
                logs, ok = await self.get_logs(
                    chain, a, b, {"address": token_addr, "topics": [TRANSFER_TOPIC]}, calls
                )
                if not ok:
                    all_ok = False
                for lg in logs:
                    parsed = parse_transfer_log(lg)
                    if not parsed:
                        continue
                    usd_val = parsed["raw"] / (10**decimals)
                    if usd_val >= min_usd:
                        parsed.update({"usd": usd_val, "sym": sym, "chain": chain})
                        events.append(parsed)

        if all_ok:
            await db.set_kv(cursor_key, latest)

        return events

    async def token_meta(self, chain: str, address: str) -> tuple[str, int]:
        """Fetch and cache ERC-20 `(symbol, decimals)`."""
        key = (chain, address.lower())
        if key in self._token_meta_cache:
            return self._token_meta_cache[key]
        sym_hex, _ = await self.rpc(
            chain, "eth_call", [{"to": address, "data": "0x95d89b41"}, "latest"]
        )
        dec_hex, _ = await self.rpc(
            chain, "eth_call", [{"to": address, "data": "0x313ce567"}, "latest"]
        )
        try:
            decimals = int(dec_hex, 16) if isinstance(dec_hex, str) else 18
        except ValueError:
            decimals = 18
        symbol = (decode_abi_string(sym_hex) if isinstance(sym_hex, str) else "?")[:12] or "?"
        self._token_meta_cache[key] = (symbol, decimals)
        return self._token_meta_cache[key]

    async def wallet_flows(
        self,
        chain: str,
        wallet: str,
        hours: float = 3.0,
        min_liquidity_usd: float = 25_000.0,
    ) -> dict[str, Any] | None:
        """Analyze recent net token buys/sells for `wallet`, filtering low-liquidity scams."""
        cfg = CHAINS[chain]
        latest = await self.block_number(chain)
        if latest is None:
            return None

        t1 = await self.block_timestamp(chain, latest)
        t0 = await self.block_timestamp(chain, max(0, latest - 1000))
        if t1 and t0 and t1 > t0:
            block_time = (t1 - t0) / 1000.0
        else:
            block_time = float(cfg["default_block_time_sec"])

        span = int(min(hours * 3600.0 / max(block_time, 0.2), 20_000))
        start_block = max(0, latest - span)
        step = int(cfg["wallet_chunk"])
        calls = [0]
        agg: dict[str, dict[str, int]] = {}
        total_logs = 0

        padded = pad_address(wallet)
        for direction, topics in (
            ("in", [TRANSFER_TOPIC, None, padded]),
            ("out", [TRANSFER_TOPIC, padded]),
        ):
            for a in range(start_block, latest + 1, step):
                b = min(a + step - 1, latest)
                logs, _ = await self.get_logs(chain, a, b, {"topics": topics}, calls)
                for lg in logs:
                    parsed = parse_transfer_log(lg)
                    if not parsed:
                        continue
                    total_logs += 1
                    if parsed["token"] in cfg["ignore"]:
                        continue
                    entry = agg.setdefault(parsed["token"], {"in": 0, "out": 0, "n": 0})
                    entry[direction] += parsed["raw"]
                    entry["n"] += 1

        if total_logs > 400:
            return {
                "note": "high_activity_excluded",
                "buys": [],
                "sells": [],
            }

        rows: list[dict[str, Any]] = []
        for tok, entry in sorted(agg.items(), key=lambda kv: -kv[1]["n"])[:8]:
            px = await self.defi.dex_token_info(tok, cfg["dex"])
            if not px or not px["price"] or px["liq"] < min_liquidity_usd:
                continue
            sym, dec = await self.token_meta(chain, tok)
            net_usd = ((entry["in"] - entry["out"]) / (10**dec)) * px["price"]
            rows.append({"sym": sym, "token": tok, "net_usd": net_usd, "liq": px["liq"]})

        rows.sort(key=lambda r: -r["net_usd"])
        return {
            "buys": [r for r in rows if r["net_usd"] > 50][:4],
            "sells": [r for r in rows if r["net_usd"] < -50][-2:],
        }

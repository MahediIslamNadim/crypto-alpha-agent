"""Solana & Base new-pool discovery and Solana smart-wallet swap watcher."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from crypto_alpha.config import Settings

if TYPE_CHECKING:
    from crypto_alpha.ingestion.http_client import AsyncHTTPClient
    from crypto_alpha.storage.db import Database

logger = logging.getLogger(__name__)

DEFAULT_SOLANA_RPC_URL = "https://api.mainnet-beta.solana.com"
GECKOTERMINAL_BASE_URL = "https://api.geckoterminal.com/api/v2"

WRAPPED_SOL_MINT = "So11111111111111111111111111111111111111112"
SOL_USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
SOL_USDT_MINT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
SOLANA_STABLE_MINTS: frozenset[str] = frozenset(
    {WRAPPED_SOL_MINT, SOL_USDC_MINT, SOL_USDT_MINT}
)

WatcherChain = Literal["solana", "base"]


class PoolDiscoveryEvent(BaseModel):
    """Newly created DEX liquidity pool on Solana or Base."""

    chain: WatcherChain
    pool_address: str
    token_address: str
    symbol: str
    name: str = ""
    price_usd: float = 0.0
    liquidity_usd: float = 0.0
    volume_24h_usd: float = 0.0
    fdv_usd: float = 0.0
    dex: str = ""
    created_at: int = Field(default_factory=lambda: int(time.time()))


class SolanaWhaleMove(BaseModel):
    """Normalized token buy/sell delta detected for a tracked Solana wallet."""

    signature: str
    wallet_address: str
    token_mint: str
    symbol: str = ""
    direction: Literal["BUY", "SELL"]
    token_amount: float = Field(gt=0.0)
    usd_value: float = 0.0
    slot: int = 0
    timestamp: int = Field(default_factory=lambda: int(time.time()))


def _safe_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _extract_token_address(raw_id: str, chain: WatcherChain) -> str:
    prefix = f"{chain}_"
    cleaned = raw_id.strip()
    if cleaned.lower().startswith(prefix):
        cleaned = cleaned[len(prefix) :]
    return cleaned.lower() if chain == "base" else cleaned


def parse_geckoterminal_new_pools(
    payload: Any,
    *,
    chain: WatcherChain,
    min_liquidity_usd: float = 25_000.0,
    now: int | None = None,
) -> list[PoolDiscoveryEvent]:
    """Parse GeckoTerminal `/networks/{chain}/new_pools` response with liquidity filter."""
    if not isinstance(payload, dict):
        return []
    raw_items = payload.get("data")
    if not isinstance(raw_items, list):
        return []

    ts = now if now is not None else int(time.time())
    events: list[PoolDiscoveryEvent] = []

    for item in raw_items:
        if not isinstance(item, dict):
            continue
        attrs = item.get("attributes")
        if not isinstance(attrs, dict):
            continue

        liquidity = _safe_float(attrs.get("reserve_in_usd"))
        if liquidity < min_liquidity_usd:
            continue

        pool_addr = str(attrs.get("address") or "").strip()
        if not pool_addr:
            continue

        rels = item.get("relationships") if isinstance(item.get("relationships"), dict) else {}
        base_rel = rels.get("base_token", {}) if isinstance(rels, dict) else {}
        base_data = base_rel.get("data", {}) if isinstance(base_rel, dict) else {}
        raw_token_id = str(base_data.get("id") or "")
        token_addr = _extract_token_address(raw_token_id, chain) if raw_token_id else ""
        if not token_addr:
            continue

        dex_rel = rels.get("dex", {}) if isinstance(rels, dict) else {}
        dex_data = dex_rel.get("data", {}) if isinstance(dex_rel, dict) else {}
        dex_name = str(dex_data.get("id") or "")

        raw_name = str(attrs.get("name") or "")
        symbol = raw_name.split("/")[0].strip().upper() if "/" in raw_name else raw_name.strip().upper()
        if not symbol:
            symbol = token_addr[:8]

        vol_obj = attrs.get("volume_usd")
        vol_24h = _safe_float(vol_obj.get("h24")) if isinstance(vol_obj, dict) else 0.0

        events.append(
            PoolDiscoveryEvent(
                chain=chain,
                pool_address=pool_addr.lower() if chain == "base" else pool_addr,
                token_address=token_addr,
                symbol=symbol,
                name=raw_name,
                price_usd=_safe_float(attrs.get("base_token_price_usd")),
                liquidity_usd=liquidity,
                volume_24h_usd=vol_24h,
                fdv_usd=_safe_float(attrs.get("fdv_usd")),
                dex=dex_name,
                created_at=ts,
            )
        )

    return events


def _collect_owner_token_balances(
    entries: Any,
    *,
    owner: str,
) -> dict[str, float]:
    balances: dict[str, float] = {}
    if not isinstance(entries, list):
        return balances
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if entry.get("owner") != owner:
            continue
        mint = str(entry.get("mint") or "").strip()
        if not mint:
            continue
        ui_info = entry.get("uiTokenAmount")
        if not isinstance(ui_info, dict):
            continue
        amount = _safe_float(
            ui_info.get("uiAmount")
            if ui_info.get("uiAmount") is not None
            else ui_info.get("uiAmountString")
        )
        balances[mint] = balances.get(mint, 0.0) + amount
    return balances


def parse_solana_token_deltas(
    tx_result: Any,
    *,
    tracked_wallet: str,
    signature: str,
    price_lookup: dict[str, float] | None = None,
    ignore_mints: frozenset[str] = SOLANA_STABLE_MINTS,
) -> list[SolanaWhaleMove]:
    """Compute net SPL token BUY/SELL deltas for `tracked_wallet` from a Solana tx."""
    if not isinstance(tx_result, dict):
        return []
    meta = tx_result.get("meta")
    if not isinstance(meta, dict) or meta.get("err") is not None:
        return []

    pre = _collect_owner_token_balances(meta.get("preTokenBalances"), owner=tracked_wallet)
    post = _collect_owner_token_balances(meta.get("postTokenBalances"), owner=tracked_wallet)
    all_mints = set(pre) | set(post)

    slot = int(tx_result.get("slot") or 0)
    block_time = int(tx_result.get("blockTime") or time.time())
    prices = price_lookup or {}

    moves: list[SolanaWhaleMove] = []
    for mint in sorted(all_mints):
        if mint in ignore_mints:
            continue
        delta = post.get(mint, 0.0) - pre.get(mint, 0.0)
        if abs(delta) <= 1e-12:
            continue
        direction: Literal["BUY", "SELL"] = "BUY" if delta > 0.0 else "SELL"
        token_amount = abs(delta)
        unit_price = _safe_float(prices.get(mint))
        moves.append(
            SolanaWhaleMove(
                signature=signature,
                wallet_address=tracked_wallet,
                token_mint=mint,
                direction=direction,
                token_amount=token_amount,
                usd_value=round(token_amount * unit_price, 2) if unit_price > 0.0 else 0.0,
                slot=slot,
                timestamp=block_time,
            )
        )
    return moves


class SolanaWatcher:
    """Async watcher for Solana & Base new pools and tracked Solana whale swaps."""

    def __init__(
        self,
        http: AsyncHTTPClient,
        *,
        settings: Settings | None = None,
        db: Database | None = None,
        rpc_url: str | None = None,
    ) -> None:
        self.http = http
        self.settings = settings or Settings()
        self.db = db
        default_rpc = getattr(self.settings, "solana_rpc_url", DEFAULT_SOLANA_RPC_URL)
        self.rpc_url = rpc_url or default_rpc

    async def fetch_new_pools(
        self,
        *,
        chain: WatcherChain = "solana",
        min_liquidity_usd: float | None = None,
        limit: int = 20,
    ) -> list[PoolDiscoveryEvent]:
        """Fetch newly created pools on Solana or Base with liquidity & FIFO dedup."""
        threshold = (
            min_liquidity_usd
            if min_liquidity_usd is not None
            else self.settings.min_liquidity_usd
        )
        url = f"{GECKOTERMINAL_BASE_URL}/networks/{chain}/new_pools"
        payload = await self.http.get_json(url, params={"page": 1})
        pools = parse_geckoterminal_new_pools(
            payload,
            chain=chain,
            min_liquidity_usd=threshold,
        )

        fresh: list[PoolDiscoveryEvent] = []
        for pool in pools:
            if self.db is not None:
                is_new = await self.db.mark_seen_if_new(
                    f"new_pool:{chain}",
                    pool.pool_address,
                    max_items=1000,
                )
                if not is_new:
                    continue
            fresh.append(pool)
            if len(fresh) >= limit:
                break
        return fresh

    async def _rpc_call(self, method: str, params: list[Any]) -> Any:
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": params,
        }
        response = await self.http.post_json(self.rpc_url, body)
        if not isinstance(response, dict):
            return None
        if response.get("error"):
            logger.warning("Solana RPC %s error: %s", method, response["error"])
            return None
        return response.get("result")

    async def fetch_wallet_swaps(
        self,
        wallet_address: str,
        *,
        limit: int = 10,
        price_lookup: dict[str, float] | None = None,
    ) -> list[SolanaWhaleMove]:
        """Fetch recent SPL token BUY/SELL moves for a tracked Solana wallet."""
        sigs_result = await self._rpc_call(
            "getSignaturesForAddress",
            [wallet_address, {"limit": limit}],
        )
        if not isinstance(sigs_result, list):
            return []

        moves: list[SolanaWhaleMove] = []
        for entry in sigs_result:
            if not isinstance(entry, dict) or entry.get("err") is not None:
                continue
            signature = str(entry.get("signature") or "").strip()
            if not signature:
                continue
            if self.db is not None:
                is_new = await self.db.mark_seen_if_new(
                    "solana_sig",
                    f"{wallet_address}:{signature}",
                    max_items=2000,
                )
                if not is_new:
                    continue

            tx_result = await self._rpc_call(
                "getTransaction",
                [
                    signature,
                    {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0},
                ],
            )
            tx_moves = parse_solana_token_deltas(
                tx_result,
                tracked_wallet=wallet_address,
                signature=signature,
                price_lookup=price_lookup,
            )
            moves.extend(tx_moves)
        return moves

"""Async free market & DeFi data sources (MEXC, DexScreener, GeckoTerminal, DefiLlama)."""

from __future__ import annotations

from typing import Any

from crypto_alpha.ingestion.http_client import AsyncHTTPClient

MEXC_BASE = "https://api.mexc.com/api/v3"


class DeFiSources:
    """Async client for free CEX/DEX/DeFi REST endpoints."""

    def __init__(self, http: AsyncHTTPClient) -> None:
        self.http = http

    # ---------------- MEXC Spot ----------------

    async def mexc_symbols(self) -> dict[str, str] | None:
        """Return active USDT spot pairs as `{ 'ABCUSDT': 'ABC' }`."""
        data = await self.http.get_json(f"{MEXC_BASE}/exchangeInfo")
        if not isinstance(data, dict):
            return None
        all_usdt: dict[str, str] = {}
        active: dict[str, str] = {}
        for item in data.get("symbols", []):
            if item.get("quoteAsset") != "USDT":
                continue
            sym = item.get("symbol", "")
            if not sym:
                continue
            base = item.get("baseAsset") or sym[:-4]
            all_usdt[sym] = base
            if str(item.get("status")) in ("1", "ENABLED") or item.get("isSpotTradingAllowed"):
                active[sym] = base
        return active or all_usdt or None

    async def mexc_tickers(self) -> dict[str, dict[str, Any]] | None:
        """Return 24h USDT tickers keyed by symbol."""
        data = await self.http.get_json(f"{MEXC_BASE}/ticker/24hr")
        if not isinstance(data, list):
            return None
        out: dict[str, dict[str, Any]] = {}
        for row in data:
            sym = row.get("symbol", "")
            if not sym.endswith("USDT"):
                continue
            try:
                last = float(row["lastPrice"])
                open_px = float(row.get("openPrice") or 0.0)
                qv = float(row.get("quoteVolume") or 0.0)
            except (KeyError, TypeError, ValueError):
                continue
            if last <= 0:
                continue
            chg24 = ((last / open_px) - 1.0) * 100.0 if open_px > 0 else 0.0
            out[sym] = {"price": last, "qv": qv, "base": sym[:-4], "chg24": chg24}
        return out or None

    async def mexc_klines(
        self, symbol: str, interval: str = "5m", limit: int = 96
    ) -> list[dict[str, float | int]]:
        """Return OHLCV candles for a MEXC spot symbol."""
        data = await self.http.get_json(
            f"{MEXC_BASE}/klines",
            params={"symbol": symbol, "interval": interval, "limit": limit},
        )
        if not isinstance(data, list):
            return []
        out: list[dict[str, float | int]] = []
        for row in data:
            try:
                out.append(
                    {
                        "t": int(row[0]),
                        "o": float(row[1]),
                        "h": float(row[2]),
                        "l": float(row[3]),
                        "c": float(row[4]),
                        "v": float(row[5]),
                    }
                )
            except (IndexError, TypeError, ValueError):
                continue
        return out

    # ---------------- DexScreener ----------------

    async def dex_search_pair(
        self,
        base_symbol: str,
        chain_id: str = "bsc",
        min_liquidity_usd: float = 0.0,
    ) -> dict[str, Any] | None:
        """Find highest-liquidity DEX pair matching exact symbol on `chain_id`."""
        data = await self.http.get_json(
            "https://api.dexscreener.com/latest/dex/search",
            params={"q": base_symbol},
        )
        best: tuple[float, dict[str, Any]] | None = None
        for pair in (data or {}).get("pairs") or []:
            if pair.get("chainId") != chain_id:
                continue
            sym = ((pair.get("baseToken") or {}).get("symbol") or "").upper()
            if sym != base_symbol.upper():
                continue
            liq = float((pair.get("liquidity") or {}).get("usd") or 0.0)
            if liq < min_liquidity_usd:
                continue
            if best is None or liq > best[0]:
                best = (liq, pair)
        return best[1] if best else None

    async def dex_token_info(
        self, token_address: str, chain_id: str = "bsc"
    ) -> dict[str, Any] | None:
        """Fetch highest-liquidity DexScreener price & liquidity for a contract address."""
        data = await self.http.get_json(
            f"https://api.dexscreener.com/latest/dex/tokens/{token_address}"
        )
        best: tuple[float, dict[str, Any]] | None = None
        for pair in (data or {}).get("pairs") or []:
            if pair.get("chainId") != chain_id:
                continue
            liq = float((pair.get("liquidity") or {}).get("usd") or 0.0)
            if best is None or liq > best[0]:
                best = (liq, pair)
        if not best:
            return None
        pair = best[1]
        try:
            return {
                "price": float(pair.get("priceUsd") or 0.0),
                "liq": best[0],
                "url": pair.get("url"),
                "fdv": float(pair.get("fdv") or 0.0),
                "pair_address": pair.get("pairAddress"),
            }
        except (TypeError, ValueError):
            return None

    # ---------------- GeckoTerminal ----------------

    async def gt_new_pools(self, network: str = "bsc", page: int = 1) -> list[dict[str, Any]]:
        """Fetch newly created pools on a GeckoTerminal network (`bsc`, `eth`, `base`, `solana`)."""
        data = await self.http.get_json(
            f"https://api.geckoterminal.com/api/v2/networks/{network}/new_pools",
            params={"page": page},
        )
        out: list[dict[str, Any]] = []
        for item in (data or {}).get("data") or []:
            attrs = item.get("attributes") or {}
            base_id = (
                ((item.get("relationships") or {}).get("base_token") or {})
                .get("data", {})
                .get("id", "")
                or ""
            )
            out.append(
                {
                    "id": item.get("id"),
                    "network": network,
                    "name": attrs.get("name"),
                    "created": attrs.get("pool_created_at"),
                    "liq": float(attrs.get("reserve_in_usd") or 0.0),
                    "vol24": float((attrs.get("volume_usd") or {}).get("h24") or 0.0),
                    "price": attrs.get("base_token_price_usd"),
                    "pool": attrs.get("address"),
                    "token": base_id.split("_", 1)[-1] if "_" in base_id else base_id,
                }
            )
        return out

    # ---------------- DefiLlama ----------------

    async def stablecoins(self) -> list[dict[str, Any]]:
        """Fetch USD-pegged stablecoin supplies and prices from DefiLlama."""
        data = await self.http.get_json(
            "https://stablecoins.llama.fi/stablecoins",
            params={"includePrices": "true"},
        )
        out: list[dict[str, Any]] = []
        for asset in (data or {}).get("peggedAssets") or []:
            if asset.get("pegType") != "peggedUSD":
                continue
            out.append(
                {
                    "id": asset.get("id"),
                    "sym": asset.get("symbol"),
                    "name": asset.get("name"),
                    "cur": float((asset.get("circulating") or {}).get("peggedUSD") or 0.0),
                    "prev": float((asset.get("circulatingPrevDay") or {}).get("peggedUSD") or 0.0),
                    "price": asset.get("price"),
                }
            )
        return out

    async def stablecoin_history(self, stablecoin_id: str) -> list[tuple[int, float]]:
        """Fetch historical circulating supply timeseries for a stablecoin ID."""
        data = await self.http.get_json(
            "https://stablecoins.llama.fi/stablecoincharts/all",
            params={"stablecoin": stablecoin_id},
        )
        out: list[tuple[int, float]] = []
        for row in data or []:
            val = (row.get("totalCirculatingUSD") or row.get("totalCirculating") or {}).get(
                "peggedUSD"
            )
            if val is not None:
                try:
                    out.append((int(row["date"]), float(val)))
                except (KeyError, TypeError, ValueError):
                    continue
        return out

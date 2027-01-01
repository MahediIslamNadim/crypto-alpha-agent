"""Smart-Money Wallet Graph: CEX/Router/MEV auto-exclusion and Tier-1 reputation scoring."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from crypto_alpha.storage.models import SignalRecord, SmartWalletRecord

if TYPE_CHECKING:
    from collections.abc import Sequence

    from crypto_alpha.storage.db import Database

WalletTier = Literal["TIER_1", "TIER_2", "UNPROVEN", "EXCLUDED"]

# Well-known CEX hot wallets (EVM lowercase + Solana Base58).
KNOWN_CEX_WALLETS: dict[str, str] = {
    "0x28c6c06298d514db089934071355e5743bf21d60": "binance_hot_14",
    "0x21a31ee1afc51d94c2efccaa2092ad1028285549": "binance_hot_15",
    "0xdfd5293d8e347dfe59e90efd55b2956a1343963d": "binance_hot_16",
    "0x503828976d22510aad0201ac7ec88293211d23da": "coinbase_hot_2",
    "0x71660c4005ba85c37ccec55d0c4493e66fe775d3": "coinbase_hot_1",
    "0x2910543af39aba0cd09dbb2d50200b3e800a63d2": "kraken_hot",
    "0x6cc5f688a315f3dc28a7781717a9a798a59fda7b": "okx_hot",
    "0xf89d7b9c864f589bbf53a82105107622b35eaa40": "bybit_hot",
    "0x75e89d5979e4f6fba9f97c104c2f0afb3f1dcb88": "mexc_hot",
    "5tzFkiKscXHK5ZXCGbXZxdw7gTjjD1mBwuoFbhUvuAi9": "binance_solana_hot",
    "H8sMJSCQxfKiFTCfDR3DUMLPwcRbM61LGFJ8N4dK3WjS": "coinbase_solana_hot",
    "FWznbcNXWQuHTawe9RxvQ2LdCENssh12dsznf4RiouN5": "kraken_solana_hot",
}

# Well-known DEX routers, aggregators, and pool authorities.
KNOWN_DEX_ROUTERS: dict[str, str] = {
    "0x7a250d5630b4cf539739df2c5dacb4c659f2488d": "uniswap_v2_router",
    "0xe592427a0aece92de3edee1f18e0157c05861564": "uniswap_v3_router",
    "0x3fc91a3afd70395cd496c647d5a6cc9d4b2b7fad": "uniswap_universal_router",
    "0x10ed43c718714eb63d5aa57b78b54704e256024e": "pancakeswap_v2_router",
    "0x13f4ea83d0bd40e75c8222255bc855a974568dd4": "pancakeswap_v3_router",
    "0xcf77a3ba9a5ca399b7c97c74d54e5b1beb874e43": "aerodrome_base_router",
    "0x1111111254eeb25477b68fb85ed929f73a960582": "1inch_v5_router",
    "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4": "jupiter_v6_aggregator",
    "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8": "raydium_amm_v4",
    "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc": "orca_whirlpool",
}

# Well-known MEV / sandwich bot addresses.
KNOWN_MEV_BOTS: dict[str, str] = {
    "0xae2fc483527b8ef99eb5d9b44875f005ba1fae13": "jaredfromsubway_mev",
    "0x6b75d8af000000e20b7a7ddf000ba900b4009a80": "mev_builder_bot",
    "96gYZGLnJYVFmbjzopPSU6QiEV5fGqZNyN9nmNhvrZU5": "jito_tip_account",
}


class WalletActivityEvent(BaseModel):
    """Normalized on-chain buy/sell event used for smart-money cluster analysis."""

    chain: str
    wallet_address: str
    token_address: str
    symbol: str = ""
    direction: Literal["BUY", "SELL"] = "BUY"
    usd_value: float = Field(ge=0.0)
    tx_hash: str = ""
    timestamp: int = Field(default_factory=lambda: int(time.time()))
    tx_count_last_hour: int = Field(default=1, ge=0)
    avg_hold_sec: float | None = None


class WalletClassification(BaseModel):
    """Reputation and exclusion classification for a single wallet."""

    chain: str
    wallet_address: str
    tier: WalletTier
    reputation_score: float = Field(ge=0.0, le=100.0)
    is_excluded: bool
    exclusion_reason: str = ""
    label: str = "unknown"
    win_rate_24h: float = 0.0
    total_tracked_buys: int = 0


class SmartMoneySignal(BaseModel):
    """Clustered smart-money accumulation signal for a single token."""

    chain: str
    token_address: str
    symbol: str
    unique_smart_wallets: int
    tier1_wallets: int
    total_buy_usd: float
    avg_wallet_reputation: float
    cluster_score: int = Field(ge=0, le=100)
    participating_wallets: list[str]
    excluded_wallets_filtered: int = 0
    timestamp: int = Field(default_factory=lambda: int(time.time()))


def normalize_address(chain: str, address: str) -> str:
    """Normalize EVM addresses to lowercase while preserving Base58 case for Solana."""
    cleaned = address.strip()
    if chain.strip().lower() == "solana":
        return cleaned
    return cleaned.lower()


def check_wallet_exclusion(
    chain: str,
    address: str,
    *,
    tx_count_last_hour: int = 0,
    avg_hold_sec: float | None = None,
    max_hourly_txs: int = 120,
    mev_flip_hold_sec: float = 30.0,
) -> tuple[bool, str]:
    """Return `(is_excluded, reason)` for CEX hot wallets, DEX routers, and MEV bots."""
    norm = normalize_address(chain, address)
    if norm in KNOWN_CEX_WALLETS:
        return True, f"cex_hot_wallet:{KNOWN_CEX_WALLETS[norm]}"
    if norm in KNOWN_DEX_ROUTERS:
        return True, f"dex_router:{KNOWN_DEX_ROUTERS[norm]}"
    if norm in KNOWN_MEV_BOTS:
        return True, f"known_mev_bot:{KNOWN_MEV_BOTS[norm]}"
    if tx_count_last_hour >= max_hourly_txs:
        return True, f"mev_high_frequency:{tx_count_last_hour}_tx_hr"
    if (
        avg_hold_sec is not None
        and avg_hold_sec < mev_flip_hold_sec
        and tx_count_last_hour >= 20
    ):
        return True, f"mev_sub30s_flip:hold={avg_hold_sec:.1f}s"
    return False, ""


def score_wallet_reputation(
    win_rate_24h: float,
    total_tracked_buys: int,
    *,
    is_excluded: bool = False,
) -> tuple[WalletTier, float]:
    """Compute sample-weighted 0-100 reputation score and wallet tier."""
    if is_excluded:
        return "EXCLUDED", 0.0

    clamped_wr = max(0.0, min(1.0, win_rate_24h))
    buys = max(0, total_tracked_buys)
    sample_weight = min(1.0, buys / 10.0)
    score = round(clamped_wr * 100.0 * (0.4 + 0.6 * sample_weight), 2)

    if clamped_wr >= 0.65 and buys >= 5:
        tier: WalletTier = "TIER_1"
    elif clamped_wr >= 0.50 and buys >= 3:
        tier = "TIER_2"
    else:
        tier = "UNPROVEN"
    return tier, min(100.0, max(0.0, score))


class SmartMoneyAgent:
    """Wallet-graph agent scoring Tier-1 smart wallets and filtering noise."""

    def __init__(
        self,
        *,
        db: Database | None = None,
        max_hourly_txs: int = 120,
        mev_flip_hold_sec: float = 30.0,
    ) -> None:
        self.db = db
        self.max_hourly_txs = max_hourly_txs
        self.mev_flip_hold_sec = mev_flip_hold_sec

    async def classify_wallet(
        self,
        chain: str,
        address: str,
        *,
        tx_count_last_hour: int = 0,
        avg_hold_sec: float | None = None,
        now: int | None = None,
    ) -> WalletClassification:
        """Classify a wallet, auto-excluding CEX/routers/MEV bots and scoring reputation."""
        chain_key = chain.strip().lower()
        norm = normalize_address(chain_key, address)
        ts = now if now is not None else int(time.time())

        excluded, reason = check_wallet_exclusion(
            chain_key,
            norm,
            tx_count_last_hour=tx_count_last_hour,
            avg_hold_sec=avg_hold_sec,
            max_hourly_txs=self.max_hourly_txs,
            mev_flip_hold_sec=self.mev_flip_hold_sec,
        )
        if excluded:
            if self.db is not None:
                await self.db.upsert_smart_wallet(
                    SmartWalletRecord(
                        chain=chain_key,
                        wallet_address=norm,
                        label=reason,
                        win_rate_24h=0.0,
                        total_tracked_buys=0,
                        is_excluded=True,
                        updated_at=ts,
                    )
                )
            return WalletClassification(
                chain=chain_key,
                wallet_address=norm,
                tier="EXCLUDED",
                reputation_score=0.0,
                is_excluded=True,
                exclusion_reason=reason,
                label=reason,
            )

        record: SmartWalletRecord | None = None
        if self.db is not None:
            record = await self.db.get_smart_wallet(chain_key, norm)

        if record is not None and record.is_excluded:
            return WalletClassification(
                chain=chain_key,
                wallet_address=norm,
                tier="EXCLUDED",
                reputation_score=0.0,
                is_excluded=True,
                exclusion_reason=record.label or "db_excluded",
                label=record.label,
                win_rate_24h=record.win_rate_24h,
                total_tracked_buys=record.total_tracked_buys,
            )

        win_rate = record.win_rate_24h if record is not None else 0.0
        total_buys = record.total_tracked_buys if record is not None else 0
        tier, score = score_wallet_reputation(win_rate, total_buys, is_excluded=False)
        label = record.label if record is not None else "unknown"

        return WalletClassification(
            chain=chain_key,
            wallet_address=norm,
            tier=tier,
            reputation_score=score,
            is_excluded=False,
            label=label,
            win_rate_24h=win_rate,
            total_tracked_buys=total_buys,
        )

    async def record_wallet_outcome(
        self,
        chain: str,
        address: str,
        *,
        won_24h: bool,
        now: int | None = None,
    ) -> SmartWalletRecord:
        """Update rolling 24h win-rate and tracked buy count for a wallet."""
        chain_key = chain.strip().lower()
        norm = normalize_address(chain_key, address)
        ts = now if now is not None else int(time.time())

        existing = (
            await self.db.get_smart_wallet(chain_key, norm)
            if self.db is not None
            else None
        )
        prev_buys = existing.total_tracked_buys if existing is not None else 0
        prev_wins = (existing.win_rate_24h * prev_buys) if existing is not None else 0.0
        new_buys = prev_buys + 1
        new_wr = round((prev_wins + (1.0 if won_24h else 0.0)) / new_buys, 4)
        is_excluded = existing.is_excluded if existing is not None else False

        tier, _ = score_wallet_reputation(new_wr, new_buys, is_excluded=is_excluded)
        if is_excluded and existing is not None:
            label = existing.label
        elif tier == "TIER_1":
            label = "tier1_smart_money"
        elif tier == "TIER_2":
            label = "tier2_smart_money"
        else:
            label = "tracked_wallet"

        updated = SmartWalletRecord(
            chain=chain_key,
            wallet_address=norm,
            label=label,
            win_rate_24h=new_wr,
            total_tracked_buys=new_buys,
            is_excluded=is_excluded,
            updated_at=ts,
        )
        if self.db is not None:
            await self.db.upsert_smart_wallet(updated)
        return updated

    async def analyze_token_flows(
        self,
        events: Sequence[WalletActivityEvent],
        *,
        min_buy_usd: float = 5_000.0,
        min_smart_wallets: int = 2,
    ) -> list[SmartMoneySignal]:
        """Group BUY flows by token, exclude noise wallets, and emit cluster signals."""
        grouped: dict[tuple[str, str], list[WalletActivityEvent]] = {}
        for event in events:
            if event.direction != "BUY":
                continue
            chain_key = event.chain.strip().lower()
            token_key = normalize_address(chain_key, event.token_address)
            grouped.setdefault((chain_key, token_key), []).append(event)

        signals: list[SmartMoneySignal] = []
        for (chain_key, token_key), token_events in grouped.items():
            excluded_count = 0
            wallet_totals: dict[str, float] = {}
            wallet_classes: dict[str, WalletClassification] = {}
            symbol = ""
            latest_ts = 0

            for event in token_events:
                if event.symbol and not symbol:
                    symbol = event.symbol.upper()
                latest_ts = max(latest_ts, event.timestamp)

                norm_wallet = normalize_address(chain_key, event.wallet_address)
                classification = wallet_classes.get(norm_wallet)
                if classification is None:
                    classification = await self.classify_wallet(
                        chain_key,
                        norm_wallet,
                        tx_count_last_hour=event.tx_count_last_hour,
                        avg_hold_sec=event.avg_hold_sec,
                        now=event.timestamp,
                    )
                    wallet_classes[norm_wallet] = classification

                if classification.is_excluded:
                    excluded_count += 1
                    continue

                if event.usd_value < min_buy_usd:
                    continue

                wallet_totals[norm_wallet] = wallet_totals.get(norm_wallet, 0.0) + event.usd_value

            if not wallet_totals:
                continue

            participating = sorted(wallet_totals.keys())
            tier1_count = sum(
                1 for w in participating if wallet_classes[w].tier == "TIER_1"
            )
            smart_count = sum(
                1 for w in participating if wallet_classes[w].tier in ("TIER_1", "TIER_2")
            )
            total_buy_usd = round(sum(wallet_totals.values()), 2)

            # Trigger if enough smart wallets cluster OR a Tier-1 whale deploys >=3x min buy.
            if smart_count < min_smart_wallets and not (
                tier1_count >= 1 and total_buy_usd >= min_buy_usd * 3.0
            ):
                continue

            avg_rep = round(
                sum(wallet_classes[w].reputation_score for w in participating)
                / len(participating),
                2,
            )
            # 0-100 cluster conviction score.
            wallet_pts = min(40.0, smart_count * 14.0 + tier1_count * 10.0)
            rep_pts = min(35.0, avg_rep * 0.35)
            usd_pts = min(25.0, (total_buy_usd / max(min_buy_usd * 5.0, 1.0)) * 25.0)
            cluster_score = min(100, round(wallet_pts + rep_pts + usd_pts))

            signals.append(
                SmartMoneySignal(
                    chain=chain_key,
                    token_address=token_key,
                    symbol=symbol or token_key[:8],
                    unique_smart_wallets=smart_count,
                    tier1_wallets=tier1_count,
                    total_buy_usd=total_buy_usd,
                    avg_wallet_reputation=avg_rep,
                    cluster_score=cluster_score,
                    participating_wallets=participating,
                    excluded_wallets_filtered=excluded_count,
                    timestamp=latest_ts or int(time.time()),
                )
            )

        return sorted(signals, key=lambda s: s.cluster_score, reverse=True)

    def to_signal_record(
        self,
        signal: SmartMoneySignal,
        *,
        entry_price: float = 0.0,
        liquidity_usd: float | None = None,
    ) -> SignalRecord:
        """Convert a `SmartMoneySignal` into a persistent `SignalRecord`."""
        verdict = (
            "WATCH_HIGH"
            if signal.cluster_score >= 75
            else "WATCH_MEDIUM"
            if signal.cluster_score >= 55
            else "IGNORE"
        )
        return SignalRecord(
            created_at=signal.timestamp,
            chain=signal.chain,
            symbol=signal.symbol,
            token_address=signal.token_address,
            signal_type="SMART_MONEY_CLUSTER",
            entry_price=entry_price,
            liquidity_usd=liquidity_usd,
            conviction_score=signal.cluster_score,
            verdict=verdict,
            raw_evidence={
                "unique_smart_wallets": signal.unique_smart_wallets,
                "tier1_wallets": signal.tier1_wallets,
                "total_buy_usd": signal.total_buy_usd,
                "avg_wallet_reputation": signal.avg_wallet_reputation,
                "participating_wallets": signal.participating_wallets,
                "excluded_wallets_filtered": signal.excluded_wallets_filtered,
            },
        )

"""Tests for Step 5: Smart-Money Wallet Graph and Solana/Base Watcher."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from crypto_alpha.agents.smart_money import (
    SmartMoneyAgent,
    WalletActivityEvent,
    check_wallet_exclusion,
    score_wallet_reputation,
)
from crypto_alpha.config import Settings
from crypto_alpha.ingestion.solana_watcher import (
    SOL_USDC_MINT,
    SolanaWatcher,
    parse_geckoterminal_new_pools,
    parse_solana_token_deltas,
)
from crypto_alpha.storage.db import Database
from crypto_alpha.storage.models import SmartWalletRecord

if TYPE_CHECKING:
    from pathlib import Path


class _FakeHTTPClient:
    def __init__(
        self,
        *,
        get_responses: dict[str, Any] | None = None,
        rpc_responses: dict[str, Any] | None = None,
    ) -> None:
        self.get_responses = get_responses or {}
        self.rpc_responses = rpc_responses or {}
        self.post_calls: list[dict[str, Any]] = []

    async def get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        _ = (params, headers)
        for key, value in self.get_responses.items():
            if key in url:
                return value
        return {}

    async def post_json(
        self,
        url: str,
        payload: dict[str, Any],
        *,
        headers: dict[str, str] | None = None,
    ) -> Any:
        _ = (url, headers)
        self.post_calls.append(payload)
        method = str(payload.get("method") or "")
        return {"jsonrpc": "2.0", "id": 1, "result": self.rpc_responses.get(method)}


def test_auto_exclusion_cex_router_and_mev_heuristics() -> None:
    # Known Binance EVM hot wallet (case-insensitive normalization).
    excl, reason = check_wallet_exclusion(
        "base",
        "0x28C6C06298D514DB089934071355E5743BF21D60",
    )
    assert excl is True
    assert reason.startswith("cex_hot_wallet:")

    # Known Aerodrome Base router.
    excl, reason = check_wallet_exclusion(
        "base",
        "0xcf77a3ba9a5ca399b7c97c74d54e5b1beb874e43",
    )
    assert excl is True
    assert reason.startswith("dex_router:")

    # Known Jupiter V6 aggregator on Solana (Base58 case-sensitive).
    excl, reason = check_wallet_exclusion(
        "solana",
        "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4",
    )
    assert excl is True
    assert reason.startswith("dex_router:")

    # Behavioral MEV bot detection: high hourly tx count or sub-30s flips.
    excl, reason = check_wallet_exclusion(
        "base",
        "0x1111111111111111111111111111111111111111",
        tx_count_last_hour=150,
    )
    assert excl is True
    assert "mev_high_frequency" in reason

    excl, reason = check_wallet_exclusion(
        "solana",
        "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU",
        tx_count_last_hour=25,
        avg_hold_sec=12.0,
    )
    assert excl is True
    assert "mev_sub30s_flip" in reason


def test_wallet_reputation_scoring_tiers() -> None:
    tier_excl, score_excl = score_wallet_reputation(0.95, 20, is_excluded=True)
    assert tier_excl == "EXCLUDED"
    assert score_excl == 0.0

    # 1 lucky trade should remain UNPROVEN.
    tier_new, score_new = score_wallet_reputation(1.0, 1)
    assert tier_new == "UNPROVEN"
    assert score_new < 50.0

    # 10 tracked buys at 80% win rate -> TIER_1 with 80.0 reputation.
    tier_1, score_1 = score_wallet_reputation(0.80, 10)
    assert tier_1 == "TIER_1"
    assert score_1 == pytest.approx(80.0)

    # 4 tracked buys at 55% win rate -> TIER_2.
    tier_2, _ = score_wallet_reputation(0.55, 4)
    assert tier_2 == "TIER_2"


@pytest.mark.asyncio
async def test_smart_money_cluster_filters_cex_mev_and_scores_tier1(tmp_path: Path) -> None:
    async with Database(tmp_path / "smart_money.db") as db:
        # Seed two proven smart wallets on Base.
        await db.upsert_smart_wallet(
            SmartWalletRecord(
                chain="base",
                wallet_address="0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                label="tier1_smart_money",
                win_rate_24h=0.80,
                total_tracked_buys=10,
                is_excluded=False,
            )
        )
        await db.upsert_smart_wallet(
            SmartWalletRecord(
                chain="base",
                wallet_address="0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                label="tier2_smart_money",
                win_rate_24h=0.60,
                total_tracked_buys=5,
                is_excluded=False,
            )
        )

        agent = SmartMoneyAgent(db=db)
        events = [
            # Binance hot wallet -> auto-excluded & persisted as excluded.
            WalletActivityEvent(
                chain="base",
                wallet_address="0x28c6c06298d514db089934071355e5743bf21d60",
                token_address="0x9999999999999999999999999999999999999999",
                symbol="AEROX",
                usd_value=500_000.0,
                timestamp=1_700_000_100,
            ),
            # Behavioral MEV bot -> auto-excluded.
            WalletActivityEvent(
                chain="base",
                wallet_address="0xcccccccccccccccccccccccccccccccccccccccc",
                token_address="0x9999999999999999999999999999999999999999",
                symbol="AEROX",
                usd_value=120_000.0,
                tx_count_last_hour=200,
                timestamp=1_700_000_105,
            ),
            # Tier-1 smart wallet buy.
            WalletActivityEvent(
                chain="base",
                wallet_address="0xAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
                token_address="0x9999999999999999999999999999999999999999",
                symbol="AEROX",
                usd_value=25_000.0,
                timestamp=1_700_000_110,
            ),
            # Tier-2 smart wallet buy.
            WalletActivityEvent(
                chain="base",
                wallet_address="0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                token_address="0x9999999999999999999999999999999999999999",
                symbol="AEROX",
                usd_value=15_000.0,
                timestamp=1_700_000_120,
            ),
        ]

        signals = await agent.analyze_token_flows(events, min_buy_usd=5_000.0, min_smart_wallets=2)
        assert len(signals) == 1
        sig = signals[0]
        assert sig.symbol == "AEROX"
        assert sig.unique_smart_wallets == 2
        assert sig.tier1_wallets == 1
        assert sig.total_buy_usd == pytest.approx(40_000.0)
        assert sig.excluded_wallets_filtered == 2
        assert sig.cluster_score >= 60

        # Excluded MEV wallet was saved in SQLite as excluded.
        saved_mev = await db.get_smart_wallet("base", "0xcccccccccccccccccccccccccccccccccccccccc")
        assert saved_mev is not None
        assert saved_mev.is_excluded is True

        # Signal persists cleanly to SQLite signals table.
        sig_id = await db.insert_signal(agent.to_signal_record(sig, entry_price=0.42))
        assert sig_id > 0

        # Recording a winning outcome updates reputation smoothly.
        updated = await agent.record_wallet_outcome(
            "base",
            "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            won_24h=True,
        )
        assert updated.total_tracked_buys == 6
        assert updated.win_rate_24h == pytest.approx(4.0 / 6.0, abs=1e-3)


def test_parse_geckoterminal_new_pools_solana_and_base() -> None:
    payload = {
        "data": [
            {
                "id": "solana_PoolGood111",
                "attributes": {
                    "address": "PoolGood111",
                    "name": "BONK2 / SOL",
                    "reserve_in_usd": "65000.5",
                    "base_token_price_usd": "0.0025",
                    "fdv_usd": "2500000",
                    "volume_usd": {"h24": "180000"},
                },
                "relationships": {
                    "base_token": {"data": {"id": "solana_MintGood111"}},
                    "dex": {"data": {"id": "raydium"}},
                },
            },
            {
                "id": "solana_PoolRug222",
                "attributes": {
                    "address": "PoolRug222",
                    "name": "SCAM / SOL",
                    "reserve_in_usd": "4500.0",
                },
                "relationships": {
                    "base_token": {"data": {"id": "solana_MintRug222"}},
                },
            },
        ]
    }
    pools = parse_geckoterminal_new_pools(payload, chain="solana", min_liquidity_usd=25_000.0)
    assert len(pools) == 1
    assert pools[0].chain == "solana"
    assert pools[0].token_address == "MintGood111"
    assert pools[0].symbol == "BONK2"
    assert pools[0].dex == "raydium"


@pytest.mark.asyncio
async def test_solana_watcher_new_pools_dedup_and_wallet_swaps(tmp_path: Path) -> None:
    wallet = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
    target_mint = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"

    tx_result = {
        "slot": 290_000_123,
        "blockTime": 1_700_000_500,
        "meta": {
            "err": None,
            "preTokenBalances": [
                {
                    "owner": wallet,
                    "mint": SOL_USDC_MINT,
                    "uiTokenAmount": {"uiAmount": 50_000.0},
                },
                {
                    "owner": wallet,
                    "mint": target_mint,
                    "uiTokenAmount": {"uiAmount": 100_000.0},
                },
            ],
            "postTokenBalances": [
                {
                    "owner": wallet,
                    "mint": SOL_USDC_MINT,
                    "uiTokenAmount": {"uiAmount": 30_000.0},
                },
                {
                    "owner": wallet,
                    "mint": target_mint,
                    "uiTokenAmount": {"uiAmount": 500_000.0},
                },
            ],
        },
    }

    # Pure delta parser test: ignores USDC stablecoin and detects 400k BUY of target_mint.
    direct_moves = parse_solana_token_deltas(
        tx_result,
        tracked_wallet=wallet,
        signature="sig_direct_1",
        price_lookup={target_mint: 0.05},
    )
    assert len(direct_moves) == 1
    assert direct_moves[0].direction == "BUY"
    assert direct_moves[0].token_amount == pytest.approx(400_000.0)
    assert direct_moves[0].usd_value == pytest.approx(20_000.0)

    fake_http = _FakeHTTPClient(
        get_responses={
            "/networks/base/new_pools": {
                "data": [
                    {
                        "attributes": {
                            "address": "0xPoolBase1",
                            "name": "DEGEN / WETH",
                            "reserve_in_usd": "80000",
                            "base_token_price_usd": "0.02",
                            "volume_usd": {"h24": "250000"},
                        },
                        "relationships": {
                            "base_token": {"data": {"id": "base_0xTokenBase1"}},
                            "dex": {"data": {"id": "aerodrome"}},
                        },
                    }
                ]
            }
        },
        rpc_responses={
            "getSignaturesForAddress": [
                {"signature": "sig_ok_1", "err": None},
                {"signature": "sig_failed_2", "err": {"InstructionError": [0, "Custom"]}},
            ],
            "getTransaction": tx_result,
        },
    )

    async with Database(tmp_path / "watcher.db") as db:
        watcher = SolanaWatcher(
            fake_http,  # type: ignore[arg-type]
            settings=Settings(min_liquidity_usd=25_000.0),
            db=db,
        )

        # First Base new-pool poll finds the pool; second poll deduplicates it.
        first_pools = await watcher.fetch_new_pools(chain="base")
        assert len(first_pools) == 1
        assert first_pools[0].token_address == "0xtokenbase1"
        assert await watcher.fetch_new_pools(chain="base") == []

        # First Solana wallet swap poll returns 1 BUY; second poll deduplicates signature.
        moves = await watcher.fetch_wallet_swaps(wallet, price_lookup={target_mint: 0.05})
        assert len(moves) == 1
        assert moves[0].signature == "sig_ok_1"
        assert moves[0].usd_value == pytest.approx(20_000.0)
        assert await watcher.fetch_wallet_swaps(wallet, price_lookup={target_mint: 0.05}) == []

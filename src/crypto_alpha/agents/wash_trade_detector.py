"""Wash-Trading, Sybil Bundle & Launch Snipe-Cluster Detector.

Protects alpha pipelines from fake DexScreener volume pumps and hidden team/VC
bundled launches by analyzing on-chain trade prints for:
- Ping-pong wash trading (wallets round-tripping buy/sell within short windows)
- Same-block / launch-window snipe bundles (Jito / Flashbots style)
- Common-funder Sybil buyer clusters
- Low unique-trader diversity and bot-uniform trade sizing
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Literal

from pydantic import BaseModel, Field

TradeSide = Literal["BUY", "SELL"]
ManipulationVerdict = Literal["ORGANIC", "SUSPICIOUS", "MANIPULATED", "BUNDLE_TRAP"]


class OnChainTradeEvent(BaseModel):
    """Single on-chain DEX swap print used for manipulation & bundle forensics."""

    tx_hash: str
    block_number: int = Field(ge=0)
    timestamp: float = Field(gt=0.0)
    wallet: str
    side: TradeSide
    amount_usd: float = Field(ge=0.0)
    token_pct_of_supply: float = Field(default=0.0, ge=0.0, le=100.0)
    funder_wallet: str | None = None


class ManipulationReport(BaseModel):
    """Forensic wash-trading and launch-bundle risk verdict."""

    symbol: str
    chain: str
    token_address: str = ""
    manipulation_score: int = Field(ge=0, le=100)
    verdict: ManipulationVerdict
    hard_block: bool = False
    conviction_penalty: int = Field(ge=-30, le=0)
    total_trades: int = Field(ge=0)
    total_volume_usd: float = Field(ge=0.0)
    wash_volume_pct: float = Field(ge=0.0, le=100.0)
    unique_trader_ratio: float = Field(ge=0.0, le=1.0)
    snipe_bundle_wallets: int = Field(ge=0)
    snipe_bundle_supply_pct: float = Field(ge=0.0, le=100.0)
    common_funder_clusters: int = Field(ge=0)
    red_flags: list[str] = Field(default_factory=list)
    summary_bn: str
    summary_en: str


class WashTradeAndBundleDetector:
    """Detects fake wash volume, same-block snipe bundles, and Sybil clusters."""

    def __init__(
        self,
        *,
        wash_window_sec: float = 300.0,
        snipe_block_window: int = 2,
        hard_block_wash_pct: float = 55.0,
        hard_block_bundle_supply_pct: float = 25.0,
        min_sybil_cluster_size: int = 3,
    ) -> None:
        self.wash_window_sec = wash_window_sec
        self.snipe_block_window = snipe_block_window
        self.hard_block_wash_pct = hard_block_wash_pct
        self.hard_block_bundle_supply_pct = hard_block_bundle_supply_pct
        self.min_sybil_cluster_size = min_sybil_cluster_size

    @staticmethod
    def _norm(addr: str) -> str:
        return addr.strip().lower()

    def analyze(
        self,
        *,
        symbol: str,
        chain: str = "solana",
        trades: list[OnChainTradeEvent],
        token_address: str = "",
        launch_block: int | None = None,
    ) -> ManipulationReport:
        """Run wash-trade, snipe-bundle, and Sybil-cluster forensics on DEX trades."""
        sym = symbol.strip().upper()
        ch = chain.strip().lower()

        if not trades:
            return ManipulationReport(
                symbol=sym,
                chain=ch,
                token_address=token_address,
                manipulation_score=0,
                verdict="ORGANIC",
                hard_block=False,
                conviction_penalty=0,
                total_trades=0,
                total_volume_usd=0.0,
                wash_volume_pct=0.0,
                unique_trader_ratio=1.0,
                snipe_bundle_wallets=0,
                snipe_bundle_supply_pct=0.0,
                common_funder_clusters=0,
                red_flags=[],
                summary_bn=f"{sym}: পর্যাপ্ত ট্রেড ডেটা নেই — কোনো ম্যানিপুলেশন সিগন্যাল পাওয়া যায়নি।",
                summary_en=f"{sym}: No trade prints provided — no manipulation signals detected.",
            )

        ordered = sorted(trades, key=lambda t: (t.block_number, t.timestamp))
        total_trades = len(ordered)
        total_vol = sum(t.amount_usd for t in ordered)
        unique_wallets = {self._norm(t.wallet) for t in ordered}
        unique_ratio = round(len(unique_wallets) / total_trades, 3)

        # 1. Ping-pong wash trading detection (same wallet buying & selling within window)
        by_wallet: dict[str, list[OnChainTradeEvent]] = defaultdict(list)
        for tr in ordered:
            by_wallet[self._norm(tr.wallet)].append(tr)

        wash_vol = 0.0
        wash_wallets = 0
        for w_trades in by_wallet.values():
            buys = [t for t in w_trades if t.side == "BUY"]
            sells = [t for t in w_trades if t.side == "SELL"]
            if not buys or not sells:
                continue
            matched_wallet_vol = 0.0
            used_sells: set[int] = set()
            for b in buys:
                for idx, s in enumerate(sells):
                    if idx in used_sells:
                        continue
                    if abs(s.timestamp - b.timestamp) <= self.wash_window_sec:
                        matched_wallet_vol += min(b.amount_usd, s.amount_usd) * 2.0
                        used_sells.add(idx)
                        break
            if matched_wallet_vol > 0.0:
                wash_vol += matched_wallet_vol
                wash_wallets += 1

        wash_pct = round(min(100.0, (wash_vol / total_vol) * 100.0), 2) if total_vol > 0 else 0.0

        # 2. Same-block / Launch-window snipe bundle detection
        first_block = launch_block if launch_block is not None else ordered[0].block_number
        snipe_buys = [
            t
            for t in ordered
            if t.side == "BUY" and first_block <= t.block_number <= first_block + self.snipe_block_window
        ]
        snipe_wallets = {self._norm(t.wallet) for t in snipe_buys}
        snipe_supply_pct = round(sum(t.token_pct_of_supply for t in snipe_buys), 2)

        # 3. Common-funder Sybil cluster detection
        funder_to_buyers: dict[str, set[str]] = defaultdict(set)
        for tr in ordered:
            if tr.side == "BUY" and tr.funder_wallet:
                funder_to_buyers[self._norm(tr.funder_wallet)].add(self._norm(tr.wallet))
        sybil_clusters = [
            (funder, buyers)
            for funder, buyers in funder_to_buyers.items()
            if len(buyers) >= self.min_sybil_cluster_size
        ]

        # 4. Bot-uniform trade size detection
        rounded_sizes = [round(t.amount_usd, -1) for t in ordered if t.amount_usd > 0]
        uniform_bot_ratio = 0.0
        if len(rounded_sizes) >= 8:
            top_bucket_count = Counter(rounded_sizes).most_common(1)[0][1]
            uniform_bot_ratio = top_bucket_count / len(rounded_sizes)

        # Score aggregation (0-100)
        score = 0
        red_flags: list[str] = []
        hard_block = False

        if wash_pct >= self.hard_block_wash_pct:
            score += 45
            hard_block = True
            red_flags.append(
                f"Extreme ping-pong wash trading: {wash_pct:.1f}% of volume across {wash_wallets} wallet(s)"
            )
        elif wash_pct >= 25.0:
            score += 24
            red_flags.append(
                f"Elevated wash-trade volume: {wash_pct:.1f}% round-tripped within {int(self.wash_window_sec)}s"
            )

        is_bundle_trap = False
        if len(snipe_wallets) >= 5 and snipe_supply_pct >= self.hard_block_bundle_supply_pct:
            score += 45
            hard_block = True
            is_bundle_trap = True
            red_flags.append(
                f"Launch snipe bundle trap: {len(snipe_wallets)} wallets grabbed "
                f"{snipe_supply_pct:.1f}% supply in <= {self.snipe_block_window} blocks"
            )
        elif len(snipe_wallets) >= 4 and snipe_supply_pct >= 12.0:
            score += 22
            red_flags.append(
                f"Coordinated launch sniping: {len(snipe_wallets)} wallets ({snipe_supply_pct:.1f}% supply)"
            )

        if sybil_clusters:
            largest_cluster = max(len(b) for _, b in sybil_clusters)
            score += 25 if largest_cluster >= 5 else 15
            red_flags.append(
                f"Common-funder Sybil cluster: {len(sybil_clusters)} funder(s), largest={largest_cluster} wallets"
            )

        if total_trades >= 10 and unique_ratio < 0.25:
            score += 15
            red_flags.append(
                f"Low unique-trader diversity ({unique_ratio:.2f} unique wallets/trade)"
            )

        if uniform_bot_ratio >= 0.60:
            score += 12
            red_flags.append(
                f"Bot-uniform trade sizing ({uniform_bot_ratio * 100:.0f}% identical order buckets)"
            )

        score = min(100, score)
        if score >= 70:
            hard_block = True

        if is_bundle_trap or (sybil_clusters and snipe_supply_pct >= self.hard_block_bundle_supply_pct):
            verdict: ManipulationVerdict = "BUNDLE_TRAP"
        elif score >= 55 or hard_block:
            verdict = "MANIPULATED"
        elif score >= 25:
            verdict = "SUSPICIOUS"
        else:
            verdict = "ORGANIC"

        penalty = -min(30, round(score * 0.30))

        if verdict == "ORGANIC":
            summary_en = (
                f"{sym}: Organic flow ({total_trades} trades, unique ratio {unique_ratio:.2f}, "
                f"wash {wash_pct:.1f}%)."
            )
            summary_bn = (
                f"{sym}: অর্গানিক ট্রেডিং ফ্লো ({total_trades} ট্রেড, ইউনিক রেশিও {unique_ratio:.2f}, "
                f"ওয়াশ ভলিউম {wash_pct:.1f}%)।"
            )
        else:
            summary_en = (
                f"{sym} [{verdict} | risk {score}/100]: wash={wash_pct:.1f}%, "
                f"snipe_bundle={len(snipe_wallets)} wallets ({snipe_supply_pct:.1f}% supply), "
                f"sybil_clusters={len(sybil_clusters)}."
            )
            summary_bn = (
                f"{sym} [{verdict} | রিস্ক {score}/100]: ওয়াশ ভলিউম {wash_pct:.1f}%, "
                f"স্নাইপ বান্ডেল {len(snipe_wallets)} ওয়ালেট ({snipe_supply_pct:.1f}% সাপ্লাই), "
                f"সিবিল ক্লাস্টার {len(sybil_clusters)}টি।"
            )

        return ManipulationReport(
            symbol=sym,
            chain=ch,
            token_address=token_address,
            manipulation_score=score,
            verdict=verdict,
            hard_block=hard_block,
            conviction_penalty=penalty,
            total_trades=total_trades,
            total_volume_usd=round(total_vol, 2),
            wash_volume_pct=wash_pct,
            unique_trader_ratio=unique_ratio,
            snipe_bundle_wallets=len(snipe_wallets),
            snipe_bundle_supply_pct=snipe_supply_pct,
            common_funder_clusters=len(sybil_clusters),
            red_flags=red_flags,
            summary_bn=summary_bn,
            summary_en=summary_en,
        )

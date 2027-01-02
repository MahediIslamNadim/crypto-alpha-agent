"""Smart-Money Cluster & Cross-Agent Alpha Confluence Detector."""

from __future__ import annotations

import time

from pydantic import BaseModel, Field


class WalletBuyEvent(BaseModel):
    """Single smart-money wallet accumulation event for a token."""

    chain: str
    symbol: str
    wallet_address: str
    usd_value: float = Field(gt=0)
    tier: int = Field(default=2, ge=1, le=3)  # 1 = Tier-1 elite, 2 = Verified, 3 = Watch
    timestamp: int = Field(default_factory=lambda: int(time.time()))
    is_excluded: bool = False


class ConfluenceInput(BaseModel):
    """Cross-agent evidence snapshot evaluated for Grade A+ confluence."""

    chain: str
    symbol: str
    base_conviction: int = Field(ge=0, le=100)
    security_score: int = Field(default=80, ge=0, le=100)
    is_honeypot: bool = False
    cex_volume_spike_x: float = Field(default=1.0, ge=0)
    has_official_catalyst: bool = False
    tvl_change_24h_pct: float = 0.0
    wallet_buys: list[WalletBuyEvent] = Field(default_factory=list)


class ConfluenceResult(BaseModel):
    """Deterministic cross-agent confluence boost, final conviction, and grade."""

    chain: str
    symbol: str
    vetoed: bool = False
    distinct_smart_wallets: int = 0
    tier1_wallets: int = 0
    cluster_usd_total: float = 0.0
    bonus_points: int = 0
    final_conviction: int = Field(ge=0, le=100)
    grade: str  # "A+" | "A" | "B" | "C" | "REJECT"
    signals_matched: list[str] = Field(default_factory=list)
    summary_bn: str = ""


class ConfluenceDetector:
    """Detects multi-wallet smart-money clusters and cross-agent alpha confluence."""

    def __init__(
        self,
        *,
        cluster_window_sec: int = 1800,
        min_cluster_wallets: int = 2,
        min_cluster_usd: float = 10_000.0,
        min_security_score: int = 50,
    ) -> None:
        self.cluster_window_sec = max(60, cluster_window_sec)
        self.min_cluster_wallets = max(2, min_cluster_wallets)
        self.min_cluster_usd = max(0.0, min_cluster_usd)
        self.min_security_score = max(0, min(100, min_security_score))

    def _grade_for_score(self, score: int, *, vetoed: bool) -> str:
        if vetoed:
            return "REJECT"
        if score >= 90:
            return "A+"
        if score >= 80:
            return "A"
        if score >= 65:
            return "B"
        return "C"

    def evaluate(
        self,
        payload: ConfluenceInput,
        *,
        now: int | None = None,
    ) -> ConfluenceResult:
        """Compute cross-agent confluence bonus with hard anti-rug veto."""
        ts = now if now is not None else int(time.time())
        c_key = payload.chain.strip().lower()
        sym = payload.symbol.strip().upper()

        # Hard anti-rug veto: never boost honeypots or unsafe contracts.
        if payload.is_honeypot or payload.security_score < self.min_security_score:
            return ConfluenceResult(
                chain=c_key,
                symbol=sym,
                vetoed=True,
                final_conviction=0,
                grade="REJECT",
                signals_matched=["security_veto"],
                summary_bn="সিকিউরিটি অডিটে ঝুঁকি বা হানিপট শনাক্ত হওয়ায় সিগন্যালটি বাতিল করা হয়েছে।",
            )

        cutoff = ts - self.cluster_window_sec
        wallets_seen: dict[str, int] = {}  # normalized wallet -> best (lowest) tier
        total_usd = 0.0
        for ev in payload.wallet_buys:
            if ev.is_excluded:
                continue
            if ev.chain.strip().lower() != c_key or ev.symbol.strip().upper() != sym:
                continue
            if ev.timestamp < cutoff or ev.timestamp > ts + 60:
                continue
            addr = ev.wallet_address.strip()
            if c_key != "solana":
                addr = addr.lower()
            total_usd += ev.usd_value
            prev_tier = wallets_seen.get(addr)
            if prev_tier is None or ev.tier < prev_tier:
                wallets_seen[addr] = ev.tier

        distinct_wallets = len(wallets_seen)
        tier1_count = sum(1 for tier in wallets_seen.values() if tier == 1)

        bonus = 0
        matched: list[str] = []

        if distinct_wallets >= self.min_cluster_wallets and total_usd >= self.min_cluster_usd:
            bonus += 8
            matched.append("smart_money_cluster")
            if tier1_count >= 1:
                bonus += 4
                matched.append("tier1_wallet_confirmation")

        if payload.cex_volume_spike_x >= 3.0:
            bonus += 4
            matched.append("cex_volume_breakout")

        if payload.has_official_catalyst:
            bonus += 4
            matched.append("official_catalyst")

        if payload.tvl_change_24h_pct >= 15.0:
            bonus += 2
            matched.append("defillama_tvl_surge")

        # Cap confluence bonus at +20 so base scoring remains grounded.
        bonus = min(20, bonus)
        final_score = max(0, min(100, payload.base_conviction + bonus))
        grade = self._grade_for_score(final_score, vetoed=False)

        if matched:
            summary_bn = (
                f"{sym} ({c_key.upper()}): {len(matched)}টি কনফ্লুয়েন্স ফ্যাক্টর মিলেছে "
                f"(+{bonus} বোনাস, গ্রেড {grade}, স্মার্ট ওয়ালেট: {distinct_wallets}টি)।"
            )
        else:
            summary_bn = f"{sym} ({c_key.upper()}): অতিরিক্ত ক্রস-এজেন্ট কনফ্লুয়েন্স পাওয়া যায়নি (গ্রেড {grade})।"

        return ConfluenceResult(
            chain=c_key,
            symbol=sym,
            vetoed=False,
            distinct_smart_wallets=distinct_wallets,
            tier1_wallets=tier1_count,
            cluster_usd_total=round(total_usd, 2),
            bonus_points=bonus,
            final_conviction=final_score,
            grade=grade,
            signals_matched=matched,
            summary_bn=summary_bn,
        )

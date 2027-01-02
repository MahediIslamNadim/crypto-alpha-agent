"""Narrative Sector Rotation & Relative Strength Leader Engine.

Tracks capital rotation across crypto narratives (AI, DeFi, RWA, L2, Meme, etc.)
against a BTC benchmark to:
- Rank sectors by breadth, relative strength vs. BTC, and volume share
- Identify Sector Leaders and high-liquidity Sympathy / Catch-Up Laggards
- Emit conviction adjustments (-10 to +12) and bilingual (Bengali/English) summaries.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Literal

from pydantic import BaseModel, Field

SectorRegime = Literal["LEADING", "ROTATING_IN", "NEUTRAL", "LAGGING", "BLEEDING"]
PickRole = Literal["SECTOR_LEADER", "CATCHUP_LAGGARD"]


class TokenMarketSnapshot(BaseModel):
    """Point-in-time market performance snapshot for a single token in a narrative sector."""

    symbol: str
    chain: str = "ethereum"
    sector: str
    price_change_24h_pct: float
    price_change_7d_pct: float = 0.0
    volume_24h_usd: float = Field(default=0.0, ge=0.0)
    volume_change_24h_pct: float = 0.0
    market_cap_usd: float = Field(default=0.0, ge=0.0)
    liquidity_usd: float = Field(default=0.0, ge=0.0)


class SectorMomentum(BaseModel):
    """Aggregated relative-strength and breadth metrics for one narrative sector."""

    sector: str
    token_count: int = Field(ge=1)
    avg_return_24h_pct: float
    avg_return_7d_pct: float
    relative_strength_vs_btc: float
    breadth_green_pct: float = Field(ge=0.0, le=100.0)
    total_volume_24h_usd: float = Field(ge=0.0)
    volume_share_pct: float = Field(ge=0.0, le=100.0)
    rotation_score: float = Field(ge=0.0, le=100.0)
    regime: SectorRegime
    leader_symbol: str
    leader_return_24h_pct: float


class RotationAlphaPick(BaseModel):
    """Actionable sector leader or sympathy catch-up laggard candidate."""

    symbol: str
    chain: str
    sector: str
    role: PickRole
    price_change_24h_pct: float
    relative_strength_vs_btc: float
    conviction_boost: int = Field(ge=-10, le=12)
    rationale_bn: str
    rationale_en: str


class SectorRotationReport(BaseModel):
    """Complete narrative rotation ranking and alpha-pick digest."""

    btc_return_24h_pct: float
    hottest_sector: str
    coldest_sector: str
    sectors: list[SectorMomentum] = Field(default_factory=list)
    alpha_picks: list[RotationAlphaPick] = Field(default_factory=list)
    summary_bn: str
    summary_en: str


class SectorRotationEngine:
    """Computes cross-sector narrative rotation, RS vs. BTC, and catch-up alpha picks."""

    def __init__(
        self,
        *,
        min_liquidity_usd: float = 25_000.0,
        catchup_min_leader_gain_pct: float = 12.0,
        catchup_max_laggard_gain_pct: float = 8.0,
        catchup_min_vol_growth_pct: float = 30.0,
    ) -> None:
        self.min_liquidity_usd = min_liquidity_usd
        self.catchup_min_leader_gain_pct = catchup_min_leader_gain_pct
        self.catchup_max_laggard_gain_pct = catchup_max_laggard_gain_pct
        self.catchup_min_vol_growth_pct = catchup_min_vol_growth_pct

    @staticmethod
    def _normalize_sector(name: str) -> str:
        return name.strip().upper().replace(" ", "_")

    @staticmethod
    def _classify_regime(rotation_score: float, rs_vs_btc: float, breadth: float) -> SectorRegime:
        if rotation_score >= 70.0 and rs_vs_btc >= 4.0 and breadth >= 65.0:
            return "LEADING"
        if rotation_score >= 56.0 and rs_vs_btc > 0.0:
            return "ROTATING_IN"
        if rotation_score <= 30.0 or (rs_vs_btc <= -6.0 and breadth <= 35.0):
            return "BLEEDING"
        if rotation_score < 45.0:
            return "LAGGING"
        return "NEUTRAL"

    def analyze(
        self,
        snapshots: list[TokenMarketSnapshot],
        *,
        btc_return_24h_pct: float = 0.0,
    ) -> SectorRotationReport:
        """Rank narrative sectors and extract leaders plus sympathy catch-up candidates."""
        if not snapshots:
            raise ValueError("snapshots must contain at least one TokenMarketSnapshot")

        grouped: dict[str, list[TokenMarketSnapshot]] = defaultdict(list)
        total_market_vol = 0.0
        for snap in snapshots:
            sec = self._normalize_sector(snap.sector)
            grouped[sec].append(snap)
            total_market_vol += snap.volume_24h_usd

        sector_rows: list[SectorMomentum] = []
        for sec, items in grouped.items():
            count = len(items)
            avg_24h = sum(t.price_change_24h_pct for t in items) / count
            avg_7d = sum(t.price_change_7d_pct for t in items) / count
            rs_vs_btc = avg_24h - btc_return_24h_pct
            green_count = sum(1 for t in items if t.price_change_24h_pct > 0.0)
            breadth = (green_count / count) * 100.0
            sec_vol = sum(t.volume_24h_usd for t in items)
            vol_share = (sec_vol / total_market_vol * 100.0) if total_market_vol > 0 else 0.0
            avg_vol_growth = sum(t.volume_change_24h_pct for t in items) / count

            # Weighted 0-100 rotation score: RS vs BTC (45), breadth (30), vol share/growth (25)
            rs_component = max(0.0, min(45.0, 22.5 + rs_vs_btc * 1.5))
            breadth_component = (breadth / 100.0) * 30.0
            vol_component = max(
                0.0,
                min(25.0, (vol_share * 0.35) + max(0.0, avg_vol_growth) * 0.15),
            )
            rotation_score = round(rs_component + breadth_component + vol_component, 2)
            regime = self._classify_regime(rotation_score, rs_vs_btc, breadth)

            leader = max(items, key=lambda t: t.price_change_24h_pct)
            sector_rows.append(
                SectorMomentum(
                    sector=sec,
                    token_count=count,
                    avg_return_24h_pct=round(avg_24h, 2),
                    avg_return_7d_pct=round(avg_7d, 2),
                    relative_strength_vs_btc=round(rs_vs_btc, 2),
                    breadth_green_pct=round(breadth, 1),
                    total_volume_24h_usd=round(sec_vol, 2),
                    volume_share_pct=round(vol_share, 2),
                    rotation_score=rotation_score,
                    regime=regime,
                    leader_symbol=leader.symbol.strip().upper(),
                    leader_return_24h_pct=round(leader.price_change_24h_pct, 2),
                )
            )

        sector_rows.sort(key=lambda s: s.rotation_score, reverse=True)
        hottest = sector_rows[0]
        coldest = sector_rows[-1]

        # Extract Sector Leaders & Sympathy Catch-Up Laggards from top hot sectors.
        picks: list[RotationAlphaPick] = []
        for sec_row in sector_rows:
            if sec_row.regime not in ("LEADING", "ROTATING_IN"):
                continue
            eligible = [
                t
                for t in grouped[sec_row.sector]
                if t.liquidity_usd >= self.min_liquidity_usd
            ]
            if not eligible:
                continue

            leader = max(eligible, key=lambda t: t.price_change_24h_pct)
            leader_sym = leader.symbol.strip().upper()
            leader_rs = round(leader.price_change_24h_pct - btc_return_24h_pct, 2)
            picks.append(
                RotationAlphaPick(
                    symbol=leader_sym,
                    chain=leader.chain.strip().lower(),
                    sector=sec_row.sector,
                    role="SECTOR_LEADER",
                    price_change_24h_pct=round(leader.price_change_24h_pct, 2),
                    relative_strength_vs_btc=leader_rs,
                    conviction_boost=10 if sec_row.regime == "LEADING" else 6,
                    rationale_en=(
                        f"{leader_sym} leads {sec_row.sector} ({leader.price_change_24h_pct:+.1f}% 24h, "
                        f"RS vs BTC {leader_rs:+.1f}%, breadth {sec_row.breadth_green_pct:.0f}%)."
                    ),
                    rationale_bn=(
                        f"{leader_sym} এখন {sec_row.sector} সেক্টরের লিডার ({leader.price_change_24h_pct:+.1f}% 24h, "
                        f"BTC-এর তুলনায় RS {leader_rs:+.1f}%, ব্রেডথ {sec_row.breadth_green_pct:.0f}%)।"
                    ),
                )
            )

            # Check for sympathy / catch-up laggards in the same hot sector.
            if leader.price_change_24h_pct >= self.catchup_min_leader_gain_pct:
                for peer in eligible:
                    peer_sym = peer.symbol.strip().upper()
                    if peer_sym == leader_sym:
                        continue
                    if (
                        0.0 <= peer.price_change_24h_pct <= self.catchup_max_laggard_gain_pct
                        and peer.volume_change_24h_pct >= self.catchup_min_vol_growth_pct
                    ):
                        peer_rs = round(peer.price_change_24h_pct - btc_return_24h_pct, 2)
                        picks.append(
                            RotationAlphaPick(
                                symbol=peer_sym,
                                chain=peer.chain.strip().lower(),
                                sector=sec_row.sector,
                                role="CATCHUP_LAGGARD",
                                price_change_24h_pct=round(peer.price_change_24h_pct, 2),
                                relative_strength_vs_btc=peer_rs,
                                conviction_boost=8 if sec_row.regime == "LEADING" else 5,
                                rationale_en=(
                                    f"Sympathy catch-up in hot {sec_row.sector}: {leader_sym} ran "
                                    f"{leader.price_change_24h_pct:+.1f}% while {peer_sym} is at "
                                    f"{peer.price_change_24h_pct:+.1f}% with +{peer.volume_change_24h_pct:.0f}% vol."
                                ),
                                rationale_bn=(
                                    f"হট {sec_row.sector} সেক্টরে ক্যাচ-আপ প্লে: লিডার {leader_sym} "
                                    f"{leader.price_change_24h_pct:+.1f}% বেড়েছে, আর {peer_sym} এখনো "
                                    f"{peer.price_change_24h_pct:+.1f}%-এ (+{peer.volume_change_24h_pct:.0f}% ভলিউম স্পাইক)।"
                                ),
                            )
                        )

        summary_en = (
            f"Capital rotating into {hottest.sector} (score {hottest.rotation_score:.1f}, "
            f"RS vs BTC {hottest.relative_strength_vs_btc:+.1f}%, leader {hottest.leader_symbol}); "
            f"weakest: {coldest.sector} ({coldest.rotation_score:.1f})."
        )
        summary_bn = (
            f"ক্যাপিটাল রোটেশন শীর্ষে: {hottest.sector} (স্কোর {hottest.rotation_score:.1f}, "
            f"BTC-এর তুলনায় RS {hottest.relative_strength_vs_btc:+.1f}%, লিডার {hottest.leader_symbol}); "
            f"সবচেয়ে দুর্বল: {coldest.sector} ({coldest.rotation_score:.1f})।"
        )

        return SectorRotationReport(
            btc_return_24h_pct=round(btc_return_24h_pct, 2),
            hottest_sector=hottest.sector,
            coldest_sector=coldest.sector,
            sectors=sector_rows,
            alpha_picks=picks,
            summary_bn=summary_bn,
            summary_en=summary_en,
        )

    @classmethod
    def get_token_sector_boost(cls, report: SectorRotationReport, sector: str) -> int:
        """Return a -10 to +12 conviction adjustment for a token based on its sector regime."""
        target = cls._normalize_sector(sector)
        match = next((s for s in report.sectors if s.sector == target), None)
        if match is None:
            return 0
        regime_map = {
            "LEADING": 10,
            "ROTATING_IN": 5,
            "NEUTRAL": 0,
            "LAGGING": -4,
            "BLEEDING": -10,
        }
        return regime_map[match.regime]

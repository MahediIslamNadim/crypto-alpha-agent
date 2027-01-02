"""Token Unlock & Emissions Cliff Risk Scorer.

Evaluates upcoming VC/team/treasury token unlocks, supply-absorption overhang
relative to 24h trading volume, and low-float/high-FDV dilution traps to emit
conviction penalties and hard-block warnings before entry.
"""

from __future__ import annotations

import time
from typing import Any, Literal

from pydantic import BaseModel, Field

UnlockCategory = Literal[
    "INVESTOR_VC",
    "TEAM",
    "TREASURY",
    "ECOSYSTEM",
    "COMMUNITY",
    "UNKNOWN",
]
UnlockRiskLevel = Literal["LOW", "MODERATE", "HIGH", "CRITICAL"]

_CATEGORY_SELL_MULTIPLIER: dict[str, float] = {
    "INVESTOR_VC": 1.35,
    "TEAM": 1.25,
    "TREASURY": 1.00,
    "COMMUNITY": 0.85,
    "ECOSYSTEM": 0.75,
    "UNKNOWN": 1.05,
}

_RISK_ORDER: dict[str, int] = {
    "CRITICAL": 3,
    "HIGH": 2,
    "MODERATE": 1,
    "LOW": 0,
}


class UnlockEvent(BaseModel):
    """A scheduled future token unlock or vesting cliff event."""

    symbol: str
    chain: str = "ethereum"
    unlock_timestamp: float = Field(gt=0.0)
    unlock_tokens: float = Field(default=0.0, ge=0.0)
    unlock_usd: float = Field(default=0.0, ge=0.0)
    pct_of_circulating_supply: float = Field(default=0.0, ge=0.0)
    pct_of_total_supply: float = Field(default=0.0, ge=0.0)
    category: UnlockCategory = "UNKNOWN"
    source: str = "manual"


class TokenSupplyProfile(BaseModel):
    """Supply, valuation, and liquidity metrics for dilution-overhang analysis."""

    symbol: str
    chain: str = "ethereum"
    circulating_supply: float = Field(default=0.0, ge=0.0)
    total_supply: float = Field(default=0.0, ge=0.0)
    market_cap_usd: float = Field(default=0.0, ge=0.0)
    fdv_usd: float = Field(default=0.0, ge=0.0)
    daily_volume_24h_usd: float = Field(default=0.0, ge=0.0)


class UnlockRiskReport(BaseModel):
    """Actionable unlock-cliff and dilution-overhang risk report."""

    symbol: str
    chain: str
    risk_level: UnlockRiskLevel
    conviction_penalty: int = Field(le=0, ge=-30)
    hard_block: bool = False
    next_unlock_hours: float | None = None
    unlock_7d_pct_circ: float = Field(default=0.0, ge=0.0)
    unlock_30d_pct_circ: float = Field(default=0.0, ge=0.0)
    unlock_7d_usd: float = Field(default=0.0, ge=0.0)
    unlock_to_daily_vol_ratio: float = Field(default=0.0, ge=0.0)
    fdv_to_mcap_ratio: float = Field(default=1.0, ge=0.0)
    upcoming_event_count: int = Field(default=0, ge=0)
    red_flags: list[str] = Field(default_factory=list)
    summary_bn: str
    summary_en: str


def _classify_category(raw: str) -> UnlockCategory:
    text = raw.strip().lower()
    if any(k in text for k in ("investor", "vc", "seed", "private", "series", "backer")):
        return "INVESTOR_VC"
    if any(k in text for k in ("team", "founder", "advisor", "contributor", "core")):
        return "TEAM"
    if any(k in text for k in ("treasury", "foundation", "reserve")):
        return "TREASURY"
    if any(k in text for k in ("ecosystem", "grant", "incentive", "liquidity")):
        return "ECOSYSTEM"
    if any(k in text for k in ("community", "airdrop", "public", "staking")):
        return "COMMUNITY"
    return "UNKNOWN"


def parse_defillama_unlocks(
    payload: dict[str, Any],
    *,
    symbol: str,
    chain: str = "ethereum",
    token_price_usd: float = 0.0,
    circulating_supply: float = 0.0,
    total_supply: float = 0.0,
) -> list[UnlockEvent]:
    """Parse DefiLlama / TokenUnlocks-style schedule JSON into `UnlockEvent` records.

    Supports payloads with an `events` list where each item has `timestamp`,
    `noOfTokens` (list[float] or float), and optional `description`/`category`.
    """
    raw_events = payload.get("events")
    if not isinstance(raw_events, list):
        return []

    sym = symbol.strip().upper()
    ch = chain.strip().lower()
    out: list[UnlockEvent] = []

    for item in raw_events:
        if not isinstance(item, dict):
            continue
        ts_raw = item.get("timestamp")
        if ts_raw is None:
            continue
        try:
            ts = float(ts_raw)
        except (TypeError, ValueError):
            continue
        if ts <= 0:
            continue

        tokens_raw = item.get("noOfTokens", item.get("tokens", 0.0))
        if isinstance(tokens_raw, list):
            tokens = sum(float(x) for x in tokens_raw if isinstance(x, (int, float)))
        else:
            try:
                tokens = float(tokens_raw)
            except (TypeError, ValueError):
                tokens = 0.0
        if tokens <= 0:
            continue

        unlock_usd = float(item.get("unlock_usd") or (tokens * max(0.0, token_price_usd)))
        pct_circ = (tokens / circulating_supply * 100.0) if circulating_supply > 0 else 0.0
        pct_total = (tokens / total_supply * 100.0) if total_supply > 0 else 0.0
        cat_text = str(item.get("category") or item.get("description") or "")

        out.append(
            UnlockEvent(
                symbol=sym,
                chain=ch,
                unlock_timestamp=ts,
                unlock_tokens=round(tokens, 4),
                unlock_usd=round(unlock_usd, 2),
                pct_of_circulating_supply=round(pct_circ, 3),
                pct_of_total_supply=round(pct_total, 3),
                category=_classify_category(cat_text),
                source="defillama",
            )
        )

    out.sort(key=lambda e: e.unlock_timestamp)
    return out


class TokenUnlockAnalyzer:
    """Scores upcoming token unlock cliffs, volume overhang, and low-float FDV traps."""

    def __init__(
        self,
        *,
        hard_block_72h_pct_circ: float = 10.0,
        hard_block_72h_vol_multiple: float = 3.0,
        high_fdv_ratio_threshold: float = 5.0,
    ) -> None:
        self.hard_block_72h_pct_circ = hard_block_72h_pct_circ
        self.hard_block_72h_vol_multiple = hard_block_72h_vol_multiple
        self.high_fdv_ratio_threshold = high_fdv_ratio_threshold

    def evaluate(
        self,
        profile: TokenSupplyProfile,
        events: list[UnlockEvent],
        *,
        now: float | None = None,
    ) -> UnlockRiskReport:
        """Compute dilution & cliff risk for a token from its supply profile and events."""
        ts_now = time.time() if now is None else float(now)
        sym = profile.symbol.strip().upper()
        ch = profile.chain.strip().lower()

        future = sorted(
            (e for e in events if e.unlock_timestamp > ts_now),
            key=lambda e: e.unlock_timestamp,
        )

        horizon_72h = ts_now + 72 * 3600
        horizon_7d = ts_now + 7 * 86_400
        horizon_30d = ts_now + 30 * 86_400

        events_72h = [e for e in future if e.unlock_timestamp <= horizon_72h]
        events_7d = [e for e in future if e.unlock_timestamp <= horizon_7d]
        events_30d = [e for e in future if e.unlock_timestamp <= horizon_30d]

        def _effective_pct_circ(ev: UnlockEvent) -> float:
            if ev.pct_of_circulating_supply > 0:
                return ev.pct_of_circulating_supply
            if profile.circulating_supply > 0 and ev.unlock_tokens > 0:
                return (ev.unlock_tokens / profile.circulating_supply) * 100.0
            return 0.0

        unlock_72h_pct = sum(_effective_pct_circ(e) for e in events_72h)
        unlock_7d_pct = sum(_effective_pct_circ(e) for e in events_7d)
        unlock_30d_pct = sum(_effective_pct_circ(e) for e in events_30d)

        weighted_7d_pct = sum(
            _effective_pct_circ(e) * _CATEGORY_SELL_MULTIPLIER.get(e.category, 1.0)
            for e in events_7d
        )
        weighted_30d_pct = sum(
            _effective_pct_circ(e) * _CATEGORY_SELL_MULTIPLIER.get(e.category, 1.0)
            for e in events_30d
        )

        unlock_72h_usd = sum(e.unlock_usd for e in events_72h)
        unlock_7d_usd = sum(e.unlock_usd for e in events_7d)
        vol_24h = profile.daily_volume_24h_usd
        vol_ratio_72h = (unlock_72h_usd / vol_24h) if vol_24h > 0 else 0.0
        vol_ratio_7d = (unlock_7d_usd / vol_24h) if vol_24h > 0 else 0.0

        fdv_ratio = (
            (profile.fdv_usd / profile.market_cap_usd)
            if profile.market_cap_usd > 0 and profile.fdv_usd > 0
            else 1.0
        )

        next_hours = (
            round((future[0].unlock_timestamp - ts_now) / 3600.0, 2) if future else None
        )

        red_flags: list[str] = []
        penalty = 0
        hard_block = False

        # 1. Immediate 72h cliff check
        vc_or_team_72h = any(e.category in ("INVESTOR_VC", "TEAM") for e in events_72h)
        if unlock_72h_pct >= self.hard_block_72h_pct_circ:
            hard_block = True
            penalty -= 18
            red_flags.append(
                f"Imminent 72h cliff: {unlock_72h_pct:.1f}% of circulating supply unlocking"
                + (" (VC/Team)" if vc_or_team_72h else "")
            )
        elif unlock_72h_pct >= 3.0:
            penalty -= 10
            red_flags.append(
                f"Near-term 72h unlock: {unlock_72h_pct:.1f}% of circulating supply"
            )

        # 2. Volume-absorption overhang check
        if vol_ratio_72h >= self.hard_block_72h_vol_multiple:
            hard_block = True
            penalty -= 10
            red_flags.append(
                f"Severe liquidity overhang: 72h unlock is {vol_ratio_72h:.1f}x daily volume"
            )
        elif vol_ratio_7d >= 1.5:
            penalty -= 6
            red_flags.append(
                f"Heavy 7d unlock overhang: {vol_ratio_7d:.1f}x 24h trading volume"
            )

        # 3. 7-day & 30-day weighted emissions shock
        if weighted_7d_pct >= 8.0 and unlock_72h_pct < self.hard_block_72h_pct_circ:
            penalty -= 8
            red_flags.append(
                f"High 7d sell-weighted supply shock ({weighted_7d_pct:.1f}% circ)"
            )
        elif weighted_30d_pct >= 12.0:
            penalty -= 6
            red_flags.append(
                f"Heavy 30d emissions schedule ({unlock_30d_pct:.1f}% of circulating supply)"
            )
        elif weighted_30d_pct >= 5.0:
            penalty -= 3
            red_flags.append(
                f"Moderate 30d unlock schedule ({unlock_30d_pct:.1f}% of circulating supply)"
            )

        # 4. Low-float / High-FDV predatory tokenomics check
        if fdv_ratio >= self.high_fdv_ratio_threshold:
            penalty -= 6
            red_flags.append(
                f"Low-float / High-FDV trap: FDV/MCap ratio is {fdv_ratio:.1f}x"
            )
        elif fdv_ratio >= 3.0:
            penalty -= 2
            red_flags.append(f"Elevated FDV/MCap ratio ({fdv_ratio:.1f}x)")

        conviction_penalty = max(-30, min(0, penalty))

        if hard_block or conviction_penalty <= -20:
            risk_level: UnlockRiskLevel = "CRITICAL"
        elif conviction_penalty <= -12:
            risk_level = "HIGH"
        elif conviction_penalty <= -5:
            risk_level = "MODERATE"
        else:
            risk_level = "LOW"

        if risk_level == "LOW":
            summary_en = (
                f"{sym}: Low unlock risk (7d: {unlock_7d_pct:.1f}% circ, FDV/MCap: {fdv_ratio:.1f}x)."
            )
            summary_bn = (
                f"{sym}: আনলক ঝুঁকি কম (৭ দিনে {unlock_7d_pct:.1f}% সার্কুলেটিং, FDV/MCap {fdv_ratio:.1f}x)।"
            )
        else:
            next_txt = f"{next_hours:.0f}h" if next_hours is not None else "N/A"
            summary_en = (
                f"{sym} [{risk_level}]: Next unlock in {next_txt}, 7d={unlock_7d_pct:.1f}% circ "
                f"({vol_ratio_7d:.1f}x 24h vol), FDV/MCap={fdv_ratio:.1f}x, penalty={conviction_penalty}."
            )
            summary_bn = (
                f"{sym} [{risk_level} আনলক ঝুঁকি]: পরবর্তী আনলক {next_txt} পরে, ৭ দিনে {unlock_7d_pct:.1f}% "
                f"সার্কুলেটিং সাপ্লাই ({vol_ratio_7d:.1f}x দৈনিক ভলিউম), FDV/MCap {fdv_ratio:.1f}x "
                f"(কনভিকশন পেনাল্টি {conviction_penalty})।"
            )

        return UnlockRiskReport(
            symbol=sym,
            chain=ch,
            risk_level=risk_level,
            conviction_penalty=conviction_penalty,
            hard_block=hard_block,
            next_unlock_hours=next_hours,
            unlock_7d_pct_circ=round(unlock_7d_pct, 3),
            unlock_30d_pct_circ=round(unlock_30d_pct, 3),
            unlock_7d_usd=round(unlock_7d_usd, 2),
            unlock_to_daily_vol_ratio=round(vol_ratio_7d, 3),
            fdv_to_mcap_ratio=round(fdv_ratio, 2),
            upcoming_event_count=len(future),
            red_flags=red_flags,
            summary_bn=summary_bn,
            summary_en=summary_en,
        )

    @staticmethod
    def rank_highest_risk(reports: list[UnlockRiskReport]) -> list[UnlockRiskReport]:
        """Sort unlock reports from most dangerous (CRITICAL / highest penalty) to safest."""
        return sorted(
            reports,
            key=lambda r: (
                int(r.hard_block),
                _RISK_ORDER.get(r.risk_level, 0),
                -r.conviction_penalty,
                r.unlock_7d_pct_circ,
            ),
            reverse=True,
        )

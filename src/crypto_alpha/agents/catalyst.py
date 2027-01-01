"""Catalyst Agent: official exchange announcement and DefiLlama TVL correlation."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from collections.abc import Sequence

    from crypto_alpha.ingestion.http_client import AsyncHTTPClient

DEFILLAMA_PROTOCOLS_URL = "https://api.llama.fi/protocols"

CatalystPolarity = Literal["BULLISH", "BEARISH", "NEUTRAL"]
CatalystTier = Literal[
    "TIER_1_LISTING",
    "TVL_BREAKOUT",
    "ECOSYSTEM_NEWS",
    "RISK_ALERT",
    "NONE",
]

BULLISH_LISTING_FLAGS: frozenset[str] = frozenset(
    {"listing", "launchpool", "launchpad", "perpetual", "futures", "spot_listing"}
)
BULLISH_ECOSYSTEM_FLAGS: frozenset[str] = frozenset(
    {"airdrop", "mainnet", "partnership", "upgrade", "buyback", "burn", "staking"}
)
BEARISH_RISK_FLAGS: frozenset[str] = frozenset(
    {"delist", "delisting", "hack", "exploit", "suspend", "suspended", "insolvency", "rug"}
)

_SYMBOL_TOKEN_RE = re.compile(r"\b[A-Z0-9]{2,12}\b")


class AnnouncementEvent(BaseModel):
    """Normalized exchange or ecosystem announcement item."""

    title: str
    url: str = ""
    source: str = ""
    published_at: int = Field(default_factory=lambda: int(time.time()))
    symbols: list[str] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)
    is_official: bool = False


class ProtocolTvlSnapshot(BaseModel):
    """DefiLlama TVL snapshot for a protocol/token."""

    protocol: str
    symbol: str
    chain: str = "multi"
    tvl_usd: float = Field(default=0.0, ge=0.0)
    change_1d_pct: float = 0.0
    change_7d_pct: float = 0.0


class CatalystAssessment(BaseModel):
    """Correlated catalyst score and classification for a single asset."""

    symbol: str
    catalyst_score: int = Field(ge=0, le=100)
    polarity: CatalystPolarity
    tier: CatalystTier
    matched_announcements: list[AnnouncementEvent] = Field(default_factory=list)
    tvl_snapshot: ProtocolTvlSnapshot | None = None
    reasons: list[str] = Field(default_factory=list)
    timestamp: int = Field(default_factory=lambda: int(time.time()))


def _safe_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def normalize_base_symbol(symbol: str) -> str:
    """Strip common quote suffixes (`USDT`, `USDC`, `USD`) to match base asset symbols."""
    cleaned = symbol.strip().upper().lstrip("$")
    for suffix in ("USDT", "USDC", "BUSD", "FDUSD", "USD"):
        if cleaned.endswith(suffix) and len(cleaned) > len(suffix) + 1:
            return cleaned[: -len(suffix)]
    return cleaned


def parse_defillama_protocols(
    payload: Any,
    *,
    min_tvl_usd: float = 1_000_000.0,
) -> list[ProtocolTvlSnapshot]:
    """Parse DefiLlama `/protocols` JSON list into `ProtocolTvlSnapshot` models."""
    if not isinstance(payload, list):
        return []

    snapshots: list[ProtocolTvlSnapshot] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "").strip().upper()
        if not symbol or symbol == "-":
            continue
        tvl = _safe_float(item.get("tvl"))
        if tvl < min_tvl_usd:
            continue
        snapshots.append(
            ProtocolTvlSnapshot(
                protocol=str(item.get("name") or item.get("slug") or symbol),
                symbol=symbol,
                chain=str(item.get("chain") or "multi").lower(),
                tvl_usd=tvl,
                change_1d_pct=round(_safe_float(item.get("change_1d")), 2),
                change_7d_pct=round(_safe_float(item.get("change_7d")), 2),
            )
        )
    return snapshots


def _announcement_matches_symbol(event: AnnouncementEvent, base_symbol: str) -> bool:
    explicit = {normalize_base_symbol(s) for s in event.symbols if s}
    if base_symbol in explicit:
        return True
    tokens = set(_SYMBOL_TOKEN_RE.findall(event.title.upper()))
    return base_symbol in tokens


class CatalystAgent:
    """Correlates verified exchange announcements with DefiLlama TVL momentum."""

    def __init__(
        self,
        *,
        tvl_min_usd: float = 5_000_000.0,
        tvl_1d_breakout_pct: float = 15.0,
        tvl_7d_breakout_pct: float = 30.0,
    ) -> None:
        self.tvl_min_usd = tvl_min_usd
        self.tvl_1d_breakout_pct = tvl_1d_breakout_pct
        self.tvl_7d_breakout_pct = tvl_7d_breakout_pct

    async def fetch_tvl_snapshots(
        self,
        http: AsyncHTTPClient,
        *,
        min_tvl_usd: float | None = None,
    ) -> list[ProtocolTvlSnapshot]:
        """Fetch and parse live protocol TVL snapshots from DefiLlama."""
        payload = await http.get_json(DEFILLAMA_PROTOCOLS_URL)
        threshold = min_tvl_usd if min_tvl_usd is not None else self.tvl_min_usd
        return parse_defillama_protocols(payload, min_tvl_usd=threshold)

    def evaluate(
        self,
        symbol: str,
        *,
        announcements: Sequence[AnnouncementEvent] = (),
        tvl_snapshots: Sequence[ProtocolTvlSnapshot] = (),
        now: int | None = None,
    ) -> CatalystAssessment:
        """Score catalyst strength (0-100) and polarity for `symbol`."""
        ts = now if now is not None else int(time.time())
        base = normalize_base_symbol(symbol)

        matched: list[AnnouncementEvent] = []
        reasons: list[str] = []
        score = 0
        has_risk = False
        has_tier1_listing = False
        has_tvl_breakout = False

        for event in announcements:
            if not _announcement_matches_symbol(event, base):
                continue
            matched.append(event)
            lower_flags = {f.strip().lower() for f in event.flags}
            title_lower = event.title.lower()

            if lower_flags & BEARISH_RISK_FLAGS or any(
                kw in title_lower for kw in ("delist", "hack", "exploit", "insolvency")
            ):
                has_risk = True
                reasons.append(f"Risk alert ({event.source or 'news'}): {event.title}")
                continue

            if event.is_official and (
                (lower_flags & BULLISH_LISTING_FLAGS)
                or any(kw in title_lower for kw in ("will list", "launchpool", "perpetual"))
            ):
                has_tier1_listing = True
                score += 65
                reasons.append(f"Verified official listing/launch ({event.source}): {event.title}")
            elif event.is_official and (lower_flags & BULLISH_ECOSYSTEM_FLAGS):
                score += 35
                reasons.append(f"Official ecosystem catalyst ({event.source}): {event.title}")
            elif not event.is_official:
                # Unofficial rumors get minimal weight to prevent spoofing.
                score += 10
                reasons.append(f"Unofficial mention (low weight): {event.title}")

        matched_tvl: ProtocolTvlSnapshot | None = None
        for snap in tvl_snapshots:
            if normalize_base_symbol(snap.symbol) == base and (
                matched_tvl is None or snap.tvl_usd > matched_tvl.tvl_usd
            ):
                matched_tvl = snap

        if matched_tvl is not None and matched_tvl.tvl_usd >= self.tvl_min_usd:
            if (
                matched_tvl.change_1d_pct >= self.tvl_1d_breakout_pct
                or matched_tvl.change_7d_pct >= self.tvl_7d_breakout_pct
            ):
                has_tvl_breakout = True
                score += 40
                reasons.append(
                    f"DefiLlama TVL breakout ({matched_tvl.protocol}): "
                    f"${matched_tvl.tvl_usd / 1e6:.1f}M "
                    f"(1d {matched_tvl.change_1d_pct:+.1f}%, 7d {matched_tvl.change_7d_pct:+.1f}%)"
                )
            elif matched_tvl.change_1d_pct <= -15.0 or matched_tvl.change_7d_pct <= -25.0:
                has_risk = True
                reasons.append(
                    f"DefiLlama TVL outflow ({matched_tvl.protocol}): "
                    f"1d {matched_tvl.change_1d_pct:+.1f}%, 7d {matched_tvl.change_7d_pct:+.1f}%"
                )

        if has_risk:
            return CatalystAssessment(
                symbol=base,
                catalyst_score=0,
                polarity="BEARISH",
                tier="RISK_ALERT",
                matched_announcements=matched,
                tvl_snapshot=matched_tvl,
                reasons=reasons,
                timestamp=ts,
            )

        clamped_score = min(100, max(0, score))
        if has_tier1_listing:
            tier: CatalystTier = "TIER_1_LISTING"
            polarity: CatalystPolarity = "BULLISH"
        elif has_tvl_breakout:
            tier = "TVL_BREAKOUT"
            polarity = "BULLISH"
        elif clamped_score >= 25:
            tier = "ECOSYSTEM_NEWS"
            polarity = "BULLISH"
        else:
            tier = "NONE"
            polarity = "NEUTRAL"

        return CatalystAssessment(
            symbol=base,
            catalyst_score=clamped_score,
            polarity=polarity,
            tier=tier,
            matched_announcements=matched,
            tvl_snapshot=matched_tvl,
            reasons=reasons,
            timestamp=ts,
        )

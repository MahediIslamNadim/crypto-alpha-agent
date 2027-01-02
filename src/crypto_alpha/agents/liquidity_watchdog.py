"""Post-entry Liquidity Rug-Pull & LP Drain Early-Warning Watchdog."""

from __future__ import annotations

import time
from collections import deque
from typing import Literal

from pydantic import BaseModel, Field

WatchdogSeverity = Literal["SAFE", "WARNING", "EMERGENCY_EXIT"]
WatchdogAction = Literal["HOLD", "TIGHTEN_STOP", "EXIT_NOW"]


class PoolLiquiditySnapshot(BaseModel):
    """Point-in-time DEX pool liquidity, flow, and holder-exit telemetry."""

    chain: str
    symbol: str
    token_address: str
    price_usd: float = Field(gt=0.0)
    liquidity_usd: float = Field(ge=0.0)
    fdv_usd: float | None = Field(default=None, ge=0.0)
    buy_volume_15m_usd: float = Field(default=0.0, ge=0.0)
    sell_volume_15m_usd: float = Field(default=0.0, ge=0.0)
    smart_wallets_exiting: int = Field(default=0, ge=0)
    timestamp: int = Field(default_factory=lambda: int(time.time()))


class WatchdogConfig(BaseModel):
    """Thresholds for post-entry LP drain and stealth-dump detection."""

    min_liquidity_floor_usd: float = Field(default=25_000.0, ge=0.0)
    lp_drain_warn_pct: float = Field(default=15.0, gt=0.0, le=100.0)
    lp_drain_emergency_pct: float = Field(default=30.0, gt=0.0, le=100.0)
    sell_buy_ratio_warn: float = Field(default=3.0, gt=1.0)
    price_drop_dump_pct: float = Field(default=15.0, gt=0.0, le=100.0)
    min_lp_to_fdv_pct: float = Field(default=1.5, gt=0.0, le=100.0)
    whale_exit_cluster_min: int = Field(default=2, ge=1)
    lookback_window_sec: int = Field(default=1800, ge=60)
    max_history_per_token: int = Field(default=64, ge=4)


class RugWarningSignal(BaseModel):
    """Structured early-warning assessment for a monitored token pool."""

    chain: str
    symbol: str
    token_address: str
    rug_risk_score: int = Field(ge=0, le=100)
    severity: WatchdogSeverity
    recommended_action: WatchdogAction
    lp_change_pct: float
    price_change_pct: float
    sell_to_buy_ratio: float
    reasons: list[str] = Field(default_factory=list)
    alert_bn: str
    alert_en: str
    evaluated_at: int


class LiquidityWatchdog:
    """Monitors rolling pool snapshots to detect LP drains and stealth insider dumps."""

    def __init__(self, config: WatchdogConfig | None = None) -> None:
        self.config = config or WatchdogConfig()
        self._history: dict[tuple[str, str], deque[PoolLiquiditySnapshot]] = {}

    @staticmethod
    def _key(chain: str, token_address: str) -> tuple[str, str]:
        return (chain.strip().lower(), token_address.strip().lower())

    def clear_token(self, chain: str, token_address: str) -> None:
        """Remove rolling snapshot history for a token."""
        self._history.pop(self._key(chain, token_address), None)

    def evaluate_snapshot(self, snapshot: PoolLiquiditySnapshot) -> RugWarningSignal:
        """Record `snapshot` and evaluate rolling LP drain, dump pressure, and whale exits."""
        chain = snapshot.chain.strip().lower()
        symbol = snapshot.symbol.strip().upper()
        addr = snapshot.token_address.strip().lower()
        key = (chain, addr)

        history = self._history.get(key)
        if history is None:
            history = deque(maxlen=self.config.max_history_per_token)
            self._history[key] = history

        cutoff = snapshot.timestamp - self.config.lookback_window_sec
        recent = [s for s in history if s.timestamp >= cutoff]
        baseline = recent[0] if recent else (history[-1] if history else None)
        history.append(snapshot)

        risk = 0
        reasons: list[str] = []
        lp_change_pct = 0.0
        price_change_pct = 0.0

        # 1. Rolling LP drain detection
        if baseline is not None and baseline.liquidity_usd > 0:
            lp_change_pct = round(
                ((snapshot.liquidity_usd - baseline.liquidity_usd) / baseline.liquidity_usd)
                * 100.0,
                2,
            )
            if lp_change_pct <= -self.config.lp_drain_emergency_pct:
                risk += 55
                reasons.append(
                    f"Severe LP drain ({lp_change_pct:.1f}% from "
                    f"${baseline.liquidity_usd:,.0f} to ${snapshot.liquidity_usd:,.0f})"
                )
            elif lp_change_pct <= -self.config.lp_drain_warn_pct:
                risk += 28
                reasons.append(f"Elevated LP withdrawal ({lp_change_pct:.1f}%)")

        if baseline is not None and baseline.price_usd > 0:
            price_change_pct = round(
                ((snapshot.price_usd - baseline.price_usd) / baseline.price_usd) * 100.0,
                2,
            )

        # 2. Hard liquidity floor breach
        if snapshot.liquidity_usd < self.config.min_liquidity_floor_usd:
            risk += 35
            reasons.append(
                f"Liquidity breached safety floor "
                f"(${snapshot.liquidity_usd:,.0f} < ${self.config.min_liquidity_floor_usd:,.0f})"
            )

        # 3. Thin liquidity vs FDV check
        if snapshot.fdv_usd and snapshot.fdv_usd > 0:
            lp_fdv_pct = (snapshot.liquidity_usd / snapshot.fdv_usd) * 100.0
            if lp_fdv_pct < self.config.min_lp_to_fdv_pct:
                risk += 15
                reasons.append(
                    f"Critically thin LP/FDV ratio ({lp_fdv_pct:.2f}% < "
                    f"{self.config.min_lp_to_fdv_pct:.1f}%)"
                )

        # 4. Sell/Buy imbalance + price crash (stealth insider dump)
        if snapshot.buy_volume_15m_usd > 0:
            sell_buy_ratio = round(snapshot.sell_volume_15m_usd / snapshot.buy_volume_15m_usd, 2)
        elif snapshot.sell_volume_15m_usd > 0:
            sell_buy_ratio = 99.0
        else:
            sell_buy_ratio = 0.0

        if sell_buy_ratio >= self.config.sell_buy_ratio_warn and (
            price_change_pct <= -self.config.price_drop_dump_pct
        ):
            risk += 30
            reasons.append(
                f"Stealth dump pressure (sell/buy {sell_buy_ratio:.1f}x, "
                f"price {price_change_pct:.1f}%)"
            )
        elif sell_buy_ratio >= self.config.sell_buy_ratio_warn:
            risk += 15
            reasons.append(f"Heavy sell imbalance (sell/buy {sell_buy_ratio:.1f}x)")

        # 5. Smart-money / whale exit cluster
        if snapshot.smart_wallets_exiting >= self.config.whale_exit_cluster_min:
            risk += 25
            reasons.append(
                f"Smart-money exit cluster ({snapshot.smart_wallets_exiting} wallets dumping)"
            )

        clamped_risk = min(100, max(0, risk))
        if clamped_risk >= 65:
            severity: WatchdogSeverity = "EMERGENCY_EXIT"
            action: WatchdogAction = "EXIT_NOW"
        elif clamped_risk >= 30:
            severity = "WARNING"
            action = "TIGHTEN_STOP"
        else:
            severity = "SAFE"
            action = "HOLD"

        driver = "; ".join(reasons[:2]) if reasons else "Liquidity and flow stable"
        alert_en = (
            f"[{severity}] {symbol} ({chain}) rug-risk {clamped_risk}/100 "
            f"-> {action}. {driver}."
        )
        alert_bn = (
            f"[{severity}] {symbol} ({chain}) রাগ-রিস্ক {clamped_risk}/100 — "
            f"পরামর্শ: {action}। কারণ: {driver}।"
        )

        return RugWarningSignal(
            chain=chain,
            symbol=symbol,
            token_address=addr,
            rug_risk_score=clamped_risk,
            severity=severity,
            recommended_action=action,
            lp_change_pct=lp_change_pct,
            price_change_pct=price_change_pct,
            sell_to_buy_ratio=sell_buy_ratio,
            reasons=reasons,
            alert_bn=alert_bn,
            alert_en=alert_en,
            evaluated_at=snapshot.timestamp,
        )

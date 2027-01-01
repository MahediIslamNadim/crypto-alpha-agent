"""Scout Agent: zero-LLM real-time price+volume confluence & market regime monitor."""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from crypto_alpha.config import Settings
from crypto_alpha.storage.models import SignalRecord

if TYPE_CHECKING:
    from collections.abc import Sequence

    from crypto_alpha.ingestion.cex_ws import TickerTick
    from crypto_alpha.storage.db import Database

MarketRegimeState = Literal["BULLISH", "NEUTRAL", "BEARISH"]
ScoutDirection = Literal["PUMP", "DUMP"]

DEFAULT_MAJOR_SYMBOLS: frozenset[str] = frozenset({"BTCUSDT", "ETHUSDT", "BNBUSDT"})


@dataclass(slots=True)
class _TickSample:
    timestamp: float
    price: float
    quote_volume: float


class MarketRegime(BaseModel):
    """Snapshot of BTC/ETH/BNB market regime over the active Scout window."""

    state: MarketRegimeState
    btc_change_pct: float | None = None
    eth_change_pct: float | None = None
    bnb_change_pct: float | None = None
    avg_major_change_pct: float = 0.0
    updated_at: float = Field(default_factory=time.time)
    reason: str = ""


class ScoutCandidate(BaseModel):
    """Anomaly candidate emitted when price move + volume spike confluence triggers."""

    exchange: str
    symbol: str
    direction: ScoutDirection
    price: float
    baseline_price: float
    price_change_pct: float
    volume_spike_ratio: float
    quote_volume_24h: float
    window_sec: float
    market_regime: MarketRegimeState
    timestamp: float
    confidence_hint: float = Field(ge=0.0, le=1.0)


class ScoutAgent:
    """Zero-LLM Scout Agent detecting +8%/-8% price + >=3x volume confluence and regime."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        db: Database | None = None,
        volume_spike_multiplier: float = 3.0,
        major_symbols: frozenset[str] = DEFAULT_MAJOR_SYMBOLS,
        regime_bearish_pct: float = -3.0,
        regime_bullish_pct: float = 2.0,
        quote_suffix: str = "USDT",
        min_samples_for_volume: int = 3,
    ) -> None:
        self.settings = settings or Settings()
        self.db = db
        self.volume_spike_multiplier = volume_spike_multiplier
        self.major_symbols = major_symbols
        self.regime_bearish_pct = regime_bearish_pct
        self.regime_bullish_pct = regime_bullish_pct
        self.quote_suffix = quote_suffix.upper()
        self.min_samples_for_volume = max(2, min_samples_for_volume)

        self._window_sec = float(self.settings.pump_window_min * 60)
        self._history: dict[str, deque[_TickSample]] = {}
        self._local_cooldowns: dict[str, float] = {}

    def _record_sample(self, tick: TickerTick) -> deque[_TickSample]:
        buf = self._history.setdefault(tick.symbol, deque())
        buf.append(
            _TickSample(
                timestamp=tick.timestamp,
                price=tick.price,
                quote_volume=tick.quote_volume,
            )
        )
        cutoff = tick.timestamp - self._window_sec
        while len(buf) > 2 and buf[0].timestamp < cutoff:
            buf.popleft()
        return buf

    def _window_change_pct(self, symbol: str) -> float | None:
        buf = self._history.get(symbol)
        if not buf or len(buf) < 2:
            return None
        baseline = buf[0].price
        if baseline <= 0.0:
            return None
        return ((buf[-1].price - baseline) / baseline) * 100.0

    def _compute_volume_spike_ratio(self, buf: deque[_TickSample]) -> float:
        """Compare latest interval volume rate against earlier baseline rate in window."""
        if len(buf) < self.min_samples_for_volume + 1:
            return 0.0

        rates: list[float] = []
        samples = list(buf)
        for prev, curr in pairwise(samples):
            dt = curr.timestamp - prev.timestamp
            if dt <= 0.0:
                continue
            # Clamp negative delta when 24h rolling volume window drops slightly.
            delta_vol = max(0.0, curr.quote_volume - prev.quote_volume)
            rates.append(delta_vol / dt)

        if len(rates) < self.min_samples_for_volume:
            return 0.0

        latest_rate = rates[-1]
        baseline_rates = [r for r in rates[:-1] if r > 0.0]
        if not baseline_rates:
            return 0.0

        avg_baseline = sum(baseline_rates) / len(baseline_rates)
        if avg_baseline <= 0.0:
            return 0.0
        return latest_rate / avg_baseline

    def get_market_regime(self, now: float | None = None) -> MarketRegime:
        """Classify current BTC/ETH/BNB market regime over the rolling window."""
        ts = now if now is not None else time.time()
        btc = self._window_change_pct("BTCUSDT")
        eth = self._window_change_pct("ETHUSDT")
        bnb = self._window_change_pct("BNBUSDT")

        available = [val for val in (btc, eth, bnb) if val is not None]
        avg_change = sum(available) / len(available) if available else 0.0

        neg_count = sum(1 for val in available if val < 0.0)
        if (btc is not None and btc <= self.regime_bearish_pct) or (
            len(available) >= 2 and neg_count >= 2 and avg_change <= self.regime_bearish_pct
        ):
            state: MarketRegimeState = "BEARISH"
            reason = f"Majors dropping (avg {avg_change:+.2f}%, BTC={btc})"
        elif (btc is not None and btc >= self.regime_bullish_pct) or (
            available and avg_change >= self.regime_bullish_pct
        ):
            state = "BULLISH"
            reason = f"Majors rallying (avg {avg_change:+.2f}%, BTC={btc})"
        else:
            state = "NEUTRAL"
            reason = f"Majors range-bound (avg {avg_change:+.2f}%)"

        return MarketRegime(
            state=state,
            btc_change_pct=round(btc, 3) if btc is not None else None,
            eth_change_pct=round(eth, 3) if eth is not None else None,
            bnb_change_pct=round(bnb, 3) if bnb is not None else None,
            avg_major_change_pct=round(avg_change, 3),
            updated_at=ts,
            reason=reason,
        )

    async def _check_cooldown(self, key: str, now: float) -> bool:
        if self.db is not None:
            return await self.db.cooldown_ok(
                key,
                minutes=self.settings.cooldown_min,
                now=now,
            )
        last = self._local_cooldowns.get(key)
        if last is not None and (now - last) < (self.settings.cooldown_min * 60):
            return False
        self._local_cooldowns[key] = now
        return True

    def _score_confidence(
        self,
        *,
        abs_pct: float,
        threshold_pct: float,
        volume_spike_ratio: float,
        direction: ScoutDirection,
        regime: MarketRegimeState,
    ) -> float:
        price_factor = min(1.0, abs_pct / max(threshold_pct * 2.0, 1.0))
        vol_factor = min(1.0, volume_spike_ratio / max(self.volume_spike_multiplier * 2.0, 1.0))
        score = 0.45 * price_factor + 0.45 * vol_factor
        if (direction == "PUMP" and regime == "BULLISH") or (
            direction == "DUMP" and regime == "BEARISH"
        ):
            score += 0.10
        elif direction == "PUMP" and regime == "BEARISH":
            score -= 0.10
        return round(max(0.0, min(1.0, score)), 3)

    async def process_tick(self, tick: TickerTick) -> ScoutCandidate | None:
        """Ingest one tick and return a `ScoutCandidate` if confluence triggers."""
        buf = self._record_sample(tick)

        # Major symbols drive the market regime monitor rather than altcoin alerts.
        if tick.symbol in self.major_symbols:
            return None

        if self.quote_suffix and not tick.symbol.endswith(self.quote_suffix):
            return None

        if tick.quote_volume < self.settings.min_quote_vol:
            return None

        if len(buf) < 2 or buf[0].price <= 0.0:
            return None

        baseline_price = buf[0].price
        change_pct = ((tick.price - baseline_price) / baseline_price) * 100.0

        direction: ScoutDirection | None = None
        threshold_pct = 0.0
        if change_pct >= self.settings.pump_pct:
            direction = "PUMP"
            threshold_pct = self.settings.pump_pct
        elif change_pct <= -self.settings.dump_pct:
            direction = "DUMP"
            threshold_pct = self.settings.dump_pct
        else:
            return None

        spike_ratio = self._compute_volume_spike_ratio(buf)
        if spike_ratio < self.volume_spike_multiplier:
            return None

        cooldown_key = f"scout:{tick.exchange}:{tick.symbol}:{direction}"
        if not await self._check_cooldown(cooldown_key, now=tick.timestamp):
            return None

        regime = self.get_market_regime(now=tick.timestamp)
        confidence = self._score_confidence(
            abs_pct=abs(change_pct),
            threshold_pct=threshold_pct,
            volume_spike_ratio=spike_ratio,
            direction=direction,
            regime=regime.state,
        )

        return ScoutCandidate(
            exchange=tick.exchange,
            symbol=tick.symbol,
            direction=direction,
            price=tick.price,
            baseline_price=baseline_price,
            price_change_pct=round(change_pct, 3),
            volume_spike_ratio=round(spike_ratio, 3),
            quote_volume_24h=tick.quote_volume,
            window_sec=round(tick.timestamp - buf[0].timestamp, 2),
            market_regime=regime.state,
            timestamp=tick.timestamp,
            confidence_hint=confidence,
        )

    async def process_ticks(self, ticks: Sequence[TickerTick]) -> list[ScoutCandidate]:
        """Process a batch of ticks and return all triggered confluence candidates."""
        candidates: list[ScoutCandidate] = []
        for tick in ticks:
            candidate = await self.process_tick(tick)
            if candidate is not None:
                candidates.append(candidate)
        return candidates

    def to_signal_record(self, candidate: ScoutCandidate) -> SignalRecord:
        """Convert a `ScoutCandidate` into a persistent `SignalRecord`."""
        conviction = round(candidate.confidence_hint * 100)
        verdict = (
            "WATCH_HIGH"
            if conviction >= 75
            else "WATCH_MEDIUM"
            if conviction >= 50
            else "IGNORE"
        )
        return SignalRecord(
            created_at=int(candidate.timestamp),
            chain=f"cex:{candidate.exchange}",
            symbol=candidate.symbol,
            token_address=None,
            signal_type=f"CEX_{candidate.direction}",
            entry_price=candidate.price,
            volume_24h=candidate.quote_volume_24h,
            conviction_score=conviction,
            verdict=verdict,
            raw_evidence={
                "exchange": candidate.exchange,
                "direction": candidate.direction,
                "baseline_price": candidate.baseline_price,
                "price_change_pct": candidate.price_change_pct,
                "volume_spike_ratio": candidate.volume_spike_ratio,
                "window_sec": candidate.window_sec,
                "market_regime": candidate.market_regime,
            },
        )

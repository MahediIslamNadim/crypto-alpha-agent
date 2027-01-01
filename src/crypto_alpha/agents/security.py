"""Security & Anti-Rug Agent: GoPlus, Honeypot.is (EVM) and RugCheck (Solana) kill-switch gate."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from pydantic import BaseModel, Field

from crypto_alpha.config import Settings
from crypto_alpha.ingestion.http_client import AsyncHTTPClient
from crypto_alpha.storage.db import Database
from crypto_alpha.storage.models import TokenAuditRecord

EVM_CHAIN_IDS: dict[str, str] = {
    "eth": "1",
    "ethereum": "1",
    "bsc": "56",
    "base": "8453",
}

GOPLUS_URL_TMPL = "https://api.gopluslabs.io/api/v1/token_security/{chain_id}"
HONEYPOT_URL = "https://api.honeypot.is/v2/IsHoneypot"
RUGCHECK_URL_TMPL = "https://api.rugcheck.xyz/v1/tokens/{address}/report/summary"


class SecurityDecision(BaseModel):
    """Structured outcome of the mandatory Anti-Rug Security Gate."""

    passed: bool
    security_score: int = Field(ge=0, le=100)
    reject_reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    record: TokenAuditRecord
    from_cache: bool = False


def _to_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _to_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes")
    return False


class SecurityAgent:
    """Mandatory anti-rug gate auditing EVM & Solana tokens with SQLite caching."""

    def __init__(
        self,
        http: AsyncHTTPClient,
        settings: Settings | None = None,
        cache_ttl_sec: int = 1800,
    ) -> None:
        self.http = http
        self.settings = settings or Settings(_env_file=None)
        self.cache_ttl_sec = cache_ttl_sec

    async def audit_token(
        self,
        chain: str,
        token_address: str,
        db: Database | None = None,
        liquidity_usd: float | None = None,
        is_new_pool: bool = False,
        force_refresh: bool = False,
    ) -> SecurityDecision:
        """Audit `token_address` on `chain`, using SQLite cache when fresh."""
        norm_chain = chain.strip().lower()
        norm_addr = token_address.strip()
        if norm_chain in EVM_CHAIN_IDS:
            norm_addr = norm_addr.lower()

        if db is not None and not force_refresh:
            cached = await db.get_token_audit(norm_chain, norm_addr, max_age_sec=self.cache_ttl_sec)
            if cached is not None:
                return self._evaluate_record(
                    cached,
                    liquidity_usd=liquidity_usd,
                    is_new_pool=is_new_pool,
                    from_cache=True,
                )

        if norm_chain in ("solana", "sol"):
            record = await self._audit_solana(norm_addr)
        elif norm_chain in EVM_CHAIN_IDS:
            record = await self._audit_evm(norm_chain, norm_addr)
        else:
            record = TokenAuditRecord(
                chain=norm_chain,
                token_address=norm_addr,
                audited_at=int(time.time()),
                is_honeypot=False,
                security_score=50,
                raw_audit={"note": "unsupported_chain"},
            )

        decision = self._evaluate_record(
            record,
            liquidity_usd=liquidity_usd,
            is_new_pool=is_new_pool,
            from_cache=False,
        )
        # Persist the final evaluated security_score
        record.security_score = decision.security_score
        if db is not None:
            await db.upsert_token_audit(record)
        return decision

    async def _audit_evm(self, chain: str, address: str) -> TokenAuditRecord:
        chain_id = EVM_CHAIN_IDS[chain]
        gp_task = self.http.get_json(
            GOPLUS_URL_TMPL.format(chain_id=chain_id),
            params={"contract_addresses": address},
        )
        hp_task = self.http.get_json(
            HONEYPOT_URL,
            params={"address": address, "chainID": chain_id},
        )
        gp_raw, hp_raw = await asyncio.gather(gp_task, hp_task)

        gp_data: dict[str, Any] = {}
        if isinstance(gp_raw, dict):
            result = gp_raw.get("result") or {}
            gp_data = result.get(address) or result.get(address.lower()) or {}

        hp_sim = (hp_raw or {}).get("simulationResult") or {} if isinstance(hp_raw, dict) else {}
        hp_res = (hp_raw or {}).get("honeypotResult") or {} if isinstance(hp_raw, dict) else {}

        # Taxes: GoPlus reports decimals (0.05 = 5%), Honeypot.is reports percentage (5.0 = 5%)
        gp_buy = _to_float(gp_data.get("buy_tax"))
        gp_sell = _to_float(gp_data.get("sell_tax"))
        gp_buy_pct = gp_buy * 100.0 if gp_buy is not None else None
        gp_sell_pct = gp_sell * 100.0 if gp_sell is not None else None
        hp_buy_pct = _to_float(hp_sim.get("buyTax"))
        hp_sell_pct = _to_float(hp_sim.get("sellTax"))

        buy_candidates = [x for x in (gp_buy_pct, hp_buy_pct) if x is not None]
        sell_candidates = [x for x in (gp_sell_pct, hp_sell_pct) if x is not None]
        buy_tax = max(buy_candidates) if buy_candidates else None
        sell_tax = max(sell_candidates) if sell_candidates else None

        is_honeypot = (
            _to_bool(gp_data.get("is_honeypot"))
            or _to_bool(gp_data.get("cannot_sell_all"))
            or _to_bool(hp_res.get("isHoneypot"))
        )

        # LP locked percentage from GoPlus lp_holders
        lp_locked_pct: float | None = None
        lp_holders = gp_data.get("lp_holders")
        if isinstance(lp_holders, list) and lp_holders:
            locked = 0.0
            for holder in lp_holders:
                if _to_bool(holder.get("is_locked")):
                    pct = _to_float(holder.get("percent")) or 0.0
                    locked += pct * 100.0 if pct <= 1.0 else pct
            lp_locked_pct = min(round(locked, 2), 100.0)

        # Top-10 non-contract/non-dead holder concentration
        top10_pct: float | None = None
        holders = gp_data.get("holders")
        if isinstance(holders, list) and holders:
            non_contract_pct = 0.0
            for holder in holders[:10]:
                if _to_bool(holder.get("is_contract")) or _to_bool(holder.get("is_locked")):
                    continue
                pct = _to_float(holder.get("percent")) or 0.0
                non_contract_pct += pct * 100.0 if pct <= 1.0 else pct
            top10_pct = min(round(non_contract_pct, 2), 100.0)

        meta = {
            "provider": "goplus+honeypot",
            "is_mintable": _to_bool(gp_data.get("is_mintable")),
            "owner_change_balance": _to_bool(gp_data.get("owner_change_balance")),
            "is_proxy": _to_bool(gp_data.get("is_proxy")),
            "is_open_source": _to_bool(gp_data.get("is_open_source", True)),
            "cannot_sell_all": _to_bool(gp_data.get("cannot_sell_all")),
            "goplus_ok": bool(gp_data),
            "honeypot_ok": isinstance(hp_raw, dict) and bool(hp_res or hp_sim),
        }

        return TokenAuditRecord(
            chain=chain,
            token_address=address,
            audited_at=int(time.time()),
            is_honeypot=is_honeypot,
            buy_tax=round(buy_tax, 2) if buy_tax is not None else None,
            sell_tax=round(sell_tax, 2) if sell_tax is not None else None,
            lp_locked_pct=lp_locked_pct,
            top10_holder_pct=top10_pct,
            security_score=100,
            raw_audit=meta,
        )

    async def _audit_solana(self, address: str) -> TokenAuditRecord:
        data = await self.http.get_json(RUGCHECK_URL_TMPL.format(address=address))
        if not isinstance(data, dict):
            return TokenAuditRecord(
                chain="solana",
                token_address=address,
                audited_at=int(time.time()),
                is_honeypot=False,
                security_score=50,
                raw_audit={"provider": "rugcheck", "rugcheck_ok": False},
            )

        rugged = _to_bool(data.get("rugged"))
        mint_active = bool(data.get("mintAuthority"))
        freeze_active = bool(data.get("freezeAuthority"))
        lp_locked_pct = _to_float(data.get("lpLockedPct"))

        top10_pct: float | None = None
        top_holders = data.get("topHolders")
        if isinstance(top_holders, list) and top_holders:
            total = sum((_to_float(h.get("pct")) or 0.0) for h in top_holders[:10])
            top10_pct = min(round(total, 2), 100.0)

        risks = data.get("risks") or []
        danger_names = [
            str(r.get("name"))
            for r in risks
            if isinstance(r, dict) and str(r.get("level", "")).lower() == "danger"
        ]

        return TokenAuditRecord(
            chain="solana",
            token_address=address,
            audited_at=int(time.time()),
            is_honeypot=rugged,
            buy_tax=0.0,
            sell_tax=0.0,
            lp_locked_pct=lp_locked_pct,
            top10_holder_pct=top10_pct,
            security_score=100,
            raw_audit={
                "provider": "rugcheck",
                "rugcheck_ok": True,
                "is_mintable": mint_active or freeze_active,
                "mint_authority": mint_active,
                "freeze_authority": freeze_active,
                "danger_risks": danger_names,
            },
        )

    def _evaluate_record(
        self,
        record: TokenAuditRecord,
        liquidity_usd: float | None,
        is_new_pool: bool,
        from_cache: bool,
    ) -> SecurityDecision:
        reject_reasons: list[str] = []
        warnings: list[str] = []
        score = 100
        meta = record.raw_audit or {}

        # 1. Honeypot / Rugged kill-switch
        if record.is_honeypot:
            reject_reasons.append("honeypot_or_rugged")
            score = 0

        # 2. Buy / Sell Tax kill-switch
        if record.buy_tax is not None:
            if record.buy_tax > self.settings.max_buy_tax_pct:
                reject_reasons.append(f"high_buy_tax:{record.buy_tax:.1f}%")
                score -= 40
            elif record.buy_tax > 5.0:
                warnings.append(f"elevated_buy_tax:{record.buy_tax:.1f}%")
                score -= 10

        if record.sell_tax is not None:
            if record.sell_tax > self.settings.max_sell_tax_pct:
                reject_reasons.append(f"high_sell_tax:{record.sell_tax:.1f}%")
                score -= 40
            elif record.sell_tax > 5.0:
                warnings.append(f"elevated_sell_tax:{record.sell_tax:.1f}%")
                score -= 10

        # 3. Minimum liquidity kill-switch
        if liquidity_usd is not None and liquidity_usd < self.settings.min_liquidity_usd:
            reject_reasons.append(f"low_liquidity:${liquidity_usd:,.0f}")
            score -= 35

        # 4. Owner balance manipulation kill-switch
        if _to_bool(meta.get("owner_change_balance")):
            reject_reasons.append("owner_can_modify_balance")
            score -= 50

        # 5. Mintable / Freezeable + Unlocked LP kill-switch
        is_mintable = _to_bool(meta.get("is_mintable"))
        lp_unlocked = record.lp_locked_pct is None or record.lp_locked_pct < 50.0
        if is_mintable and lp_unlocked:
            reject_reasons.append("mintable_with_unlocked_lp")
            score -= 45
        elif is_mintable:
            warnings.append("mintable_token")
            score -= 15
        elif record.lp_locked_pct is not None and record.lp_locked_pct < 50.0:
            warnings.append(f"low_lp_lock:{record.lp_locked_pct:.1f}%")
            score -= 15

        # 6. Top-10 holder concentration kill-switch
        holder_limit = 50.0 if is_new_pool else 65.0
        if record.top10_holder_pct is not None:
            if record.top10_holder_pct > holder_limit:
                reject_reasons.append(f"concentrated_holders:{record.top10_holder_pct:.1f}%")
                score -= 35
            elif record.top10_holder_pct > 35.0:
                warnings.append(f"moderate_holder_concentration:{record.top10_holder_pct:.1f}%")
                score -= 10

        # 7. Secondary code-quality penalties
        if meta.get("is_open_source") is False:
            warnings.append("unverified_contract_source")
            score -= 15
        if _to_bool(meta.get("is_proxy")):
            warnings.append("upgradeable_proxy")
            score -= 10

        if reject_reasons:
            score = min(score, 15) if not record.is_honeypot else 0
        score = max(0, min(100, int(score)))

        return SecurityDecision(
            passed=len(reject_reasons) == 0,
            security_score=score,
            reject_reasons=reject_reasons,
            warnings=warnings,
            record=record,
            from_cache=from_cache,
        )

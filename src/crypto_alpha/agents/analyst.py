"""Chief Analyst LLM Agent with Multi-LLM router (OpenAI-compatible + Gemini fallback)."""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any

import aiohttp
from pydantic import BaseModel, Field

from crypto_alpha.config import Settings
from crypto_alpha.storage.models import VerdictType

if TYPE_CHECKING:
    from collections.abc import Sequence

    from crypto_alpha.ingestion.http_client import AsyncHTTPClient
    from crypto_alpha.scoring.engine import ConvictionResult

logger = logging.getLogger(__name__)

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


class AnalystThesis(BaseModel):
    """Structured Bull/Bear/Red-Flag thesis in Bengali and English."""

    symbol: str
    verdict: VerdictType
    conviction_score: int = Field(ge=0, le=100)
    summary_bn: str
    summary_en: str
    bull_case: list[str] = Field(default_factory=list)
    bear_case: list[str] = Field(default_factory=list)
    red_flags: list[str] = Field(default_factory=list)
    entry_plan: str = ""
    invalidation_level: str = ""
    provider_used: str = "deterministic_fallback"
    raw_json: dict[str, Any] = Field(default_factory=dict)


def extract_json_object(raw_text: str) -> dict[str, Any] | None:
    """Extract the first valid JSON object from raw or markdown-fenced LLM output."""
    text = raw_text.strip()
    if not text:
        return None

    fenced = _JSON_FENCE_RE.search(text)
    candidates = [fenced.group(1)] if fenced else []
    candidates.append(text)

    first_brace = text.find("{")
    last_brace = text.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidates.append(text[first_brace : last_brace + 1])

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


class MultiLLMRouter:
    """Routes structured JSON prompts across self-hosted OpenAI-compat and Gemini APIs."""

    def __init__(
        self,
        http: AsyncHTTPClient,
        *,
        openai_base_url: str = "",
        openai_api_key: str = "",
        openai_models: Sequence[str] = (),
        gemini_api_key: str = "",
        gemini_model: str = DEFAULT_GEMINI_MODEL,
    ) -> None:
        self.http = http
        self.openai_base_url = openai_base_url.rstrip("/")
        self.openai_api_key = openai_api_key.strip()
        self.openai_models = [m.strip() for m in openai_models if m.strip()]
        self.gemini_api_key = gemini_api_key.strip()
        self.gemini_model = gemini_model.strip() or DEFAULT_GEMINI_MODEL

    async def _call_openai_compat(
        self,
        model: str,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> dict[str, Any] | None:
        url = f"{self.openai_base_url}/chat/completions"
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.openai_api_key:
            headers["Authorization"] = f"Bearer {self.openai_api_key}"

        payload: dict[str, Any] = {
            "model": model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            response = await self.http.post_json(url, payload, headers=headers)
        except (aiohttp.ClientError, TimeoutError, OSError, RuntimeError) as exc:
            logger.warning("OpenAI-compat model %s failed: %s", model, exc)
            return None

        if not isinstance(response, dict):
            return None
        choices = response.get("choices")
        if not isinstance(choices, list) or not choices:
            return None
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else ""
        return extract_json_object(str(content or ""))

    async def _call_gemini(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> dict[str, Any] | None:
        url = f"{GEMINI_API_BASE}/{self.gemini_model}:generateContent?key={self.gemini_api_key}"
        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json",
            },
        }
        try:
            response = await self.http.post_json(
                url,
                payload,
                headers={"Content-Type": "application/json"},
            )
        except (aiohttp.ClientError, TimeoutError, OSError, RuntimeError) as exc:
            logger.warning("Gemini fallback (%s) failed: %s", self.gemini_model, exc)
            return None

        if not isinstance(response, dict):
            return None
        candidates = response.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            return None
        content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list) or not parts:
            return None
        text = parts[0].get("text") if isinstance(parts[0], dict) else ""
        return extract_json_object(str(text or ""))

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> tuple[dict[str, Any] | None, str]:
        """Try primary OpenAI-compatible models first, then Gemini auto-fallback."""
        if self.openai_base_url and self.openai_models:
            for model in self.openai_models:
                parsed = await self._call_openai_compat(
                    model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                )
                if parsed is not None:
                    return parsed, f"openai_compat:{model}"

        if self.gemini_api_key:
            parsed = await self._call_gemini(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
            )
            if parsed is not None:
                return parsed, f"gemini:{self.gemini_model}"

        return None, "deterministic_fallback"


def _coerce_str_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _coerce_verdict(value: Any, default: VerdictType) -> VerdictType:
    cleaned = str(value or "").strip().upper()
    if cleaned == "WATCH_HIGH":
        return "WATCH_HIGH"
    if cleaned == "WATCH_MEDIUM":
        return "WATCH_MEDIUM"
    if cleaned == "IGNORE":
        return "IGNORE"
    return default


class ChiefAnalystAgent:
    """Synthesizes structured Bengali/English Bull/Bear/Red-Flag theses for top signals."""

    SYSTEM_PROMPT = (
        "You are Chief Crypto Alpha Analyst. Analyze ONLY the supplied verified evidence. "
        "Never invent prices, audits, or wallet data. Respond with a single JSON object "
        "containing keys: verdict ('WATCH_HIGH'|'WATCH_MEDIUM'|'IGNORE'), summary_bn (concise "
        "Bengali summary), summary_en (concise English summary), bull_case (list of strings), "
        "bear_case (list of strings), red_flags (list of strings), entry_plan (string), "
        "invalidation_level (string)."
    )

    def __init__(
        self,
        router: MultiLLMRouter,
        *,
        settings: Settings | None = None,
    ) -> None:
        self.router = router
        self.settings = settings or Settings()

    @classmethod
    def from_settings(
        cls,
        http: AsyncHTTPClient,
        settings: Settings | None = None,
    ) -> ChiefAnalystAgent:
        """Build a `ChiefAnalystAgent` directly from `Settings` environment config."""
        cfg = settings or Settings()
        raw_models = getattr(cfg, "llm_model_list", [])
        models = raw_models() if callable(raw_models) else list(raw_models)
        base_url = str(
            getattr(cfg, "llm_api_base", "") or getattr(cfg, "llm_base_url", "") or ""
        ).strip()
        api_key = str(getattr(cfg, "llm_api_key", "") or "").strip()
        fallback_base = str(getattr(cfg, "llm_fallback_api_base", "") or "").strip()
        fallback_key = str(getattr(cfg, "llm_fallback_api_key", "") or "").strip()
        explicit_gemini_key = str(getattr(cfg, "gemini_api_key", "") or "").strip()

        is_primary_gemini = "generativelanguage.googleapis.com" in base_url.lower()
        is_fallback_gemini = "generativelanguage.googleapis.com" in fallback_base.lower()

        openai_base = ""
        openai_key = ""
        openai_models: list[str] = []
        gemini_key = explicit_gemini_key
        gemini_model = str(
            getattr(cfg, "gemini_model", DEFAULT_GEMINI_MODEL) or DEFAULT_GEMINI_MODEL
        )

        if base_url and not is_primary_gemini:
            openai_base = base_url
            openai_key = api_key
            openai_models = models or ["auto"]
            if not gemini_key and is_fallback_gemini and fallback_key:
                gemini_key = fallback_key
        elif is_primary_gemini:
            if not gemini_key:
                gemini_key = api_key
            if models:
                gemini_model = models[0]
            if fallback_base and not is_fallback_gemini:
                openai_base = fallback_base
                openai_key = fallback_key
                openai_models = ["auto"]

        router = MultiLLMRouter(
            http,
            openai_base_url=openai_base,
            openai_api_key=openai_key,
            openai_models=openai_models,
            gemini_api_key=gemini_key,
            gemini_model=gemini_model,
        )
        return cls(router, settings=cfg)

    def _deterministic_thesis(
        self,
        *,
        symbol: str,
        chain: str,
        conviction: ConvictionResult,
        evidence: dict[str, Any],
    ) -> AnalystThesis:
        reasons = conviction.reasons or ["Automated 5-factor scoring complete"]
        bull_case = [r for r in reasons if "penalty" not in r.lower() and "failed" not in r.lower()]
        red_flags = [r for r in reasons if "penalty" in r.lower() or "failed" in r.lower()]
        bear_case = [
            f"Market regime or liquidity risk on {chain}; confirm slippage before sizing."
        ]
        summary_en = (
            f"{symbol} on {chain} scored {conviction.score}/100 (Grade {conviction.grade}, "
            f"{conviction.verdict}). Key drivers: {'; '.join(reasons[:3])}."
        )
        summary_bn = (
            f"{symbol} ({chain}) কনভিকশন স্কোর {conviction.score}/100 "
            f"(গ্রেড {conviction.grade}, ভার্ডিক্ট: {conviction.verdict})। "
            f"মূল কারণ: {', '.join(reasons[:2])}।"
        )
        return AnalystThesis(
            symbol=symbol.upper(),
            verdict=conviction.verdict,
            conviction_score=conviction.score,
            summary_bn=summary_bn,
            summary_en=summary_en,
            bull_case=bull_case or ["Confluence thresholds satisfied"],
            bear_case=bear_case,
            red_flags=red_flags,
            entry_plan="Scale in only after verifying orderbook depth and spread.",
            invalidation_level="Invalidate if volume fades or price breaks pre-breakout support.",
            provider_used="deterministic_fallback",
            raw_json={"fallback": True, "evidence_keys": sorted(evidence.keys())},
        )

    async def analyze(
        self,
        *,
        symbol: str,
        chain: str,
        conviction: ConvictionResult,
        evidence: dict[str, Any],
    ) -> AnalystThesis:
        """Produce a structured thesis using Multi-LLM routing with deterministic fallback."""
        if not conviction.should_invoke_llm:
            return self._deterministic_thesis(
                symbol=symbol,
                chain=chain,
                conviction=conviction,
                evidence=evidence,
            )

        user_prompt = json.dumps(
            {
                "symbol": symbol.upper(),
                "chain": chain,
                "conviction_score": conviction.score,
                "grade": conviction.grade,
                "suggested_verdict": conviction.verdict,
                "breakdown": conviction.breakdown.model_dump(),
                "reasons": conviction.reasons,
                "evidence": evidence,
            },
            ensure_ascii=False,
        )

        parsed, provider = await self.router.complete_json(
            system_prompt=self.SYSTEM_PROMPT,
            user_prompt=user_prompt,
        )
        if parsed is None:
            return self._deterministic_thesis(
                symbol=symbol,
                chain=chain,
                conviction=conviction,
                evidence=evidence,
            )

        fallback = self._deterministic_thesis(
            symbol=symbol,
            chain=chain,
            conviction=conviction,
            evidence=evidence,
        )
        return AnalystThesis(
            symbol=symbol.upper(),
            verdict=_coerce_verdict(parsed.get("verdict"), conviction.verdict),
            conviction_score=conviction.score,
            summary_bn=str(parsed.get("summary_bn") or fallback.summary_bn).strip(),
            summary_en=str(parsed.get("summary_en") or fallback.summary_en).strip(),
            bull_case=_coerce_str_list(parsed.get("bull_case")) or fallback.bull_case,
            bear_case=_coerce_str_list(parsed.get("bear_case")) or fallback.bear_case,
            red_flags=_coerce_str_list(parsed.get("red_flags")),
            entry_plan=str(parsed.get("entry_plan") or fallback.entry_plan).strip(),
            invalidation_level=str(
                parsed.get("invalidation_level") or fallback.invalidation_level
            ).strip(),
            provider_used=provider,
            raw_json=parsed,
        )

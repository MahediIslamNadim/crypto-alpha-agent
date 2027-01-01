"""Centralized typed configuration powered by Pydantic Settings."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- LLM Provider (Gemini or OpenAI-compatible self-hosted endpoint) ---
    llm_api_base: str = Field(
        default="https://generativelanguage.googleapis.com/v1beta",
        description="Base URL for LLM API requests.",
    )
    llm_api_key: str = Field(default="", description="Primary LLM API key.")
    llm_models: str = Field(
        default="gemini-2.5-flash-lite,gemini-2.5-flash",
        description="Comma-separated ordered list of LLM models for fallback.",
    )
    llm_fallback_api_base: str = Field(
        default="",
        description="Optional secondary OpenAI-compatible LLM base URL.",
    )
    llm_fallback_api_key: str = Field(
        default="",
        description="Optional secondary LLM API key.",
    )

    # --- Notifications ---
    telegram_bot_token: str = Field(default="")
    telegram_chat_id: str = Field(default="")
    ntfy_server: str = Field(default="https://ntfy.sh")
    ntfy_topic: str = Field(default="")
    ntfy_token: str = Field(default="")
    dry_run: bool = Field(default=True)

    # --- Database & Timezone ---
    database_path: Path = Field(default=Path("data/crypto_alpha.db"))
    tz_offset_hours: float = Field(default=6.0)

    # --- Detection & Risk Thresholds ---
    alert_every_min: int = Field(default=5, ge=1, le=60)
    report_every_min: int = Field(default=30, ge=5, le=1440)
    min_conviction_score: int = Field(default=70, ge=0, le=100)
    high_conviction_score: int = Field(default=85, ge=0, le=100)
    min_liquidity_usd: float = Field(default=25_000.0, ge=0.0)
    max_buy_tax_pct: float = Field(default=10.0, ge=0.0, le=100.0)
    max_sell_tax_pct: float = Field(default=10.0, ge=0.0, le=100.0)
    whale_min_usd: float = Field(default=1_000_000.0, ge=1_000.0)
    pump_pct: float = Field(default=8.0, ge=1.0)
    dump_pct: float = Field(default=8.0, ge=1.0)
    pump_window_min: int = Field(default=15, ge=1, le=120)
    min_quote_vol: float = Field(default=100_000.0, ge=0.0)
    cooldown_min: int = Field(default=120, ge=1)

    # --- Web Control Panel ---
    web_host: str = Field(default="127.0.0.1")
    web_port: int = Field(default=8080, ge=1, le=65535)
    web_admin_password: str = Field(default="")

    @field_validator("llm_api_base", "llm_fallback_api_base", "ntfy_server")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return value.strip().rstrip("/")

    @property
    def llm_model_list(self) -> list[str]:
        """Return ordered non-empty model names."""
        return [m.strip() for m in self.llm_models.split(",") if m.strip()]

    def safe_dump(self) -> dict[str, Any]:
        """Return settings dictionary with sensitive credentials redacted."""
        secret_fields = {
            "llm_api_key",
            "llm_fallback_api_key",
            "telegram_bot_token",
            "ntfy_token",
            "web_admin_password",
        }
        data = self.model_dump(mode="json")
        for key in secret_fields:
            if data.get(key):
                data[key] = "***REDACTED***"
        return data


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached singleton Settings instance."""
    return Settings()

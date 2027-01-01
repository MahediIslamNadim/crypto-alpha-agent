"""Tests for Pydantic Settings configuration."""

from crypto_alpha.config import Settings


def test_settings_defaults_and_model_parsing():
    cfg = Settings(_env_file=None)
    assert cfg.tz_offset_hours == 6.0
    assert cfg.min_conviction_score == 70
    assert cfg.high_conviction_score == 85
    assert cfg.min_liquidity_usd == 25_000.0
    assert cfg.llm_model_list == ["gemini-2.5-flash-lite", "gemini-2.5-flash"]


def test_settings_env_overrides_and_slash_stripping(monkeypatch):
    monkeypatch.setenv("LLM_API_BASE", "https://my-vps.example.com/v1///")
    monkeypatch.setenv("LLM_MODELS", " model-a , , model-b ")
    monkeypatch.setenv("MIN_CONVICTION_SCORE", "78")
    monkeypatch.setenv("DRY_RUN", "false")

    cfg = Settings(_env_file=None)
    assert cfg.llm_api_base == "https://my-vps.example.com/v1"
    assert cfg.llm_model_list == ["model-a", "model-b"]
    assert cfg.min_conviction_score == 78
    assert cfg.dry_run is False


def test_safe_dump_redacts_secrets():
    cfg = Settings(
        _env_file=None,
        llm_api_key="AIza-fake-key",
        telegram_bot_token="123456:fake-token",
        ntfy_token="tk_secret",
        web_admin_password="super-secret-password",
    )
    dumped = cfg.safe_dump()
    assert dumped["llm_api_key"] == "***REDACTED***"
    assert dumped["telegram_bot_token"] == "***REDACTED***"
    assert dumped["ntfy_token"] == "***REDACTED***"
    assert dumped["web_admin_password"] == "***REDACTED***"
    assert dumped["llm_fallback_api_key"] == ""

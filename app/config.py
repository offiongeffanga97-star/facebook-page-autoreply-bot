"""Environment-driven settings. Everything secret lives in .env (never in guidelines.yaml)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent


def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, "1" if default else "0").strip().lower() in ("1", "true", "yes", "on")


def _path(value: str) -> Path:
    if value == ":memory:":
        return Path(":memory:")
    p = Path(value)
    return p if p.is_absolute() else ROOT / p


@dataclass
class Settings:
    graph_version: str = "v26.0"
    app_secret: str = ""
    verify_token: str = ""
    page_access_token: str = ""
    page_id: str = ""
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_mock: bool = False
    guidelines_path: Path = ROOT / "guidelines.yaml"
    db_path: Path = ROOT / "data" / "bot.db"
    history_turns: int = 12
    dry_run: bool = False
    log_level: str = "INFO"
    owner_psid: str = ""
    owner_webhook_url: str = ""
    owner_email: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    admin_token: str = ""
    admin_cors_origin: str = ""
    demo_mode: bool = False
    wa_access_token: str = ""
    wa_phone_number_id: str = ""
    wa_verify_token_: str = ""

    @property
    def use_mock_llm(self) -> bool:
        return self.demo_mode or self.llm_mock or not self.llm_api_key

    @property
    def wa_verify_token(self) -> str:
        return self.wa_verify_token_ or self.verify_token

    @property
    def whatsapp_configured(self) -> bool:
        return bool(self.wa_access_token and self.wa_phone_number_id)

    @property
    def wa_send_enabled(self) -> bool:
        return self.whatsapp_configured and not self.dry_run and not self.demo_mode

    @property
    def send_enabled(self) -> bool:
        return bool(self.page_access_token) and not self.dry_run and not self.demo_mode


def load_settings() -> Settings:
    load_dotenv(ROOT / ".env")
    g = os.getenv
    return Settings(
        graph_version=g("GRAPH_API_VERSION", "v26.0"),
        app_secret=g("APP_SECRET", ""),
        verify_token=g("VERIFY_TOKEN", ""),
        page_access_token=g("PAGE_ACCESS_TOKEN", ""),
        page_id=g("PAGE_ID", ""),
        llm_base_url=g("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
        llm_api_key=g("LLM_API_KEY", ""),
        llm_model=g("LLM_MODEL", "gpt-4o-mini"),
        llm_mock=_bool("LLM_MOCK"),
        guidelines_path=_path(g("GUIDELINES_PATH", "guidelines.yaml")),
        db_path=_path(g("DB_PATH", "data/bot.db")),
        history_turns=int(g("HISTORY_TURNS", "12")),
        dry_run=_bool("DRY_RUN"),
        log_level=g("LOG_LEVEL", "INFO").upper(),
        owner_psid=g("OWNER_PSID", ""),
        owner_webhook_url=g("OWNER_WEBHOOK_URL", ""),
        owner_email=g("OWNER_EMAIL", ""),
        smtp_host=g("SMTP_HOST", ""),
        smtp_port=int(g("SMTP_PORT", "587") or 587),
        smtp_user=g("SMTP_USER", ""),
        smtp_password=g("SMTP_PASSWORD", ""),
        admin_token=g("ADMIN_TOKEN", ""),
        admin_cors_origin=g("ADMIN_CORS_ORIGIN", "").rstrip("/"),
        demo_mode=_bool("DEMO_MODE"),
        wa_access_token=g("WA_ACCESS_TOKEN", ""),
        wa_phone_number_id=g("WA_PHONE_NUMBER_ID", ""),
        wa_verify_token_=g("WA_VERIFY_TOKEN", ""),
    )

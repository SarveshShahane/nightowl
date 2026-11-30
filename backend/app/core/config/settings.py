"""Typed application settings.

Every value has a safe default so the project runs with zero configuration in
mock/heuristic mode. Supports heuristic, Groq, Ollama, and OpenAI-compatible
reasoning providers via environment variables or `.env` files.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from dotenv import dotenv_values
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core import constants as C

_APP_DIR = Path(__file__).resolve().parents[2]
_BACKEND_DIR = Path(__file__).resolve().parents[3]
_ENV_FILES = (
    str(_BACKEND_DIR / ".env"),
    str(_BACKEND_DIR / ".env.local"),
    str(_APP_DIR / ".env"),
    str(_APP_DIR / ".env.local"),
    ".env",
    ".env.local",
)

PROVIDER_DEFAULT_BASE_URLS = {
    "openai": "https://api.openai.com/v1",
    "groq": "https://api.groq.com/openai/v1",
    "ollama": "http://127.0.0.1:11434/v1",
}

PROVIDER_DEFAULT_MODELS = {
    "heuristic": "heuristic",
    "openai": "gpt-4o-mini",
    "groq": "llama-3.3-70b-versatile",
    "ollama": "llama3.1",
}


def _normalize_base_url(url: str, *, ensure_v1: bool = False) -> str:
    cleaned = url.strip().rstrip("/")
    if ensure_v1 and cleaned and not cleaned.endswith("/v1"):
        cleaned = f"{cleaned}/v1"
    return cleaned


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILES,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---- App -------------------------------------------------------------
    app_name: str = "NightOwl"
    environment: str = "development"
    api_prefix: str = "/api"
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"]
    )

    # ---- Storage ---------------------------------------------------------
    database_url: str = "sqlite:///./nightowl.db"
    redis_url: str = "redis://localhost:6379/0"
    sql_echo: bool = False

    # ---- Reasoning -------------------------------------------------------
    llm_provider: str = ""  # "" -> auto ("groq"/"openai" if key configured else "heuristic")
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: str = ""
    groq_api_key: str = ""
    ollama_base_url: str = "http://127.0.0.1:11434/v1"
    ollama_api_key: str = ""
    llm_timeout_seconds: float = 30.0
    llm_max_calls_per_workflow: int = 8
    embedding_dim: int = 384

    # ---- Autonomy --------------------------------------------------------
    autonomy_ceiling: str = C.AUTONOMY_CONDITIONAL
    kill_switch: bool = False
    require_approval_for_high_risk: bool = True

    # ---- Demo identity ---------------------------------------------------
    demo_user_name: str = "Avery Chen"
    demo_user_email: str = "avery@northwind.dev"
    demo_timezone: str = "America/New_York"
    working_hours_start: str = "09:00"
    working_hours_end: str = "18:00"

    # ---- Integrations ----------------------------------------------------
    integration_mode: str = "mock"  # mock | live
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://127.0.0.1:8000/api/auth/google/callback"
    frontend_url: str = "http://localhost:5173"
    gmail_sync_query: str = "in:inbox category:primary is:unread newer_than:3d -from:noreply -from:no-reply"
    gmail_sync_incremental: bool = True
    gmail_sync_interval_minutes: int = 15
    llm_pre_filter: bool = True
    slack_client_id: str = ""
    slack_client_secret: str = ""
    slack_bot_token: str = ""
    slack_user_token: str = ""
    slack_app_token: str = ""
    slack_signing_secret: str = ""
    slack_sync_channels: list[str] = Field(default_factory=list)
    github_token: str = ""
    github_repos: list[str] = Field(default_factory=list)
    github_webhook_secret: str = ""

    # ---- Runtime ---------------------------------------------------------
    workflow_runtime: str = "db"  # db | temporal
    workflow_max_steps: int = 40
    workflow_step_timeout_seconds: int = 120

    # ---- Crypto ----------------------------------------------------------
    # Used to encrypt refresh tokens at rest. Set in production.
    token_encryption_key: str = "dev-only-insecure-key-change-me"

    @field_validator("cors_origins", "slack_sync_channels", "github_repos", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _normalize_provider(cls, value: object) -> str:
        return str(value or "").strip().lower()

    @model_validator(mode="after")
    def _auto_detect_llm_provider(self) -> "Settings":
        if not self.llm_provider:
            if self.groq_api_key.strip():
                self.llm_provider = "groq"
            elif self.llm_api_key.strip():
                self.llm_provider = "openai"
            else:
                self.llm_provider = "heuristic"
        return self

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")

    @property
    def resolved_llm_base_url(self) -> str:
        provider = self.llm_provider
        if self.llm_base_url.strip():
            return _normalize_base_url(
                self.llm_base_url, ensure_v1=(provider == "ollama")
            )
        if provider == "ollama":
            return _normalize_base_url(self.ollama_base_url, ensure_v1=True)
        return PROVIDER_DEFAULT_BASE_URLS.get(provider, PROVIDER_DEFAULT_BASE_URLS["openai"])

    @property
    def resolved_llm_model(self) -> str:
        if self.llm_model.strip():
            return self.llm_model.strip()
        return PROVIDER_DEFAULT_MODELS.get(self.llm_provider, "gpt-4o-mini")

    @property
    def resolved_llm_api_key(self) -> str:
        provider = self.llm_provider
        if provider == "groq":
            return (self.groq_api_key or self.llm_api_key).strip()
        if provider == "ollama":
            return (self.ollama_api_key or self.llm_api_key).strip()
        return self.llm_api_key.strip()

    @property
    def llm_enabled(self) -> bool:
        provider = self.llm_provider
        if provider == "heuristic":
            return False
        if provider == "ollama":
            return bool(self.resolved_llm_base_url)
        if provider in ("groq", "openai"):
            return bool(self.resolved_llm_api_key)
        return bool(self.resolved_llm_base_url and self.resolved_llm_api_key)

    def reload_integration_env(self) -> None:
        """Refresh unpinned integration credentials from .env files without restarting uvicorn."""
        merged: dict[str, str] = {}
        for path in _ENV_FILES:
            p = Path(path)
            if p.is_file():
                for k, v in dotenv_values(p).items():
                    if k and v is not None:
                        merged[k.upper()] = str(v)

        for field_name in (
            "integration_mode",
            "llm_provider",
            "llm_model",
            "groq_api_key",
            "llm_api_key",
            "slack_client_id",
            "slack_client_secret",
            "slack_bot_token",
            "slack_user_token",
            "slack_app_token",
            "slack_signing_secret",
            "slack_sync_channels",
            "github_token",
            "github_repos",
            "github_webhook_secret",
        ):
            env_key = field_name.upper()
            if env_key in os.environ or env_key not in merged:
                continue
            raw_val = merged[env_key].strip()
            if field_name in ("slack_sync_channels", "github_repos"):
                setattr(self, field_name, [part.strip() for part in raw_val.split(",") if part.strip()])
            else:
                setattr(self, field_name, raw_val)
        if "LLM_PROVIDER" not in os.environ and "LLM_PROVIDER" not in merged:
            if self.groq_api_key.strip():
                self.llm_provider = "groq"
            elif self.llm_api_key.strip():
                self.llm_provider = "openai"


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()

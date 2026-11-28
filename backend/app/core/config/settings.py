"""Typed application settings.

Every value has a safe default so the project runs with zero configuration in
mock/heuristic mode. `DATABASE_URL` is the only setting that changes the
deployment shape in practice.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core import constants as C


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", ".env.local"),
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
    llm_provider: str = "heuristic"  # heuristic | openai
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_api_key: str = ""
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
    slack_client_id: str = ""
    slack_client_secret: str = ""
    github_token: str = ""

    # ---- Runtime ---------------------------------------------------------
    workflow_runtime: str = "db"  # db | temporal
    workflow_max_steps: int = 40
    workflow_step_timeout_seconds: int = 120

    # ---- Crypto ----------------------------------------------------------
    # Used to encrypt refresh tokens at rest. Set in production.
    token_encryption_key: str = "dev-only-insecure-key-change-me"

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")

    @property
    def llm_enabled(self) -> bool:
        return self.llm_provider != "heuristic" and bool(self.llm_api_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()

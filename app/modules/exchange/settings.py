"""Module settings from environment variables (prefix ``SCM_EXCHANGE_``)."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class ExchangeSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SCM_EXCHANGE_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # Largest package accepted for import, in MB. The unpacked content may be at most
    # four times this (zip-bomb guard).
    max_package_mb: int = 200

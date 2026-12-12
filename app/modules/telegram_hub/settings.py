"""Telegram hub settings (prefix ``SCM_TELEGRAM_``). The bot token and username are the
notifications module's (``SCM_NOTIFY_TELEGRAM_BOT_TOKEN`` / ``_BOT_USERNAME``): one bot,
one ``getUpdates`` consumer."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class HubSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SCM_TELEGRAM_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # Incoming files larger than this are not downloaded (the Bot API limit is 20 MB).
    max_media_mb: int = Field(default=10, ge=1, le=20)
    # Outgoing photo/document size limit (the Bot API limit is 50 MB).
    max_upload_mb: int = Field(default=20, ge=1, le=50)
    # Rate limits (below Telegram's ~30 messages/s overall, ~20/min per group).
    per_second: int = Field(default=25, ge=1, le=30)
    per_group_minute: int = Field(default=18, ge=1, le=20)
    # Messages per job run (broadcast recipients, replies, posts).
    batch: int = Field(default=200, ge=1, le=5000)
    max_attempts: int = Field(default=6, ge=1, le=50)
    link_code_hours: int = Field(default=72, ge=1, le=720)
    timeout_seconds: float = Field(default=20.0, gt=0, le=120)


@lru_cache
def hub_settings() -> HubSettings:
    return HubSettings()

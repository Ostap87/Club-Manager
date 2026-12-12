"""Module settings from environment variables (prefix ``SCM_MAIL_``)."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class MailEnv(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SCM_MAIL_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # First sync of a mailbox: only messages of the last N days, at most M per folder.
    initial_days: int = Field(default=90, ge=1, le=3650)
    initial_max: int = Field(default=500, ge=10, le=10000)
    # Minutes between runs of the ``mail.sync`` job (2-30).
    sync_minutes: int = Field(default=3, ge=2, le=30)
    # Messages per folder fetched in one run, and bodies prefetched in the background.
    batch: int = Field(default=200, ge=10, le=2000)
    prefetch_bodies: int = Field(default=20, ge=0, le=500)
    # Largest message downloaded in full, and largest outgoing message (with attachments).
    max_message_mb: int = Field(default=25, ge=1, le=200)
    max_send_mb: int = Field(default=20, ge=1, le=100)
    # Local cache: bodies and downloaded attachments of messages older than N days are
    # dropped by the daily ``mail.cleanup`` job and downloaded again on demand (0 = keep).
    cache_days: int = Field(default=365, ge=0, le=36500)
    timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    max_attempts: int = Field(default=6, ge=1, le=50)
    # Development / tests only (ignored when SCM_ENV=prod): an in-memory mail server with
    # sample messages replaces IMAP/SMTP, so the module can be tried without a mailbox.
    fake_server: bool = False


@lru_cache
def mail_env() -> MailEnv:
    return MailEnv()

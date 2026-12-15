"""Module settings, from environment variables only (prefix ``SCM_NOTIFY_``).

Secrets (bot token, SMTP password) live only here: never in the database, the UI, the
audit log or the application log. Per-club destinations (chat ids, addresses) are data.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class NotifySettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SCM_NOTIFY_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    telegram_bot_token: SecretStr | None = None
    # Bot username (without @) for the "open the bot" link when linking a user.
    telegram_bot_username: str | None = None
    telegram_api_url: str = "https://api.telegram.org"

    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str | None = None
    smtp_tls: Literal["starttls", "ssl", "none"] = "starttls"
    smtp_timeout: int = 20

    # Base URL of the app (e.g. https://club.example.com) for links in messages.
    public_url: str | None = None
    # Dry run: Telegram and e-mail deliveries go to the app log instead. Unset = on when
    # SCM_ENV is dev or test, off in prod.
    dry_run: bool | None = None
    max_attempts: int = 5
    batch_size: int = 50
    # Personal cabinets: nothing goes to Telegram or e-mail between these two times by
    # the club's own clock (its time zone is a club option; SCM_TIMEZONE is only the
    # default); queued notices wait. At most this many per account per day
    # and channel; the rest stay in the application only.
    quiet_from: str = "21:00"
    quiet_until: str = "08:00"
    cabinet_daily_cap: int = 10

    @field_validator("quiet_from", "quiet_until", mode="after")
    @classmethod
    def _hhmm(cls, v: str) -> str:
        hours, _, minutes = v.strip().partition(":")
        if not (hours.isdigit() and minutes.isdigit()):
            raise ValueError("expected HH:MM")
        h, m = int(hours), int(minutes)
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise ValueError("expected HH:MM")
        return f"{h:02d}:{m:02d}"

    @field_validator("smtp_tls", mode="before")
    @classmethod
    def _tls_alias(cls, v: object) -> object:
        aliases = {"true": "starttls", "1": "starttls", "false": "none", "0": "none"}
        return aliases.get(str(v).strip().lower(), v) if v is not None else v

    @field_validator("public_url", mode="after")
    @classmethod
    def _strip_slash(cls, v: str | None) -> str | None:
        return v.rstrip("/") if v else None

    @property
    def token(self) -> str | None:
        return self.telegram_bot_token.get_secret_value() if self.telegram_bot_token else None

    @property
    def telegram_configured(self) -> bool:
        return bool(self.token)

    @property
    def smtp_configured(self) -> bool:
        return bool(self.smtp_host and self.smtp_from)

    def is_dry_run(self, env: str) -> bool:
        return self.dry_run if self.dry_run is not None else env in ("dev", "test")


@lru_cache
def get_notify_settings() -> NotifySettings:
    return NotifySettings()

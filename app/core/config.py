"""Application settings, loaded exclusively from environment variables (prefix ``SCM_``)."""

from __future__ import annotations

import contextlib
import secrets
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

DEFAULT_MODULES = [
    "app.modules.dashboard",
    "app.modules.athletes",
    "app.modules.reports",
    "app.modules.sport",
    "app.modules.regalia",
    "app.modules.competitions",
    "app.modules.insurance",
    "app.modules.attendance",
    "app.modules.membership",
    "app.modules.medical",
    "app.modules.profiles",
    "app.modules.notifications",
    "app.modules.exchange",
    "app.modules.teams",
    "app.modules.helpers",
    "app.modules.mail",
    "app.modules.storage_monitor",
    "app.modules.cloud",
    "app.modules.telegram_hub",
    "app.modules.clubinfo",
    "app.modules.restrictions",
    "app.modules.groups",
    "app.modules.absence",
    "app.modules.tags",
    "app.modules.shop",
    "app.modules.portal",
    "app.modules.family",
    "app.modules.messages",
    "app.modules.broadcast",
    "app.modules.polls",
    "app.modules.lessons",
    "app.modules.trials",
    "app.modules.private_training",
    "app.modules.summary",
    "app.modules.expenses",
    "app.modules.myteam",
    "app.modules.admin_contact",
    "app.modules.equipment",
    "app.modules.today",
    "app.modules.attention",
]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SCM_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    env: Literal["dev", "test", "prod"] = "prod"
    data_dir: Path = Path("data")
    database_url: str | None = None
    secret_key: str | None = None

    # Comma-separated list of installed modules (dotted import paths). Modules not
    # listed here are not mounted at all: no routes, no navigation, no API.
    modules: Annotated[list[str], NoDecode] = Field(default_factory=lambda: list(DEFAULT_MODULES))

    default_locale: str = "uk"
    timezone: str = "Europe/Kyiv"
    phone_default_region: str = "UA"
    currency: str = "UAH"

    # Security
    cookie_secure: bool | None = None  # defaults to True unless env is dev/test
    session_ttl_hours: int = 12
    password_min_length: int = 12
    login_max_attempts: int = 5
    login_lockout_minutes: int = 15
    # New browsers one account may sign in from in a day (``app.core.auth.devices``). The
    # next one is refused until the day is over; a browser the account knows always works.
    new_devices_per_day: int = Field(default=10, ge=1)
    # Guided tours start by themselves the first time a user opens a page. False: only
    # from the help button.
    tours_auto: bool = True
    # The name under the icon on a phone's home screen. Empty: the club's name when the
    # installation has one club, else the name of the application.
    app_name: str | None = None
    # How long an invitation link works.
    invite_hours: int = 72
    # Password reset by e-mail: how long a link works, and how many links one account and
    # one network address may ask for in an hour (beyond that nothing is sent).
    password_reset_minutes: int = Field(default=30, ge=5, le=1440)
    password_reset_per_account: int = Field(default=3, ge=1)
    password_reset_per_ip: int = Field(default=10, ge=1)
    # The address people open the application at (https://club.example.com). Used in
    # links given to other people; empty: the address of the current request.
    public_url: str | None = None
    # The description of the JSON API (/api/docs, /api/v1/openapi.json). Unset: everywhere
    # except production. The API itself works either way.
    api_docs_enabled: bool | None = None
    # When true, an admin without 2FA must set it up right after the password step.
    require_2fa_for_admins: bool = False

    # How many requests are worked on at the same moment; the others wait their turn. Python
    # runs one thread at a time, so more of them only get in each other's way: with 40 (the
    # default of the web framework) fifty pages at once took up to half as long again. Fewer
    # than 16 are a little faster still, but a page that waits for a mail server holds its
    # thread meanwhile, and the door must not wait for it.
    request_threads: int = Field(default=16, ge=2, le=100)

    # Uploads
    max_upload_mb: int = 15

    # Backups
    backup_enabled: bool = True
    backup_cron_hour: int = 3
    backup_retention_count: int = 14

    # Storage space monitoring: warn admins when less than this share of the disk of
    # data/ is free; refuse new uploads below the hard minimum (0 turns the guard off).
    storage_warn_percent: float = Field(default=15.0, ge=0, le=100)
    storage_min_free_mb: int = Field(default=1024, ge=0)

    @field_validator("modules", mode="before")
    @classmethod
    def _split_modules(cls, v: object) -> object:
        if isinstance(v, str):
            return [m.strip() for m in v.split(",") if m.strip()]
        return v

    @property
    def db_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{(self.data_dir / 'scm.db').as_posix()}"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def secure_cookies(self) -> bool:
        if self.cookie_secure is not None:
            return self.cookie_secure
        return self.env == "prod"

    @property
    def api_docs(self) -> bool:
        if self.api_docs_enabled is not None:
            return self.api_docs_enabled
        return self.env != "prod"

    def resolved_secret_key(self) -> str:
        """Return the secret key; if unset, generate one once and persist it under data/."""
        if self.secret_key:
            return self.secret_key
        path = self.data_dir / ".secret_key"
        if path.exists():
            return path.read_text(encoding="utf-8").strip()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        key = secrets.token_urlsafe(48)
        path.write_text(key, encoding="utf-8")
        with contextlib.suppress(OSError):  # e.g. Windows
            path.chmod(0o600)
        return key

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.uploads_dir, self.backups_dir):
            d.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()

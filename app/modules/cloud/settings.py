"""Module settings from environment variables (prefix ``SCM_CLOUD_``)."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class CloudEnv(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SCM_CLOUD_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # Your own Google Cloud OAuth client of type "TVs and Limited Input devices".
    google_client_id: str = ""
    google_client_secret: str = ""
    # Optional: the cloud encryption key saved from the page ``/admin/cloud/key`` or printed
    # by ``python -m app.modules.cloud key-export``. When empty, the key is derived
    # from the app secret key. Needed on a new installation to read old encrypted copies.
    encryption_key: str = ""
    # Objects uploaded per run of the ``cloud.sync`` job and the attempts before "error".
    sync_batch: int = Field(default=50, ge=1, le=1000)
    max_attempts: int = Field(default=8, ge=1, le=50)
    http_timeout_seconds: float = Field(default=60.0, gt=0)

    @property
    def google_configured(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

"""Cloud module tables. Not ``BusinessModel``: tokens must never reach the field-level
audit log, and objects change too often for it; important actions are audited explicitly
(see ``service.py``)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    and_,
    func,
    or_,
)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql.elements import ColumnElement

from app.core.db import Base, IdMixin, TimestampMixin


class AccountStatus(StrEnum):
    CONNECTING = "connecting"  # device flow started, waiting for the user's approval
    CONNECTED = "connected"
    REAUTH = "reauth"  # tokens revoked/expired or unreadable: connect again
    ERROR = "error"  # the last connect attempt failed


# Area of the backup zips, and the code of a copy that ``cloud.verify`` did not find in the
# cloud (the file being gone here too).
BACKUPS_AREA = "backups"
REMOTE_MISSING = "remote_missing"


class ObjectStatus(StrEnum):
    QUEUED = "queued"
    UPLOADING = "uploading"
    UPLOADED = "uploaded"
    ERROR = "error"
    DELETE_PENDING = "delete_pending"  # mirror deletions: remove the cloud copy
    DELETED = "deleted"


class AreaMode(StrEnum):
    OFF = "off"
    MANUAL = "manual"
    AUTO = "auto"


class BackupMode(StrEnum):
    OFF = "off"
    LATEST = "latest"
    ALL = "all"


class CloudAccount(IdMixin, TimestampMixin, Base):
    """The cloud connection of a club (one per club)."""

    __tablename__ = "cloud_account"

    club_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("club.id", ondelete="CASCADE"), unique=True
    )
    provider: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16))
    # Fernet-sealed JSON with the access and refresh tokens (never logged or returned).
    token_blob: Mapped[str | None] = mapped_column(Text, nullable=True)
    account_email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    connected_by: Mapped[str | None] = mapped_column(String(26), nullable=True)
    connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Device flow in progress (the device code is sealed like the tokens).
    device_code_blob: Mapped[str | None] = mapped_column(Text, nullable=True)
    user_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    verification_url: Mapped[str | None] = mapped_column(String(200), nullable=True)
    device_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    poll_interval: Mapped[int] = mapped_column(Integer, default=5)
    folder_ids: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    quota_used: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    quota_total: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    quota_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(64), nullable=True)  # a code


class CloudObject(IdMixin, TimestampMixin, Base):
    """The cloud copy of one stored file (or backup zip)."""

    __tablename__ = "cloud_object"
    __table_args__ = (
        UniqueConstraint("club_id", "storage_key", name="uq_cloud_object_club_key"),
        Index("ix_cloud_object_status_next", "status", "next_attempt_at"),
        Index("ix_cloud_object_club_area", "club_id", "area"),
    )

    club_id: Mapped[str] = mapped_column(String(26), ForeignKey("club.id", ondelete="CASCADE"))
    # Upload key ``<club>/<area>/<id>.<ext>``, or ``backups/<name>.zip`` for backups.
    storage_key: Mapped[str] = mapped_column(String(255))
    area: Mapped[str] = mapped_column(String(32))
    remote_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)  # of the local file
    encrypted: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16), default=ObjectStatus.QUEUED.value)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(64), nullable=True)  # a code, no PII
    uploaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    requested_by: Mapped[str | None] = mapped_column(String(26), nullable=True)
    restore_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    local_deleted: Mapped[bool] = mapped_column(Boolean, default=False)

    @hybrid_property
    def delete_failed(self) -> bool:
        """The error is of a deletion of the cloud copy, not of an upload. Nothing extra is
        stored: only a deletion fails with a copy in the cloud (``remote_id``) of a file
        that was deleted here on purpose, or of a backup (its retention)."""
        return (
            self.status == ObjectStatus.ERROR
            and self.remote_id is not None
            and self.last_error != REMOTE_MISSING
            and (self.local_deleted or self.area == BACKUPS_AREA)
        )

    @delete_failed.inplace.expression
    @classmethod
    def _delete_failed_sql(cls) -> ColumnElement[bool]:
        return and_(
            cls.status == ObjectStatus.ERROR.value,
            cls.remote_id.is_not(None),
            func.coalesce(cls.last_error, "") != REMOTE_MISSING,
            or_(cls.local_deleted.is_(True), cls.area == BACKUPS_AREA),
        )


class CloudSettings(IdMixin, TimestampMixin, Base):
    """Per-club choices: what is uploaded, encrypted, mirrored."""

    __tablename__ = "cloud_settings"

    club_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("club.id", ondelete="CASCADE"), unique=True
    )
    # {area: {"mode": "off|manual|auto", "encrypt": bool}}
    areas: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    mirror_deletions: Mapped[bool] = mapped_column(Boolean, default=False)
    backups_mode: Mapped[str] = mapped_column(String(8), default=BackupMode.OFF.value)
    backups_keep: Mapped[int] = mapped_column(Integer, default=7)

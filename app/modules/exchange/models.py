"""Exchange module tables: installation id, import links, presets, uploads, history."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel, IdMixin, utcnow


class Installation(IdMixin, Base):
    """This installation's stable id (one row, created on first use). Not tenant-scoped:
    one installation may hold several clubs, the id names the installation."""

    __tablename__ = "exchange_installation"

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ExchangeLink(BusinessModel, Base):
    """An athlete imported from another installation: a second package from the same
    source updates this athlete instead of creating a duplicate."""

    __tablename__ = "exchange_link"
    __table_args__ = (
        Index(
            "ux_exchange_link_source",
            "club_id",
            "source_installation_id",
            "source_athlete_id",
            unique=True,
        ),
    )

    source_installation_id: Mapped[str] = mapped_column(String(26))
    source_athlete_id: Mapped[str] = mapped_column(String(26))
    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ExportPreset(BusinessModel, Base):
    """A user's saved choice of fields and file categories."""

    __tablename__ = "exchange_preset"

    user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(80))
    columns: Mapped[list[str]] = mapped_column(JSON, default=list)
    file_categories: Mapped[list[str]] = mapped_column(JSON, default=list)


class PendingUpload(Base):
    """An uploaded package between preview and commit. The decrypted content lives in
    ``data/exchange/pending/<id>`` encrypted with a key derived from the token, which only
    the uploader holds; the row stores the token's hash, never the token.

    An import that stopped half way leaves the package parked: ``done`` tells which of
    its rows went through, so that the same import can be started again."""

    __tablename__ = "exchange_upload"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256(token)
    club_id: Mapped[str] = mapped_column(String(26), ForeignKey("club.id", ondelete="CASCADE"))
    user_id: Mapped[str] = mapped_column(String(26), ForeignKey("user.id", ondelete="CASCADE"))
    file_name: Mapped[str] = mapped_column(String(200))
    size: Mapped[int] = mapped_column(Integer)
    encrypted: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # {id of the row in the package: "created" | "updated" | "proposed"}: the rows an
    # import of this package has stored, each written in the row's own transaction.
    done: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)


class ImportRecord(BusinessModel, Base):
    """Import history shown in the admin tab (counts only, no personal values). One
    record per parked package, however many attempts its import took and however many
    requests ran it at once: the unique index refuses a second one."""

    __tablename__ = "exchange_import"
    __table_args__ = (Index("ux_exchange_import_upload", "upload_id", unique=True),)

    # The package that was imported (``PendingUpload.id``: the hash of its token);
    # empty for the imports recorded before packages were remembered.
    upload_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    source_installation_id: Mapped[str] = mapped_column(String(26))
    source_name: Mapped[str] = mapped_column(String(200))
    exporter_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    file_name: Mapped[str] = mapped_column(String(200))
    encrypted: Mapped[bool] = mapped_column(default=False)
    counts: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

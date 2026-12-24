"""Personal cabinet: which user account belongs to which athlete. An athlete from 15 has
an account of their own; before that (and until 18) a parent's account is linked to the
child. A link is ended, not deleted."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel

LIVE_SELF_SQL = "relation = 'self' AND ended_at IS NULL AND deleted_at IS NULL"


class PortalLink(BusinessModel, Base):
    __tablename__ = "portal_link"
    __table_args__ = (
        Index(
            "ux_portal_link_live",
            "user_id",
            "athlete_id",
            unique=True,
            sqlite_where=text("ended_at IS NULL AND deleted_at IS NULL"),
            postgresql_where=text("ended_at IS NULL AND deleted_at IS NULL"),
        ),
        # An athlete has one own account at most (the service says so in words first).
        Index(
            "ux_portal_link_self",
            "athlete_id",
            unique=True,
            sqlite_where=text(LIVE_SELF_SQL),
            postgresql_where=text(LIVE_SELF_SQL),
        ),
    )

    user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    # self: the athlete's own account; parent: a parent or guardian of a minor.
    relation: Mapped[str] = mapped_column(String(8), default="self")
    # Set when the access is taken away; the row stays.
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


PENDING, ACCEPTED, DECLINED, WITHDRAWN = "pending", "accepted", "declined", "withdrawn"
PENDING_SQL = "status = 'pending' AND deleted_at IS NULL"


class DocumentUpload(BusinessModel):
    """The columns of a photo or a PDF of a document that a cabinet sent and the staff has
    not looked at yet (``uploads.py``). Each module that takes such photos has a table of
    its own, with the link to the record it became and a unique index over the waiting
    ones (``PENDING_SQL``): one per athlete. A declined or withdrawn one loses its file."""

    __abstract__ = True
    __audit_private__ = frozenset({"file_key", "decision_note"})

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    file_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(String(12), default=PENDING)
    # Kept as written: the account may be renamed or removed later.
    author_name: Mapped[str] = mapped_column(String(200), default="")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(String(300), nullable=True)

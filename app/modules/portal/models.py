"""Personal cabinet: which user account belongs to which athlete. An athlete from 15 has
an account of their own; before that (and until 18) a parent's account is linked to the
child. A link is ended, not deleted."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel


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

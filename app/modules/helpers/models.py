"""Helpers ("Помічники"): a private, per-user list of people who help a coach or the club
(competition organisation, transport, purchases, media...), and the shares through which
the owner of a list lets other users of the club see (or also edit) it.

Every row belongs to the user who created the list (``owner_user_id``) within a club.
Nobody else, admins included, sees a list unless the owner shared it (see
:mod:`app.modules.helpers.service`).
"""

from __future__ import annotations

from enum import StrEnum

from sqlalchemy import JSON, Boolean, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel


class HelperArea(StrEnum):
    """Stable codes of the areas a helper covers; labels live in ``helpers.area.*``."""

    COMPETITIONS = "competitions"
    TRANSPORT = "transport"
    PURCHASES = "purchases"
    ORDERS = "orders"
    MEDIA = "media"
    FINANCE = "finance"
    OTHER = "other"


class ShareLevel(StrEnum):
    READ = "read"
    WRITE = "write"


class Helper(BusinessModel, Base):
    __tablename__ = "helper"
    __table_args__ = (Index("ix_helper_club_owner", "club_id", "owner_user_id"),)
    # The whole entry is private to the list: the generic audit trail (visible to the
    # club admins) records only that these fields changed, never their values.
    __audit_exclude__ = frozenset(
        {"first_name", "last_name", "athlete_id", "areas", "phone", "telegram", "email", "notes"}
    )

    owner_user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str | None] = mapped_column(String(100))
    phone: Mapped[str | None] = mapped_column(String(32))
    telegram: Mapped[str | None] = mapped_column(String(32))
    email: Mapped[str | None] = mapped_column(String(254))
    areas: Mapped[list[str]] = mapped_column(JSON, default=list)
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    athlete_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="SET NULL"), index=True
    )

    @property
    def full_name(self) -> str:
        return " ".join(p for p in (self.last_name, self.first_name) if p)

    @property
    def initials(self) -> str:
        return ((self.first_name or "")[:1] + (self.last_name or "")[:1]).upper()


class HelperShare(BusinessModel, Base):
    """The owner's whole list shared with one user of the same club. Revoking soft-deletes
    the row; sharing again with the same user revives it."""

    __tablename__ = "helper_share"
    __table_args__ = (UniqueConstraint("club_id", "owner_user_id", "grantee_user_id"),)

    owner_user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    grantee_user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    level: Mapped[str] = mapped_column(String(16), default=ShareLevel.READ.value)

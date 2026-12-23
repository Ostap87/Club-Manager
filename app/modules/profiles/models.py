"""Profiles module tables: a generic user profile and the coach assignment history."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import JSON, Column, Date, DateTime, ForeignKey, Index, String, Table, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, BusinessModel
from app.modules.athletes.models import Discipline, MemberClub


class UserProfile(BusinessModel, Base):
    """Personal page of any user (admin, coach; later athletes and non-athlete members).

    Deliberately generic: nothing coach-specific lives here (see :class:`CoachAssignment`).
    One profile per user; ``club_id`` is the club the profile was created in.
    """

    __tablename__ = "user_profile"
    __audit_exclude__ = frozenset({"photo_thumb_key"})
    # The log says that these changed, never their values. ``contact_ways`` holds kinds of
    # contact only ("viber"), no number or address.
    __audit_private__ = frozenset(
        {"phone", "public_email", "birth_date", "telegram_username", "bio", "hobbies"}
    )

    user_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="CASCADE"), unique=True
    )
    photo_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    photo_thumb_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    bio: Mapped[str | None] = mapped_column(Text, nullable=True)
    hobbies: Mapped[str | None] = mapped_column(String(500), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)  # E.164
    public_email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    birth_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Up to three ways to reach the person, the best first (app/core/contact_ways.py).
    contact_ways: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    telegram_username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # When the coach read what families will see and agreed; empty: they see the name alone.
    shown_to_families_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


coach_assignment_discipline = Table(
    "coach_assignment_discipline",
    Base.metadata,
    Column(
        "assignment_id",
        String(26),
        ForeignKey("coach_assignment.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "discipline_id",
        String(26),
        ForeignKey("discipline.id", ondelete="RESTRICT"),
        primary_key=True,
        index=True,
    ),
)


class CoachAssignment(BusinessModel, Base):
    """A period during which a user coaches at a member club (history, not a flag).

    Current coaches are those with ``since <= today`` and ``until`` empty or not passed.
    An assignment without disciplines covers every discipline of the member club. This is
    the public coach card; which athletes a coach may *see* is still decided by the
    athletes module (member club coaches).
    """

    __tablename__ = "coach_assignment"
    __table_args__ = (Index("ix_coach_assignment_user_until", "user_id", "until"),)

    user_id: Mapped[str] = mapped_column(String(26), ForeignKey("user.id", ondelete="CASCADE"))
    member_club_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("member_club.id", ondelete="CASCADE"), index=True
    )
    # Free-text training groups, e.g. "Діти 7-10" or "Дорослі BJJ Gi вечір".
    groups: Mapped[list[str]] = mapped_column(JSON, default=list)
    since: Mapped[date] = mapped_column(Date)
    until: Mapped[date | None] = mapped_column(Date, nullable=True)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)

    member_club: Mapped[MemberClub] = relationship(lazy="selectin")
    disciplines: Mapped[list[Discipline]] = relationship(
        secondary=coach_assignment_discipline, lazy="selectin", order_by="Discipline.sort_order"
    )

    def is_current(self, today: date) -> bool:
        return self.since <= today and (self.until is None or self.until >= today)

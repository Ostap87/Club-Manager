"""Attendance tables: training sessions and per-athlete marks."""

from __future__ import annotations

from datetime import date, time
from enum import StrEnum

from sqlalchemy import Date, ForeignKey, Index, String, Time, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, BusinessModel


class MarkStatus(StrEnum):
    PRESENT = "present"
    ABSENT = "absent"
    EXCUSED = "excused"


class AttendanceSession(BusinessModel, Base):
    """One training of a member club on a date (optionally per discipline and start time)."""

    __tablename__ = "attendance_session"
    # The core audit serialiser handles date/datetime but not ``time``; the start time is
    # recorded as "HH:MM" by AttendanceService.apply instead (it is set on creation only).
    __audit_exclude__ = frozenset({"start_time"})
    __table_args__ = (
        Index("ix_attendance_session_club_date", "club_id", "held_on"),
        Index("ix_attendance_session_member_club_date", "member_club_id", "held_on"),
    )

    member_club_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("member_club.id", ondelete="CASCADE")
    )
    held_on: Mapped[date] = mapped_column(Date)
    discipline_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("discipline.id", ondelete="SET NULL"), nullable=True
    )
    start_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    coach_user_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Where the roster came from, "<key>:<value>" of an ``attendance.roster_source``
    # (a training group); None: the athletes of the member club.
    source: Mapped[str | None] = mapped_column(String(64), nullable=True)

    marks: Mapped[list[AttendanceMark]] = relationship(
        back_populates="session", cascade="all, delete-orphan", lazy="selectin"
    )


class AttendanceMark(BusinessModel, Base):
    """Status of one athlete in one session. Individual mark rows are not audited by the
    generic hook (a session easily has 30 of them); the service writes one field-level
    audit entry per save instead (``marks.<athlete_id>: [before, after]``)."""

    __tablename__ = "attendance_mark"
    __audited__ = False
    __table_args__ = (
        UniqueConstraint("session_id", "athlete_id"),
        Index("ix_attendance_mark_athlete_status", "athlete_id", "status"),
    )

    session_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("attendance_session.id", ondelete="CASCADE")
    )
    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE")
    )
    status: Mapped[str] = mapped_column(String(16), default=MarkStatus.PRESENT.value)
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)

    session: Mapped[AttendanceSession] = relationship(back_populates="marks")

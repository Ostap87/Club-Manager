"""Attendance tables: training sessions and per-athlete marks; the athletes' personal
attendance codes (QR) and the entrance devices that scan them."""

from __future__ import annotations

from datetime import date, datetime, time
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Time,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, BusinessModel, utcnow

# ``AttendanceMark.source`` of a mark written by a scan of the athlete's QR code.
MARK_SOURCE_QR = "qr"

# Which sheets the unique indexes of a group's training cover: the live ones, except those
# doubled before the indexes came (``AttendanceSession.twin``).
_ONE_SHEET = "deleted_at IS NULL AND source IS NOT NULL AND NOT twin"


class MarkStatus(StrEnum):
    PRESENT = "present"
    ABSENT = "absent"
    EXCUSED = "excused"


class AttendanceSession(BusinessModel, Base):
    """One training of a member club on a date (optionally per discipline and start time)."""

    __tablename__ = "attendance_session"
    # The core audit serialiser handles date/datetime but not ``time``; the start time is
    # recorded as "HH:MM" by AttendanceService.apply instead (it is set on creation only).
    # ``twin`` is the program's own note about the record, not something a person changes.
    __audit_exclude__ = frozenset({"start_time", "twin"})
    __table_args__ = (
        Index("ix_attendance_session_club_date", "club_id", "held_on"),
        Index("ix_attendance_session_member_club_date", "member_club_id", "held_on"),
        # One live sheet per training of a group: its day and hour at its member club.
        # The service looks for the sheet under a lock before it starts one; this is the
        # second line, for whatever gets past the lock. Two indexes, because a sheet
        # saved without an hour has NULL there, and NULLs never equal each other.
        Index(
            "uq_attendance_session_training",
            "club_id",
            "member_club_id",
            "source",
            "held_on",
            "start_time",
            unique=True,
            sqlite_where=text(f"{_ONE_SHEET} AND start_time IS NOT NULL"),
            postgresql_where=text(f"{_ONE_SHEET} AND start_time IS NOT NULL"),
        ),
        Index(
            "uq_attendance_session_training_no_hour",
            "club_id",
            "member_club_id",
            "source",
            "held_on",
            unique=True,
            sqlite_where=text(f"{_ONE_SHEET} AND start_time IS NULL"),
            postgresql_where=text(f"{_ONE_SHEET} AND start_time IS NULL"),
        ),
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
    # There were two live sheets of this training when the unique indexes came
    # (attendance_0005), and this is not the one the indexes took: it stays as it is,
    # outside them, until an administrator has left one sheet (``settle_twins``).
    twin: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())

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
    # How the mark got here: None, the coach's sheet; "qr", a scan at an entrance device.
    # A mark the coach changes afterwards is the coach's again.
    source: Mapped[str | None] = mapped_column(String(16), nullable=True)

    session: Mapped[AttendanceSession] = relationship(back_populates="marks")


class AttendanceCode(BusinessModel, Base):
    """The athlete's personal attendance code: what the QR code of the card says. One row
    per athlete; a new code replaces ``token`` in place, so the old one stops working at
    once. The token is a random number that says nothing about the athlete and is never
    written to the audit log."""

    __tablename__ = "attendance_code"
    __audit_exclude__ = frozenset({"token", "last_scan_at", "last_scan"})
    __table_args__ = (UniqueConstraint("athlete_id"), UniqueConstraint("token"))

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE")
    )
    token: Mapped[str] = mapped_column(String(64))
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # When the code was last read and what came of it (``entry_code.remember``): the phone
    # that shows the code asks, says so and folds it. The audit log has the scan itself.
    last_scan_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_scan: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class AttendanceDevice(BusinessModel, Base):
    """An entrance device ("Reception"): a link that opens the scan page of one member
    club without signing in. Only the hash of the link's token is kept, so the link is
    shown once, when it is made. Switched off or deleted, the link is dead at once."""

    __tablename__ = "attendance_device"
    # The hash is a secret of its own kind; the last use changes with every scan.
    __audit_exclude__ = frozenset({"token_hash", "last_used_at"})
    __table_args__ = (UniqueConstraint("token_hash"),)

    member_club_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("member_club.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(80))
    token_hash: Mapped[str] = mapped_column(String(64))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

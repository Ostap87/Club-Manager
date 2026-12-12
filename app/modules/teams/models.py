"""Competition teams (trips): who goes to a tournament, who accompanies them and the
travel plan.

A :class:`Team` belongs to one member club (the club that organises the trip) and may
point at a tournament of the competitions module. Members are athletes (or reserves),
staff are users of the installation or free-text people (parents, drivers), legs are
the logistics timeline. A leg applies to everyone travelling unless people are bound to
it through :class:`TeamLegPerson` (e.g. car 1 vs car 2).
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, BusinessModel, IdMixin


class TeamStatus(StrEnum):
    DRAFT = "draft"
    CONFIRMED = "confirmed"
    TRAVELLING = "travelling"
    FINISHED = "finished"
    CANCELLED = "cancelled"


class MemberRole(StrEnum):
    ATHLETE = "athlete"
    RESERVE = "reserve"


class MemberStatus(StrEnum):
    INVITED = "invited"
    CONFIRMED = "confirmed"
    DECLINED = "declined"
    WITHDRAWN = "withdrawn"


class StaffRole(StrEnum):
    HEAD_COACH = "head_coach"
    COACH = "coach"
    SECOND = "second"
    ESCORT = "escort"
    MEDIC = "medic"
    DRIVER = "driver"
    OTHER = "other"


class LegKind(StrEnum):
    DEPARTURE = "departure"
    TRANSFER = "transfer"
    ACCOMMODATION = "accommodation"
    WEIGH_IN = "weigh_in"
    COMPETITION = "competition"
    RETURN = "return"
    OTHER = "other"


class Transport(StrEnum):
    BUS = "bus"
    CAR = "car"
    TRAIN = "train"
    PLANE = "plane"
    OTHER = "other"
    NONE = "none"


class Team(BusinessModel, Base):
    __tablename__ = "team"
    # Named explicitly: the default ``ix_team_member_club_id`` clashes with the
    # ``club_id`` index of the ``team_member`` table.
    __table_args__ = (Index("ix_team_owner_club", "member_club_id"),)

    name: Mapped[str] = mapped_column(String(200))
    tournament_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("tournament.id", ondelete="SET NULL"), index=True
    )
    # Sports are represented by disciplines in this application (MMA, grappling, BJJ...).
    discipline_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("discipline.id", ondelete="SET NULL"), index=True
    )
    member_club_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("member_club.id", ondelete="SET NULL")
    )
    starts_on: Mapped[date | None] = mapped_column(Date, index=True)
    ends_on: Mapped[date | None] = mapped_column(Date)
    destination: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(16), default=TeamStatus.DRAFT.value, index=True)
    notes: Mapped[str | None] = mapped_column(Text)

    tournament = relationship("Tournament", lazy="joined")
    discipline = relationship("Discipline", lazy="joined")
    member_club = relationship("MemberClub", lazy="joined")


class TeamMember(BusinessModel, Base):
    __tablename__ = "team_member"
    __table_args__ = (
        # One live row per athlete and team; soft-deleted rows may repeat.
        Index(
            "ux_team_member_athlete",
            "team_id",
            "athlete_id",
            unique=True,
            sqlite_where=text("deleted_at IS NULL"),
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    team_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("team.id", ondelete="CASCADE"), index=True
    )
    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(16), default=MemberRole.ATHLETE.value)
    status: Mapped[str] = mapped_column(String(16), default=MemberStatus.INVITED.value)
    discipline_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("discipline.id", ondelete="SET NULL")
    )
    weight_class: Mapped[str | None] = mapped_column(String(60))
    age_category: Mapped[str | None] = mapped_column(String(60))
    travels: Mapped[bool] = mapped_column(Boolean, default=True)
    needs_accommodation: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(String(1000))

    discipline = relationship("Discipline", lazy="joined")


class TeamStaff(BusinessModel, Base):
    __tablename__ = "team_staff"

    team_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("team.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="SET NULL"), index=True
    )
    name: Mapped[str | None] = mapped_column(String(200))  # people without an account
    role: Mapped[str] = mapped_column(String(16), default=StaffRole.COACH.value)
    travels: Mapped[bool] = mapped_column(Boolean, default=True)
    phone: Mapped[str | None] = mapped_column(String(40))
    notes: Mapped[str | None] = mapped_column(String(1000))

    user = relationship("User", lazy="joined")


class TeamLegPerson(IdMixin, Base):
    """Binds a member or a staff person to a leg (exactly one of the two is set)."""

    __tablename__ = "team_leg_person"

    leg_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("team_leg.id", ondelete="CASCADE"), index=True
    )
    member_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("team_member.id", ondelete="CASCADE"), index=True
    )
    staff_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("team_staff.id", ondelete="CASCADE"), index=True
    )


class TeamLeg(BusinessModel, Base):
    __tablename__ = "team_leg"

    team_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("team.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16), default=LegKind.OTHER.value)
    title: Mapped[str] = mapped_column(String(200))
    place: Mapped[str | None] = mapped_column(String(300))
    starts_at: Mapped[datetime | None] = mapped_column(DateTime)  # local time (GARDA_TIMEZONE)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime)
    transport: Mapped[str] = mapped_column(String(16), default=Transport.NONE.value)
    details: Mapped[str | None] = mapped_column(String(1000))
    map_url: Mapped[str | None] = mapped_column(String(500))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)

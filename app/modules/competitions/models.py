"""Competitions: tournaments (events), athlete registrations and competition results.

A :class:`Tournament` is a lightweight club-level entity so several athletes can be
registered to one event and results can link to it. A :class:`Result` may also stand
alone (a past event that was never created as a tournament): it then carries its own
event name, date and location.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    Date,
    ForeignKey,
    Integer,
    String,
    Text,
    event,
    false,
    select,
)
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from app.core.db import Base, BusinessModel
from app.modules.athletes.models import MemberClub


class TournamentLevel(StrEnum):
    CLUB = "club"
    REGIONAL = "regional"
    NATIONAL = "national"
    INTERNATIONAL = "international"


class RegistrationStatus(StrEnum):
    REGISTERED = "registered"
    CONFIRMED = "confirmed"
    WITHDRAWN = "withdrawn"


class Tournament(BusinessModel, Base):
    __tablename__ = "tournament"

    name: Mapped[str] = mapped_column(String(200))
    starts_on: Mapped[date] = mapped_column(Date, index=True)
    ends_on: Mapped[date | None] = mapped_column(Date)
    location: Mapped[str | None] = mapped_column(String(200))
    organizer: Mapped[str | None] = mapped_column(String(200))
    federation_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("federation.id", ondelete="SET NULL"), index=True
    )
    level: Mapped[str] = mapped_column(String(16), default=TournamentLevel.REGIONAL.value)
    registration_deadline: Mapped[date | None] = mapped_column(Date)
    url: Mapped[str | None] = mapped_column(String(300))
    notes: Mapped[str | None] = mapped_column(Text)
    # Whose tournament it is; empty: for the athletes of every member club.
    member_club_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("member_club.id", ondelete="SET NULL"), index=True
    )
    # Not shown in the personal cabinets (a plan, nothing settled yet). Whoever is entered
    # sees it all the same.
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())

    federation = relationship("Federation", lazy="joined")
    member_club = relationship("MemberClub", lazy="joined")

    @property
    def last_day(self) -> date:
        return self.ends_on or self.starts_on


class Registration(BusinessModel, Base):
    """An athlete entered into a tournament (one row per discipline entered)."""

    __tablename__ = "tournament_registration"

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    tournament_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("tournament.id", ondelete="CASCADE"), index=True
    )
    discipline_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("discipline.id", ondelete="SET NULL"), index=True
    )
    weight_class: Mapped[str | None] = mapped_column(String(60))
    age_category: Mapped[str | None] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(16), default=RegistrationStatus.REGISTERED.value)
    notes: Mapped[str | None] = mapped_column(String(1000))

    tournament = relationship("Tournament", lazy="joined")
    discipline = relationship("Discipline", lazy="joined")
    athlete = relationship("Athlete", lazy="select")


class Result(BusinessModel, Base):
    __tablename__ = "competition_result"

    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    tournament_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("tournament.id", ondelete="SET NULL"), index=True
    )
    event_name: Mapped[str] = mapped_column(String(200))
    event_date: Mapped[date] = mapped_column(Date, index=True)
    location: Mapped[str | None] = mapped_column(String(200))
    discipline_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("discipline.id", ondelete="SET NULL"), index=True
    )
    weight_class: Mapped[str | None] = mapped_column(String(60))
    age_category: Mapped[str | None] = mapped_column(String(60))
    # Belt / level at the time of the event.
    rank_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("sport_rank.id", ondelete="SET NULL"), index=True
    )
    place: Mapped[int] = mapped_column(Integer, default=0)  # 1-3 medal, 0 = participated
    fights: Mapped[int] = mapped_column(Integer, default=0)
    wins: Mapped[int] = mapped_column(Integer, default=0)
    losses: Mapped[int] = mapped_column(Integer, default=0)
    wins_submission: Mapped[int] = mapped_column(Integer, default=0)
    wins_points: Mapped[int] = mapped_column(Integer, default=0)
    wins_ko: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[str | None] = mapped_column(String(1000))

    tournament = relationship("Tournament", lazy="joined")
    discipline = relationship("Discipline", lazy="joined")
    athlete = relationship("Athlete", lazy="select")
    rank = relationship("Rank", lazy="joined")


# First of all the listeners: the change log's own then sees the tournaments change.
@event.listens_for(Session, "before_flush", insert=True)
def _hide_tournaments_of(session: Session, _context: Any, _instances: Any) -> None:
    """A member club goes for good and its tournaments lose their link to it. Without a
    club a tournament is for everybody, so they leave the cabinets first."""
    clubs = [obj.id for obj in session.deleted if isinstance(obj, MemberClub)]
    if not clubs:
        return
    with session.no_autoflush:
        for tournament in session.scalars(
            select(Tournament).where(
                Tournament.member_club_id.in_(clubs), Tournament.hidden.is_(False)
            )
        ):
            tournament.hidden = True

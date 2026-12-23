"""Training groups: who trains together ("Kids 7-10") and when (weekly slots). Nothing
here is deleted by a coach: an athlete leaves a group (``left_on``), a slot ends
(``ended_on``), a group is switched off (``is_active``). A plan says what a group works
on in one week. A group may have a limit of places; whoever does not fit waits in its
queue and moves in when a place frees up."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, BusinessModel


class TrainingGroup(BusinessModel, Base):
    """A group has a coach or, when it trains on its own (it rents the hall), at least a
    responsible person: an account registered in the club (staff or a personal cabinet)
    that can be reached. Groups made before the rule may have neither (``unattended``)
    until saved."""

    __tablename__ = "training_group"

    # Not indexed: a club has a handful of groups, and the generated index name would
    # be the one of training_group_member.club_id.
    member_club_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("member_club.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(120))
    discipline_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("discipline.id", ondelete="SET NULL"), nullable=True
    )
    # The coach who leads the group; shown in the schedule and used for "my groups".
    coach_user_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    # Who answers for a group without a coach: an account of the club (any role) with an
    # e-mail or a phone (``GroupService.reachable``).
    responsible_user_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    color: Mapped[str] = mapped_column(String(16), default="sky")
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # How many athletes the group takes; None: no limit.
    capacity: Mapped[int | None] = mapped_column(Integer, nullable=True)

    @property
    def unattended(self) -> bool:
        """Neither a coach nor a responsible person: a group made before the rule."""
        return not (self.coach_user_id or self.responsible_user_id)


class TrainingGroupMember(BusinessModel, Base):
    """An athlete in a group from ``joined_on`` until ``left_on``."""

    __tablename__ = "training_group_member"
    __table_args__ = (
        Index(
            "ux_training_group_member_live",
            "group_id",
            "athlete_id",
            unique=True,
            sqlite_where=text("left_on IS NULL AND deleted_at IS NULL"),
            postgresql_where=text("left_on IS NULL AND deleted_at IS NULL"),
        ),
    )

    group_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("training_group.id", ondelete="CASCADE"), index=True
    )
    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    joined_on: Mapped[date] = mapped_column(Date)
    left_on: Mapped[date | None] = mapped_column(Date, nullable=True)


class WaitlistEntry(BusinessModel, Base):
    """An athlete waiting for a place in a group. An entry is never deleted: it ends
    (``ended_on``) with an ``outcome``, and only an entry that has not ended is in the
    queue. Who added it and when: ``created_by`` / ``created_at``."""

    __tablename__ = "training_group_waitlist"
    __table_args__ = (
        Index(
            "ux_training_group_waitlist_live",
            "group_id",
            "athlete_id",
            unique=True,
            sqlite_where=text("ended_on IS NULL AND deleted_at IS NULL"),
            postgresql_where=text("ended_on IS NULL AND deleted_at IS NULL"),
        ),
    )

    group_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("training_group.id", ondelete="CASCADE"), index=True
    )
    athlete_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("athlete.id", ondelete="CASCADE"), index=True
    )
    # 1 moves in first; the queue is renumbered whenever it changes.
    position: Mapped[int] = mapped_column(Integer)
    added_on: Mapped[date] = mapped_column(Date)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    ended_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Why it ended: "promoted" (a place freed up), "joined" (added to the group by
    # hand), "removed" (taken out by the staff), "dropped" (the athlete left the club).
    outcome: Mapped[str | None] = mapped_column(String(16), nullable=True)


class TrainingSlot(BusinessModel, Base):
    """One weekly training of a group: weekday 1 (Monday) to 7, "HH:MM" to "HH:MM"."""

    __tablename__ = "training_slot"

    group_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("training_group.id", ondelete="CASCADE"), index=True
    )
    weekday: Mapped[int] = mapped_column(SmallInteger)
    # Times are kept as "HH:MM" text: portable, sortable and readable in the audit log.
    starts_at: Mapped[str] = mapped_column(String(5))
    ends_at: Mapped[str] = mapped_column(String(5))
    place: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # The slot is on the schedule from ``started_on`` to ``ended_on`` (None: still is).
    started_on: Mapped[date] = mapped_column(Date)
    ended_on: Mapped[date | None] = mapped_column(Date, nullable=True)

    def live_on(self, day: date) -> bool:
        """On the schedule that day."""
        return self.started_on <= day and (self.ended_on is None or self.ended_on >= day)

    def current(self, today: date) -> bool:
        """Not taken off the schedule (it may start later)."""
        return self.ended_on is None or self.ended_on >= today


class TrainingSessionChange(BusinessModel, Base):
    """What is different about one training of the schedule: ``slot_id`` on ``held_on``,
    its day by the schedule. The weekly slot itself stays as it is.

    ``kind``: "cancelled", "moved" (another date, time or place) or "substitute"
    (somebody else leads it; a moved training may have a substitute too). Nothing is
    deleted: a change that is called off is withdrawn (``withdrawn_at``) and the
    training is back on the schedule. How changes and slots become trainings:
    ``app/modules/groups/sessions.py``."""

    __tablename__ = "training_session_change"
    __table_args__ = (
        Index(
            "ux_training_session_change_live",
            "slot_id",
            "held_on",
            unique=True,
            sqlite_where=text("withdrawn_at IS NULL AND deleted_at IS NULL"),
            postgresql_where=text("withdrawn_at IS NULL AND deleted_at IS NULL"),
        ),
    )
    # The sending of the notice has an entry of its own in the audit log (the text and
    # to whom); these columns only remember it.
    __audit_exclude__ = frozenset(
        {"version", "notified_version", "notified_at", "notified_by", "notice_text"}
    )

    group_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("training_group.id", ondelete="CASCADE"), index=True
    )
    slot_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("training_slot.id", ondelete="CASCADE"), index=True
    )
    held_on: Mapped[date] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(String(16))
    # Where a moved training takes place: all of it, also what did not change.
    new_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    new_starts_at: Mapped[str | None] = mapped_column(String(5), nullable=True)
    new_ends_at: Mapped[str | None] = mapped_column(String(5), nullable=True)
    new_place: Mapped[str | None] = mapped_column(String(120), nullable=True)
    substitute_user_id: Mapped[str | None] = mapped_column(
        String(26), ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    # Shown to the athletes and parents next to the training.
    reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Grows with every edit and with the withdrawal. The group is told about a version
    # once: ``notified_version`` is the last one it was told about.
    version: Mapped[int] = mapped_column(Integer, default=1)
    notified_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notified_by: Mapped[str | None] = mapped_column(String(26), nullable=True)
    notice_text: Mapped[str | None] = mapped_column(Text, nullable=True)


class TrainingPlan(BusinessModel, Base):
    """What a group works on in the week that starts on ``week_start`` (a Monday)."""

    __tablename__ = "training_plan"
    __table_args__ = (
        Index(
            "ux_training_plan_group_week",
            "group_id",
            "week_start",
            unique=True,
            sqlite_where=text("deleted_at IS NULL"),
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    group_id: Mapped[str] = mapped_column(
        String(26), ForeignKey("training_group.id", ondelete="CASCADE")
    )
    week_start: Mapped[date] = mapped_column(Date)
    # The theme in a few words ("Guard passing"); the details below it.
    theme: Mapped[str] = mapped_column(String(200), default="")
    content: Mapped[str | None] = mapped_column(Text, nullable=True)

    @property
    def filled(self) -> bool:
        """A cleared plan keeps its row (nothing is deleted) and counts as no plan."""
        return bool(self.theme or self.content)

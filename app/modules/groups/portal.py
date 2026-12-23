"""The personal cabinet: the athlete's groups, when they train and what the week is
about; and the queues the athlete waits in, with the own position only (never who else
waits)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.models import User
from app.modules.athletes.extensions import PortalCard
from app.modules.athletes.models import Athlete
from app.modules.groups import sessions, waitlist
from app.modules.groups.models import (
    TrainingGroup,
    TrainingGroupMember,
    TrainingPlan,
    TrainingSlot,
    WaitlistEntry,
)
from app.modules.groups.service import monday_of
from app.modules.groups.sessions import Occurrence


def _waiting(session: Session, club_id: str, athlete: Athlete) -> list[dict[str, Any]]:
    """Groups the athlete waits for a place in, each with the athlete's own position."""
    groups = session.scalars(
        select(TrainingGroup)
        .join(WaitlistEntry, WaitlistEntry.group_id == TrainingGroup.id)
        .where(
            TrainingGroup.club_id == club_id,
            TrainingGroup.deleted_at.is_(None),
            TrainingGroup.is_active.is_(True),
            WaitlistEntry.club_id == club_id,
            WaitlistEntry.athlete_id == athlete.id,
            WaitlistEntry.deleted_at.is_(None),
            WaitlistEntry.ended_on.is_(None),
        )
        .order_by(TrainingGroup.name)
    ).unique()
    rows = []
    for group in groups:
        position = waitlist.position_of(session, club_id, group.id, athlete.id)
        if position is not None:
            rows.append({"group": group, "position": position})
    return rows


def _changes(
    session: Session, club_id: str, group_ids: list[str], today: date
) -> tuple[dict[str, list[Occurrence]], dict[str, Occurrence]]:
    """The changed trainings that are still ahead, by group, one row per change (a moved
    training: its new date, the planned one is told next to it); and those planned for
    today as they are now, by slot, for the weekly times."""
    changes = sessions.changes_of(session, club_id, group_ids, today, None)
    if not changes:
        return {}, {}
    slots = sessions.slots_of(session, club_id, group_ids)
    days = [d for c in changes for d in (c.held_on, c.new_date) if d is not None]
    first = min([today, *days])
    found: dict[str, list[Occurrence]] = {}
    off: dict[str, Occurrence] = {}
    for o in sessions.expand(slots, changes, first, max([today + timedelta(days=1), *days])):
        if o.change is None:
            continue
        if o.change.held_on == today and (o.struck or o.state == sessions.MOVED):
            off[o.slot.id] = o
        if o.state != sessions.AWAY:
            found.setdefault(o.slot.group_id, []).append(o)
    return found, off


def card(session: Session, club_id: str, athlete: Athlete, today: date) -> dict[str, Any] | None:
    waiting = _waiting(session, club_id, athlete)
    groups = list(
        session.scalars(
            select(TrainingGroup)
            .join(TrainingGroupMember, TrainingGroupMember.group_id == TrainingGroup.id)
            .where(
                TrainingGroup.club_id == club_id,
                TrainingGroup.deleted_at.is_(None),
                TrainingGroup.is_active.is_(True),
                TrainingGroupMember.athlete_id == athlete.id,
                TrainingGroupMember.deleted_at.is_(None),
                TrainingGroupMember.joined_on <= today,
                or_(TrainingGroupMember.left_on.is_(None), TrainingGroupMember.left_on >= today),
            )
            .order_by(TrainingGroup.name)
        ).unique()
    )
    if not groups and not waiting:
        return None
    ids = [g.id for g in groups]
    slots: dict[str, list[TrainingSlot]] = {}
    for s in session.scalars(
        select(TrainingSlot)
        .where(TrainingSlot.group_id.in_(ids), TrainingSlot.deleted_at.is_(None))
        .order_by(TrainingSlot.weekday, TrainingSlot.starts_at)
    ):
        if s.live_on(today):
            slots.setdefault(s.group_id, []).append(s)
    plans = {
        p.group_id: p
        for p in session.scalars(
            select(TrainingPlan).where(
                TrainingPlan.group_id.in_(ids),
                TrainingPlan.week_start == monday_of(today),
                TrainingPlan.deleted_at.is_(None),
            )
        )
        if p.filled
    }
    changes, today_off = _changes(session, club_id, ids, today)
    substitutes = {
        o.change.substitute_user_id for rows in changes.values() for o in rows if o.change
    }
    coach_ids = {g.coach_user_id for g in groups if g.coach_user_id}
    coaches = (
        {
            u.id: u.display_name
            for u in session.scalars(
                select(User).where(User.id.in_(coach_ids), User.deleted_at.is_(None))
            )
        }
        if coach_ids
        else {}
    )
    return {
        "groups": [
            {
                "group": g,
                "coach": coaches.get(g.coach_user_id or ""),
                "slots": slots.get(g.id, []),
                "plan": plans.get(g.id),
                "changes": changes.get(g.id, []),
            }
            for g in groups
        ],
        "waiting": waiting,
        "weekday": today.isoweekday(),
        "today": today_off,
        "people": {
            u.id: u
            for u in session.scalars(
                select(User).where(
                    User.id.in_([i for i in substitutes if i]), User.deleted_at.is_(None)
                )
            )
        },
    }


CARD = PortalCard(
    key="groups",
    label_key="groups.portal.title",
    template="groups/_portal.html",
    context=card,
    icon="clock",
    order=10,
)

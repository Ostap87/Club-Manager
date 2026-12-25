"""The personal cabinet: the athlete's groups, when they train and what the week is
about; and the queues the athlete waits in, with the own position only (never who else
waits)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.db import read_once
from app.core.i18n import Translator
from app.core.models import User
from app.modules.athletes.coach_contacts import out as contact_out
from app.modules.athletes.extensions import PORTAL_TRAINING, PortalCard, PortalTraining
from app.modules.athletes.models import Athlete, AthleteStatus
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

# How far ahead the first page looks for the next training: past a holiday of three weeks.
AHEAD = timedelta(days=28)
TONES = {sessions.CANCELLED: "danger", sessions.SUBSTITUTE: "accent", sessions.PLANNED: "muted"}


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


def _groups(session: Session, club_id: str, athlete: Athlete, today: date) -> list[TrainingGroup]:
    """The groups the athlete is in on this day: the card and the next training ask."""
    key = ("groups.portal", club_id, athlete.id, today)
    return list(read_once(session, key, lambda: _groups_on(session, club_id, athlete, today)))


def _groups_on(
    session: Session, club_id: str, athlete: Athlete, today: date
) -> list[TrainingGroup]:
    return list(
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


def _names(session: Session, user_ids: set[str]) -> dict[str, str]:
    if not user_ids:
        return {}
    rows = session.scalars(select(User).where(User.id.in_(user_ids), User.deleted_at.is_(None)))
    return {u.id: u.display_name for u in rows}


def card(session: Session, club_id: str, athlete: Athlete, today: date) -> dict[str, Any] | None:
    waiting = _waiting(session, club_id, athlete)
    groups = _groups(session, club_id, athlete, today)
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
    coaches = _names(session, coach_ids)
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


def family_coaches(session: Session, club_id: str, today: date) -> set[str]:
    """``athlete.family_coaches``: the coaches of the groups that train now."""
    return set(
        session.scalars(
            select(TrainingGroup.coach_user_id).where(
                TrainingGroup.club_id == club_id,
                TrainingGroup.deleted_at.is_(None),
                TrainingGroup.is_active.is_(True),
                TrainingGroup.coach_user_id.is_not(None),
            )
        )
    )


def _note(o: Occurrence, t: Translator) -> str:
    """What the change of a training means: when it is instead, what it replaces, why."""
    change = o.change
    if change is None:
        return ""

    def when(day: date, start: str) -> str:
        return f"{t.gettext(f'groups.weekday.short.{day.isoweekday()}')} {day:%d.%m}, {start}"

    parts = []
    if o.state == sessions.AWAY and change.new_date is not None:
        start = change.new_starts_at or o.slot.starts_at
        parts.append(t.gettext("groups.change.takes_place", when=when(change.new_date, start)))
    elif o.state in (sessions.HERE, sessions.MOVED):
        planned = when(change.held_on, o.slot.starts_at)
        parts.append(f"{t.gettext('groups.change.instead_of')} {planned}")
    if change.reason:
        parts.append(t.gettext("groups.change.reason", reason=change.reason))
    return " \u00b7 ".join(parts)


def coming(
    session: Session, club_id: str, athlete: Athlete, now: datetime, t: Translator
) -> list[PortalTraining]:
    """``athlete.portal_training``: the trainings of the athlete's groups that are not over
    yet, with their changes. An athlete who does not train now has none."""
    if athlete.status != AthleteStatus.ACTIVE.value:
        return []
    today, clock = now.date(), f"{now:%H:%M}"
    groups = {g.id: g for g in _groups(session, club_id, athlete, today)}
    ahead = [
        o
        for o in sessions.trainings_between(session, club_id, list(groups), today, today + AHEAD)
        if o.day > today or o.ends_at > clock
    ]
    leads = {o: o.substitute_id or groups[o.slot.group_id].coach_user_id or "" for o in ahead}
    names = _names(session, set(leads.values()) - {""})
    return [
        PortalTraining(
            o.day,
            o.starts_at,
            o.ends_at,
            groups[o.slot.group_id].name,
            place=o.place or "",
            coach=names.get(leads[o], ""),
            off=o.struck,
            state=""
            if o.state == sessions.PLANNED
            else t.gettext(f"groups.change.state.{o.state}"),
            tone=TONES.get(o.state, "warning"),
            note=_note(o, t),
            key=o.key,
            # The group's own coach, also when somebody else holds the training: a substitute
            # has not asked this family to call.
            contact_of="" if o.struck else groups[o.slot.group_id].coach_user_id or "",
        )
        for o in ahead
    ]


def out(card: dict[str, Any]) -> dict[str, Any]:
    return {
        "groups": [
            {
                "name": row["group"].name,
                "coach": row["coach"],
                "coach_contact": contact_out(card["contacts"].get(row["group"].coach_user_id)),
                "slots": [
                    {
                        "weekday": s.weekday,
                        "starts_at": s.starts_at,
                        "ends_at": s.ends_at,
                        "place": s.place,
                    }
                    for s in row["slots"]
                ],
                "plan": {"theme": row["plan"].theme, "content": row["plan"].content}
                if row["plan"]
                else None,
                "changes": [
                    {
                        "date": o.day.isoformat(),
                        "starts_at": o.starts_at,
                        "ends_at": o.ends_at,
                        "place": o.place,
                        "state": o.state,
                        "reason": o.change.reason if o.change else None,
                    }
                    for o in row["changes"]
                ],
            }
            for row in card["groups"]
        ],
        "waiting": [
            {"name": row["group"].name, "position": row["position"]} for row in card["waiting"]
        ],
    }


CARD = PortalCard(
    key="groups",
    label_key="groups.portal.title",
    template="groups/_portal.html",
    context=card,
    icon="clock",
    order=10,
    section=PORTAL_TRAINING,
    coaches=lambda card: [row["group"].coach_user_id for row in card["groups"]],
    out=out,
)

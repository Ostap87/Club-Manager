"""What an athlete (or a parent) may ask to change in their own record, and how the
request is made. The cabinet module checks that the account owns the athlete; this
module knows the fields, cleans the values and files the change requests.

Nothing is written to the athlete here: every change waits for a decision. A request
carries the fields of one permission group (names are core data, phones are contacts),
and names ``<group>.update`` as the permission that lets a coach decide it: a coach
approves what that coach could have edited directly, the administrator the rest.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.changes.service import ChangeRequestService
from app.core.contact_ways import FIELD as WAYS_FIELD
from app.core.contact_ways import WAYS_ERROR, clean_ways
from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.models import ChangeRequest, ChangeStatus
from app.modules.athletes.domain import normalize_email, normalize_phone
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import (
    GROUP_OF,
    MAX_LEN,
    clean_parents,
    settle_ways,
    snapshot,
    validate_state,
)

ENTITY = "athlete"
# In the order of the form.
SELF_FIELDS: tuple[str, ...] = (
    "last_name",
    "first_name",
    "patronymic",
    "phone",
    "email",
    "contact_ways",
    "address",
    "emergency_name",
    "emergency_relationship",
    "emergency_phone",
    "parents",
)
_PHONES = ("phone", "emergency_phone")
# Requests one account may file in a day: an account that keeps changing its mind (or a
# script) must not bury the staff in notifications.
DAILY_LIMIT = 20


def clean(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Canonical values of the submitted own fields; unknown fields are dropped."""
    out: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for f in SELF_FIELDS:
        if f not in raw:
            continue
        value = raw[f]
        text = None if value is None else str(value)
        try:
            if f == "parents":
                if value is None:  # no change; [] clears the entries
                    continue
                out[f] = clean_parents(value, errors)
            elif f == WAYS_FIELD:
                out[f] = clean_ways(value)
            elif f in _PHONES:
                out[f] = normalize_phone(text)
            elif f == "email":
                out[f] = normalize_email(text)
            else:
                text = " ".join((text or "").split())
                if len(text) > MAX_LEN.get(f, 200):
                    errors[f] = "athletes.error.too_long"
                out[f] = text or None
        except ValueError:
            errors[f] = (
                "athletes.error.phone"
                if f in _PHONES
                else WAYS_ERROR
                if f == WAYS_FIELD
                else "athletes.error.email"
            )
    if errors:
        raise ValidationFailed(errors)
    return out


def _mine(session: Session, ctx: ClubContext, athlete: Athlete) -> list[ChangeRequest]:
    """The actor's own requests about this athlete, newest first."""
    return list(
        session.scalars(
            select(ChangeRequest)
            .where(
                ChangeRequest.club_id == ctx.club_id,
                ChangeRequest.entity_type == ENTITY,
                ChangeRequest.entity_id == athlete.id,
                ChangeRequest.requested_by == ctx.actor.user_id,
            )
            .order_by(ChangeRequest.requested_at.desc(), ChangeRequest.id.desc())
        )
    )


def own_requests(
    session: Session, ctx: ClubContext, athlete: Athlete, *, decided: int = 3
) -> tuple[list[ChangeRequest], list[ChangeRequest]]:
    """(waiting for a decision, the latest decided ones) among the actor's requests."""
    rows = _mine(session, ctx, athlete)
    pending = [r for r in rows if r.status == ChangeStatus.PENDING.value]
    done = [
        r for r in rows if r.status in (ChangeStatus.APPROVED.value, ChangeStatus.REJECTED.value)
    ]
    return pending, done[:decided]


def own_values(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    """What the edit form starts with: the record, with the actor's waiting requests on
    top, so they see what they have asked for already."""
    values = {f: v for f, v in snapshot(athlete).items() if f in SELF_FIELDS}
    pending, _done = own_requests(session, ctx, athlete)
    for cr in reversed(pending):  # the newest wins
        values.update({f: v for f, v in cr.payload.items() if f in SELF_FIELDS})
    return values


@dataclass(frozen=True)
class Outcome:
    """What sending the own data did to the actor's requests about the athlete."""

    made: list[ChangeRequest] = field(default_factory=list)  # filed now
    kept: list[ChangeRequest] = field(default_factory=list)  # waited already, unchanged
    withdrawn: list[ChangeRequest] = field(default_factory=list)  # replaced or dropped

    @property
    def waiting(self) -> list[ChangeRequest]:
        return [*self.kept, *self.made]


def _group(cr: ChangeRequest) -> str:
    return next((GROUP_OF[f] for f in cr.payload if f in GROUP_OF), "")


def _filed_today(session: Session, ctx: ClubContext) -> int:
    since = utcnow() - timedelta(days=1)
    return int(
        session.scalar(
            select(func.count(ChangeRequest.id)).where(
                ChangeRequest.club_id == ctx.club_id,
                ChangeRequest.entity_type == ENTITY,
                ChangeRequest.requested_by == ctx.actor.user_id,
                ChangeRequest.requested_at >= since,
            )
        )
        or 0
    )


def propose_own(
    session: Session, ctx: ClubContext, athlete: Athlete, raw: Mapping[str, Any], today: date
) -> Outcome:
    """Make the actor's waiting requests say what was sent. A field that was sent is the
    wish for that field; a field left out keeps what was wished before (or the record).
    Per permission group: a request that already says the same stays as it is (nobody
    is told twice), a different one is taken back and filed anew, and a wish that equals
    the record is dropped. Does not commit."""
    current = snapshot(athlete)
    pending, _done = own_requests(session, ctx, athlete)
    # The person's contacts as they will be: the record with what was asked for already.
    wished = {f: v for cr in reversed(pending) for f, v in cr.payload.items()}
    values = settle_ways(clean(raw), {**current, **wished})
    waited: dict[str, dict[str, Any]] = {}
    for cr in reversed(pending):  # the newest wins
        waited.setdefault(_group(cr), {}).update(cr.payload)
    touched = {GROUP_OF[f] for f in values}
    wish: dict[str, dict[str, Any]] = {}
    for group in touched:
        merged = {
            **waited.get(group, {}),
            **{f: v for f, v in values.items() if GROUP_OF[f] == group},
        }
        wish[group] = {f: v for f, v in merged.items() if v != current.get(f)}
    every = {
        f: v
        for group in {*waited, *wish}
        for f, v in wish.get(group, waited.get(group, {})).items()
    }
    errors = validate_state({**current, **every}, today)
    if errors:
        raise ValidationFailed(errors)

    svc = ChangeRequestService(session, ctx)
    out = Outcome()
    settled: set[str] = set()
    for cr in pending:  # newest first: the one that says the wish stays, the rest go
        group = _group(cr)
        if group not in touched:
            out.kept.append(cr)
        elif group not in settled and cr.payload == wish[group]:
            out.kept.append(cr)
            settled.add(group)
        else:
            out.withdrawn.append(svc.withdraw(cr.id))
    todo = {g: payload for g, payload in wish.items() if payload and g not in settled}
    if todo and _filed_today(session, ctx) + len(todo) > DAILY_LIMIT:
        raise ValidationFailed({"limit": "athletes.error.too_many_requests"})
    for group, payload in todo.items():
        out.made.append(
            svc.propose(
                ENTITY,
                "update",
                payload,
                before={f: current.get(f) for f in payload},
                entity_id=athlete.id,
                decide_permission=f"{group}.update",
            )
        )
    return out


def void_requests(
    session: Session, ctx: ClubContext, athlete: Athlete, user_id: str, note: str
) -> int:
    """The account lost the athlete's cabinet: what it asked about the athlete and nobody
    decided yet is closed, in the name of the staff member who took the access away."""
    svc = ChangeRequestService(session, ctx)
    rows = session.scalars(
        select(ChangeRequest).where(
            ChangeRequest.club_id == ctx.club_id,
            ChangeRequest.entity_type == ENTITY,
            ChangeRequest.entity_id == athlete.id,
            ChangeRequest.requested_by == user_id,
            ChangeRequest.status == ChangeStatus.PENDING.value,
        )
    ).all()
    for cr in rows:
        svc.void(cr, note)
    return len(rows)

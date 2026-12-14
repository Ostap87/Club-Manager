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
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.changes.service import ChangeRequestService
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.models import ChangeRequest, ChangeStatus
from app.modules.athletes.domain import normalize_email, normalize_phone
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import GROUP_OF, MAX_LEN, snapshot, validate_state

ENTITY = "athlete"
# In the order of the form.
SELF_FIELDS: tuple[str, ...] = (
    "last_name",
    "first_name",
    "patronymic",
    "phone",
    "email",
    "address",
    "emergency_name",
    "emergency_relationship",
    "emergency_phone",
)
_PHONES = ("phone", "emergency_phone")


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
            if f in _PHONES:
                out[f] = normalize_phone(text)
            elif f == "email":
                out[f] = normalize_email(text)
            else:
                text = " ".join((text or "").split())
                if len(text) > MAX_LEN.get(f, 200):
                    errors[f] = "athletes.error.too_long"
                out[f] = text or None
        except ValueError:
            errors[f] = "athletes.error.phone" if f in _PHONES else "athletes.error.email"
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


def propose_own(
    session: Session, ctx: ClubContext, athlete: Athlete, raw: Mapping[str, Any], today: date
) -> list[ChangeRequest]:
    """File the change requests for what differs from the record. The form holds the
    whole wish, so the actor's earlier waiting requests about this athlete are taken
    back first. Returns the new requests ([]: nothing differs). Does not commit."""
    values = clean(raw)
    current = snapshot(athlete)
    changes = {f: v for f, v in values.items() if v != current.get(f)}
    errors = validate_state({**current, **changes}, today)
    if errors:
        raise ValidationFailed(errors)
    svc = ChangeRequestService(session, ctx)
    pending, _done = own_requests(session, ctx, athlete)
    for old in pending:
        svc.withdraw(old.id)
    by_group: dict[str, dict[str, Any]] = {}
    for f, v in changes.items():
        by_group.setdefault(GROUP_OF[f], {})[f] = v
    return [
        svc.propose(
            ENTITY,
            "update",
            payload,
            before={f: current.get(f) for f in payload},
            entity_id=athlete.id,
            decide_permission=f"{group}.update",
        )
        for group, payload in by_group.items()
    ]

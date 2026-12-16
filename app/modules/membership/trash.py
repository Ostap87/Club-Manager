"""What the membership module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.trash import TrashKind, day, join
from app.modules.athletes.models import Athlete
from app.modules.athletes.trash import athlete_name
from app.modules.membership.freezes import restore as restore_freeze
from app.modules.membership.models import Membership, MembershipFreeze, MembershipPlan, Payment


def _plan_name(session: Session, plan_id: str | None) -> str:
    plan = session.get(MembershipPlan, plan_id) if plan_id else None
    return plan.name if plan is not None else ""


def _membership(session: Session, m: Membership) -> str:
    return join(
        athlete_name(session, m.athlete_id),
        _plan_name(session, m.plan_id),
        f"{day(m.start_date)} \u2013 {day(m.end_date)}",
    )


def _payment(session: Session, p: Payment) -> str:
    membership = session.get(Membership, p.membership_id)
    currency = membership.currency if membership is not None else ""
    return join(
        athlete_name(session, p.athlete_id), f"{p.amount} {currency}".strip(), day(p.paid_on)
    )


def _freeze(session: Session, f: MembershipFreeze) -> str:
    membership = session.get(Membership, f.membership_id)
    return join(
        athlete_name(session, membership.athlete_id) if membership is not None else "",
        f"{day(f.start_date)} \u2013 {day(f.end_date)}" if f.end_date else day(f.start_date),
        f.reason,
    )


def _plan(session: Session, plan: MembershipPlan) -> str:
    return join(plan.name, f"{plan.price} {plan.currency}")


KINDS = [
    TrashKind(
        "membership",
        Membership,
        "membership.trash.membership",
        _membership,
        parents=(("athlete_id", Athlete),),
        order=70,
    ),
    TrashKind(
        "membership_payment",
        Payment,
        "membership.trash.payment",
        _payment,
        parents=(("athlete_id", Athlete), ("membership_id", Membership)),
        order=72,
    ),
    TrashKind(
        "membership_freeze",
        MembershipFreeze,
        "membership.trash.freeze",
        _freeze,
        parents=(("membership_id", Membership),),
        # The period must still fit between the other periods of the membership.
        restore=restore_freeze,
        order=73,
    ),
    TrashKind("membership_plan", MembershipPlan, "membership.trash.plan", _plan, order=74),
]

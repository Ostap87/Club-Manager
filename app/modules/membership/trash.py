"""What the membership module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.db import BusinessModel
from app.core.purge import purge_kind
from app.core.trash import TrashKind, day, join
from app.modules.athletes.models import Athlete
from app.modules.athletes.trash import athlete_name
from app.modules.membership.freezes import restore as restore_freeze
from app.modules.membership.models import (
    DiscountGroup,
    DiscountRule,
    Membership,
    MembershipFreeze,
    MembershipPlan,
    Payment,
)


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


def _own_rows(session: Session, m: Membership) -> list[BusinessModel]:
    """The payments and periods of a membership: the ORM would empty their link to it."""
    return [*m.payments, *m.freezes]


KINDS = [
    TrashKind(
        "membership",
        Membership,
        "membership.trash.membership",
        _membership,
        parents=(("athlete_id", Athlete),),
        # Its payments and periods go with it.
        purge=purge_kind("membership_payment", "membership_freeze", children=_own_rows),
        order=70,
    ),
    TrashKind(
        "membership_payment",
        Payment,
        "membership.trash.payment",
        _payment,
        parents=(("athlete_id", Athlete), ("membership_id", Membership)),
        purge=purge_kind(),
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
        purge=purge_kind(),
        order=73,
    ),
    TrashKind(
        "membership_plan",
        MembershipPlan,
        "membership.trash.plan",
        _plan,
        # Refused while any membership, deleted or not, was sold on the plan.
        purge=purge_kind(),
        order=74,
    ),
    TrashKind(
        "membership_discount_rule",
        DiscountRule,
        "membership.trash.discount_rule",
        lambda _session, rule: str(rule.name),
        # Memberships keep the discount they were given, not a link to the rule.
        purge=purge_kind(),
        order=75,
    ),
    TrashKind(
        "membership_discount_group",
        DiscountGroup,
        "membership.trash.discount_group",
        lambda _session, group: str(group.name),
        purge=purge_kind("membership_discount_member", children=lambda _s, g: g.member_rows),
        order=76,
    ),
]

"""What the membership module puts into the administrator's trash (``app/core/trash.py``)."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import BusinessModel
from app.core.purge import PurgeKept, purge_kind
from app.core.trash import TrashKind, day, join
from app.modules.athletes.models import Athlete
from app.modules.athletes.trash import athlete_name
from app.modules.membership.audit import group_title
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


# Why a deleted membership stays in the trash: it has payments that nobody deleted.
HAS_PAYMENTS = "membership.trash.has_payments"

_purge_whole = purge_kind("membership_payment", "membership_freeze", children=_own_rows)


def _with_payments(session: Session, ctx: ClubContext, ids: Sequence[str]) -> dict[str, str]:
    """``TrashKind.purge_kept``: the deleted memberships that still have a payment which
    is not deleted itself. Today a membership is not deleted while it has payments
    (``MembershipService.delete``); these were deleted before that rule, and removing
    one for good would take money received out of the club's books."""
    if not ids:
        return {}
    found = session.scalars(
        select(Payment.membership_id)
        .where(
            Payment.club_id == ctx.club_id,
            Payment.membership_id.in_(ids),
            Payment.deleted_at.is_(None),
        )
        .distinct()
    )
    return dict.fromkeys(found, HAS_PAYMENTS)


def _purge_membership(session: Session, ctx: ClubContext, m: Membership) -> None:
    """With its periods and its deleted payments; refused while a payment is not deleted
    (the same answer as ``_with_payments``, for whoever calls the purge)."""
    if _with_payments(session, ctx, [m.id]):
        raise PurgeKept({"_": HAS_PAYMENTS})
    _purge_whole(session, ctx, m)


KINDS = [
    TrashKind(
        "membership",
        Membership,
        "membership.trash.membership",
        _membership,
        parents=(("athlete_id", Athlete),),
        # Its periods and its deleted payments go with it; payments that are not deleted
        # keep it.
        purge=_purge_membership,
        purge_kept=_with_payments,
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
        lambda session, group: group_title(session, group.id) or str(group.name),
        purge=purge_kind("membership_discount_member", children=lambda _s, g: g.member_rows),
        order=76,
    ),
]

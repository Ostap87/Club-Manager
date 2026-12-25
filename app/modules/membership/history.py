"""What memberships tell in the athlete's history (``athlete.timeline``): bought, frozen,
used up, ended; and, of the money, the payments and what is still owed. Two providers, since the
money has a right of its own."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.models import Role
from app.core.rbac.service import PermissionService
from app.core.ui import shown
from app.modules.athletes.extensions import TimelineEntry, TrainingVisit, day_of, in_cabinet
from app.modules.athletes.models import Athlete
from app.modules.athletes.training import may_read_visits
from app.modules.membership import domain, freezes
from app.modules.membership.models import Membership
from app.modules.membership.service import MEMBERSHIP, UI_DEBTORS
from app.modules.membership.trainings import Usage, usage_of


def _all(session: Session, ctx: ClubContext, athlete: Athlete) -> list[Membership]:
    return list(
        session.scalars(
            select(Membership)
            .where(
                Membership.club_id == ctx.club_id,
                Membership.athlete_id == athlete.id,
                Membership.deleted_at.is_(None),
            )
            .order_by(Membership.start_date.desc(), Membership.id.desc())
        )
    )


def _href(ctx: ClubContext, m: Membership) -> str | None:
    return None if in_cabinet(ctx) else f"/membership/{m.id}"


def _used_up(usage: Usage | None, readable: Callable[[TrainingVisit], bool]) -> date | None:
    """The day of the training that took the last one of the number; None: some are left,
    they all were used before the club began to count here, or the viewer may not read of
    that training (``readable``)."""
    if usage is None or not usage.spent:
        return None
    taken = [x.visit for x in usage.taken if not x.over]  # oldest first
    return taken[-1].on if taken and readable(taken[-1]) else None


def _reader(session: Session, ctx: ClubContext) -> Callable[[TrainingVisit], bool]:
    """Whose day the viewer may know, as on the page of a membership: a private training of
    another coach is not told to a coach who reads the private ones only."""
    if in_cabinet(ctx):
        return lambda _visit: True
    perms = PermissionService(session, ctx.actor)
    group = may_read_visits(session, ctx, perms)
    private = may_read_visits(session, ctx, perms, private=True)
    actor = ctx.actor
    return lambda v: (
        group or (private and v.private and (actor.is_admin or v.coach_user_id == actor.user_id))
    )


def terms(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Translator
) -> list[TimelineEntry]:
    today = ctx.today()
    out = []
    found = _all(session, ctx, athlete)
    usage = usage_of(session, ctx.club_id, found)
    readable = _reader(session, ctx)
    for m in found:
        href, plan, end = _href(ctx, m), m.plan.name, domain.ends_on(m, today)
        # Bought ahead: the day it was entered. Entered later than it began: its first day.
        bought = min(day_of(ctx, m.created_at), m.start_date)
        sold = TimelineEntry(
            bought,
            "membership",
            t.gettext("membership.history.bought", plan=plan),
            # With an open freeze the last day moves every day: it is not told.
            t.gettext(
                "membership.history.term_open"
                if any(f.end_date is None for f in freezes.live(m))
                else "membership.history.term",
                first=f"{m.start_date:%d.%m.%Y}",
                last=f"{end:%d.%m.%Y}",
            ),
            href=href,
        )
        # The newest first, also of what happened on one day.
        if end < today:
            text = t.gettext("membership.history.ended", plan=plan)
            out.append(TimelineEntry(end, "membership_end", text, href=href))
        spent = _used_up(usage.get(m.id), readable)
        if spent is not None:
            text = t.gettext("membership.history.used_up", plan=plan)
            about = t.ngettext("membership.history.used", m.sessions_total or 0)
            out.append(TimelineEntry(spent, "membership_used", text, about, href=href))
        for f in sorted(freezes.live(m), key=lambda f: f.start_date, reverse=True):
            text = (
                t.gettext("membership.history.frozen", plan=plan, until=f"{f.end_date:%d.%m.%Y}")
                if f.end_date
                else t.gettext("membership.history.frozen_open", plan=plan)
            )
            out.append(TimelineEntry(f.start_date, "freeze", text, href=href))
        out.append(sold)
    return out


def money(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Translator
) -> list[TimelineEntry]:
    today = ctx.today()
    # A payment is a part of its membership: the staff read it with the right to both.
    staff = ctx.actor.role != Role.ATHLETE
    if staff and not PermissionService(session, ctx.actor).can_read(MEMBERSHIP):
        return []
    # Whom the administrator keeps the list of debtors from does not read of debts here.
    debts = shown(session, ctx.actor, UI_DEBTORS)
    out = []
    for m in _all(session, ctx, athlete):
        href, plan = _href(ctx, m), m.plan.name
        owed = domain.debt(m)
        # Owed from the first day of the membership, as in «Потребує уваги».
        if debts and owed > 0 and m.start_date < today:
            text = t.gettext("membership.history.owed", sum=domain.fmt_money(owed, m.currency))
            about = t.gettext("membership.history.for", plan=plan)
            out.append(
                TimelineEntry(m.start_date, "debt", text, about, href=href, needs=MEMBERSHIP)
            )
        for p in sorted(m.payments, key=lambda p: (p.paid_on, p.id), reverse=True):
            if p.deleted_at is None:
                paid = domain.fmt_money(p.amount, m.currency)
                method = t.gettext(f"membership.method.{p.method}").lower()
                text = t.gettext("membership.history.paid", sum=paid, method=method)
                about = t.gettext("membership.history.for", plan=plan)
                out.append(
                    TimelineEntry(p.paid_on, "payment", text, about, href=href, needs=MEMBERSHIP)
                )
    return out

"""What memberships tell in the athlete's history (``athlete.timeline``): bought, frozen,
ended; and, of the money, the payments and what is still owed. Two providers, since the
money has a right of its own."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.modules.athletes.extensions import TimelineEntry, day_of, in_cabinet
from app.modules.athletes.models import Athlete
from app.modules.membership import domain, freezes
from app.modules.membership.models import Membership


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


def terms(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Translator
) -> list[TimelineEntry]:
    today = ctx.today()
    out = []
    for m in _all(session, ctx, athlete):
        href, plan, end = _href(ctx, m), m.plan.name, domain.ends_on(m, today)
        # Bought ahead: the day it was entered. Entered later than it began: its first day.
        bought = min(day_of(ctx, m.created_at), m.start_date)
        out.append(
            TimelineEntry(
                bought,
                "membership",
                t.gettext("membership.history.bought", plan=plan),
                t.gettext(
                    "membership.history.term",
                    first=f"{m.start_date:%d.%m.%Y}",
                    last=f"{end:%d.%m.%Y}",
                ),
                href=href,
            )
        )
        for f in freezes.live(m):
            text = (
                t.gettext("membership.history.frozen", plan=plan, until=f"{f.end_date:%d.%m.%Y}")
                if f.end_date
                else t.gettext("membership.history.frozen_open", plan=plan)
            )
            out.append(TimelineEntry(f.start_date, "freeze", text, href=href))
        if end < today:
            text = t.gettext("membership.history.ended", plan=plan)
            out.append(TimelineEntry(end, "membership_end", text, href=href))
    return out


def money(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Translator
) -> list[TimelineEntry]:
    today = ctx.today()
    out = []
    for m in _all(session, ctx, athlete):
        href, plan = _href(ctx, m), m.plan.name
        owed = domain.debt(m)
        # Owed from the first day of the membership, as in «Потребує уваги».
        if owed > 0 and m.start_date < today:
            text = t.gettext("membership.history.owed", sum=domain.fmt_money(owed, m.currency))
            about = t.gettext("membership.history.for", plan=plan)
            out.append(TimelineEntry(m.start_date, "debt", text, about, href=href))
        for p in sorted(m.payments, key=lambda p: (p.paid_on, p.id), reverse=True):
            if p.deleted_at is None:
                paid = domain.fmt_money(p.amount, m.currency)
                method = t.gettext(f"membership.method.{p.method}").lower()
                text = t.gettext("membership.history.paid", sum=paid, method=method)
                about = t.gettext("membership.history.for", plan=plan)
                out.append(TimelineEntry(p.paid_on, "payment", text, about, href=href))
    return out

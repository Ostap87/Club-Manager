"""What memberships put on «Потребує уваги» (``app/core/attention.py``): debts, and
memberships that are running out, over or used up."""

from __future__ import annotations

from collections.abc import Iterator

from app.core.attention import (
    DANGER,
    DEFAULT_ACTION,
    WARNING,
    AttentionItem,
    AttentionQuery,
    AttentionSource,
)
from app.core.rbac.permissions import Decision
from app.core.ui import hidden_ui
from app.modules.membership import domain
from app.modules.membership.domain import Status
from app.modules.membership.listing import UI_TAB
from app.modules.membership.service import MEMBERSHIP, PAYMENT, MembershipService, Row

_TERM_TONE = {Status.EXPIRING: WARNING, Status.EXPIRED: DANGER, Status.USED_UP: DANGER}


def _rows(q: AttentionQuery) -> list[Row]:
    """The current membership of every athlete the viewer may see, read once for both
    sources. With those who left and still owe (``Row.left``): they are a matter of the
    debts only."""
    return q.once(
        "membership.rows",
        lambda: MembershipService(q.session, q.ctx, q.perms).rows(
            q.today, with_left=True, names_only=True
        ),
    )


def _name(row: Row) -> str:
    return f"{row.athlete.last_name} {row.athlete.first_name}"


def debts(q: AttentionQuery) -> Iterator[AttentionItem]:
    if UI_TAB + "debtors" in hidden_ui(q.session, q.ctx.actor):
        return  # the administrator hid the debtors from this coach
    action = "membership.payment.add" if q.perms.can(f"{PAYMENT}.create") else DEFAULT_ACTION
    for r in _rows(q):
        # A matter per membership that is not paid: each has its own page, where the
        # payment is recorded. A debt for an earlier membership stays one after the
        # next membership is issued, and after the athlete left.
        for m, owed in r.debts:
            other = "" if m.id == r.membership.id else "_earlier"
            if other and m.start_date > q.today:
                other = "_next"  # issued in advance
            subject = _name(r)
            if r.left:
                subject = q.t.gettext("membership.attention.left", name=subject)
            yield AttentionItem(
                key=m.id,
                # Another amount is another matter: a payment came in, the price was changed.
                occurrence=f"debt:{owed.normalize():f}",
                title=q.t.gettext(f"membership.attention.debt{other}"),
                subject=subject,
                athlete_id=m.athlete_id,
                detail=q.t.gettext(
                    "membership.attention.debt_amount", amount=domain.fmt_money(owed, m.currency)
                ),
                since=m.start_date,
                tone=DANGER,
                href=f"/membership/{m.id}",
                action_key=action,
            )


def terms(q: AttentionQuery) -> Iterator[AttentionItem]:
    hidden = hidden_ui(q.session, q.ctx.actor)
    can_renew = q.perms.decision(f"{MEMBERSHIP}.create") != Decision.DENY
    for r in _rows(q):
        tone = _TERM_TONE.get(r.status)
        if r.left or tone is None or UI_TAB + r.status.value in hidden:
            continue
        m = r.membership
        last = domain.last_day(m)
        left = r.usage.left if r.usage is not None else None
        detail = why = ""
        if r.status == Status.EXPIRING:
            # Few trainings and little time are two matters: the second one is news.
            low = domain.running_low(left, m.sessions_total)
            near = (r.ends - q.today).days <= domain.EXPIRING_DAYS
            why = f":{'low' if low else ''}:{'near' if near else ''}"
            detail = q.t.ngettext("membership.flag.left", left or 0) if low else ""
        yield AttentionItem(
            key=m.id,
            # Not ``r.ends``: under a freeze without a last day it moves every day.
            occurrence=f"{r.status.value}:{last.isoformat()}:{m.sessions_total}{why}",
            title=q.t.gettext(f"membership.attention.{r.status.value}"),
            subject=_name(r),
            athlete_id=m.athlete_id,
            detail=detail,
            # Nobody knows the last day under such a freeze.
            due=None if any(s.end is None for s in domain.spans(m)) else r.ends,
            tone=tone,
            href=f"/membership/new?renew={m.id}" if can_renew else f"/membership/{m.id}",
            action_key="membership.attention.renew" if can_renew else DEFAULT_ACTION,
        )


SOURCES = [
    AttentionSource(
        "membership.debt",
        "membership.attention.debts",
        debts,
        icon="wallet",
        order=10,
        permissions=(MEMBERSHIP, PAYMENT),
    ),
    AttentionSource(
        "membership.term",
        "membership.attention.terms",
        terms,
        icon="calendar",
        order=20,
        permissions=(MEMBERSHIP,),
    ),
]

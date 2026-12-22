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
from app.modules.membership.router import UI_TAB
from app.modules.membership.service import MEMBERSHIP, PAYMENT, MembershipService, Row

_TERM_TONE = {Status.EXPIRING: WARNING, Status.EXPIRED: DANGER, Status.USED_UP: DANGER}


def _rows(q: AttentionQuery) -> list[Row]:
    """The current membership of every athlete the viewer may see, read once for both
    sources."""
    return q.once(
        "membership.rows", lambda: MembershipService(q.session, q.ctx, q.perms).rows(q.today)
    )


def _name(row: Row) -> str:
    return f"{row.athlete.last_name} {row.athlete.first_name}"


def debts(q: AttentionQuery) -> Iterator[AttentionItem]:
    if UI_TAB + "debtors" in hidden_ui(q.session, q.ctx.actor):
        return  # the administrator hid the debtors from this coach
    action = "membership.payment.add" if q.perms.can(f"{PAYMENT}.create") else DEFAULT_ACTION
    for r in _rows(q):
        if r.debt <= 0:
            continue
        m = r.membership
        yield AttentionItem(
            key=m.id,
            # Another amount is another matter: a payment came in, the price was changed.
            occurrence=f"debt:{r.debt.normalize():f}",
            title=q.t.gettext("membership.attention.debt"),
            subject=_name(r),
            detail=q.t.gettext(
                "membership.attention.debt_amount", amount=domain.fmt_money(r.debt, m.currency)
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
        if tone is None or UI_TAB + r.status.value in hidden:
            continue
        m = r.membership
        left = r.usage.left if r.usage is not None else None
        detail = ""
        if r.status == Status.EXPIRING and domain.running_low(left, m.sessions_total):
            detail = q.t.ngettext("membership.flag.left", left or 0)
        yield AttentionItem(
            key=m.id,
            # Not ``r.ends``: under a freeze without a last day it moves every day.
            occurrence=f"{r.status.value}:{domain.last_day(m).isoformat()}:{m.sessions_total}",
            title=q.t.gettext(f"membership.attention.{r.status.value}"),
            subject=_name(r),
            detail=detail,
            # Used up is over now, whatever day the membership was to end.
            due=None if r.status == Status.USED_UP else r.ends,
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

"""What the list of memberships shows for its address: the tab, the filters and what of
them the viewer may use. One place for the page, the API and the renewal of a whole list."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import Select

from app.core.context import ClubContext
from app.core.filters import QUICK, Field, FilterBar, Option, Params
from app.core.i18n import Translator
from app.core.rbac.service import PermissionService
from app.core.ui import hidden_ui
from app.modules.athletes.filters import PERSON, athlete_filters, search_placeholder
from app.modules.membership.service import PAYMENT, SESSIONS_TAB, TABS, MembershipService, Row

# ---- interface elements the administrator can hide (Settings -> Interface) -----

DEBTORS_TAB = "debtors"
UI_TAB = "ui:membership.tab."  # + tab name; "active" always stays
UI_FILTER_CLUB = "ui:membership.filter.club"
UI_FILTER_PLAN = "ui:membership.filter.plan"


def visible_tabs(
    hidden: frozenset[str], sessions: bool = True, *, payments: bool
) -> tuple[str, ...]:
    """The tabs offered to the viewer. ``sessions``: the club counts trainings (without
    it there is nothing to be used up, so that tab is not offered). ``payments``: the
    viewer may read payments; who owes is itself about money."""
    return tuple(
        t
        for t in TABS
        if (t == "active" or UI_TAB + t not in hidden)
        and (sessions or t != SESSIONS_TAB)
        and (payments or t != DEBTORS_TAB)
    )


def require_tab(perms: PermissionService, tab: str | None) -> None:
    """The list of those who owe, asked for by its address, needs the right to payments."""
    if tab == DEBTORS_TAB:
        perms.require(f"{PAYMENT}.read")


def visible_filters(hidden: frozenset[str], club: str, plan: str) -> tuple[str, str]:
    """A hidden filter filters nothing, also when its parameter is passed by hand."""
    return (
        "" if UI_FILTER_CLUB in hidden else club,
        "" if UI_FILTER_PLAN in hidden else plan,
    )


@dataclass(frozen=True)
class ListQuery:
    """A list somebody asked for, with everything they may not use left out."""

    tab: str
    tabs: tuple[str, ...]
    club_id: str
    plan_id: str
    has_sessions: bool
    bar: FilterBar | None = None  # of the page; the API has the club and the plan only
    narrow: Select[tuple[str]] | None = None  # the athletes the filters of people leave

    @property
    def params(self) -> Sequence[tuple[str, str]]:
        if self.bar is not None:
            return [("tab", self.tab), *self.bar.filter_params()]
        return [("tab", self.tab), ("club", self.club_id), ("plan", self.plan_id)]

    @property
    def query(self) -> str:
        """The same list as the part of an address after "?"."""
        return urlencode([(k, v) for k, v in self.params if v])

    def rows(self, svc: MembershipService, today: date) -> list[Row]:
        rows = svc.rows(
            today,
            tab=self.tab,
            member_club_id=self.club_id,
            plan_id=self.plan_id,
            narrow=self.narrow,
        )
        first, last = self.bar.days("ends") if self.bar is not None else (None, None)
        return [r for r in rows if (first or r.ends) <= r.ends <= (last or r.ends)]


def asked(
    db: Any,
    ctx: ClubContext,
    perms: PermissionService,
    svc: MembershipService,
    tab: str | None,
    club: str | None = "",
    plan: str | None = "",
) -> ListQuery:
    """A tab that is not there (or is hidden) falls back to «Активні»."""
    hidden = hidden_ui(db, ctx.actor)
    require_tab(perms, tab)
    has_sessions = svc.has_sessions()
    tabs = visible_tabs(hidden, has_sessions, payments=perms.can_read(PAYMENT))
    club_id, plan_id = visible_filters(hidden, club or "", plan or "")
    shown = tab if tab in tabs else "active"
    return ListQuery(str(shown), tabs, club_id, plan_id, has_sessions)


def _fields(
    svc: MembershipService, hidden: frozenset[str], t: Translator, *, in_club: bool = False
) -> list[Field]:
    """What the list itself is filtered by: the club, the plan, the last day. The rest
    are the filters of people. A single club is no choice, but an address that names it
    (``in_club``) keeps its filter."""
    clubs, plans = svc.clubs(), svc.plans.all()
    fields = []
    if (len(clubs) > 1 or in_club) and UI_FILTER_CLUB not in hidden:
        options = tuple(Option(c.id, c.label, c.color) for c in clubs)
        label = t.gettext("membership.filter.club")
        fields.append(
            Field(
                "club",
                label,
                "choice",
                options,
                place=QUICK,
                everything=t.gettext("membership.filter.all_clubs"),
            )
        )
    if plans and UI_FILTER_PLAN not in hidden:
        options = tuple(Option(p.id, p.name) for p in plans)
        label = t.gettext("membership.field.plan_id")
        fields.append(
            Field(
                "plan",
                label,
                "choice",
                options,
                place=QUICK,
                everything=t.gettext("membership.filter.all_plans"),
            )
        )
    label = t.gettext("membership.field.end_date")
    fields.append(Field("ends", label, "dates", place="money"))
    return fields


def opened(
    db: Any,
    ctx: ClubContext,
    perms: PermissionService,
    svc: MembershipService,
    t: Translator,
    params: Params,
) -> ListQuery:
    """The list of a page, by the parameters of its address: the tab, the search and every
    filter of the bar. The renewal of a whole list reads the same address, so it takes
    those the list shows."""
    base = asked(db, ctx, perms, svc, next(iter(params.get("tab", ())), None))
    people = athlete_filters(db, ctx, perms, t, params, own=PERSON, skip=("membership_state",))
    in_club = any(params.get("club", ()))
    fields = _fields(svc, hidden_ui(db, ctx.actor), t, in_club=in_club)
    bar = FilterBar(
        "membership",
        "/membership",
        [*fields, *people.fields],
        params,
        t,
        placeholder=t.gettext(search_placeholder(perms)),
        keep=[("tab", base.tab)],
    )
    return replace(
        base,
        club_id=bar.one("club"),
        plan_id=bar.one("plan"),
        bar=bar,
        narrow=people.ids(people.read(params), bar.q),
    )

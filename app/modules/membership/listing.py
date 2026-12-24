"""What the list of memberships shows for its address: the tab, the filters and what of
them the viewer may use. One place for the page, the API and the renewal of a whole list."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any
from urllib.parse import urlencode

from app.core.context import ClubContext
from app.core.rbac.service import PermissionService
from app.core.ui import hidden_ui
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

    @property
    def params(self) -> dict[str, str]:
        return {"tab": self.tab, "club": self.club_id, "plan": self.plan_id}

    @property
    def query(self) -> str:
        """The same list as the part of an address after "?"."""
        return urlencode({k: v for k, v in self.params.items() if v})

    def rows(self, svc: MembershipService, today: date) -> list[Row]:
        return svc.rows(today, tab=self.tab, member_club_id=self.club_id, plan_id=self.plan_id)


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

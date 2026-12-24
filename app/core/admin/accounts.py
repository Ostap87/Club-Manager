"""The administrator's list of users: the search, the filters and the page of accounts.

Of every account the viewer may see only what the filters ask is read; the accounts
themselves are read for one page. A choice, a count and the search know nothing of the
accounts the viewer is not shown (``UserAdminService.visible``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.core.admin.service import UserAdminService, UserRow
from app.core.config import Settings
from app.core.context import Actor
from app.core.filters import QUICK, Field, FilterBar, Option, Params
from app.core.i18n import Translator
from app.core.invitations.service import InvitationService, state_of
from app.core.models import ClubRole, Invitation, Role, User, UserClub
from app.core.names import sort_key
from app.core.search import matches, words
from app.core.web.paging import Pager

BASE = "/admin/users"
STAFF, CABINET = "staff", "cabinet"
ACTIVE, OFF = "active", "off"


@dataclass(frozen=True)
class AccountPage:
    bar: FilterBar
    pager: Pager[str]
    rows: list[UserRow]
    invitations: list[tuple[Invitation, str, list[str]]]
    total: int  # of what is looked for: the accounts, or the invitations
    only_invitations: bool


def _fields(
    accounts: Sequence[Any], waiting: Sequence[tuple[Invitation, str]], t: Translator, asked: Params
) -> list[Field]:
    """A filter stands where it has something to choose from, or the address names it."""

    def options(prefix: str, values: Sequence[str]) -> tuple[Option, ...]:
        return tuple(Option(v, t.gettext(f"{prefix}.{v}")) for v in values)

    roles = {a.club_role for a in accounts} | {inv.invited_role.value for inv, _s in waiting}
    states = {state for _inv, state in waiting}
    out = []
    if asked.get("kind") or len({a.role == Role.ATHLETE.value for a in accounts}) == 2:
        found = options("admin.users.filter.kind", (STAFF, CABINET))
        out.append(Field("kind", t.gettext("admin.users.filter.kind"), "choice", found, QUICK))
    if asked.get("state") or any(not a.is_active and a.deleted_at is None for a in accounts):
        found = options("admin.users.filter.state", (ACTIVE, OFF))
        out.append(Field("state", t.gettext("admin.users.status"), "choice", found, QUICK))
    if len(roles) > 1 or asked.get("role"):
        found = options("role", [r.value for r in ClubRole if r.value in roles])
        out.append(Field("role", t.gettext("admin.users.role"), "multi", found, "person"))
    if asked.get("signed") or any(a.last_login_at is None for a in accounts):
        found = options("admin.users.filter.signed", ("never",))
        label = t.gettext("admin.users.last_login")
        out.append(Field("signed", label, "choice", found, "other"))
    if states or asked.get("invite"):
        found = options("admin.users.filter.invite", ("pending", "expired"))
        label = t.gettext("admin.users.filter.invite")
        hint = "admin.users.filter.invite.hint"
        out.append(Field("invite", label, "choice", found, "other", hint=hint))
    return out


def accounts_page(
    db: Session,
    actor: Actor,
    settings: Settings,
    t: Translator,
    params: Params,
    *,
    deleted: bool = False,
) -> AccountPage:
    svc = UserAdminService(db, actor, settings)
    invites = InvitationService(db, settings)
    accounts = db.execute(
        svc.visible(include_deleted=deleted).with_only_columns(
            User.id,
            User.display_name,
            User.username,
            User.is_active,
            User.last_login_at,
            User.deleted_at,
            UserClub.role,
            UserClub.club_role,
        )
    ).all()
    waiting = [(inv, state_of(inv)) for inv in invites.waiting(actor)]
    bar = FilterBar(
        "accounts",
        BASE,
        _fields(accounts, waiting, t, params),
        params,
        t,
        t.gettext("admin.users.filter.search"),
        keep=[("deleted", "true" if deleted else "")],
    )
    terms, roles = words(bar.q), set(bar.many("role"))
    kind, state, never = bar.one("kind"), bar.one("state"), bool(bar.one("signed"))
    invite = bar.one("invite")

    def fits(a: Any) -> bool:
        return (
            (not kind or (a.role == Role.ATHLETE.value) == (kind == CABINET))
            and (not state or (a.deleted_at is None and a.is_active == (state == ACTIVE)))
            and (not roles or a.club_role in roles)
            and (not never or a.last_login_at is None)
            and (not bar.q or (bool(terms) and matches(terms, a.display_name, a.username)))
        )

    # An invitation is of the staff and has neither a state of an account nor a sign-in.
    asked = [
        (inv, s)
        for inv, s in waiting
        if not (kind == CABINET or state or never)
        and (not invite or s == invite)
        and (not roles or inv.invited_role.value in roles)
        and (not bar.q or (bool(terms) and matches(terms, inv.display_name)))
    ]
    found = [] if invite else [a for a in accounts if fits(a)]
    found.sort(key=lambda a: (sort_key(a.display_name), a.id))
    pager = bar.paginate([str(a.id) for a in found])
    return AccountPage(
        bar=bar,
        pager=pager,
        rows=svc.list(ids=pager.rows, include_deleted=deleted),
        invitations=[(inv, s, invites.describe(inv)) for inv, s in asked],
        total=len(asked) if invite else len(found),
        only_invitations=bool(invite),
    )

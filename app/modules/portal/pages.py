"""The pages of the personal cabinet: the first one ("/my") says what is next and what
needs the person, the others hold the cards of the modules, one subject a page.

The portal knows no module: a card names its page (``PortalCard.section``) and its lines for
the first page (``PortalCard.brief``); the trainings ahead come from
``athlete.portal_training``. A page without a card is not offered, neither here nor in the
menu."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import read_once
from app.core.i18n import Translator
from app.core.invitations.service import aware
from app.core.models import ChangeStatus, Role
from app.core.modules.registry import ModuleAccess, registry
from app.core.web.templating import Page
from app.modules.athletes import selfedit
from app.modules.athletes.coach_contacts import family_contacts
from app.modules.athletes.extensions import (
    PORTAL_CARD,
    PORTAL_DOCUMENTS,
    PORTAL_PAYMENT,
    PORTAL_RESULTS,
    PORTAL_SECTIONS,
    PORTAL_TRAINING,
    PORTAL_TRAININGS,
    FamilyContact,
    PortalBrief,
    PortalCard,
    PortalTraining,
)
from app.modules.athletes.models import Athlete
from app.modules.portal import minors
from app.modules.portal.service import Mine, PortalService, sees_coach_contacts

log = logging.getLogger(__name__)

HOME = "/my"
PROFILE = "/my/profile"
HISTORY = "/my/history"
ICONS = {
    PORTAL_TRAINING: "calendar",
    PORTAL_PAYMENT: "wallet",
    PORTAL_DOCUMENTS: "document",
    PORTAL_RESULTS: "trophy",
}
# Which of an account's children the pages show; written by the server, read by
# static/js/entry-code.js too.
CHILD_COOKIE = "scm_child"
TONES = ("danger", "warning", "accent", "muted")  # the most pressing first
PRESSING = ("danger", "warning")
DECIDED_FOR = timedelta(days=7)  # how long the first page names a decided request
OFF_SHOWN = 2  # cancelled trainings named before the next one that takes place


def choose(page: Page, mine: Sequence[Mine], asked: str) -> Mine | None:
    """Whose cabinet to show: the one asked for (``?a=``), else the one looked at last, else
    the first. The choice goes along to the other pages."""
    kept = page.request.cookies.get(CHILD_COOKIE) or ""
    for wanted in (asked, kept):
        for m in mine:
            if m.athlete.id == wanted:
                if len(mine) > 1:
                    page.remember(CHILD_COOKIE, wanted)
                return m
    return mine[0] if mine else None


@dataclass(frozen=True)
class Card:
    card: PortalCard
    data: dict[str, Any]


def children(session: Session, ctx: ClubContext) -> list[Mine]:
    """The athletes of the account: the page and its menu ask for the same ones, so they are
    read once a request."""
    key = ("portal.mine", ctx.club_id, ctx.actor.user_id)
    if key not in session.info:
        session.info[key] = PortalService(session, ctx).mine(ctx.today())
    found: list[Mine] = session.info[key]
    return found


def _items(session: Session, club_id: str) -> list[PortalCard]:
    """The cards of the modules the club shows to athletes, in their order; read once a
    request, as ``children``."""
    key = ("portal.items", club_id)
    if key not in session.info:
        access = ModuleAccess(session, club_id)
        session.info[key] = sorted(
            (
                item
                for module, item in registry.extensions(PORTAL_CARD)
                if isinstance(item, PortalCard) and access.is_enabled(module, Role.ATHLETE)
            ),
            key=lambda c: c.order,
        )
    found: list[PortalCard] = session.info[key]
    return found


def _contacts(
    session: Session, ctx: ClubContext, athlete: Athlete, coach_ids: Iterable[str | None]
) -> dict[str, FamilyContact]:
    """Whom of these coaches this account may call, by user id: the one place that decides
    it for the pages and the API, by whose cabinet it is and by the coach's agreement."""
    today = ctx.today()
    mine = next((m for m in children(session, ctx) if m.athlete.id == athlete.id), None)
    if mine is None or not sees_coach_contacts(mine, today):
        return {}
    return family_contacts(session, ctx.club_id, athlete, coach_ids)


def _parents_pay(session: Session, ctx: ClubContext, athlete: Athlete) -> bool:
    """The cabinet is the own one of an athlete under 18 and a parent has the cabinet too:
    the money is the parents' to see (``minors.parents_pay``). Asked once a request."""
    key = ("portal.parents_pay", ctx.club_id, ctx.actor.user_id, athlete.id)
    if key not in session.info:
        mine = next((m for m in children(session, ctx) if m.athlete.id == athlete.id), None)
        session.info[key] = mine is not None and minors.parents_pay(session, mine, ctx.today())
    return bool(session.info[key])


def _drawn(session: Session, ctx: ClubContext, athlete: Athlete, item: PortalCard) -> Card | None:
    """The card of the athlete, None while it has nothing to say. The page, the marks of the
    other children and the menu ask for the same ones: drawn once a request."""
    if item.context is None:
        return Card(item, {})
    drawn = session.info.setdefault("portal.cards", {})
    key = (ctx.club_id, athlete.id, item.key)
    if key not in drawn:
        data = item.context(session, ctx.club_id, athlete, ctx.today())
        if data is not None and item.coaches is not None:
            data = {**data, "contacts": _contacts(session, ctx, athlete, item.coaches(data))}
        if data is not None and _parents_pay(session, ctx, athlete):
            # ``card.parents_pay``: a card about money shows a line instead of the sums.
            data = {**data, "parents_pay": True}
        drawn[key] = None if data is None else Card(item, data)
    found: Card | None = drawn[key]
    return found


def cards(session: Session, ctx: ClubContext, athlete: Athlete, section: str = "") -> list[Card]:
    """What the enabled modules have to say to this athlete, in their order: of one page, or
    of all (then also the modules that give only lines for the first page)."""
    items = _items(session, ctx.club_id)
    if section:
        items = [i for i in items if i.section == section and i.template]
    return [c for i in items if (c := _drawn(session, ctx, athlete, i)) is not None]


def link(href: str, athlete: Athlete) -> str:
    return f"{href}{'&' if '?' in href else '?'}a={athlete.id}"


@dataclass(frozen=True)
class FirstPage:
    # The next one with the others of its day; before them, those that are off.
    trainings: list[PortalTraining]
    briefs: list[PortalBrief]
    sections: list[str]


def _request_lines(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Translator
) -> list[PortalBrief]:
    """The person's own requests to change the data: the last decision, and that one waits."""
    waiting, decided = selfedit.own_requests(session, ctx, athlete, decided=1)
    lines = []
    for cr in decided:
        if cr.decided_at and ctx.local_now() - aware(cr.decided_at) < DECIDED_FOR:
            tone = "warning" if cr.status == ChangeStatus.REJECTED.value else "accent"
            text = t.gettext(f"portal.brief.request.{cr.status}")
            lines.append(PortalBrief(text, tone, PROFILE))
    if waiting:
        lines.append(PortalBrief(t.gettext("portal.brief.request.pending"), "muted", PROFILE))
    return lines


def pressing(
    session: Session, ctx: ClubContext, mine: Sequence[Mine], t: Translator
) -> frozenset[str]:
    """The children with a line that asks for an action: their tabs are marked, so the first
    page of one child does not hide what another one needs."""
    return frozenset(
        m.athlete.id
        for m in mine
        if any(b.tone in PRESSING for b in _briefs(session, ctx, m.athlete, t))
    )


def first_page(session: Session, ctx: ClubContext, athlete: Athlete, t: Translator) -> FirstPage:
    found = cards(session, ctx, athlete)
    has = {c.card.section for c in found if c.card.template}
    return FirstPage(
        [_with_action(x, found, athlete, t) for x in _next(session, ctx, athlete, t)],
        _briefs(session, ctx, athlete, t),
        [s for s in PORTAL_SECTIONS if s in has],
    )


def _with_action(
    training: PortalTraining, found: Sequence[Card], athlete: Athlete, t: Translator
) -> PortalTraining:
    """The training with what a module offers to do about it."""
    if training.off:
        return training
    for c in found:
        if c.card.training and (action := c.card.training(athlete, c.data, training, t)):
            return replace(training, action=replace(action, href=link(action.href, athlete)))
    return training


def _briefs(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Translator
) -> list[PortalBrief]:
    """The lines of the first page. Its own and the marks of the tabs ask for the same ones:
    read once a request."""
    key = ("portal.briefs", ctx.club_id, ctx.actor.user_id, athlete.id, t.lang)
    return [*read_once(session, key, lambda: _read_briefs(session, ctx, athlete, t))]


def _read_briefs(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Translator
) -> list[PortalBrief]:
    briefs = [
        replace(b, href=link(b.href, athlete)) for b in _request_lines(session, ctx, athlete, t)
    ]
    for item in _items(session, ctx.club_id):
        # A card without lines is not drawn for the sake of the mark of another child.
        if item.brief is None or (c := _drawn(session, ctx, athlete, item)) is None:
            continue
        for b in item.brief(session, ctx, athlete, c.data, t):
            briefs.append(replace(b, href=link(b.href or f"{HOME}/{item.section}", athlete)))
    briefs.sort(key=lambda b: TONES.index(b.tone))
    return briefs


def _next(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Translator
) -> list[PortalTraining]:
    now = ctx.local_now()
    ahead = [
        training
        for module, source in registry.extensions(PORTAL_TRAININGS)
        if ModuleAccess(session, ctx.club_id).is_enabled(module, Role.ATHLETE)
        for training in source(session, ctx.club_id, athlete, now, t)
    ]
    ahead.sort(key=lambda x: (x.day, x.starts_at))
    at = next((i for i, x in enumerate(ahead) if not x.off), None)
    if at is None:
        return ahead[:OFF_SHOWN]
    # The rest of that day too: after a private training there may be one of the group.
    shown = [*ahead[:at][:OFF_SHOWN], *(x for x in ahead[at:] if x.day == ahead[at].day)]
    contacts = _contacts(session, ctx, athlete, {x.contact_of for x in shown})
    return [replace(x, contact=contacts.get(x.contact_of)) for x in shown]


def offered(section: str) -> Callable[[Session, ClubContext], bool]:
    """``NavItem.shown``: some athlete of the account has a card on this page. The menu is
    built several times a request; the answer is kept for that long."""

    def shown(session: Session, ctx: ClubContext) -> bool:
        key = ("portal.section", ctx.club_id, ctx.actor.user_id, section)
        if key not in session.info:
            session.info[key] = any(
                item.section == section
                and item.template
                and _drawn(session, ctx, m.athlete, item) is not None
                for m in children(session, ctx)
                for item in _items(session, ctx.club_id)
            )
        return bool(session.info[key])

    return shown

"""The pages of the personal cabinet: the first one ("/my") says what is next and what
needs the person, the others hold the cards of the modules, one subject a page.

The portal knows no module: a card names its page (``PortalCard.section``) and its lines for
the first page (``PortalCard.brief``); the trainings ahead come from
``athlete.portal_training``. A page without a card is not offered, neither here nor in the
menu."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.models import Role
from app.core.modules.registry import ModuleAccess, registry
from app.core.web.templating import Page
from app.modules.athletes.extensions import (
    PORTAL_CARD,
    PORTAL_DOCUMENTS,
    PORTAL_PAYMENT,
    PORTAL_RESULTS,
    PORTAL_SECTIONS,
    PORTAL_TRAINING,
    PORTAL_TRAININGS,
    PortalBrief,
    PortalCard,
    PortalTraining,
)
from app.modules.athletes.models import Athlete
from app.modules.portal.service import Mine, PortalService

log = logging.getLogger(__name__)

HOME = "/my"
PROFILE = "/my/profile"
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


def _items(session: Session, club_id: str, point: str, kind: Any) -> list[Any]:
    access = ModuleAccess(session, club_id)
    return [
        item
        for module, item in registry.extensions(point)
        if isinstance(item, kind) and access.is_enabled(module, Role.ATHLETE)
    ]


def _drawn(session: Session, ctx: ClubContext, athlete: Athlete, item: PortalCard) -> Card | None:
    if item.context is None:
        return Card(item, {})
    data = item.context(session, ctx.club_id, athlete, ctx.today())
    return None if data is None else Card(item, data)


def cards(session: Session, ctx: ClubContext, athlete: Athlete, section: str = "") -> list[Card]:
    """What the enabled modules have to say to this athlete, in their order: of one page, or
    of all (then also the modules that give only lines for the first page)."""
    items = sorted(_items(session, ctx.club_id, PORTAL_CARD, PortalCard), key=lambda c: c.order)
    if section:
        items = [i for i in items if i.section == section and i.template]
    return [c for i in items if (c := _drawn(session, ctx, athlete, i)) is not None]


def link(href: str, athlete: Athlete) -> str:
    return f"{href}{'&' if '?' in href else '?'}a={athlete.id}"


@dataclass(frozen=True)
class FirstPage:
    trainings: list[PortalTraining]  # the next one last; before it, those that are off
    briefs: list[PortalBrief]
    sections: list[str]


def first_page(session: Session, ctx: ClubContext, athlete: Athlete, t: Translator) -> FirstPage:
    found = cards(session, ctx, athlete)
    briefs: list[PortalBrief] = []
    for c in found:
        if c.card.brief is None:
            continue
        for b in c.card.brief(session, ctx, athlete, c.data, t):
            briefs.append(replace(b, href=link(b.href or f"{HOME}/{c.card.section}", athlete)))
    briefs.sort(key=lambda b: TONES.index(b.tone))
    has = {c.card.section for c in found if c.card.template}
    return FirstPage(
        _next(session, ctx, athlete, t), briefs, [s for s in PORTAL_SECTIONS if s in has]
    )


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
    return [*ahead[:at][:OFF_SHOWN], ahead[at]]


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
                for m in PortalService(session, ctx).mine(ctx.today())
                for item in _items(session, ctx.club_id, PORTAL_CARD, PortalCard)
            )
        return bool(session.info[key])

    return shown

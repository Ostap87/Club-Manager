"""The history of one athlete: what happened and when, newest first, a plain sentence a line.

The lines come from the records of the modules (``athlete.timeline``), never from the change
log: a deleted record has no line, and nobody learns more here than on the pages the records
are on. The staff sees the lines of the modules that are on, not hidden from them, and whose
data they may read; a personal cabinet those of the modules the club shows to athletes."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date
from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi import Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.models import Role
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.core.ui import blocked_path
from app.modules.athletes.extensions import (
    HISTORY_KINDS,
    TIMELINE,
    TimelineEntry,
    TimelineProvider,
    in_cabinet,
)
from app.modules.athletes.models import Athlete
from app.modules.athletes.views import _visible

PAGE = 20


@dataclass(frozen=True)
class History:
    lines: list[tuple[str, TimelineEntry]]  # (kind, entry): those shown
    kinds: list[str]  # of all the lines the viewer has
    kind: str  # the chosen one; empty: all
    total: int  # of the chosen kind
    # The payments are left out: the athlete is under 18 and the parents see them.
    parents_pay: bool = False
    asked: int = PAGE  # how many lines were asked for, in whole portions

    @property
    def more(self) -> int:
        """How many to show after "more"; 0: these are all."""
        return len(self.lines) + PAGE if self.total > len(self.lines) else 0


def opened(
    session: Session, ctx: ClubContext, perms: PermissionService, e: TimelineEntry
) -> TimelineEntry:
    """The entry for a member of the staff: no link to a page that would refuse them."""
    if e.href and (
        (e.needs and not perms.can_read(e.needs))
        or blocked_path(session, ctx.actor, e.href.partition("#")[0])
    ):
        return replace(e, href=None)
    return e


def _number(raw: str) -> int:
    asked = int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 7 else PAGE
    return max(PAGE, -(-asked // PAGE) * PAGE)


def _gather(
    session: Session,
    ctx: ClubContext,
    athlete: Athlete,
    t: Translator,
    providers: Iterable[TimelineProvider],
    kind: str,
    n: str,
    parents_pay: bool = False,
) -> History:
    today: date = ctx.today()
    found: list[tuple[str, TimelineEntry]] = []
    if athlete.joined_date:
        joined = t.gettext("athletes.timeline.joined")
        found.append(("club", TimelineEntry(athlete.joined_date, "joined", joined, icon="star")))
    hidden = False
    for p in providers:
        if p.money and parents_pay:
            hidden = True
            continue
        found += [(p.kind, e) for e in p.entries(session, ctx, athlete, t)]
    found = [x for x in found if x[1].on <= today]
    present = {k for k, _e in found}
    kinds = [k for k in HISTORY_KINDS if k in present]
    kind = kind if kind in present else ""
    if kind:
        found = [x for x in found if x[0] == kind]
    # Within a day the order of the kinds: the payment above the membership it is for.
    order = {k: i for i, k in enumerate(HISTORY_KINDS)}
    found.sort(key=lambda x: (-x[1].on.toordinal(), order[x[0]]))
    return History(found[: _number(n)], kinds, kind, len(found), hidden, _number(n))


def staff(
    session: Session,
    ctx: ClubContext,
    perms: PermissionService,
    athlete: Athlete,
    t: Translator,
    kind: str = "",
    n: str = "",
) -> History:
    """The caller has checked that the viewer may see the athlete."""
    providers = [
        p for p in _visible(session, ctx, perms, TIMELINE) if isinstance(p, TimelineProvider)
    ]
    got = _gather(session, ctx, athlete, t, providers, kind, n)
    lines = [(k, opened(session, ctx, perms, e)) for k, e in got.lines]
    return replace(got, lines=lines)


def cabinet(
    session: Session,
    ctx: ClubContext,
    athlete: Athlete,
    t: Translator,
    kind: str = "",
    n: str = "",
    *,
    parents_pay: bool,
) -> History:
    """The caller has checked whose cabinet it is; ``parents_pay``: ``minors.parents_pay``."""
    if not in_cabinet(ctx):  # the lines and their links are made for the viewer
        raise ValueError("not a personal cabinet")
    access = ModuleAccess(session, ctx.club_id)
    providers = [
        p
        for module, p in registry.extensions(TIMELINE)
        if isinstance(p, TimelineProvider) and access.is_enabled(module, Role.ATHLETE)
    ]
    return _gather(session, ctx, athlete, t, providers, kind, n, parents_pay)


def unkept(request: Request, response: Response, events: History, *pages: str) -> Response:
    """One address, two answers (a page and its piece for HTMX): the browser keeps neither.

    With a piece the address of the page it goes into (one of ``pages``) gets what was
    chosen, so that «Back» from a record opens the same list again."""
    here = urlsplit(request.headers.get("HX-Current-URL", ""))
    if request.headers.get("HX-Request") and here.path in pages:
        # A tab named by the address is the one it was opened with, not the one on screen.
        kept = [
            (k, "history" if k == "tab" else v)
            for k, v in parse_qsl(here.query)
            if k not in ("kind", "n")
        ]
        if events.kind:
            kept.append(("kind", events.kind))
        if events.asked > PAGE:
            kept.append(("n", str(events.asked)))
        response.headers["HX-Replace-Url"] = here.path + ("?" + urlencode(kept) if kept else "")
    response.headers["Vary"] = "HX-Request"
    response.headers["Cache-Control"] = "no-store"
    return response

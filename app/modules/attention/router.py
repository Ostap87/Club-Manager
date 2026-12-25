"""The page ``/attention``, the block of the home page and ``/api/v1/attention``. No right
of its own: every item needs the rights of the module it comes from."""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from functools import partial
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import Query, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.config import get_settings
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.filters import FilterBar, multi_params
from app.core.i18n import Translator, get_translator
from app.core.rbac.service import PermissionService
from app.core.search import matches, words
from app.core.tenancy import NotFound
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.attention.schemas import (
    AttentionListOut,
    AttentionOut,
    DecisionIn,
    ItemIn,
    SnoozeIn,
)
from app.modules.attention.service import (
    OPEN,
    SNOOZE_MAX_DAYS,
    STATES,
    AttentionService,
    Entry,
    Group,
    Overview,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["attention"])

# Up to so many items the page shows them at once; more, and it starts with the list of
# kinds, each with its number.
ALL_AT_ONCE = 10
PAGE_SIZE = 15  # items of the page of one kind
WIDGET_LIMIT = 3
SNOOZE_DEFAULT_DAYS = 7


def _address(state: str, source: str = "", page: int = 1, q: str = "") -> str:
    params = {"state": state if state != OPEN else "", "source": source, "q": q}
    if page > 1:
        params["page"] = str(page)
    query = urlencode({k: v for k, v in params.items() if v})
    return f"/attention?{query}" if query else "/attention"


# ---- the page -------------------------------------------------------------------------------


@web.get("/attention")
def attention_page(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    state: Annotated[str, Query()] = OPEN,
    source: Annotated[str, Query()] = "",
    number: Annotated[str, Query(alias="page")] = "1",
) -> Response:
    state = state if state in STATES else OPEN
    overview = AttentionService(db, ctx, perms, page.t).overview()
    groups = overview.groups(state)
    several = len(groups) > 1
    chosen = next((s for s in overview.sources if s.key == source), None)
    asked_kind = chosen
    bar = FilterBar(
        "attention",
        "/attention",
        [],
        multi_params(page.request.query_params.multi_items()),
        page.t,
        page.t.gettext("attention.search"),
        keep=[("state", state if state != OPEN else ""), ("source", chosen.key if chosen else "")],
    )
    counts = overview.counts()
    if bar.q:
        terms = words(bar.q)

        def found(e: Entry) -> bool:
            return bool(terms) and matches(terms, e.item.subject, e.item.title, e.item.detail)

        for g in groups:
            g.entries = [e for e in g.entries if found(e)]
        groups = [g for g in groups if g.entries]
        counts = dict(Counter(e.state for e in overview.entries if found(e)))
        counts = {s: counts.get(s, 0) for s in STATES}
    total = sum(len(g.entries) for g in groups)
    kinds: list[Group] = []
    if chosen is None and total > ALL_AT_ONCE:
        if len(groups) == 1:  # a list of one kind would only be one more tap
            chosen = groups[0].source
        else:
            # What is broken or overdue first; inside, the order of the sections.
            kinds = sorted(groups, key=lambda g: g.urgent == 0)
    shown, pages, current = ([] if kinds else groups), 1, 1
    if chosen is not None:
        shown = [g for g in groups if g.source.key == chosen.key]
        total = sum(len(g.entries) for g in shown)
        pages = max(1, -(-total // PAGE_SIZE))
        asked = int(number) if number.isdecimal() and len(number) < 7 else 1
        current = min(max(asked, 1), pages)
        for g in shown:
            g.entries = g.entries[(current - 1) * PAGE_SIZE : current * PAGE_SIZE]
    today = ctx.today()
    return page.render(
        "attention/list.html",
        groups=shown,
        kinds=kinds,
        several=several and asked_kind is not None,
        bar=bar,
        total=total,
        also=overview.also,
        counts=counts,
        failed=overview.failed,
        failed_names=overview.failed_names(page.t),
        has_sources=bool(overview.sources),
        states=STATES,
        state=state,
        chosen=chosen,
        pages=pages,
        current=current,
        address=partial(_address, q=bar.q),
        back=_address(state, chosen.key if chosen else "", current, bar.q),
        today=today,
        snooze_min=today + timedelta(days=1),
        snooze_default=today + timedelta(days=SNOOZE_DEFAULT_DAYS),
        snooze_max=today + timedelta(days=SNOOZE_MAX_DAYS),
    )


def _back(raw: str) -> str:
    return raw if raw == "/attention" or raw.startswith("/attention?") else "/attention"


def _day(raw: Any) -> date | None:
    try:
        return date.fromisoformat(str(raw or "").strip())
    except ValueError:
        return None


@web.post("/attention/{action}")
async def attention_decide(
    action: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    if action not in ("snooze", "resolve", "reopen"):
        raise NotFound(action)
    form = await request.form()
    svc = AttentionService(db, ctx, perms, page.t)
    source, key = str(form.get("source") or ""), str(form.get("key") or "")
    occurrence = str(form.get("occurrence") or "") or None
    back = _back(str(form.get("back") or ""))
    try:
        if action == "snooze":
            svc.snooze(source, key, _day(form.get("until")), occurrence)
        elif action == "resolve":
            svc.resolve(source, key, occurrence)
        else:
            svc.reopen(source, key)
    except NotFound:
        # The cause went away while the page was open: nothing is left to decide.
        db.rollback()
        return redirect(back, flash=("success", "attention.flash.gone"))
    except ValidationFailed as exc:
        db.rollback()
        return redirect(back, flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    return redirect(back, flash=("success", f"attention.flash.{action}"))


# ---- the block of the home page ---------------------------------------------------------


def widget(db: Session, ctx: ClubContext) -> dict[str, Any]:
    """The most urgent items and how many there are; the block stays away when nothing
    waits (unless a source could not answer: then silence would be a lie)."""
    t = get_translator(get_settings().default_locale)
    overview = AttentionService(db, ctx, PermissionService(db, ctx.actor), t).overview()
    entries = overview.in_state(OPEN)
    if not entries and not overview.failed:
        return {}
    return {
        "entries": entries[:WIDGET_LIMIT],
        "total": len(entries),
        "failed": overview.failed,
        "failed_names": overview.failed_names(t),
        "today": ctx.today(),
        "warning": True,
    }


# ---- API --------------------------------------------------------------------------------------


def _out(e: Entry, t: Translator) -> AttentionOut:
    i = e.item
    return AttentionOut(
        source=e.source.key,
        source_label=t.gettext(e.source.label_key),
        key=i.key,
        occurrence=e.version,
        state=e.state,
        until=e.until,
        title=i.title,
        subject=i.subject,
        detail=i.detail,
        due=i.due,
        since=i.since,
        tone=i.tone,
        href=e.href,
        action=t.gettext(i.action_key),
        athlete_id=i.athlete_id or None,
    )


def _service(db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep) -> AttentionService:
    return AttentionService(db, ctx, perms, get_translator(settings.default_locale))


@api.get("/attention", response_model=AttentionListOut)
def attention_list(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
    state: Annotated[str, Query(pattern="^(open|snoozed|resolved)$")] = OPEN,
    source: Annotated[str | None, Query(max_length=64)] = None,
) -> AttentionListOut:
    """What needs the caller's attention: only the items of the modules whose records the
    caller may read. Most urgent first."""
    svc = _service(db, ctx, perms, settings)
    overview: Overview = svc.overview()
    entries = [e for e in overview.in_state(state) if source in (None, e.source.key)]
    return AttentionListOut(
        items=[_out(e, svc.t) for e in entries],
        counts=overview.counts(),
        failed=[s.key for s in overview.failed],
    )


@api.post("/attention/snooze", response_model=AttentionOut)
def attention_snooze(
    body: SnoozeIn, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> AttentionOut:
    """Put an item aside until a day. The decision is the caller's own."""
    svc = _service(db, ctx, perms, settings)
    entry = svc.snooze(body.source, body.key, body.until, body.occurrence)
    db.commit()
    return _out(entry, svc.t)


@api.post("/attention/resolve", response_model=AttentionOut)
def attention_resolve(
    body: DecisionIn, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> AttentionOut:
    """Mark an item as solved: it stays aside until its cause changes or comes back."""
    svc = _service(db, ctx, perms, settings)
    entry = svc.resolve(body.source, body.key, body.occurrence)
    db.commit()
    return _out(entry, svc.t)


@api.post("/attention/reopen", response_model=AttentionOut)
def attention_reopen(
    body: ItemIn, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> AttentionOut:
    """Return a postponed or solved item to the list."""
    svc = _service(db, ctx, perms, settings)
    entry = svc.reopen(body.source, body.key)
    db.commit()
    return _out(entry, svc.t)

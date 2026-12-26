"""Broadcasts: the window, the check, the history ("/broadcasts") and their API."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from fastapi import HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms
from app.core.clock import club_timezone
from app.core.errors import ValidationFailed
from app.core.filters import QUICK, Field, FilterBar, Option, multi_params
from app.core.i18n import get_translator
from app.core.search import matches, words
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.basket import chosen_ids
from app.modules.broadcast import engine, sources, texts
from app.modules.broadcast.message_types import TEXT
from app.modules.broadcast.models import Broadcast, BroadcastStatus, RecipientStatus
from app.modules.broadcast.people import CHANNELS, Person
from app.modules.broadcast.schemas import (
    BroadcastIn,
    BroadcastOut,
    BroadcastPage,
    ConfirmIn,
    OptionOut,
    OptionsOut,
    PersonOut,
    PreviewOut,
    RecipientOut,
    RecipientsOut,
    RetryIn,
    SelectionIn,
)
from app.modules.broadcast.service import (
    CREATE,
    PAGE_SIZE,
    READ,
    TEXT_MAX,
    TITLE_MAX,
    BroadcastService,
    ListChanged,
    WrongState,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["broadcasts"])

BASE = "/broadcasts"
CHANGED = ("warning", "broadcast.flash.changed")


# ---- the window -----------------------------------------------------------------------


def _read(form: FormData) -> dict[str, Any]:
    """The form as the service takes it. The channels come as "first, then, then"."""
    raw: dict[str, Any] = {
        k: str(v) for k, v in form.items() if isinstance(v, str) and k != "csrf_token"
    }
    # What a kind of message of another module reads; a field sent several times is a list.
    raw["payload"] = {
        k: v if len(v := [str(x) for x in form.getlist(k)]) > 1 else raw[k] for k in raw
    }
    raw["selection"] = {k: [str(v) for v in form.getlist(k)] for k in sources.KINDS}
    raw["channels"] = [str(form.get(f"channel_{n}") or "") for n in (1, 2, 3)]
    if raw.get("when") != "later":
        raw["scheduled_at"] = ""
    elif not raw.get("scheduled_at"):
        raw["scheduled_at"] = "-"  # "later" without a time is an error, not "now"
    return raw


def _values(svc: BroadcastService, b: Broadcast) -> dict[str, Any]:
    at = engine.aware(b.scheduled_at)
    local = at.astimezone(club_timezone(svc.session, b.club_id)) if at else None
    return {
        "title": b.title,
        "text": b.text,
        "message_type": b.message_type,
        "payload": b.payload or {},
        "selection": svc.shown_selection(b),
        "audience": b.audience,
        "about_money": b.about_money and svc.may_see_people(b),
        "channels": list(b.channels or []),
        "text_date": b.text_date.isoformat() if b.text_date else "",
        "when": "later" if local else "now",
        "scheduled_at": local.strftime("%Y-%m-%dT%H:%M") if local else "",
    }


def _window(
    page: Page,
    svc: BroadcastService,
    values: Mapping[str, Any],
    *,
    b: Broadcast | None = None,
    errors: dict[str, str] | None = None,
    options: sources.Options | None = None,
    dropped: bool = False,
) -> Response:
    v = {**values}
    v["scheduled_at"] = "" if v.get("scheduled_at") == "-" else v.get("scheduled_at", "")
    kinds = svc.types()
    return page.render(
        "broadcast/form.html",
        status_code=422 if errors else 200,
        b=b,
        v=v,
        payload=v.get("payload") or {},
        errors=errors or {},
        options=options or svc.sources.options(),
        dropped=dropped,
        kinds=kinds,
        kind=kinds.get(str(v.get("message_type") or TEXT)),
        templates=texts.TEMPLATES,
        tokens=texts.tokens(page.t),
        channels=CHANNELS,
        title_max=TITLE_MAX,
        text_max=TEXT_MAX,
        now=svc.ctx.local_now().strftime("%Y-%m-%dT%H:%M"),
    )


def _blank(selection: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "message_type": TEXT,
        "selection": sources.clean(selection),
        "audience": "family",
        "channels": list(CHANNELS),
        "when": "now",
    }


@web.get(BASE)
def history(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    svc = BroadcastService(db, ctx, perms)
    t = page.t
    states = tuple(Option(s.value, t.gettext(f"broadcast.status.{s}")) for s in BroadcastStatus)
    bar = FilterBar(
        "broadcasts",
        BASE,
        [Field("status", t.gettext("broadcast.field.status"), "choice", states, QUICK)],
        multi_params(page.request.query_params.multi_items()),
        t,
        t.gettext("broadcast.filter.text"),
    )
    pager = bar.paginate(svc.found(bar.q, bar.one("status") or ""), size=PAGE_SIZE)
    rows = svc.page(pager.rows)
    return page.render(
        "broadcast/list.html",
        rows=rows,
        counts=svc.counts(rows),
        labels={b.id: svc.sources.label(page.t, b.selection or {}) for b in rows},
        authors=svc.names(b.sender_id or b.created_by for b in rows),
        can_send=svc.can_send(),
        bar=bar,
        pager=pager,
    )


@web.get(f"{BASE}/new")
def new(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    group: list[str] = Query(default=[]),
    tournament: list[str] = Query(default=[]),
    segment: list[str] = Query(default=[]),
) -> Response:
    """The window; the address may name groups, tournaments and segments to start with
    (never athletes: see ``/broadcasts/start``)."""
    perms.require(CREATE)
    svc = BroadcastService(db, ctx, perms)
    asked = sources.clean({"groups": group, "tournaments": tournament, "segments": segment})
    options = svc.sources.options()
    offered = {
        "groups": {i for i, _name, _n in options.groups},
        "tournaments": {i for i, _name, _on in options.tournaments},
        "segments": {k for k, _n in options.segments},
    }
    chosen = {k: [i for i in asked[k] if i in known] for k, known in offered.items()}
    dropped = any(len(chosen[k]) != len(asked[k]) for k in chosen)
    return _window(page, svc, _blank(chosen), options=options, dropped=dropped)


@web.post(f"{BASE}/start")
async def start(request: Request, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    """Open the window with people chosen on another page: the fields ``athletes``,
    ``groups``, ``tournaments`` and ``segments`` (each may repeat), and optionally
    ``title`` and ``text``."""
    form = await request.form()
    return _opened(
        db,
        BroadcastService(db, ctx, perms),
        {k: [str(v) for v in form.getlist(k)] for k in sources.KINDS},
        back=BASE,
        title=str(form.get("title") or ""),
        text=str(form.get("text") or ""),
    )


@web.post(f"{BASE}/selected")
def start_selected(db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    """The window for the athletes chosen in the list (``athlete.selection_link``). The
    choice stays: the person may go on with another action."""
    perms.require(CREATE)
    ids = chosen_ids(db, ctx, perms)
    if not ids:
        return redirect("/athletes", flash=("error", "athletes.bulk.empty"))
    svc = BroadcastService(db, ctx, perms)
    return _opened(db, svc, {sources.ATHLETES: ids}, back="/athletes")


def _opened(
    db: DbSession,
    svc: BroadcastService,
    selection: dict[str, list[str]],
    *,
    back: str,
    title: str = "",
    text: str = "",
) -> Response:
    """The window of a new draft. Whoever left the club is not in it: said now, not lost on
    the way; with nobody else chosen there is no draft."""
    asked = sources.clean(selection)[sources.ATHLETES]
    b = svc.new_draft(selection, title=title, text=text)
    if asked and sources.empty(b.selection):
        db.rollback()
        return redirect(back, flash=("error", "broadcast.selected.none"))
    db.commit()
    left = len(b.selection[sources.ATHLETES]) < len(asked)
    flash = ("warning", "broadcast.selected.left") if left else None
    return redirect(f"{BASE}/{b.id}/edit", flash=flash)


async def _save(
    request: Request, page: Page, svc: BroadcastService, b: Broadcast | None
) -> Response:
    raw = _read(await request.form())
    if raw.get("template"):
        ready = texts.template(page.t, raw["template"])
        if ready is not None:
            raw["title"], raw["text"] = ready
            raw["about_money"] = raw.get("about_money") or (
                "1" if raw["template"] in texts.MONEY_TEMPLATES else ""
            )
        # Not saved yet: the page comes back with the text filled in, or with the block
        # of another kind of message.
        return _window(page, svc, raw, b=b)
    try:
        saved = svc.update(b, raw, page.t) if b is not None else svc.create(raw, page.t)
    except ValidationFailed as exc:
        svc.session.rollback()
        return _window(page, svc, raw, b=b, errors=exc.errors)
    except WrongState:
        svc.session.rollback()
        return redirect(f"{BASE}/{request.path_params['broadcast_id']}", flash=CHANGED)
    svc.session.commit()
    if raw.get("action") == "draft":
        return redirect(BASE, flash=("success", "broadcast.flash.saved"))
    return redirect(f"{BASE}/{saved.id}/review")


@web.post(BASE)
async def create(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(CREATE)
    return await _save(request, page, BroadcastService(db, ctx, perms), None)


def _draft(svc: BroadcastService, broadcast_id: str) -> Broadcast | None:
    """The draft, or None when it is not one any more."""
    b = svc.get(broadcast_id)
    return b if b.status == BroadcastStatus.DRAFT.value else None


@web.get(f"{BASE}/{{broadcast_id}}/edit")
def edit(broadcast_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(CREATE)
    svc = BroadcastService(db, ctx, perms)
    b = _draft(svc, broadcast_id)
    if b is None:
        return redirect(f"{BASE}/{broadcast_id}", flash=CHANGED)
    return _window(page, svc, _values(svc, b), b=b)


@web.post(f"{BASE}/{{broadcast_id}}/edit")
async def edit_save(
    broadcast_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(CREATE)
    svc = BroadcastService(db, ctx, perms)
    b = _draft(svc, broadcast_id)
    if b is None:
        return redirect(f"{BASE}/{broadcast_id}", flash=CHANGED)
    return await _save(request, page, svc, b)


@web.get(f"{BASE}/{{broadcast_id}}/review")
def review(broadcast_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(CREATE)
    svc = BroadcastService(db, ctx, perms)
    b = _draft(svc, broadcast_id)
    if b is None:
        return redirect(f"{BASE}/{broadcast_id}", flash=CHANGED)
    try:
        seen = svc.preview(b)
    except ValidationFailed as exc:
        return _window(page, svc, _values(svc, b), b=b, errors=exc.errors)
    return page.render(
        "broadcast/review.html", b=b, seen=seen, label=svc.sources.label(page.t, b.selection)
    )


@web.post(f"{BASE}/{{broadcast_id}}/confirm")
async def confirm(
    broadcast_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(CREATE)
    svc = BroadcastService(db, ctx, perms)
    b = svc.get(broadcast_id)
    form = await request.form()
    try:
        svc.confirm(b, str(form.get("fingerprint") or ""))
    except ListChanged:
        db.rollback()
        return redirect(
            f"{BASE}/{broadcast_id}/review", flash=("warning", "broadcast.flash.list_changed")
        )
    except WrongState:
        db.rollback()
        return redirect(f"{BASE}/{broadcast_id}", flash=CHANGED)
    except ValidationFailed as exc:
        db.rollback()
        db.refresh(b)
        return _window(page, svc, _values(svc, b), b=b, errors=exc.errors)
    db.commit()
    done = "scheduled" if b.status == BroadcastStatus.SCHEDULED.value else "sending"
    return redirect(f"{BASE}/{b.id}", flash=("success", f"broadcast.flash.{done}"))


# ---- one broadcast -----------------------------------------------------------------------


@web.get(f"{BASE}/{{broadcast_id}}")
def detail(
    broadcast_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    status: str = "",
) -> Response:
    svc = BroadcastService(db, ctx, perms)
    b = svc.get(broadcast_id)
    if b.status == BroadcastStatus.DRAFT.value and svc.can_send():
        return redirect(f"{BASE}/{b.id}/edit")
    status = status if status in {s.value for s in RecipientStatus} else ""
    people, hidden = svc.recipients(b, status)
    # Only names the viewer sees are searched; how many are left out does not follow the
    # search, or it would tell whether a hidden person is among them.
    bar = FilterBar(
        "broadcast-recipients",
        f"{BASE}/{b.id}",
        [],
        multi_params(page.request.query_params.multi_items()),
        page.t,
        page.t.gettext("broadcast.filter.person"),
        keep=[("status", status)],
    )
    counts = svc.counts([b])[b.id]
    shown: Mapping[str, int] = counts.by_status  # beside the tabs: of those found
    if bar.q:
        terms = words(bar.q)
        found = [
            r
            for r in (svc.recipients(b)[0] if status else people)
            if terms and matches(terms, *(a.full_name for a in r.athletes))
        ]
        people = [r for r in found if status in ("", r.recipient.status)]
        shown = Counter(r.recipient.status for r in found)
    pager = bar.paginate(people, size=PAGE_SIZE)
    who = b.sender_id or b.created_by
    kind = svc.types().get(b.message_type)
    results = kind.result_url(db, b) if kind and kind.result_url and b.started_at else None
    return page.render(
        "broadcast/detail.html",
        b=b,
        counts=counts,
        shown=shown,
        rows=svc.with_attempts(pager.rows),
        bar=bar,
        pager=pager,
        hidden=hidden,
        visible=svc.may_see_people(b),
        label=svc.sources.label(page.t, b.selection or {}),
        author=svc.names([who]).get(who or ""),
        statuses=[s.value for s in RecipientStatus],
        status=status,
        can_send=svc.can_send(),
        type_known=kind is not None,
        results=results,
    )


@web.post(f"{BASE}/{{broadcast_id}}/{{action}}")
async def act(
    broadcast_id: str,
    action: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    """The buttons of a broadcast: cancel, reopen, retry, copy, delete."""
    if action not in ("cancel", "reopen", "retry", "copy", "delete"):
        raise HTTPException(status_code=404)
    if action == "delete":
        perms.require(f"{engine.RESOURCE}.delete")  # administrators only
    else:
        perms.require(CREATE)
    svc = BroadcastService(db, ctx, perms)
    b = svc.get(broadcast_id)
    target, flash = f"{BASE}/{b.id}", ("success", f"broadcast.flash.{action}")
    try:
        if action == "cancel":
            svc.cancel(b)
        elif action == "reopen":
            svc.reopen(b)
            target = f"{BASE}/{b.id}/edit"
        elif action == "retry":
            form = await request.form()
            if not svc.retry(b, unconfirmed=form.get("unconfirmed") == "1"):
                db.rollback()
                return redirect(target, flash=("info", "broadcast.flash.retry_none"))
        elif action == "copy":
            target = f"{BASE}/{svc.copy(b).id}/edit"
        else:
            svc.remove(b)
            target = BASE
    except WrongState:
        db.rollback()
        return redirect(f"{BASE}/{broadcast_id}", flash=CHANGED)
    except ValidationFailed as exc:
        db.rollback()
        return redirect(f"{BASE}/{broadcast_id}", flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    return redirect(target, flash=flash)


# ---- API ----------------------------------------------------------------------------------


def _out(svc: BroadcastService, b: Broadcast) -> BroadcastOut:
    return _many(svc, [b])[0]


def _many(svc: BroadcastService, rows: list[Broadcast]) -> list[BroadcastOut]:
    counts = svc.counts(rows)
    names = svc.names(b.sender_id or b.created_by for b in rows)
    return [
        BroadcastOut(
            id=b.id,
            title=b.title,
            text=b.text,
            status=b.status,
            reason=b.reason,
            message_type=b.message_type,
            payload=dict(b.payload or {}),
            selection=SelectionIn(**svc.shown_selection(b)),
            audience=b.audience,
            about_money=b.about_money and svc.may_see_people(b),
            channels=list(b.channels or []),
            text_date=b.text_date,
            scheduled_at=engine.aware(b.scheduled_at),
            started_at=engine.aware(b.started_at),
            finished_at=engine.aware(b.finished_at),
            created_at=engine.aware(b.created_at) or b.created_at,
            sender=names.get(b.sender_id or b.created_by or ""),
            counts=counts[b.id].by_status,
        )
        for b in rows
    ]


def _people_out(people: list[Person]) -> list[PersonOut]:
    return [
        PersonOut(athletes=[a.full_name for a in p.athletes], relation=p.relation) for p in people
    ]


def _conflict(db: Session, detail: str) -> HTTPException:
    db.rollback()
    return HTTPException(status_code=409, detail=detail)


MOVED_ON = "The broadcast is in another state now"


@api.get(BASE, response_model=BroadcastPage)
def api_list(db: DbSession, ctx: ClubCtx, perms: Perms, page: int = 1) -> BroadcastPage:
    """The caller's broadcasts (an administrator: the club's), the latest first."""
    svc = BroadcastService(db, ctx, perms)
    rows, total = svc.history(page=page)
    return BroadcastPage(total=total, items=_many(svc, rows))


@api.get(f"{BASE}/options", response_model=OptionsOut)
def api_options(db: DbSession, ctx: ClubCtx, perms: Perms) -> OptionsOut:
    """Whom the caller may write to, and what the text may hold."""
    perms.require(CREATE)
    svc = BroadcastService(db, ctx, perms)
    options = svc.sources.options()
    return OptionsOut(
        groups=[OptionOut(id=i, name=name, people=n) for i, name, n in options.groups],
        tournaments=[OptionOut(id=i, name=name) for i, name, _on in options.tournaments],
        segments=[OptionOut(id=k, name=k, people=n) for k, n in options.segments],
        channels=list(CHANNELS),
        placeholders=texts.tokens(get_translator("uk")),
        message_types=list(svc.types()),
    )


@api.post(BASE, response_model=BroadcastOut, status_code=201)
def api_create(body: BroadcastIn, db: DbSession, ctx: ClubCtx, perms: Perms) -> BroadcastOut:
    """Save a draft. Nothing is sent before ``confirm``."""
    svc = BroadcastService(db, ctx, perms)
    b = svc.create(body.model_dump(mode="json"), get_translator("uk"))
    db.commit()
    return _out(svc, b)


@api.get(f"{BASE}/{{broadcast_id}}", response_model=BroadcastOut)
def api_get(broadcast_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> BroadcastOut:
    """One broadcast and how many people are in each state."""
    svc = BroadcastService(db, ctx, perms)
    return _out(svc, svc.get(broadcast_id))


@api.put(f"{BASE}/{{broadcast_id}}", response_model=BroadcastOut)
def api_update(
    broadcast_id: str, body: BroadcastIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> BroadcastOut:
    """Change a draft (409 when it is not one)."""
    perms.require(CREATE)
    svc = BroadcastService(db, ctx, perms)
    b = svc.get(broadcast_id)
    try:
        svc.update(b, body.model_dump(mode="json"), get_translator("uk"))
    except WrongState:
        raise _conflict(db, MOVED_ON) from None
    db.commit()
    return _out(svc, b)


@api.get(f"{BASE}/{{broadcast_id}}/preview", response_model=PreviewOut)
def api_preview(broadcast_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> PreviewOut:
    """The check: how many people, who has no channel, an example of the text."""
    perms.require(CREATE)
    svc = BroadcastService(db, ctx, perms)
    b = svc.get(broadcast_id)
    if b.status != BroadcastStatus.DRAFT.value:
        raise _conflict(db, MOVED_ON)
    seen = svc.preview(b)
    return PreviewOut(
        recipients=len(seen.people),
        reachable=seen.reachable,
        athletes=seen.athletes,
        by_channel=seen.by_channel,
        missing=_people_out(seen.missing),
        without_group=seen.without_group,
        sample_title=seen.sample.title if seen.sample else None,
        sample_text=seen.sample.body if seen.sample else None,
        quiet_until=seen.quiet_until,
        fingerprint=seen.fingerprint,
    )


@api.post(f"{BASE}/{{broadcast_id}}/confirm", response_model=BroadcastOut)
def api_confirm(
    broadcast_id: str, body: ConfirmIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> BroadcastOut:
    """Send, or put on the clock. 409: it is confirmed already, or the people or the
    text are not those of the check."""
    perms.require(CREATE)
    svc = BroadcastService(db, ctx, perms)
    b = svc.get(broadcast_id)
    try:
        svc.confirm(b, body.fingerprint)
    except ListChanged:
        raise _conflict(db, "The recipients or the text changed: check again") from None
    except WrongState:
        raise _conflict(db, MOVED_ON) from None
    db.commit()
    return _out(svc, b)


@api.get(f"{BASE}/{{broadcast_id}}/recipients", response_model=RecipientsOut)
def api_recipients(
    broadcast_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, status: str = ""
) -> RecipientsOut:
    """What became of the message for each person. No addresses and no parents' names."""
    svc = BroadcastService(db, ctx, perms)
    b = svc.get(broadcast_id)
    rows, hidden = svc.recipients(b, status)
    return RecipientsOut(
        visible=svc.may_see_people(b),
        hidden=hidden,
        items=[
            RecipientOut(
                id=r.recipient.id,
                athletes=[a.full_name for a in r.athletes],
                athlete_ids=[a.id for a in r.athletes],
                relation=r.recipient.relation,
                channel=r.recipient.channel,
                status=r.recipient.status,
                sent_at=engine.aware(r.recipient.sent_at),
                next_attempt_at=engine.aware(r.next_attempt_at),
            )
            for r in svc.with_attempts(rows)
        ],
    )


@api.post(f"{BASE}/{{broadcast_id}}/cancel", response_model=BroadcastOut)
def api_cancel(broadcast_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> BroadcastOut:
    """Cancel a draft or a scheduled broadcast, or stop one that is being sent."""
    perms.require(CREATE)
    svc = BroadcastService(db, ctx, perms)
    b = svc.get(broadcast_id)
    try:
        svc.cancel(b)
    except WrongState:
        raise _conflict(db, MOVED_ON) from None
    db.commit()
    return _out(svc, b)


@api.post(f"{BASE}/{{broadcast_id}}/reopen", response_model=BroadcastOut)
def api_reopen(broadcast_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> BroadcastOut:
    """Take a scheduled broadcast back to a draft to change it."""
    perms.require(CREATE)
    svc = BroadcastService(db, ctx, perms)
    b = svc.get(broadcast_id)
    try:
        svc.reopen(b)
    except WrongState:
        raise _conflict(db, MOVED_ON) from None
    db.commit()
    return _out(svc, b)


@api.post(f"{BASE}/{{broadcast_id}}/retry", response_model=BroadcastOut)
def api_retry(
    broadcast_id: str, body: RetryIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> BroadcastOut:
    """Send again to those who did not get it; whoever got it is left alone."""
    perms.require(CREATE)
    svc = BroadcastService(db, ctx, perms)
    b = svc.get(broadcast_id)
    try:
        if not svc.retry(b, unconfirmed=body.unconfirmed):
            db.rollback()
    except WrongState:
        raise _conflict(db, MOVED_ON) from None
    db.commit()
    return _out(svc, b)


@api.post(f"{BASE}/{{broadcast_id}}/copy", response_model=BroadcastOut, status_code=201)
def api_copy(broadcast_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> BroadcastOut:
    """A new draft with the same text and people."""
    perms.require(CREATE)
    svc = BroadcastService(db, ctx, perms)
    new = svc.copy(svc.get(broadcast_id))
    db.commit()
    return _out(svc, new)


@api.delete(f"{BASE}/{{broadcast_id}}", status_code=204)
def api_delete(
    broadcast_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, _admin: AdminActor
) -> Response:
    """Take a broadcast out of the history (administrators); it is kept in the database."""
    svc = BroadcastService(db, ctx, perms)
    try:
        svc.remove(svc.get(broadcast_id))
    except WrongState:
        raise _conflict(db, MOVED_ON) from None
    db.commit()
    return Response(status_code=204)


__all__ = ["READ", "api", "web"]

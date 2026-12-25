"""Renewing many memberships at once: the page (the preview, its rows, the result) and the
JSON API (``renewals.RenewalService``)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.errors import ValidationFailed
from app.core.filters import multi_params
from app.core.rbac.service import PermissionService
from app.core.web.release import ReleasingRoute
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.basket import chosen_ids
from app.modules.membership import domain, listing
from app.modules.membership.renewals import (
    FIELDS,
    MAX_ROWS,
    Preview,
    Renewal,
    RenewalService,
    RenewalStale,
)
from app.modules.membership.schemas import (
    RenewalChange,
    RenewalOut,
    RenewalsIn,
    RenewalSkipOut,
    RenewalsOut,
    RenewalsPreviewIn,
    RenewalsPreviewOut,
)
from app.modules.membership.service import MEMBERSHIP, RENEWABLE, MembershipService, totals

PAGE = "/membership/renewals"
SELECTED = "selected"  # ``from``: the athletes chosen in the list of athletes
WAS = "was:"  # + membership id: what the opened fields of a row started with
OWN = "own:"  # + membership id: which of ``FOLLOW`` a person has typed
FOLLOW = ("end_date", "base_price")  # nobody typed them: they follow the plan and the start
INSTEAD = "instead:"  # + plan id

web = APIRouter(include_in_schema=False, route_class=ReleasingRoute)
api = APIRouter(prefix="/membership/renewals", tags=["membership"], route_class=ReleasingRoute)


def _service(db: Any, ctx: Any, perms: PermissionService, settings: Any) -> RenewalService:
    perms.require(f"{MEMBERSHIP}.read")
    return RenewalService(MembershipService(db, ctx, perms, settings.currency))


# ---- what the form sends --------------------------------------------------------------------
#
# A form of the program holds up to 1000 fields, and a list up to 500 people. So everybody is
# in one field (``ids``), a row that nobody changed is its tick alone (``keep``: the membership
# and the token of what was shown), and only an opened row has fields of its own.


@dataclass
class _Sent:
    ids: list[str] = field(default_factory=list)
    keep: dict[str, str] = field(default_factory=dict)  # membership id -> token
    typed: dict[str, dict[str, str]] = field(default_factory=dict)
    changed: set[str] = field(default_factory=set)  # rows that are not as they were shown
    own: dict[str, set[str]] = field(default_factory=dict)  # row -> what a person typed there
    edit: str = ""  # the row whose «Змінити» was pressed
    blocked: set[str] = field(default_factory=set)  # rows that could not be ticked
    none: list[str] = field(default_factory=list)  # athletes without a membership
    instead: dict[str, str] = field(default_factory=dict)
    back: str = ""  # the list it was opened from: the part of its address after "?"

    @property
    def listed(self) -> bool:
        """Opened from a list of memberships, not from the choice among the athletes."""
        return "tab=" in self.back

    @property
    def back_url(self) -> str:
        return f"/membership?{self.back}" if self.listed else "/athletes"


def _sent(form: Any) -> _Sent:
    def text(name: str) -> str:
        value = form.get(name)
        return value if isinstance(value, str) else ""

    out = _Sent(
        ids=text("ids").split(),
        blocked={v for v in form.getlist("blocked") if isinstance(v, str)},
        none=text("none").split(),
        back=urlencode(parse_qsl(text("back"))),
    )
    for value in form.getlist("keep"):
        if isinstance(value, str):
            membership_id, _, token = value.partition(":")
            out.keep[membership_id] = token
    for name in form:
        if name.startswith(INSTEAD) and text(name):
            out.instead[name.removeprefix(INSTEAD)] = text(name)
        elif name.startswith(WAS):
            membership_id = name.removeprefix(WAS)
            was = dict(zip(FIELDS, (text(name).split("|") + [""] * 4)[:4], strict=True))
            now = {k: text(f"{k}:{membership_id}").strip()[:40] for k in FIELDS}
            if now != was:
                out.changed.add(membership_id)
            plan = now["plan_id"] != was["plan_id"]
            own = {k for k in text(f"{OWN}{membership_id}").split() if k in FOLLOW}
            own |= {k for k in FOLLOW if now[k] != was[k]}
            own = {k for k in own if now[k]}  # emptied: the program's again
            if (plan or now["start_date"] != was["start_date"]) and "end_date" not in own:
                now["end_date"] = ""
            if plan and "base_price" not in own:
                now["base_price"] = ""
            out.own[membership_id] = own
            out.typed[membership_id] = now
    # The row whose «Змінити» was pressed: opened with what the program proposes.
    if edit := text("edit"):
        out.typed.setdefault(edit, {})
        out.edit = edit
    return out


def _tick(rows: Sequence[Renewal], sent: _Sent) -> None:
    """A row that somebody has just put right is one they want."""
    for r in rows:
        if r.id in sent.changed or (r.id in sent.blocked and r.plan is not None):
            r.keep = r.keep or not (r.errors or r.overlaps)


# ---- web --------------------------------------------------------------------------------------


def _context(svc: RenewalService, sent: _Sent) -> dict[str, Any]:
    return {
        "sent": sent,
        "plans": svc.svc.plans.all(active_only=True),
        "badge": domain.STATUS_BADGE,
        "money": domain.fmt_money,
    }


def _page(
    page: Page,
    svc: RenewalService,
    seen: Preview,
    sent: _Sent,
    *,
    status: int = 200,
    changed: set[str] | None = None,
    error: str = "",
) -> Response:
    """``changed``: rows that are not what was confirmed, to look at again."""
    stale = ""
    if changed and not changed & {r.id for r in seen.rows}:
        stale = "already"  # confirmed twice, or by two people
    elif changed:  # counted anew for what this person has just typed, or changed by somebody
        stale = "counted" if changed <= sent.changed else "stale"
    return page.render(
        "membership/renewals.html",
        status_code=status,
        seen=seen,
        changed=changed or set(),
        error=error,
        stale=stale,
        nobody=[s.athlete.id for s in seen.skips if not s.membership_id],
        **_context(svc, sent),
    )


def _again(svc: RenewalService, sent: _Sent) -> Preview:
    seen = svc.preview(sent.ids, sent.typed, sent.keep, sent.instead)
    seen.skips += svc.without(sent.none)
    return seen


@web.get(PAGE)
def renewals_page(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    """The people of a list (its tab, search and filters: ``listing.opened``) or those
    chosen among the athletes (``from=selected``), with the next membership of each.
    Changes nothing."""
    svc = _service(db, ctx, perms, settings)
    q = request.query_params
    if q.get("from") == SELECTED:
        ids = chosen_ids(db, ctx, perms)
        if not ids:
            return redirect("/athletes", flash=("error", "athletes.bulk.empty"))
        return _page(page, svc, svc.of_athlete_ids(ids), _Sent())
    tab = q.get("tab") or RENEWABLE[0]
    if tab not in RENEWABLE:
        return redirect("/membership")
    params = {**multi_params(q.multi_items()), "tab": [tab]}
    asked = listing.opened(db, ctx, perms, svc.svc, page.t, params)
    if asked.tab != tab:  # hidden from this person: never another list instead of it
        return redirect("/membership")
    return _page(page, svc, svc.of_rows(asked.rows(svc.svc, svc.today)), _Sent(back=asked.query))


@web.post(f"{PAGE}/selected")
def renewals_selected(db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep) -> Response:
    """From the choice in the list of athletes (``athlete.selection_link``)."""
    _service(db, ctx, perms, settings)
    if not chosen_ids(db, ctx, perms):
        return redirect("/athletes", flash=("error", "athletes.bulk.empty"))
    return redirect(f"{PAGE}?from={SELECTED}")


# Hundreds of rows are counted off the event loop, so that nobody else waits for them.


@web.post(f"{PAGE}/preview")
async def renewals_preview(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    """The page again with what was changed on it. Changes nothing."""
    sent = _sent(await request.form())

    def answer() -> Response:
        svc = _service(db, ctx, perms, settings)
        seen = _again(svc, sent)
        _tick(seen.rows, sent)
        return _page(page, svc, seen, sent)

    return await run_in_threadpool(answer)


@web.post(f"{PAGE}/row")
async def renewals_row(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    """One row again (``row``): opened, or counted anew after a change in it."""
    form = await request.form()
    sent = _sent(form)
    row_id = str(form.get("row") or form.get("edit") or "")

    def answer() -> Response:
        svc = _service(db, ctx, perms, settings)
        seen = svc.preview([row_id], sent.typed, sent.keep, sent.instead)
        _tick(seen.rows, sent)
        return page.render(
            "membership/_renewal_row.html",
            r=seen.rows[0] if seen.rows else None,
            skip=seen.skips[0] if seen.skips else None,
            changed=set(),
            **_context(svc, sent),
        )

    return await run_in_threadpool(answer)


@web.post(PAGE)
async def renewals_save(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Response:
    """Everything that is ticked, or nothing: 409, when something is not what was shown."""
    sent = _sent(await request.form())
    return await run_in_threadpool(_saved, page, db, _service(db, ctx, perms, settings), sent)


def _saved(page: Page, db: Session, svc: RenewalService, sent: _Sent) -> Response:
    if len(sent.ids) > MAX_ROWS:  # not from the page: there is nothing to show again
        raise ValidationFailed({"_": "membership.renewals.error.too_many"})
    try:
        done = svc.execute(sent.ids, sent.typed, sent.keep, sent.instead)
    except RenewalStale as exc:
        db.rollback()
        seen = _again(svc, sent)
        for r in seen.rows:  # a membership for the same days turned up: not without a look
            r.keep = r.keep and not (r.id in exc.changed and r.overlaps)
        return _page(page, svc, seen, sent, status=409, changed=exc.changed)
    except ValidationFailed as exc:
        db.rollback()
        error = exc.errors.get("_", "")
        return _page(page, svc, _again(svc, sent), sent, status=422, error=error)
    done.skips += svc.without(sent.none)
    db.commit()
    return page.render(
        "membership/renewals_done.html",
        done=done,
        back=sent.back_url,
        **_context(svc, sent),
    )


# ---- JSON API ----------------------------------------------------------------------------------


def _changes(rows: Sequence[RenewalChange]) -> dict[str, Mapping[str, str]]:
    return {
        r.membership_id: {k: str(getattr(r, k)) for k in FIELDS if getattr(r, k) is not None}
        for r in rows
    }


def _row_out(r: Renewal) -> RenewalOut:
    ready = bool(r.data)
    return RenewalOut(
        membership_id=r.id,
        athlete_id=r.athlete.id,
        athlete_name=r.athlete.full_name,
        status=r.status.value,
        ends=r.ends,
        plan_id=r.plan.id if r.plan is not None else None,
        plan_name=r.plan.name if r.plan is not None else None,
        start_date=r.start if ready else None,
        end_date=r.end if ready else None,
        base_price=r.data.get("base_price"),
        price=r.data.get("price"),
        currency=r.currency,
        discount_name=r.data.get("discount_name"),
        debt=totals(r.debts),
        overlaps=[m.id for m in r.overlaps],
        notes=r.notes,
        errors=r.errors,
        proposed=r.keep,
        token=r.token,
    )


@api.post("/preview", response_model=RenewalsPreviewOut)
def api_renewals_preview(
    body: RenewalsPreviewIn, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> RenewalsPreviewOut:
    """The next membership of each person, and who gets none and why. Changes nothing."""
    svc = _service(db, ctx, perms, settings)
    typed = _changes(body.changes)
    if body.membership_ids is not None:
        seen = svc.preview(body.membership_ids, typed)
    elif body.athlete_ids is not None:
        seen = svc.of_athlete_ids(body.athlete_ids, typed)
    else:
        if body.tab not in RENEWABLE:
            raise ValidationFailed({"tab": "membership.renewals.error.tab"})
        asked = listing.asked(db, ctx, perms, svc.svc, body.tab, body.club, body.plan)
        if asked.tab != body.tab:  # hidden from this person
            raise ValidationFailed({"tab": "membership.renewals.error.tab"})
        seen = svc.of_rows(asked.rows(svc.svc, svc.today), typed)
    return RenewalsPreviewOut(
        rows=[_row_out(r) for r in seen.rows],
        skipped=[
            RenewalSkipOut(
                athlete_id=s.athlete.id,
                athlete_name=s.athlete.full_name,
                membership_id=s.membership_id or None,
                reason=s.reason,
            )
            for s in seen.skips
        ],
        unavailable=seen.gone,
        more=seen.more,
        needs_approval=seen.proposes,
    )


@api.post(
    "",
    response_model=RenewalsOut,
    responses={202: {"model": RenewalsOut}, 409: {"description": "Not what was confirmed"}},
)
def api_renewals(
    body: RenewalsIn, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> Response:
    """Issue the next memberships of the preview: all of ``rows`` or none. The same
    changes go along with the tokens they were shown with. 409 ``state_changed``: one of
    them would be something else now; ask for the preview again. 202: sent for approval as
    one request."""
    svc = _service(db, ctx, perms, settings)
    keep = {r.membership_id: r.token for r in body.rows}
    try:
        done = svc.execute(list(keep), _changes(body.rows), keep)
    except RenewalStale as exc:
        db.rollback()
        raise HTTPException(409, detail="state_changed") from exc
    db.commit()
    out = RenewalsOut(
        status="pending" if done.change is not None else "done",
        created=[m.id for m in done.created.values()],
        skipped=done.skipped,
        change_id=done.change.id if done.change is not None else None,
    )
    return JSONResponse(out.model_dump(mode="json"), 202 if done.change is not None else 200)

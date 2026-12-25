"""Change request review: administrators approve or reject, and so do coaches for the
requests they may decide; everybody sees their own proposals."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import Form, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from app.core.auth.deps import AdminActor, ClubCtx, DbSession
from app.core.changes.service import AlreadyDecided, AuthorLostRight, ChangeRequestService
from app.core.context import ClubContext
from app.core.errors import NeedsConfirmation, ValidationFailed
from app.core.filters import MAX_QUERY, QUICK, FilterBar, Option, multi_params
from app.core.filters import Field as FilterField
from app.core.models import ChangeRequest, ChangeStatus
from app.core.web.paging import ALL
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/api/v1/changes", tags=["changes"])

STATUSES = [s.value for s in ChangeStatus]


def _status_param(status: str | None, default: str | None) -> str | None:
    if status == "all":
        return None
    return status if status in STATUSES else default


@web.get("/admin/changes")
def admin_changes(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, actor: AdminActor
) -> Response:
    return _list_page(request, page, ctx, ChangeRequestService(db, ctx), ChangeStatus.PENDING.value)


@web.get("/changes")
def my_changes(request: Request, page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    if ctx.actor.is_admin:
        return redirect("/admin/changes")
    svc = ChangeRequestService(db, ctx)
    to_decide, _mine = svc.waiting()
    # Somebody who has requests to decide lands on them, as an administrator does.
    default = ChangeStatus.PENDING.value if to_decide else None
    return _list_page(request, page, ctx, svc, default, bool(to_decide))


def _list_page(
    request: Request,
    page: Page,
    ctx: ClubContext,
    svc: ChangeRequestService,
    default: str | None,
    decides: bool = False,
) -> Response:
    admin = ctx.actor.is_admin
    params = multi_params(request.query_params.multi_items())
    asked = request.query_params.get("status")
    status = _status_param(asked, default)
    kinds = svc.kinds()
    fields = []
    if len(kinds) > 1 or params.get("kind"):
        options = sorted((page.t.gettext(label), key) for key, label in kinds.items())
        found = tuple(Option(key, text) for text, key in options)
        label = page.t.gettext("changes.filter.kind")
        fields.append(FilterField("kind", label, "choice", found, QUICK))
    base = "/admin/changes" if admin else "/changes"
    # The state is the tab; the one the page opens with needs no place in the address.
    bar = FilterBar(
        "changes",
        base,
        fields,
        params,
        page.t,
        page.t.gettext("changes.filter.search"),
        keep=[("status", (status or "all") if status != default else "")],
    )
    pager = bar.paginate(svc.found(status, bar.one("kind"), bar.q), size=svc.PAGE_SIZE)
    # The state is said even when it is the usual one: for a coach that changes with the
    # last request that waited.
    here = [("status", status or "all"), *bar.filter_params()]
    if pager.everything or pager.page > 1:
        here.append(("page", ALL if pager.everything else str(pager.page)))
    return page.render(
        "core/changes/list.html",
        from_list=urlencode(here),
        views=svc.briefs(pager.rows, page.t),
        bar=bar,
        pager=pager,
        total=pager.total,
        status=status or "all",
        statuses=[*STATUSES, "all"],
        # An administrator decides every request.
        decides=decides or admin,
    )


@web.get("/changes/{change_id}")
def change_detail(change_id: str, page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    svc = ChangeRequestService(db, ctx)
    cr = svc.get(change_id)
    return page.render("core/changes/detail.html", **_detail(svc, cr, page), errors={})


def _detail(svc: ChangeRequestService, cr: ChangeRequest, page: Page) -> dict[str, Any]:
    return {
        "from_list": _from_list(page.request),
        "v": svc.view(cr, page.t),
        "can_decide": svc.can_decide(cr),
        "needs": svc.confirmation(cr),
        "can_withdraw": cr.requested_by == svc.ctx.actor.user_id,
    }


# What the address of the list may carry; the page of a request and its buttons pass it on.
LIST_PARAMS = ("status", "kind", "q", "page")


def _from_list(request: Request) -> str:
    """The filters of the list the request was opened from, as the end of an address."""
    kept = [
        (k, v[:MAX_QUERY]) for k, v in request.query_params.multi_items() if k in LIST_PARAMS and v
    ]
    return f"?{urlencode(kept)}" if kept else ""


def _back(ctx: Any, request: Request) -> str:
    """The list, as it was filtered when the request was opened."""
    return ("/admin/changes" if ctx.actor.is_admin else "/changes") + _from_list(request)


def _page_of(change_id: str, request: Request) -> str:
    return f"/changes/{change_id}{_from_list(request)}"


def _decided(change_id: str, request: Request) -> Response:
    """Somebody was first (another tab, another administrator): the page of the request
    shows what was decided."""
    return redirect(_page_of(change_id, request), flash=("error", "changes.already_decided"))


@web.post("/changes/{change_id}/approve")
def change_approve(
    change_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    note: Annotated[str, Form(max_length=2000)] = "",
    confirm: Annotated[str, Form(max_length=64)] = "",
) -> Response:
    svc = ChangeRequestService(db, ctx)
    try:
        svc.approve(change_id, note, confirm=confirm)
    except NeedsConfirmation:
        # It came up after the page was opened: the page again, with the warning.
        db.rollback()
        detail = _detail(svc, svc.get(change_id), page)
        return page.render(
            "core/changes/detail.html", status_code=409, **detail, errors={}, note=note
        )
    except AuthorLostRight:
        # Closed instead of applied: the page of the request says why.
        return redirect(_page_of(change_id, request), flash=("error", "changes.author_lost_access"))
    except AlreadyDecided:
        return _decided(change_id, request)
    except ValidationFailed as e:
        db.rollback()
        detail = _detail(svc, svc.get(change_id), page)
        return page.render("core/changes/detail.html", status_code=400, **detail, errors=e.errors)
    return redirect(_back(ctx, request), flash=("success", "changes.approved"))


@web.post("/changes/{change_id}/reject")
def change_reject(
    change_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    note: Annotated[str, Form(max_length=2000)] = "",
) -> Response:
    try:
        ChangeRequestService(db, ctx).reject(change_id, note)
    except AlreadyDecided:
        return _decided(change_id, request)
    return redirect(_back(ctx, request), flash=("success", "changes.rejected"))


@web.post("/changes/{change_id}/close")
def change_close(change_id: str, request: Request, db: DbSession, ctx: ClubCtx) -> Response:
    """Close a request that will not be applied: its author lost the right to ask."""
    try:
        closed = ChangeRequestService(db, ctx).close_lapsed(change_id)
    except AlreadyDecided:
        return _decided(change_id, request)
    if closed is None:  # the author has the right again: it is decided as usual
        return redirect(_page_of(change_id, request))
    return redirect(_back(ctx, request), flash=("success", "changes.closed"))


@web.post("/changes/{change_id}/withdraw")
def change_withdraw(change_id: str, request: Request, db: DbSession, ctx: ClubCtx) -> Response:
    try:
        ChangeRequestService(db, ctx).withdraw(change_id)
    except AlreadyDecided:
        return _decided(change_id, request)
    db.commit()
    return redirect(_back(ctx, request), flash=("success", "changes.withdrawn"))


# ---- API --------------------------------------------------------------------------------


class ChangeOut(BaseModel):
    id: str
    entity_type: str
    entity_id: str | None
    action: str
    status: str
    payload: dict[str, Any]
    before: dict[str, Any]
    summary: str | None
    requested_by: str | None
    requested_by_name: str | None
    requested_at: datetime
    decided_by_name: str | None
    decided_at: datetime | None
    decision_note: str | None
    decide_permission: str | None = Field(
        None, description="A permission whose holders may decide it besides administrators"
    )
    author_lost_access: str | None = Field(
        None,
        description="A pending request that will not be applied: why its author may not "
        "ask for it any more. Approving it closes it (409); it can be rejected",
    )


class DecisionIn(BaseModel):
    note: str = Field("", max_length=2000)


class ApproveIn(DecisionIn):
    confirm: bool = Field(
        False, description="Approve although the answer was 409 (a possible duplicate)"
    )


def _out(cr: ChangeRequest, lapsed: str | None = None) -> ChangeOut:
    out = ChangeOut.model_validate(cr, from_attributes=True)
    out.author_lost_access = lapsed
    return out


@api.get("", response_model=list[ChangeOut])
def api_list(
    db: DbSession,
    ctx: ClubCtx,
    status: str | None = None,
    entity_id: str | None = None,
    page: int = Query(1, ge=1),
) -> list[ChangeOut]:
    """Admins see every request in the club; other users their own and those they may
    decide."""
    svc = ChangeRequestService(db, ctx)
    rows, _ = svc.list(_status_param(status, None), page=page, entity_id=entity_id)
    lapsed = svc.lapsed_among(rows)
    return [_out(r, lapsed.get(r.id)) for r in rows]


@api.get("/{change_id}", response_model=ChangeOut)
def api_get(change_id: str, db: DbSession, ctx: ClubCtx) -> ChangeOut:
    svc = ChangeRequestService(db, ctx)
    cr = svc.get(change_id)
    return _out(cr, svc.lapsed(cr))


@api.post("/{change_id}/approve", response_model=ChangeOut, responses={409: {}})
def api_approve(
    change_id: str, body: ApproveIn, db: DbSession, ctx: ClubCtx
) -> ChangeOut | JSONResponse:
    """An administrator, or a coach who may decide this request (403 otherwise). 409: the
    change needs a confirmation (``detail`` says which, e.g. ``possible_duplicate`` with
    the matches); send ``confirm: true`` to approve it all the same. 409 with ``detail:
    author_lost_access``: the author may not ask for this any more (a parent whose child
    came of age); the request is closed with ``message`` as its note, nothing is applied."""
    try:
        return _out(
            ChangeRequestService(db, ctx).approve(change_id, body.note, confirm=body.confirm)
        )
    except AuthorLostRight as e:
        return JSONResponse({"detail": "author_lost_access", "message": e.note}, 409)
    except NeedsConfirmation:
        db.rollback()
        raise
    except ValidationFailed as e:
        db.rollback()
        raise HTTPException(422, detail={"errors": e.errors}) from e


@api.post("/{change_id}/reject", response_model=ChangeOut)
def api_reject(change_id: str, body: DecisionIn, db: DbSession, ctx: ClubCtx) -> ChangeOut:
    return _out(ChangeRequestService(db, ctx).reject(change_id, body.note))


@api.post("/{change_id}/withdraw", response_model=ChangeOut)
def api_withdraw(change_id: str, db: DbSession, ctx: ClubCtx) -> ChangeOut:
    """Take the own pending request back."""
    cr = ChangeRequestService(db, ctx).withdraw(change_id)
    db.commit()
    return _out(cr)

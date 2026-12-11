"""Change request review: admin approves/rejects, coaches see their own proposals."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Form, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.core.auth.deps import AdminActor, ClubCtx, DbSession
from app.core.changes.service import ChangeRequestService
from app.core.errors import ValidationFailed
from app.core.models import ChangeRequest, ChangeStatus
from app.core.web.templating import PageDep, redirect

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/api/v1/changes", tags=["changes"])

STATUSES = [s.value for s in ChangeStatus]


def _status_param(status: str | None, default: str | None) -> str | None:
    if status == "all":
        return None
    return status if status in STATUSES else default


@web.get("/admin/changes")
def admin_changes(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    actor: AdminActor,
    status: str | None = None,
    p: int = Query(1, ge=1),
) -> Response:
    return _list_page(page, db, ctx, _status_param(status, ChangeStatus.PENDING.value), p, True)


@web.get("/changes")
def my_changes(
    page: PageDep, db: DbSession, ctx: ClubCtx, status: str | None = None, p: int = Query(1, ge=1)
) -> Response:
    if ctx.actor.is_admin:
        return redirect("/admin/changes")
    return _list_page(page, db, ctx, _status_param(status, None), p, False)


def _list_page(
    page: PageDep, db: DbSession, ctx: ClubCtx, status: str | None, p: int, admin: bool
) -> Response:
    svc = ChangeRequestService(db, ctx)
    rows, total = svc.list(status, page=p)
    views = [svc.view(cr, page.t) for cr in rows]
    return page.render(
        "core/changes/list.html",
        views=views,
        total=total,
        status=status or "all",
        statuses=STATUSES,
        page_no=p,
        pages=max(1, -(-total // svc.PAGE_SIZE)),
        base=("/admin/changes" if admin else "/changes"),
        tab="changes",
        admin_area=admin,
    )


@web.get("/changes/{change_id}")
def change_detail(change_id: str, page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    svc = ChangeRequestService(db, ctx)
    view = svc.view(svc.get(change_id), page.t)
    return page.render("core/changes/detail.html", v=view, errors={})


@web.post("/changes/{change_id}/approve")
def change_approve(
    change_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    actor: AdminActor,
    note: Annotated[str, Form(max_length=2000)] = "",
) -> Response:
    svc = ChangeRequestService(db, ctx)
    try:
        svc.approve(change_id, note)
    except ValidationFailed as e:
        db.rollback()
        view = svc.view(svc.get(change_id), page.t)
        return page.render("core/changes/detail.html", status_code=400, v=view, errors=e.errors)
    return redirect("/admin/changes", flash=("success", "changes.approved"))


@web.post("/changes/{change_id}/reject")
def change_reject(
    change_id: str,
    db: DbSession,
    ctx: ClubCtx,
    actor: AdminActor,
    note: Annotated[str, Form(max_length=2000)] = "",
) -> Response:
    ChangeRequestService(db, ctx).reject(change_id, note)
    return redirect("/admin/changes", flash=("success", "changes.rejected"))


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


class DecisionIn(BaseModel):
    note: str = Field("", max_length=2000)


def _out(cr: ChangeRequest) -> ChangeOut:
    return ChangeOut.model_validate(cr, from_attributes=True)


@api.get("", response_model=list[ChangeOut])
def api_list(
    db: DbSession,
    ctx: ClubCtx,
    status: str | None = None,
    entity_id: str | None = None,
    page: int = Query(1, ge=1),
) -> list[ChangeOut]:
    """Admins see every request in the club; other users only their own."""
    rows, _ = ChangeRequestService(db, ctx).list(
        _status_param(status, None), page=page, entity_id=entity_id
    )
    return [_out(r) for r in rows]


@api.get("/{change_id}", response_model=ChangeOut)
def api_get(change_id: str, db: DbSession, ctx: ClubCtx) -> ChangeOut:
    return _out(ChangeRequestService(db, ctx).get(change_id))


@api.post("/{change_id}/approve", response_model=ChangeOut)
def api_approve(
    change_id: str, body: DecisionIn, db: DbSession, ctx: ClubCtx, actor: AdminActor
) -> ChangeOut:
    try:
        return _out(ChangeRequestService(db, ctx).approve(change_id, body.note))
    except ValidationFailed as e:
        db.rollback()
        raise HTTPException(422, detail={"errors": e.errors}) from e


@api.post("/{change_id}/reject", response_model=ChangeOut)
def api_reject(
    change_id: str, body: DecisionIn, db: DbSession, ctx: ClubCtx, actor: AdminActor
) -> ChangeOut:
    return _out(ChangeRequestService(db, ctx).reject(change_id, body.note))

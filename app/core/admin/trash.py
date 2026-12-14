"""Admin "Trash" tab and JSON API: deleted records of the modules and their restore."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from app.core.auth.deps import AdminActor, DbSession
from app.core.context import ClubContext
from app.core.tenancy import NotFound
from app.core.trash import PAGE_SIZE, TrashError, TrashItem, TrashService
from app.core.web.templating import PageDep, redirect

# Mounted under the admin routers: /admin/trash and /api/v1/admin/trash.
web = APIRouter(prefix="/trash", include_in_schema=False)
api = APIRouter(prefix="/trash", tags=["admin"])


class TrashKindOut(BaseModel):
    key: str
    label_key: str
    count: int


class TrashItemOut(BaseModel):
    kind: str
    id: str
    title: str
    deleted_at: datetime
    deleted_by: str | None = None
    # False while the record it belongs to is deleted itself: restore that one first.
    restorable: bool


class TrashOut(BaseModel):
    kinds: list[TrashKindOut]
    items: list[TrashItemOut]


def _service(db: DbSession, actor: AdminActor) -> TrashService:
    assert actor.club_id is not None
    return TrashService(db, ClubContext(club_id=actor.club_id, actor=actor))


def _item_out(item: TrashItem) -> TrashItemOut:
    return TrashItemOut(
        kind=item.kind.key,
        id=item.id,
        title=item.title,
        deleted_at=item.deleted_at,
        deleted_by=item.deleted_by,
        restorable=item.blocked_by is None,
    )


@web.get("")
def trash_page(page: PageDep, db: DbSession, actor: AdminActor, kind: str = "") -> Response:
    svc = _service(db, actor)
    kinds = svc.kinds()
    current = kind if kind in {k.key for k in kinds} else ""
    counts = svc.counts()
    return page.render(
        "core/admin/trash.html",
        kinds=[k for k in kinds if counts.get(k.key)],
        counts=counts,
        total=sum(counts.values()),
        current=current,
        items=svc.items(current or None),
        page_size=PAGE_SIZE,
        tab="trash",
    )


@web.post("/{kind}/{item_id}/restore")
def trash_restore(kind: str, item_id: str, db: DbSession, actor: AdminActor) -> Response:
    try:
        _service(db, actor).restore(kind, item_id)
    except NotFound as e:
        raise HTTPException(404) from e
    except TrashError as e:
        db.rollback()
        return redirect("/admin/trash", flash=("error", e.key))
    db.commit()
    return redirect("/admin/trash", flash=("success", "common.restored"))


@api.get("", response_model=TrashOut)
def api_trash(db: DbSession, actor: AdminActor, kind: str | None = None) -> TrashOut:
    """Deleted records of the club, the latest first (administrators only)."""
    svc = _service(db, actor)
    try:
        items = svc.items(kind or None)
    except NotFound as e:
        raise HTTPException(404) from e
    counts = svc.counts()
    return TrashOut(
        kinds=[
            TrashKindOut(key=k.key, label_key=k.label_key, count=counts.get(k.key, 0))
            for k in svc.kinds()
        ],
        items=[_item_out(i) for i in items],
    )


@api.post("/{kind}/{item_id}/restore", status_code=204)
def api_trash_restore(kind: str, item_id: str, db: DbSession, actor: AdminActor) -> Response:
    try:
        _service(db, actor).restore(kind, item_id)
    except NotFound as e:
        raise HTTPException(404) from e
    except TrashError as e:
        db.rollback()
        raise HTTPException(422, detail={"errors": {"_": e.key}}) from e
    db.commit()
    return Response(status_code=204)

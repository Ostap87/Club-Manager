"""Pages and API of the actions over the chosen athletes (:mod:`.bulk`): the form of an
action, the confirmation, the execution. The pages work on the personal selection of the
list (:class:`app.modules.athletes.basket.Basket`), so no athlete is named in an address."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.rbac.service import PermissionService
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.athletes.basket import Basket
from app.modules.athletes.bulk import (
    MAX_ATHLETES,
    BulkOutcome,
    BulkPreview,
    BulkService,
    BulkStale,
)
from app.modules.athletes.extensions import BulkAction

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/athletes", tags=["athletes"])

# Fields of the forms that are not parameters of the action.
_OWN_FIELDS = frozenset({"csrf_token", "fingerprint"})


# ---- web ------------------------------------------------------------------------------


def _form_page(
    page: Any,
    db: Any,
    ctx: ClubContext,
    perms: PermissionService,
    action: BulkAction,
    *,
    values: Mapping[str, Any] | None = None,
    errors: Mapping[str, str] | None = None,
    status: int = 200,
) -> Response:
    response: Response = page.render(
        "athletes/bulk.html",
        status_code=status,
        action=action,
        athletes=Basket(db, ctx, perms).athletes(),
        ctx=action.context(db, ctx),
        values=dict(values or {}),
        errors=dict(errors or {}),
    )
    return response


def _confirm_page(
    page: Any, db: Any, ctx: ClubContext, seen: BulkPreview, *, stale: bool = False
) -> Response:
    def show(value: Any) -> str:
        return seen.action.show(db, ctx, value, page.t)

    reasons: dict[str, list[str]] = {}
    for skip in seen.skips:
        reasons.setdefault(skip.reason_key, []).append(skip.athlete.full_name)
    response: Response = page.render(
        "athletes/bulk_confirm.html",
        status_code=409 if stale else 200,
        seen=seen,
        rows=[(c.athlete, show(c.before), show(c.after)) for c in seen.changes],
        reasons=reasons,
        stale=stale,
    )
    return response


async def _raw(request: Request) -> dict[str, str]:
    form = await request.form()
    return {k: v for k, v in form.items() if isinstance(v, str) and k not in _OWN_FIELDS}


@web.get("/athletes/bulk")
def bulk_start() -> Response:
    """No action named (the help opens this address): the list, where athletes are chosen."""
    return redirect("/athletes")


@web.get("/athletes/bulk/{key}")
def bulk_form(
    key: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """«Назад» of the confirmation brings the choices back in the address (what to do, no
    person)."""
    action = BulkService(db, ctx, perms).action(key)
    return _form_page(page, db, ctx, perms, action, values=request.query_params)


@web.post("/athletes/bulk/{key}/preview")
async def bulk_preview(
    key: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    raw = await _raw(request)
    svc = BulkService(db, ctx, perms)
    action = svc.action(key)
    try:
        seen = svc.preview(key, Basket(db, ctx, perms).picked(), raw)
    except ValidationFailed as e:
        return _form_page(page, db, ctx, perms, action, values=raw, errors=e.errors, status=422)
    return _confirm_page(page, db, ctx, seen)


@web.post("/athletes/bulk/{key}")
async def bulk_execute(
    key: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    raw = await _raw(request)
    fingerprint = str((await request.form()).get("fingerprint") or "")
    svc = BulkService(db, ctx, perms)
    action = svc.action(key)
    try:
        done = svc.execute(key, Basket(db, ctx, perms).picked(), raw, fingerprint)
    except BulkStale:
        # Somebody changed something meanwhile: nothing is done, the person looks again.
        db.rollback()
        seen = svc.preview(key, Basket(db, ctx, perms).picked(), raw)
        return _confirm_page(page, db, ctx, seen, stale=True)
    except ValidationFailed as e:
        db.rollback()
        return _form_page(page, db, ctx, perms, action, values=raw, errors=e.errors, status=422)
    db.commit()
    if done.change is not None:
        return redirect("/athletes", flash=("info", "athletes.bulk.flash.proposed"))
    return redirect("/athletes", flash=("success", "athletes.bulk.flash.done"))


# ---- API ------------------------------------------------------------------------------


class BulkActionOut(BaseModel):
    key: str
    label: str
    decision: str = Field(description="allow: done at once; propose: sent for approval")


class BulkPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    params: dict[str, Any] = Field(
        default_factory=dict,
        description="group: group_id, mode (move | add), overflow (skip | queue); "
        "status: status; tag: tag_id",
    )
    athlete_ids: list[str] | None = Field(
        None,
        max_length=MAX_ATHLETES,
        description="Whom; left out: the current user's selection (/athletes/selection)",
    )


class BulkIn(BulkPreviewIn):
    fingerprint: str = Field(min_length=1, description="Of the preview that was confirmed")


class BulkChangeOut(BaseModel):
    athlete_id: str
    name: str
    before: str
    after: str


class BulkSkipOut(BaseModel):
    athlete_id: str
    name: str
    reason: str
    message: str


class BulkPreviewOut(BaseModel):
    action: str
    target: str
    decision: str
    count: int
    changes: list[BulkChangeOut]
    skipped: list[BulkSkipOut]
    unavailable: int = Field(description="Chosen athletes who are deleted or out of reach")
    fingerprint: str


class BulkOut(BaseModel):
    status: str = Field(description="done | pending")
    changed: int
    skipped: int
    batch_id: str | None = None
    change_id: str | None = None


def _preview_out(page: Any, db: Any, ctx: ClubContext, seen: BulkPreview) -> BulkPreviewOut:
    def show(value: Any) -> str:
        return seen.action.show(db, ctx, value, page.t)

    return BulkPreviewOut(
        action=seen.action.key,
        target=seen.target,
        decision=seen.decision.value,
        count=len(seen.changes),
        changes=[
            BulkChangeOut(
                athlete_id=c.athlete.id,
                name=c.athlete.full_name,
                before=show(c.before),
                after=show(c.after),
            )
            for c in seen.changes
        ],
        skipped=[
            BulkSkipOut(
                athlete_id=s.athlete.id,
                name=s.athlete.full_name,
                reason=s.reason_key,
                message=page.t.gettext(s.reason_key),
            )
            for s in seen.skips
        ],
        unavailable=seen.unavailable,
        fingerprint=seen.fingerprint,
    )


def _out(done: BulkOutcome) -> BulkOut:
    return BulkOut(
        status="pending" if done.change is not None else "done",
        changed=done.changed,
        skipped=done.skipped,
        batch_id=done.batch_id,
        change_id=done.change.id if done.change is not None else None,
    )


def _whom(body: BulkPreviewIn, db: Any, ctx: ClubContext, perms: PermissionService) -> list[str]:
    if body.athlete_ids is not None:
        return body.athlete_ids
    return Basket(db, ctx, perms).picked()


@api.get("/bulk", response_model=list[BulkActionOut])
def api_bulk_actions(
    page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> list[BulkActionOut]:
    """What the current user may do with several athletes at once."""
    return [
        BulkActionOut(
            key=a.key,
            label=page.t.gettext(a.label_key),
            decision=perms.decision(a.permission).value,
        )
        for a in BulkService(db, ctx, perms).actions()
    ]


@api.post("/bulk/{action}/preview", response_model=BulkPreviewOut)
def api_bulk_preview(
    action: str, body: BulkPreviewIn, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> BulkPreviewOut:
    """What would change, for whom, and who would be left out. Changes nothing."""
    svc = BulkService(db, ctx, perms)
    return _preview_out(
        page, db, ctx, svc.preview(action, _whom(body, db, ctx, perms), body.params)
    )


@api.post(
    "/bulk/{action}",
    response_model=BulkOut,
    responses={202: {"model": BulkOut}, 409: {"description": "Not what was confirmed"}},
)
def api_bulk_execute(
    action: str, body: BulkIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """Do what the preview showed: all of it or nothing. 409 ``state_changed``: it would be
    something else now; nothing was changed, ask for the preview again. 202: sent for
    approval as one request (the propose level)."""
    svc = BulkService(db, ctx, perms)
    try:
        done = svc.execute(action, _whom(body, db, ctx, perms), body.params, body.fingerprint)
    except BulkStale as e:
        db.rollback()
        raise HTTPException(409, detail="state_changed") from e
    db.commit()
    return JSONResponse(
        _out(done).model_dump(mode="json"), status_code=202 if done.change is not None else 200
    )

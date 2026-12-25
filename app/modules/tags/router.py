"""Tags: the settings page of the list of tags, the block of the profile and the API."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.db import savepoint
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.rbac.service import PermissionService
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.athletes.bulk import BulkOutcome, BulkService
from app.modules.athletes.extensions import BlockSummary
from app.modules.athletes.models import Athlete
from app.modules.athletes.schemas import ProposalOut
from app.modules.tags.bulk import KEY
from app.modules.tags.models import Tag
from app.modules.tags.schemas import TagIn, TagOut
from app.modules.tags.service import COLORS, TAG, TagService, tag_service

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["tags"])

FIELDS = ("name", "color", "sort_order")
SETTINGS = "/admin/tags"


def _out(tag: Tag) -> TagOut:
    return TagOut.model_validate(tag, from_attributes=True)


# ---- the block of the profile ----------------------------------------------------------


def profile_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    svc = tag_service(session, ctx)
    tags = svc.of_athlete(athlete.id)
    have = {t.id for t in tags}
    return {
        "tags": tags,
        "options": [t for t in svc.tags(active_only=True) if t.id not in have],
        "decision": svc.perms.decision(f"{TAG}.update").value,
    }


def block_summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary:
    names = ", ".join(tag.name for tag in ctx.get("tags") or [])
    return BlockSummary(names or t.gettext("tags.athlete_none"))


def _add(
    db: Session, ctx: ClubContext, perms: PermissionService, athlete_id: str, tag_id: str
) -> BulkOutcome | None:
    """The tag on one athlete: at once (None), or as a proposal (the bulk action with one
    athlete)."""
    perms.require(f"{TAG}.update", allow_propose=True)
    svc = TagService(db, ctx, perms)
    athlete = svc.athlete(athlete_id)
    if tag_id in {t.id for t in svc.of_athlete(athlete.id)}:
        return None
    if perms.can(f"{TAG}.update"):
        with savepoint(db):  # the write lock first: two people may add it at once
            svc.change(athlete.id, add=[svc.active(tag_id)])
        return None
    return BulkService(db, ctx, perms).execute(KEY, [athlete.id], {"tag_id": tag_id}, None)


@web.post("/athletes/{athlete_id}/tags")
async def tag_web_add(
    athlete_id: str, request: Request, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    form = await request.form()
    back = f"/athletes/{athlete_id}#tags"
    try:
        done = _add(db, ctx, perms, athlete_id, str(form.get("tag_id") or ""))
    except ValidationFailed as e:
        db.rollback()
        return redirect(back, flash=("error", next(iter(e.errors.values()))))
    db.commit()
    if done is not None and done.change is not None:
        return redirect(back, flash=("info", "athletes.flash.proposed"))
    return redirect(back, flash=("success", "tags.flash.added"))


@web.post("/athletes/{athlete_id}/tags/{tag_id}/remove")
def tag_web_remove(
    athlete_id: str, tag_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{TAG}.update")
    svc = TagService(db, ctx, perms)
    athlete = svc.athlete(athlete_id)
    svc.change(athlete.id, remove=[svc.repo.get(tag_id)])
    db.commit()
    return redirect(f"/athletes/{athlete.id}#tags", flash=("success", "tags.flash.removed"))


# ---- settings ---------------------------------------------------------------------------


def _settings(
    page: Any,
    svc: TagService,
    *,
    status: int = 200,
    errors: Mapping[str, str] | None = None,
    v: Mapping[str, Any] | None = None,
) -> Response:
    response: Response = page.render(
        "tags/settings.html",
        status_code=status,
        tab="tags",
        items=svc.tags(),
        usage=svc.usage(),
        colors=COLORS,
        errors=dict(errors or {}),
        v=dict(v or {}),
    )
    return response


@web.get(SETTINGS)
def tags_page(page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    return _settings(page, tag_service(db, ctx))


@web.post(SETTINGS)
async def tag_create(
    request: Request, page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    form = await request.form()
    raw = {k: form.get(k) for k in FIELDS}
    svc = tag_service(db, ctx)
    try:
        svc.create(raw)
    except ValidationFailed as e:
        db.rollback()
        return _settings(page, svc, status=422, errors=e.errors, v=raw)
    db.commit()
    return redirect(SETTINGS, flash=("success", "tags.flash.saved"))


@web.post(SETTINGS + "/{tag_id}")
async def tag_update(
    tag_id: str, request: Request, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    form = await request.form()
    svc = tag_service(db, ctx)
    tag = svc.repo.get(tag_id)
    try:
        svc.update(tag, {k: form.get(k) for k in FIELDS}, active=form.get("is_active") == "true")
    except ValidationFailed as e:
        db.rollback()
        return redirect(SETTINGS, flash=("error", next(iter(e.errors.values()))))
    db.commit()
    return redirect(SETTINGS, flash=("success", "tags.flash.saved"))


@web.post(SETTINGS + "/{tag_id}/delete")
def tag_delete(tag_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    svc = tag_service(db, ctx)
    svc.delete(svc.repo.get(tag_id))
    db.commit()
    return redirect(SETTINGS, flash=("success", "tags.flash.deleted"))


# ---- API ----------------------------------------------------------------------------------


@api.get("/tags", response_model=list[TagOut])
def api_tags(db: DbSession, ctx: ClubCtx, perms: Perms) -> list[TagOut]:
    perms.require(f"{TAG}.read")
    return [_out(t) for t in TagService(db, ctx, perms).tags()]


@api.post("/tags", response_model=TagOut, status_code=201)
def api_tag_create(body: TagIn, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> TagOut:
    """Administrators only, as every change of the list of tags."""
    svc = tag_service(db, ctx)
    tag = svc.create(body.model_dump(include=set(FIELDS)))
    if body.is_active is False:
        tag.is_active = False
    db.commit()
    return _out(tag)


@api.patch("/tags/{tag_id}", response_model=TagOut)
def api_tag_update(
    tag_id: str, body: TagIn, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> TagOut:
    svc = tag_service(db, ctx)
    tag = svc.repo.get(tag_id)
    sent = body.model_dump(exclude_none=True)
    raw = {k: sent.get(k, getattr(tag, k)) for k in FIELDS}
    svc.update(tag, raw, active=sent.get("is_active", tag.is_active))
    db.commit()
    return _out(tag)


@api.delete("/tags/{tag_id}", status_code=204)
def api_tag_delete(tag_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    """Into the trash; the athletes have it again when it is brought back."""
    svc = tag_service(db, ctx)
    svc.delete(svc.repo.get(tag_id))
    db.commit()
    return Response(status_code=204)


@api.get("/athletes/{athlete_id}/tags", response_model=list[TagOut])
def api_athlete_tags(athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> list[TagOut]:
    perms.require(f"{TAG}.read")
    svc = TagService(db, ctx, perms)
    return [_out(t) for t in svc.of_athlete(svc.athlete(athlete_id).id)]


@api.put(
    "/athletes/{athlete_id}/tags/{tag_id}",
    response_model=list[TagOut],
    responses={202: {"model": ProposalOut}},
)
def api_athlete_tag_add(
    athlete_id: str, tag_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Any:
    """Put a tag on the athlete. 202: sent for approval (the propose level)."""
    done = _add(db, ctx, perms, athlete_id, tag_id)
    db.commit()
    if done is not None and done.change is not None:
        body = ProposalOut(
            change_id=done.change.id,
            status=done.change.status,
            applied=[],
            proposed=["tags"],
            athlete_id=athlete_id,
        )
        return JSONResponse(body.model_dump(mode="json"), status_code=202)
    return [_out(t) for t in TagService(db, ctx, perms).of_athlete(athlete_id)]


@api.delete("/athletes/{athlete_id}/tags/{tag_id}", response_model=list[TagOut])
def api_athlete_tag_remove(
    athlete_id: str, tag_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> list[TagOut]:
    perms.require(f"{TAG}.update")
    svc = TagService(db, ctx, perms)
    athlete = svc.athlete(athlete_id)
    svc.change(athlete.id, remove=[svc.repo.get(tag_id)])
    db.commit()
    return [_out(t) for t in svc.of_athlete(athlete.id)]

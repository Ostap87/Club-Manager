"""``/admin/personal-data``: warnings about unusually many opened or exported cards
(``app.core.watch``) and the records past their period (``app.core.retention``).

The super-administrator's alone, in the club he is working in. The page counts, shows and
asks; records leave only through a list somebody looked at and confirmed."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any

from fastapi import Form, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core import watch
from app.core.admin.backups import SuperAdminActor
from app.core.auth.confirm import CONFIRM_FIELD, Confirmed
from app.core.auth.deps import DbSession
from app.core.clock import club_context
from app.core.config import get_settings
from app.core.context import Actor
from app.core.errors import ValidationFailed
from app.core.i18n import get_translator
from app.core.retention import (
    MONTHS_MAX,
    MONTHS_MIN,
    PAGE_SIZE,
    RetentionService,
    RetentionState,
    period_key,
    save,
)
from app.core.tenancy import NotFound
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect

web = APIRouter(prefix="/personal-data", include_in_schema=False)
api = APIRouter(prefix="/personal-data", tags=["admin"])

PAGE = watch.PAGE
TAB = "personal-data"


def _service(db: Session, actor: Actor) -> RetentionService:
    if actor.club_id is None:
        raise HTTPException(404)
    return RetentionService(db, club_context(db, actor.club_id, actor))


def _state(service: RetentionService, kind: str) -> RetentionState:
    try:
        return service.state(service.kind(kind))
    except NotFound as e:
        raise HTTPException(404) from e


# ---- web ------------------------------------------------------------------------------------


def _overview(
    page: Any,
    db: Session,
    actor: Actor,
    *,
    errors: dict[str, str] | None = None,
    typed: dict[str, str] | None = None,
) -> Response:
    service = _service(db, actor)
    club_id = service.ctx.club_id
    response: Response = page.render(
        "core/admin/personal_data.html",
        status_code=422 if errors else 200,
        states=service.states(),
        period_key=period_key,
        months=(MONTHS_MIN, MONTHS_MAX),
        alerts=watch.alerts(db, club_id),
        limits=[(x, watch.limits(db, club_id)[x.key]) for x in watch.LIMITS],
        keep_days=watch.KEEP_DAYS,
        errors=errors or {},
        typed=typed or {},
        tab=TAB,
    )
    return response


@web.get("")
def personal_data_page(page: PageDep, db: DbSession, actor: SuperAdminActor) -> Response:
    return _overview(page, db, actor)


@web.post("/settings")
async def personal_data_settings(
    request: Request,
    page: PageDep,
    db: DbSession,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
) -> Response:
    form = await request.form()
    raw = {k: str(v)[:20] for k, v in form.items() if k not in ("csrf_token", CONFIRM_FIELD)}
    try:
        save(db, _service(db, actor).ctx, raw, page.t)
    except ValidationFailed as e:
        return _overview(page, db, actor, errors=e.errors, typed=raw)
    db.commit()
    return redirect(PAGE, flash=("success", "personal.flash.saved"))


def _list(
    page: Any, state: RetentionState, *, errors: dict[str, str] | None = None, chosen: list[str]
) -> Response:
    response: Response = page.render(
        "core/admin/personal_data_list.html",
        status_code=422 if errors else 200,
        s=state,
        rows=state.removable[:PAGE_SIZE],
        kept=state.kept[:PAGE_SIZE],
        errors=errors or {},
        chosen=chosen,
        page_size=PAGE_SIZE,
        tab=TAB,
    )
    return response


@web.get("/{kind}")
def personal_data_list(kind: str, page: PageDep, db: DbSession, actor: SuperAdminActor) -> Response:
    return _list(page, _state(_service(db, actor), kind), chosen=[])


@web.post("/{kind}/remove")
def personal_data_remove(
    kind: str,
    page: PageDep,
    db: DbSession,
    actor: SuperAdminActor,
    _confirmed: Confirmed,
    ids: Annotated[list[str] | None, Form()] = None,
    confirmed: Annotated[str, Form(max_length=8)] = "",
) -> Response:
    service = _service(db, actor)
    _state(service, kind)
    try:
        service.remove(kind, ids or [], confirmed=confirmed == "yes", t=page.t)
    except ValidationFailed as e:
        db.rollback()
        return _list(page, _state(service, kind), errors=e.errors, chosen=ids or [])
    db.commit()
    return redirect(f"{PAGE}/{kind}", flash=("success", "personal.flash.removed"))


# ---- API ------------------------------------------------------------------------------------


class AlertOut(BaseModel):
    """One account over a limit on one day; never whose cards they were."""

    user_id: str
    name: str
    kind: str = Field(description="`cards` (opened in an hour) or `records` (taken out in a day)")
    count: int
    limit: int
    at: datetime


class KindOut(BaseModel):
    kind: str
    label_key: str
    months: int
    before: date
    past: int = Field(description="records past the period that may be removed")
    kept: int = Field(description="past the period, but something still rests on them")


class PersonalDataOut(BaseModel):
    limits: dict[str, int]
    alerts: list[AlertOut]
    counts_kept_days: int
    kinds: list[KindOut]


class RowOut(BaseModel):
    id: str
    title: str
    since: date
    kept_reason_key: str | None = None


class KindRowsOut(KindOut):
    rows: list[RowOut]


class PersonalSettingsIn(BaseModel):
    """What is left out stays as it is."""

    model_config = ConfigDict(extra="forbid")

    limits: dict[str, int] = {}
    months: dict[str, int] = Field({}, description="kind -> months")


class RemoveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[str] = Field(max_length=PAGE_SIZE)
    confirmed: bool = Field(False, description="the list was looked at; required")


class RemovedOut(BaseModel):
    removed: int


def _kind_out(s: RetentionState) -> KindOut:
    return KindOut(
        kind=s.kind.key,
        label_key=s.kind.label_key,
        months=s.months,
        before=s.before,
        past=len(s.removable),
        kept=len(s.kept),
    )


def _out(db: Session, actor: Actor) -> PersonalDataOut:
    service = _service(db, actor)
    club_id = service.ctx.club_id
    return PersonalDataOut(
        limits=watch.limits(db, club_id),
        alerts=[
            AlertOut(
                user_id=a.user_id, name=a.name, kind=a.kind, count=a.count, limit=a.limit, at=a.at
            )
            for a in watch.alerts(db, club_id)
        ],
        counts_kept_days=watch.KEEP_DAYS,
        kinds=[_kind_out(s) for s in service.states()],
    )


@api.get("", response_model=PersonalDataOut)
def api_personal_data(db: DbSession, actor: SuperAdminActor) -> PersonalDataOut:
    return _out(db, actor)


@api.put("/settings", response_model=PersonalDataOut, responses={422: {}})
def api_personal_data_settings(
    body: PersonalSettingsIn, db: DbSession, actor: SuperAdminActor, _confirmed: Confirmed
) -> PersonalDataOut:
    service = _service(db, actor)
    known = {x.key for x in watch.LIMITS} | {k.key for k in service.kinds()}
    unknown = (set(body.limits) | set(body.months)) - known
    if unknown:
        raise HTTPException(422, detail={"errors": {k: "personal.error.unknown" for k in unknown}})
    raw = {**body.limits, **{period_key(k): v for k, v in body.months.items()}}
    try:
        save(db, service.ctx, raw, get_translator(get_settings().default_locale))
    except ValidationFailed as e:
        raise HTTPException(422, detail={"errors": e.errors}) from e
    db.commit()
    return _out(db, actor)


@api.get("/{kind}", response_model=KindRowsOut, responses={404: {}})
def api_personal_data_kind(kind: str, db: DbSession, actor: SuperAdminActor) -> KindRowsOut:
    """The records past the period, the oldest first: those that may go, then the kept."""
    s = _state(_service(db, actor), kind)
    rows = [*s.removable, *s.kept]
    return KindRowsOut(
        **_kind_out(s).model_dump(),
        rows=[
            RowOut(id=r.id, title=r.title, since=r.since, kept_reason_key=r.kept_key or None)
            for r in rows
        ],
    )


@api.post("/{kind}/remove", response_model=RemovedOut, responses={404: {}, 422: {}})
def api_personal_data_remove(
    kind: str, body: RemoveIn, db: DbSession, actor: SuperAdminActor, _confirmed: Confirmed
) -> RemovedOut:
    """Delete the named records into the trash, all or none (422: one of them is not in
    the list, or ``confirmed`` is missing)."""
    service = _service(db, actor)
    _state(service, kind)
    t = get_translator(get_settings().default_locale)
    try:
        removed = service.remove(kind, body.ids, confirmed=body.confirmed, t=t)
    except ValidationFailed as e:
        db.rollback()
        raise HTTPException(422, detail={"errors": e.errors}) from e
    db.commit()
    return RemovedOut(removed=removed)

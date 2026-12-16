"""Sport reference data (admin) and federation memberships."""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.web.templating import PageDep, redirect
from app.modules.athletes.models import Athlete, Attire, Sex
from app.modules.athletes.record_routes import mount_record_routes
from app.modules.athletes.service import CORE, DisciplineService
from app.modules.sport.models import Federation, FederationMembership, FederationScope, Rank
from app.modules.sport.schemas import (
    FederationOut,
    MembershipIn,
    MembershipOut,
    RankOut,
    WeightCategoryOut,
)
from app.modules.sport.service import (
    FEE_BADGES,
    MAX_CSV_BYTES,
    RANK_COLORS,
    FederationService,
    MembershipService,
    RankService,
    WeightCategoryService,
    fee_state,
    membership_service,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["sport"])

FED_FIELDS = ("name", "short_name", "scope", "url", "sort_order", "notes")
RANK_FIELDS = ("scale", "name", "short_name", "color", "max_stripes", "sort_order")
WC_FIELDS = (
    "discipline",
    "federation",
    "sex",
    "age_group",
    "attire",
    "name",
    "min_kg",
    "max_kg",
    "sort_order",
)


# ---- admin: federations ---------------------------------------------------------------


def _federations_page(
    page: Any, db: Session, ctx: ClubContext, errors: dict[str, str], v: dict[str, Any]
) -> Response:
    items = FederationService(db, ctx).list()
    disciplines = DisciplineService(db, ctx).list()
    db.commit()  # persist lazily created defaults
    return page.render(
        "sport/federations.html",
        status_code=422 if errors else 200,
        tab="federations",
        items=items,
        disciplines=disciplines,
        scopes=[s.value for s in FederationScope],
        errors=errors,
        v=v,
    )


@web.get("/admin/federations")
def federations_page(page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    return _federations_page(page, db, ctx, {}, {})


def _fed_raw(form: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {k: form.get(k) for k in FED_FIELDS}
    raw["disciplines"] = [str(x) for x in form.getlist("disciplines")]
    return raw


@web.post("/admin/federations")
async def federation_create(
    request: Request, page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    raw = _fed_raw(await request.form())
    try:
        FederationService(db, ctx).create(raw)
    except ValidationFailed as exc:
        db.rollback()
        return _federations_page(page, db, ctx, exc.errors, raw)
    db.commit()
    return redirect("/admin/federations", flash=("success", "sport.flash.reference_saved"))


@web.post("/admin/federations/{federation_id}")
async def federation_update(
    federation_id: str, request: Request, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    form = await request.form()
    svc = FederationService(db, ctx)
    try:
        svc.update(
            svc.repo.get(federation_id), _fed_raw(form), active=form.get("is_active") == "true"
        )
    except ValidationFailed as exc:
        db.rollback()
        return redirect("/admin/federations", flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    return redirect("/admin/federations", flash=("success", "sport.flash.reference_saved"))


# ---- admin: ranks ---------------------------------------------------------------------


def _ranks_page(
    page: Any, db: Session, ctx: ClubContext, errors: dict[str, str], v: dict[str, Any]
) -> Response:
    svc = RankService(db, ctx)
    items = svc.list()
    db.commit()
    groups: dict[str, list[Rank]] = {}
    for r in items:
        groups.setdefault(r.scale, []).append(r)
    return page.render(
        "sport/ranks.html",
        status_code=422 if errors else 200,
        tab="ranks",
        groups=list(groups.items()),
        scales=svc.scales(),
        colors=RANK_COLORS,
        errors=errors,
        v=v,
    )


@web.get("/admin/ranks")
def ranks_page(page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    return _ranks_page(page, db, ctx, {}, {})


@web.post("/admin/ranks")
async def rank_create(
    request: Request, page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    form = await request.form()
    raw = {k: form.get(k) for k in RANK_FIELDS}
    try:
        RankService(db, ctx).create(raw)
    except ValidationFailed as exc:
        db.rollback()
        return _ranks_page(page, db, ctx, exc.errors, raw)
    db.commit()
    return redirect("/admin/ranks", flash=("success", "sport.flash.reference_saved"))


@web.post("/admin/ranks/{rank_id}")
async def rank_update(
    rank_id: str, request: Request, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    form = await request.form()
    svc = RankService(db, ctx)
    raw = {k: form.get(k) for k in RANK_FIELDS}
    try:
        svc.update(svc.repo.get(rank_id), raw, active=form.get("is_active") == "true")
    except ValidationFailed as exc:
        db.rollback()
        return redirect("/admin/ranks", flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    return redirect("/admin/ranks", flash=("success", "sport.flash.reference_saved"))


# ---- admin: weight categories ---------------------------------------------------------


def _weights_page(
    page: Any,
    db: Session,
    ctx: ClubContext,
    errors: dict[str, str],
    v: dict[str, Any],
    discipline: str = "",
    federation: str = "",
    report: Any = None,
) -> Response:
    disciplines = DisciplineService(db, ctx).list()
    federations = FederationService(db, ctx).list()
    items = WeightCategoryService(db, ctx).list(
        discipline_id=discipline or None, federation_id=federation or None
    )
    db.commit()
    return page.render(
        "sport/weight_categories.html",
        status_code=422 if errors else 200,
        tab="weight_categories",
        items=items,
        disciplines=disciplines,
        federations=federations,
        sexes=[s.value for s in Sex],
        attires=[a.value for a in Attire],
        discipline=discipline,
        federation=federation,
        report=report,
        errors=errors,
        v=v,
    )


@web.get("/admin/weight-categories")
def weight_categories_page(
    page: PageDep,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    discipline: str = "",
    federation: str = "",
) -> Response:
    return _weights_page(page, db, ctx, {}, {}, discipline, federation)


@web.post("/admin/weight-categories")
async def weight_category_create(
    request: Request, page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    form = await request.form()
    raw = {k: form.get(k) for k in WC_FIELDS}
    try:
        WeightCategoryService(db, ctx).create(raw)
    except ValidationFailed as exc:
        db.rollback()
        return _weights_page(page, db, ctx, exc.errors, raw)
    db.commit()
    return redirect("/admin/weight-categories", flash=("success", "sport.flash.reference_saved"))


@web.post("/admin/weight-categories/import")
async def weight_categories_import(
    request: Request, page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    form = await request.form()
    upload = form.get("file")
    if not hasattr(upload, "read"):
        return redirect("/admin/weight-categories", flash=("error", "sport.error.csv_missing"))
    data = await upload.read(MAX_CSV_BYTES + 1)  # type: ignore[union-attr]
    try:
        report = WeightCategoryService(db, ctx).import_csv(data)
    except ValidationFailed as exc:
        db.rollback()
        return _weights_page(page, db, ctx, exc.errors, {})
    db.commit()
    return _weights_page(page, db, ctx, {}, {}, report=report)


@web.get("/admin/weight-categories/export.csv")
def weight_categories_export(_admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    body = WeightCategoryService(db, ctx).export_csv()
    return Response(
        body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="weight-categories.csv"'},
    )


@web.post("/admin/weight-categories/{category_id}/delete")
def weight_category_delete(
    category_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    svc = WeightCategoryService(db, ctx)
    svc.delete(svc.repo.get(category_id))
    db.commit()
    return redirect("/admin/weight-categories", flash=("success", "sport.flash.reference_deleted"))


# ---- profile section ------------------------------------------------------------------


def profile_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    svc = membership_service(session, ctx)
    today = ctx.today()
    codes = {d.code for d in athlete.disciplines if d.code}
    feds = FederationService(session, ctx)
    options = feds.for_discipline_codes(codes) if codes else feds.list(active_only=True)
    items = svc.for_athlete(athlete)
    used = {m.federation_id for m in items}
    options += [f for f in feds.list() if f.id in used and f not in options]
    return {
        "memberships": [(m, fee_state(m, today)) for m in items],
        "federations": options,
        "badges": FEE_BADGES,
        "decision": svc.decision("create").value,
        "edit_decision": svc.decision("update").value,
        "season": today.year,
    }


# ---- athlete records: federation memberships ------------------------------------------


def _membership_out(m: FederationMembership, today: date) -> dict[str, Any]:
    return {
        "id": m.id,
        "athlete_id": m.athlete_id,
        "federation_id": m.federation_id,
        "federation": m.federation.short_name,
        "season": m.season,
        "member_number": m.member_number,
        "fee_paid": m.fee_paid,
        "fee_paid_on": m.fee_paid_on,
        "fee_amount": m.fee_amount,
        "valid_until": m.valid_until,
        "fee_state": fee_state(m, today),
        "notes": m.notes,
    }


def _membership_factory(session: Session, ctx: ClubContext) -> MembershipService:
    return membership_service(session, ctx)


mount_record_routes(
    web,
    api,
    path="federations",
    factory=_membership_factory,
    anchor="federations",
    flash_prefix="sport",
    schema_in=MembershipIn,
    schema_out=MembershipOut,
    out=_membership_out,
    tag="sport",
)


# ---- JSON API: reference data ---------------------------------------------------------


def _fed_out(f: Federation) -> FederationOut:
    return FederationOut(
        id=f.id,
        code=f.code,
        name=f.name,
        short_name=f.short_name,
        scope=f.scope,
        disciplines=f.discipline_codes,
        url=f.url,
        is_active=f.is_active,
    )


@api.get("/federations", response_model=list[FederationOut])
def api_federations(db: DbSession, ctx: ClubCtx, perms: Perms) -> list[FederationOut]:
    perms.require(f"{CORE}.read")
    items = FederationService(db, ctx).list()
    db.commit()
    return [_fed_out(f) for f in items]


@api.get("/ranks", response_model=list[RankOut])
def api_ranks(db: DbSession, ctx: ClubCtx, perms: Perms, scale: str | None = None) -> list[RankOut]:
    perms.require(f"{CORE}.read")
    items = RankService(db, ctx).list(scale=scale)
    db.commit()
    return [RankOut.model_validate(r, from_attributes=True) for r in items]


@api.get("/weight-categories", response_model=list[WeightCategoryOut])
def api_weight_categories(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    discipline_id: str | None = None,
    federation_id: str | None = None,
) -> list[WeightCategoryOut]:
    perms.require(f"{CORE}.read")
    items = WeightCategoryService(db, ctx).list(
        active_only=True, discipline_id=discipline_id, federation_id=federation_id
    )
    return [WeightCategoryOut.model_validate(w, from_attributes=True) for w in items]


@api.post("/weight-categories/import")
async def api_weight_categories_import(
    file: UploadFile, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> dict[str, Any]:
    """Upsert weight categories from a CSV file (see the admin page for the format)."""
    data = await file.read(MAX_CSV_BYTES + 1)
    report = WeightCategoryService(db, ctx).import_csv(data)
    db.commit()
    return {
        "created": report.created,
        "updated": report.updated,
        "errors": [{"line": line, "error": err} for line, err in report.errors],
    }


__all__ = ["api", "profile_context", "web"]

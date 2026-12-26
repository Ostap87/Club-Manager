"""Sport reference data (admin) and federation memberships."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from fastapi import Request, UploadFile
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied
from app.core.tenancy import NotFound
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.athletes.models import Athlete, Attire, Sex
from app.modules.athletes.record_routes import mount_record_routes
from app.modules.athletes.service import CORE, DisciplineService
from app.modules.sport.models import (
    Federation,
    FederationMembership,
    FederationScope,
    Rank,
    WeightCategory,
)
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
    SCALES,
    FederationService,
    MembershipService,
    RankService,
    WeightCategoryService,
    category_fits,
    category_groups,
    discipline_allowed,
    federation_categories,
    federation_disciplines,
    fee_state,
    form_disciplines,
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
        rank_scales=RankService(db, ctx).scales(),
        known_scales=SCALES,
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
    raw["rank_scales"] = [str(x) for x in form.getlist("rank_scales")]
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


PREFIX = re.compile(r"^[a-z][a-z0-9-]{0,60}$")


def safe_prefix(prefix: str) -> str:
    """The id prefix of a form: echoed into element ids, so only a safe slug."""
    if not PREFIX.match(prefix):
        raise ValidationFailed({"prefix": "athletes.error.choice"})
    return prefix


def membership_deps(
    session: Session,
    ctx: ClubContext,
    athlete: Athlete,
    prefix: str,
    federation_id: str | None,
    discipline_id: str | None,
    weight_category_id: str | None,
    *,
    notes: bool = False,
) -> dict[str, Any]:
    """The dependent fields of a membership form (discipline, weight category) for the
    chosen federation. ``notes`` (a change in the form): clear the values that do not fit
    the federation any more and say so; without it (a saved record) they stay listed."""
    out: dict[str, Any] = {
        "prefix": prefix,
        "url": f"/athletes/{athlete.id}/federations/fields",
        "federation": None,
        "disciplines": [],
        "discipline_id": None,
        "category_groups": [],
        "weight_category_id": None,
        "notes": [],
        "status": "",
    }
    fed = None
    if federation_id:
        try:
            fed = FederationService(session, ctx).repo.get(federation_id)
        except NotFound:
            fed = None
    if fed is None:
        return out
    t_notes: list[tuple[str, str]] = []
    all_disc, disc = form_disciplines(session, ctx, discipline_id)
    if notes and disc is not None and not discipline_allowed(fed, disc):
        t_notes.append(("sport.deps.reset_discipline", fed.short_name))
        disc = None
    cat: WeightCategory | None = None
    if weight_category_id:
        try:
            cat = WeightCategoryService(session, ctx).repo.get(
                weight_category_id, include_deleted=True
            )
        except NotFound:
            cat = None
    if not notes:
        pass  # a saved record: its values stay listed even if the reference changed since
    elif cat is not None and cat.federation_id != fed.id:
        owner = cat.federation.short_name if cat.federation else ""
        t_notes.append(("sport.deps.reset_category", owner))
        cat = None
    elif cat is not None and not category_fits(cat, disc):
        cat = None
    cats = federation_categories(session, ctx, fed, disc, athlete.sex, keep=cat.id if cat else None)
    out.update(
        federation=fed,
        disciplines=federation_disciplines(fed, all_disc, keep=disc.id if disc else None),
        discipline_id=disc.id if disc else None,
        category_groups=category_groups(cats),
        weight_category_id=cat.id if cat else None,
        notes=t_notes,
    )
    return out


def profile_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    svc = membership_service(session, ctx)
    today = ctx.today()
    codes = {d.code for d in athlete.disciplines if d.code}
    feds = FederationService(session, ctx)
    options = feds.for_discipline_codes(codes) if codes else feds.list(active_only=True)
    items = svc.for_athlete(athlete)
    used = {m.federation_id for m in items}
    options += [f for f in feds.list() if f.id in used and f not in options]
    decision = svc.decision("create").value
    edit_decision = svc.decision("update").value
    deps: dict[str, dict[str, Any]] = {}
    if decision != Decision.DENY.value:
        deps["new"] = membership_deps(session, ctx, athlete, "fm-new", None, None, None)
    if edit_decision != Decision.DENY.value:
        for m in items:
            deps[m.id] = membership_deps(
                session,
                ctx,
                athlete,
                f"fm-{m.id.lower()}",
                m.federation_id,
                m.discipline_id,
                m.weight_category_id,
            )
    return {
        "memberships": [(m, fee_state(m, today)) for m in items],
        "federations": options,
        "badges": FEE_BADGES,
        "decision": decision,
        "edit_decision": edit_decision,
        "season": today.year,
        "deps": deps,
    }


@web.get("/athletes/{athlete_id}/federations/fields")
def membership_fields(
    athlete_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    prefix: str = "fm-new",
    federation_id: str = "",
    discipline_id: str = "",
    weight_category_id: str = "",
) -> Response:
    """The dependent fields of a membership form after the federation or the discipline
    changed (HTMX fragment). Reference names only."""
    svc = membership_service(db, ctx)
    a = svc.athlete(athlete_id)
    allowed = (Decision.ALLOW, Decision.PROPOSE)
    if svc.decision("create") not in allowed and svc.decision("update") not in allowed:
        raise PermissionDenied(f"{svc.resource}.update")
    deps = membership_deps(
        db,
        ctx,
        a,
        safe_prefix(prefix),
        federation_id or None,
        discipline_id or None,
        weight_category_id or None,
        notes=True,
    )
    db.commit()  # persist lazily created defaults
    return page.render("sport/_deps_fragment.html", deps=deps)


# ---- athlete records: federation memberships ------------------------------------------


def _membership_out(m: FederationMembership, today: date) -> dict[str, Any]:
    return {
        "id": m.id,
        "athlete_id": m.athlete_id,
        "federation_id": m.federation_id,
        "federation": m.federation.short_name,
        "discipline_id": m.discipline_id,
        "weight_category_id": m.weight_category_id,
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
        rank_scales=f.scale_keys,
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

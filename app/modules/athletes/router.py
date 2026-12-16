"""Athletes web pages and JSON API."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select
from starlette.datastructures import FormData, UploadFile

from app.core.audit.service import record
from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms, SettingsDep
from app.core.changes.service import ChangeRequestService
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.models import AuditLog, ChangeStatus
from app.core.modules.registry import ModuleAccess, registry
from app.core.numbers import fmt_number
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.reports import PREVIEW_ALL, Chip, ReportEngine, ReportState, to_csv
from app.core.storage import Storage, StorageDep, file_response
from app.core.storage.images import CropBox
from app.core.ui import hidden_ui, module_hidden
from app.core.web.templating import PageDep, redirect
from app.modules.athletes import queries
from app.modules.athletes.basket import basket_state
from app.modules.athletes.charts import LineChart, line_chart
from app.modules.athletes.domain import (
    AGE_GROUPS,
    AgeGroup,
    age_group,
    age_on,
    format_phone,
    is_minor,
)
from app.modules.athletes.extensions import (
    HEADER_BADGES,
    PROFILE_SECTION,
    PROGRESS,
    TIMELINE,
    HeaderBadge,
    HeaderBadgeProvider,
    ProfileSection,
    ProgressBlock,
    TimelineEntry,
    TimelineProvider,
)
from app.modules.athletes.models import Athlete, AthleteStatus, Attire, IdDocType, Sex
from app.modules.athletes.reports import EXPORT_COLUMNS, report_filters
from app.modules.athletes.schemas import (
    AthleteIn,
    AthleteOut,
    AthletePage,
    DisciplineOut,
    MemberClubOut,
    ProposalOut,
    WeightIn,
    WeightOut,
)
from app.modules.athletes.service import (
    CONTACTS,
    CORE,
    DISCIPLINE_COLORS,
    DOCUMENTS,
    FIELD_GROUPS,
    IDENTITY,
    NOTES,
    WEIGHT,
    AgeGroupService,
    AthleteService,
    DisciplineService,
    MemberClubService,
    PhotoUpload,
    SaveResult,
    snapshot,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/athletes", tags=["athletes"])
api_disciplines = APIRouter(prefix="/disciplines", tags=["athletes"])
api_member_clubs = APIRouter(prefix="/member-clubs", tags=["athletes"])

PAGE_SIZE = 24
STATUS_COLORS = {"active": "emerald", "paused": "amber", "left": "slate"}


def _service(
    db: Any, ctx: ClubContext, perms: PermissionService, storage: Storage, max_mb: int
) -> AthleteService:
    return AthleteService(db, ctx, perms, storage, max_upload_mb=max_mb)


def _params(request: Request) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for k, v in request.query_params.multi_items():
        out.setdefault(k, []).append(v)
    return out


# ---- view helpers ---------------------------------------------------------------------


class AthleteView:
    """Template-friendly wrapper: derived values and permission-aware accessors."""

    def __init__(
        self,
        a: Athlete,
        today: date,
        perms: PermissionService,
        groups: Sequence[AgeGroup] = AGE_GROUPS,
    ) -> None:
        self.a = a
        self.id = a.id
        self.today = today
        self.age = age_on(a.birth_date, today)
        self.minor = is_minor(a.birth_date, today)
        self.age_group = age_group(a.birth_date, today, groups)
        self.can_contacts = perms.can_read(CONTACTS)
        self.can_weight = perms.can_read(WEIGHT)
        self.can_notes = perms.can_read(NOTES)
        self.can_documents = perms.can_read(DOCUMENTS)
        self.can_identity = perms.can_read(IDENTITY)
        self.club = a.live_club
        self.status_color = STATUS_COLORS.get(a.status, "muted")
        self.phone = format_phone(a.phone) if self.can_contacts else ""
        self.emergency_phone = format_phone(a.emergency_phone) if self.can_contacts else ""
        self.consent_missing = self.minor and self.can_documents and not a.consent_given
        self.emergency_missing = (
            self.minor and self.can_contacts and not (a.emergency_name and a.emergency_phone)
        )
        version = a.updated_at.strftime("%Y%m%d%H%M%S") if a.updated_at else ""
        self.photo_url = f"/athletes/{a.id}/photo?v={version}" if a.photo_key else None
        self.thumb_url = f"/athletes/{a.id}/photo?size=thumb&v={version}" if a.photo_key else None
        # A discipline the administrator switched off disappears everywhere.
        self.chips = [Chip(d.name, d.color) for d in a.disciplines if d.is_active]


def _discipline_choices(db: Any, ctx: ClubContext) -> list[Any]:
    return list(DisciplineService(db, ctx).list(active_only=True))


def _list_context(
    request: Request, db: Any, ctx: ClubContext, perms: PermissionService
) -> dict[str, Any]:
    f = queries.restrict(
        queries.AthleteFilter.from_params(_params(request)), hidden_ui(db, ctx.actor)
    )
    view = request.query_params.get("view", "grid")
    view = view if view in ("grid", "table") else "grid"
    try:
        page_no = max(1, int(request.query_params.get("page", "1")))
    except ValueError:
        page_no = 1
    svc_repo = AthleteService(db, ctx, perms, None)  # type: ignore[arg-type]
    if f.deleted and ctx.actor.is_admin:
        stmt = svc_repo.repo.query(include_deleted=True).where(Athlete.deleted_at.is_not(None))
    else:
        f.deleted = False
        stmt = svc_repo.repo.query()
    today = ctx.today()
    groups = AgeGroupService(db, ctx).groups()
    stmt = queries.apply_filter(stmt, f, today, groups, contacts=perms.can_read(CONTACTS))
    total = svc_repo.repo.count(stmt)
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page_no = min(page_no, pages)
    rows = svc_repo.repo.list(stmt.limit(PAGE_SIZE).offset((page_no - 1) * PAGE_SIZE))
    base = f.to_params()
    clubs = list(MemberClubService(db, ctx).visible())

    def club_url(club_id: str | None) -> str:
        params = f.to_params(clubs=[club_id] if club_id else [])
        params.append(("view", view))
        return "/athletes?" + urlencode(params)

    def url(**kw: Any) -> str:
        params = f.to_params(**{k: v for k, v in kw.items() if k == "sort"})
        params.append(("view", kw.get("view", view)))
        page = kw.get("page", 1 if "sort" in kw else page_no)
        if page > 1:
            params.append(("page", str(page)))
        return "/athletes?" + urlencode(params)

    return {
        "f": f,
        "view": view,
        "athletes": [AthleteView(a, today, perms, groups) for a in rows],
        "total": total,
        "page_no": page_no,
        "pages": pages,
        "url": url,
        "query": urlencode(base),
        "clubs": clubs,
        "club_url": club_url,
        "club_tab": f.clubs[0] if len(f.clubs) == 1 else ("" if not f.clubs else None),
        "no_club": queries.NO_CLUB,
        "disciplines": _discipline_choices(db, ctx),
        "age_groups": groups,
        "statuses": [s.value for s in AthleteStatus],
        "attires": [a.value for a in Attire],
        "can_create": perms.decision(f"{CORE}.create") != Decision.DENY,
        "can_weight": perms.can_read(WEIGHT),
        "can_contacts": perms.can_read(CONTACTS),
        "can_documents": perms.can_read(DOCUMENTS),
        "can_export": perms.can(f"{CORE}.export"),
        "oob": False,
    }


# ---- web: list ------------------------------------------------------------------------


@web.get("/athletes")
def athletes_list(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{CORE}.read")
    context = _list_context(request, db, ctx, perms)
    if page.is_htmx and request.headers.get("HX-Target") == "results":
        context["oob"] = True
        return page.render("athletes/_results.html", **context)
    return page.render("athletes/list.html", **context)


@web.get("/athletes/export.csv")
def athletes_export(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """CSV of the current list filter; the full column choice lives in the report builder."""
    perms.require(f"{CORE}.export")
    engine = ReportEngine(db, ctx, perms, page.t)
    ds = engine.dataset("athletes")
    if ds is None:
        raise PermissionDenied(f"{CORE}.read")
    f = queries.restrict(
        queries.AthleteFilter.from_params(_params(request)), hidden_ui(db, ctx.actor)
    )
    state = ReportState.from_dict({"filters": report_filters(f)}, ds)
    state.columns = [c.key for c in ds.columns if c.key in EXPORT_COLUMNS]
    result = engine.run(ds, state, PREVIEW_ALL)
    record(db, "export", "athlete", None, summary=f"athletes.csv rows={result.total}")
    db.commit()
    stamp = ctx.today().strftime("%Y%m%d")
    return Response(
        to_csv(result.columns, result.rows, page.t),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="athletes-{stamp}.csv"'},
    )


# ---- web: create / edit ---------------------------------------------------------------


def _form_context(
    db: Any,
    ctx: ClubContext,
    svc: AthleteService,
    athlete: Athlete | None,
    values: Mapping[str, Any],
    errors: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    create = athlete is None
    decisions = svc.decisions(create=create)
    groups = {g: d.value for g, d in decisions.items()}
    today = ctx.today()
    return {
        "athlete": athlete,
        "v": values,
        "errors": dict(errors or {}),
        "groups": groups,
        "any_propose": any(d == Decision.PROPOSE for d in decisions.values()),
        "disciplines": _discipline_choices(db, ctx),
        "clubs": _club_choices(db, ctx, athlete),
        "club_required": not ctx.actor.is_admin,
        "id_doc_types": [t.value for t in IdDocType],
        "statuses": [s.value for s in AthleteStatus],
        "sexes": [s.value for s in Sex],
        "today": today.isoformat(),
        "adult_cutoff": _adult_cutoff(today).isoformat(),
        "photo_url": (
            f"/athletes/{athlete.id}/photo?v={athlete.updated_at:%Y%m%d%H%M%S}"
            if athlete is not None and athlete.photo_key
            else None
        ),
    }


def _club_choices(db: Any, ctx: ClubContext, athlete: Athlete | None) -> list[Any]:
    clubs = list(MemberClubService(db, ctx).visible())
    current = athlete.live_club if athlete is not None else None
    if current is not None and current not in clubs:
        clubs.append(current)
    return clubs


def _adult_cutoff(today: date) -> date:
    from app.modules.athletes.domain import ADULT_AGE, years_ago

    return years_ago(today, ADULT_AGE)


def _form_values(form: FormData, fields: set[str]) -> dict[str, Any]:
    raw: dict[str, Any] = {}
    for f in fields:
        if f in ("photo", "consent_doc"):
            continue
        if f == "disciplines":
            raw[f] = [str(v) for v in form.getlist("disciplines")]
        elif f == "consent_given":
            raw[f] = form.get("consent_given") == "true"
        else:
            v = form.get(f)
            raw[f] = v if isinstance(v, str) else ""
    return raw


async def _file(form: FormData, name: str) -> bytes | None:
    up = form.get(name)
    if isinstance(up, UploadFile) and up.filename:
        data = await up.read()
        return data or None
    return None


def _crop(form: FormData) -> CropBox | None:
    try:
        x, y, size = (int(float(str(form.get(k) or ""))) for k in ("crop_x", "crop_y", "crop_size"))
    except ValueError:
        return None
    return CropBox(x, y, size) if size > 0 else None


def _saved_redirect(result: SaveResult, fallback: str) -> Response:
    if result.change is not None and not result.applied:
        target = f"/athletes/{result.athlete.id}" if result.athlete is not None else "/changes"
        return redirect(target, flash=("info", "athletes.flash.proposed"))
    target = f"/athletes/{result.athlete.id}" if result.athlete is not None else fallback
    if result.change is not None:
        return redirect(target, flash=("info", "athletes.flash.partly_proposed"))
    return redirect(target, flash=("success", "athletes.flash.saved"))


@web.get("/athletes/new")
def athlete_new(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    svc = _service(db, ctx, perms, storage, settings.max_upload_mb)
    perms.require(f"{CORE}.create", allow_propose=True)
    values = {**snapshot(None), "joined_date": ctx.today().isoformat()}
    return page.render("athletes/form.html", **_form_context(db, ctx, svc, None, values))


@web.post("/athletes/new")
async def athlete_create(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    svc = _service(db, ctx, perms, storage, settings.max_upload_mb)
    form = await request.form()
    raw = _form_values(form, svc.editable_fields(create=True))
    photo = await _file(form, "photo")
    try:
        result = svc.save(
            None,
            raw,
            photo=PhotoUpload(photo, _crop(form)) if photo else None,
            consent_doc=await _file(form, "consent_doc"),
        )
    except ValidationFailed as exc:
        db.rollback()
        return page.render(
            "athletes/form.html",
            status_code=422,
            **_form_context(db, ctx, svc, None, raw, exc.errors),
        )
    db.commit()
    return _saved_redirect(result, "/athletes")


@web.get("/athletes/{athlete_id}/edit")
def athlete_edit(
    athlete_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    svc = _service(db, ctx, perms, storage, settings.max_upload_mb)
    a = svc.repo.get(athlete_id)
    if not svc.can_edit():
        raise PermissionDenied(f"{CORE}.update")
    return page.render("athletes/form.html", **_form_context(db, ctx, svc, a, snapshot(a)))


@web.post("/athletes/{athlete_id}/edit")
async def athlete_update(
    athlete_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    svc = _service(db, ctx, perms, storage, settings.max_upload_mb)
    a = svc.repo.get(athlete_id)
    form = await request.form()
    raw = _form_values(form, svc.editable_fields(create=False))
    photo = await _file(form, "photo")
    try:
        result = svc.save(
            a,
            raw,
            photo=PhotoUpload(photo, _crop(form)) if photo else None,
            remove_photo=form.get("photo_remove") == "1",
            consent_doc=await _file(form, "consent_doc"),
        )
    except ValidationFailed as exc:
        db.rollback()
        a = svc.repo.get(athlete_id)
        return page.render(
            "athletes/form.html",
            status_code=422,
            **_form_context(db, ctx, svc, a, {**snapshot(a), **raw}, exc.errors),
        )
    db.commit()
    if not result.applied and not result.proposed:
        return redirect(f"/athletes/{a.id}", flash=("info", "athletes.flash.unchanged"))
    return _saved_redirect(result, f"/athletes/{a.id}")


# ---- web: profile ---------------------------------------------------------------------


def _visible(db: Any, ctx: ClubContext, perms: PermissionService, point: str) -> list[Any]:
    access = ModuleAccess(db, ctx.club_id)
    return [
        item
        for module, item in registry.extensions(point)
        if access.is_enabled(module, ctx.actor.role)
        and not module_hidden(db, ctx.actor, module)  # hidden by the administrator
        and perms.can_read(item.resource)
    ]


def _sections(db: Any, ctx: ClubContext, perms: PermissionService, a: Athlete) -> list[Any]:
    out = [
        (item, item.context(db, ctx, a))
        for item in _visible(db, ctx, perms, PROFILE_SECTION)
        if isinstance(item, ProfileSection)
    ]
    return sorted(out, key=lambda x: x[0].order)


def _header_badges(
    db: Any, ctx: ClubContext, perms: PermissionService, a: Athlete
) -> list[HeaderBadge]:
    out: list[HeaderBadge] = []
    for item in _visible(db, ctx, perms, HEADER_BADGES):
        if isinstance(item, HeaderBadgeProvider):
            out.extend(item.badges(db, ctx, a))
    return out


TIMELINE_LIMIT = 40


def _timeline(
    db: Any, ctx: ClubContext, perms: PermissionService, a: Athlete, t: Any, weights: list[Any]
) -> list[TimelineEntry]:
    entries: list[TimelineEntry] = []
    for item in _visible(db, ctx, perms, TIMELINE):
        if isinstance(item, TimelineProvider):
            entries.extend(item.entries(db, ctx, a, t))
    if a.joined_date:
        entries.append(
            TimelineEntry(
                a.joined_date,
                "joined",
                t.gettext("athletes.timeline.joined"),
                icon="star",
                color="violet",
            )
        )
    # Weigh-ins: only the first one of each month keeps the timeline readable.
    seen: set[tuple[int, int]] = set()
    for w in weights:
        key = (w.measured_on.year, w.measured_on.month)
        if key in seen:
            continue
        seen.add(key)
        entries.append(
            TimelineEntry(
                w.measured_on,
                "weight",
                t.gettext("athletes.kg", value=fmt_number(w.weight_kg)),
                w.note or "",
                icon="scale",
                color="sky",
            )
        )
    entries.sort(key=lambda e: e.on, reverse=True)
    return entries[:TIMELINE_LIMIT]


@dataclass(frozen=True)
class WeightProgress:
    """The weight block of the progress history: chart and summary over all weigh-ins."""

    chart: LineChart | None
    count: int
    first: Any = None  # WeightEntry
    last: Any = None
    lowest: Decimal | None = None
    highest: Decimal | None = None

    @property
    def delta(self) -> Decimal | None:
        if self.count < 2:
            return None
        return Decimal(self.last.weight_kg) - Decimal(self.first.weight_kg)


def weight_progress(weights: Sequence[Any]) -> WeightProgress:
    """Summarise weigh-ins ordered oldest first."""
    if not weights:
        return WeightProgress(None, 0)
    values = [w.weight_kg for w in weights]
    chart = line_chart([(w.measured_on, w.weight_kg) for w in weights])
    return WeightProgress(chart, len(weights), weights[0], weights[-1], min(values), max(values))


def _progress(
    db: Any,
    ctx: ClubContext,
    perms: PermissionService,
    a: Athlete,
    t: Any,
    weights: list[Any] | None,
) -> dict[str, Any]:
    """Context of the progress history; ``weights`` is None without weight permission."""
    blocks = sorted(
        (
            (item, item.context(db, ctx, a))
            for item in _visible(db, ctx, perms, PROGRESS)
            if isinstance(item, ProgressBlock)
        ),
        key=lambda x: x[0].order,
    )
    return {
        "weight": weight_progress(weights) if weights is not None else None,
        "blocks": blocks,
        "timeline": _timeline(db, ctx, perms, a, t, weights or []),
    }


@web.get("/athletes/{athlete_id}/progress")
def athlete_progress(
    athlete_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    """Progress history: a fragment for the dialog (HTMX) or a page of its own."""
    perms.require(f"{CORE}.read")
    svc = _service(db, ctx, perms, storage, 0)
    a = svc.repo.get(athlete_id, include_deleted=ctx.actor.is_admin)
    weights = list(svc.weight_history(a)) if perms.can_read(WEIGHT) else None
    progress = _progress(db, ctx, perms, a, page.t, weights)
    template = "athletes/_progress_dialog.html" if page.is_htmx else "athletes/progress.html"
    return page.render(template, a=a, progress=progress)


# Tabs of the athlete profile: key, label, icon. Modules place their sections with
# ``ProfileSection.tab``; a tab without anything to show for this viewer is left out.
PROFILE_TABS = (
    ("overview", "athletes.tab.overview", "user"),
    ("sport", "athletes.tab.sport", "trophy"),
    ("health", "athletes.tab.health", "heart"),
    ("payments", "athletes.tab.payments", "wallet"),
    ("contact", "athletes.tab.contact", "send"),
    ("history", "athletes.tab.history", "history"),
)
_TAB_KEYS = frozenset(key for key, _label, _icon in PROFILE_TABS)


def _sections_by_tab(sections: list[Any]) -> dict[str, list[Any]]:
    out: dict[str, list[Any]] = {}
    for section, sctx in sections:
        tab = section.tab if section.tab in _TAB_KEYS else "overview"
        out.setdefault(tab, []).append((section, sctx))
    return out


@web.get("/athletes/{athlete_id}")
def athlete_profile(
    athlete_id: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    tab: Annotated[str, Query(max_length=16)] = "",
) -> Response:
    perms.require(f"{CORE}.read")
    svc = _service(db, ctx, perms, storage, settings.max_upload_mb)
    a = svc.repo.get(athlete_id, include_deleted=ctx.actor.is_admin)
    today = ctx.today()
    view = AthleteView(a, today, perms, AgeGroupService(db, ctx).groups())
    weights = list(svc.weight_history(a)) if view.can_weight else []
    chart = line_chart([(w.measured_on, w.weight_kg) for w in weights[-60:]])
    changes = ChangeRequestService(db, ctx)
    pending, _ = changes.list(ChangeStatus.PENDING.value, entity_id=a.id)
    history = []
    if ctx.actor.is_admin:
        history = list(
            db.scalars(
                select(AuditLog)
                .where(
                    AuditLog.club_id == ctx.club_id,
                    AuditLog.entity_type.in_(("athlete",)),
                    AuditLog.entity_id == a.id,
                )
                .order_by(AuditLog.created_at.desc())
                .limit(15)
            )
        )
    by_tab = _sections_by_tab(_sections(db, ctx, perms, a))
    progress = _progress(db, ctx, perms, a, page.t, weights if view.can_weight else None)
    has_progress = progress["weight"] is not None or progress["blocks"] or progress["timeline"]
    shown = {
        "overview": True,
        "sport": view.can_weight or bool(by_tab.get("sport")),
        "health": view.can_documents or view.can_identity or bool(by_tab.get("health")),
        "payments": bool(by_tab.get("payments")),
        "contact": bool(by_tab.get("contact")),
        "history": bool(has_progress) or ctx.actor.is_admin,
    }
    tabs = [t for t in PROFILE_TABS if shown[t[0]]]
    tab_keys = [t[0] for t in tabs]
    return page.render(
        "athletes/profile.html",
        v=view,
        a=a,
        tabs=tabs,
        tab_keys=tab_keys,
        active_tab=tab if tab in tab_keys else "overview",
        sections_by_tab=by_tab,
        weights=list(reversed(weights))[:8],
        weight_count=len(weights),
        weight_delta=(weights[-1].weight_kg - weights[0].weight_kg) if len(weights) > 1 else None,
        chart=chart,
        weight_decision=perms.decision(f"{WEIGHT}.create").value,
        can_edit=svc.can_edit(),
        pending=[changes.view(cr, page.t) for cr in pending],
        history=history,
        header_badges=_header_badges(db, ctx, perms, a),
        progress=progress,
        today=today.isoformat(),
        **basket_state(db, ctx, perms, a.id),
    )


@web.get("/athletes/{athlete_id}/photo")
def athlete_photo(
    athlete_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    size: str = "full",
) -> Response:
    perms.require(f"{CORE}.read")
    a = _service(db, ctx, perms, storage, 0).repo.get(athlete_id, include_deleted=True)
    return file_response(storage, a.photo_thumb_key if size == "thumb" else a.photo_key)


@web.get("/athletes/{athlete_id}/consent-doc")
def athlete_consent_doc(
    athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, storage: StorageDep
) -> Response:
    perms.require(f"{DOCUMENTS}.read")
    a = _service(db, ctx, perms, storage, 0).repo.get(athlete_id, include_deleted=True)
    ext = (a.consent_doc_key or "").rsplit(".", 1)[-1]
    return file_response(storage, a.consent_doc_key, download_name=f"consent-{a.id}.{ext}")


# ---- web: weight ----------------------------------------------------------------------


@web.post("/athletes/{athlete_id}/weight")
async def athlete_weight_add(
    athlete_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    svc = _service(db, ctx, perms, storage, 0)
    a = svc.repo.get(athlete_id)
    form = await request.form()
    try:
        out = svc.add_weight(
            a, form.get("measured_on"), form.get("weight_kg"), str(form.get("note") or "")
        )
    except ValidationFailed as exc:
        db.rollback()
        key = next(iter(exc.errors.values()))
        return redirect(f"/athletes/{a.id}#weight", flash=("error", key))
    db.commit()
    proposed = not hasattr(out, "weight_kg")
    flash = (
        ("info", "athletes.flash.proposed") if proposed else ("success", "athletes.flash.weight")
    )
    return redirect(f"/athletes/{a.id}#weight", flash=flash)


@web.post("/athletes/{athlete_id}/weight/{entry_id}/delete")
def athlete_weight_delete(
    athlete_id: str,
    entry_id: str,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    svc = _service(db, ctx, perms, storage, 0)
    a = svc.repo.get(athlete_id)
    svc.delete_weight(a, entry_id)
    db.commit()
    return redirect(f"/athletes/{a.id}#weight", flash=("success", "athletes.flash.weight_deleted"))


# ---- web: lifecycle (admin) -----------------------------------------------------------


@web.post("/athletes/{athlete_id}/delete")
def athlete_delete(
    athlete_id: str,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    svc = _service(db, ctx, perms, storage, 0)
    svc.delete(svc.repo.get(athlete_id))
    db.commit()
    return redirect("/athletes", flash=("success", "athletes.flash.deleted"))


@web.post("/athletes/{athlete_id}/restore")
def athlete_restore(
    athlete_id: str,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    svc = _service(db, ctx, perms, storage, 0)
    a = svc.repo.get(athlete_id, include_deleted=True)
    svc.restore(a)
    db.commit()
    return redirect(f"/athletes/{a.id}", flash=("success", "athletes.flash.restored"))


@web.post("/athletes/{athlete_id}/purge")
async def athlete_purge(
    athlete_id: str,
    request: Request,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    svc = _service(db, ctx, perms, storage, 0)
    a = svc.repo.get(athlete_id, include_deleted=True)
    form = await request.form()
    if a.deleted_at is None or form.get("confirm_name", "") != a.last_name:
        return redirect(f"/athletes/{a.id}", flash=("error", "athletes.flash.purge_confirm"))
    svc.purge(a)
    db.commit()
    return redirect("/athletes?deleted=1", flash=("success", "athletes.flash.purged"))


# ---- web: disciplines admin tab -------------------------------------------------------


@web.get("/admin/disciplines")
def disciplines_page(page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    items = DisciplineService(db, ctx).list()
    db.commit()  # persist lazily created defaults
    return page.render(
        "athletes/disciplines.html",
        tab="disciplines",
        items=items,
        colors=DISCIPLINE_COLORS,
        attires=[a.value for a in Attire],
        errors={},
        v={},
    )


@web.post("/admin/disciplines")
async def discipline_create(
    request: Request, page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    form = await request.form()
    svc = DisciplineService(db, ctx)
    raw = {k: form.get(k) for k in ("name", "attire", "color", "sort_order")}
    try:
        svc.create(raw)
    except ValidationFailed as exc:
        db.rollback()
        return page.render(
            "athletes/disciplines.html",
            status_code=422,
            tab="disciplines",
            items=svc.list(),
            colors=DISCIPLINE_COLORS,
            attires=[a.value for a in Attire],
            errors=exc.errors,
            v=raw,
        )
    db.commit()
    return redirect("/admin/disciplines", flash=("success", "athletes.flash.discipline_saved"))


@web.post("/admin/disciplines/{discipline_id}")
async def discipline_update(
    discipline_id: str, request: Request, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    form = await request.form()
    svc = DisciplineService(db, ctx)
    d = svc.repo.get(discipline_id)
    raw = {k: form.get(k) for k in ("name", "attire", "color", "sort_order")}
    try:
        svc.update(d, raw, active=form.get("is_active") == "true")
    except ValidationFailed:
        db.rollback()
        return redirect("/admin/disciplines", flash=("error", "athletes.flash.discipline_invalid"))
    db.commit()
    return redirect("/admin/disciplines", flash=("success", "athletes.flash.discipline_saved"))


# ---- web: age groups admin tab ---------------------------------------------------------

AGE_FIELDS = ("name", "min_age", "max_age", "sort_order")


def _age_groups_page(
    page: Any, svc: AgeGroupService, status_code: int = 200, **extra: Any
) -> Response:
    return page.render(
        "athletes/age_groups.html",
        status_code=status_code,
        tab="age_groups",
        items=svc.list(),
        **{"errors": {}, "v": {}, **extra},
    )


@web.get("/admin/age-groups")
def age_groups_page(page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    svc = AgeGroupService(db, ctx)
    response = _age_groups_page(page, svc)
    db.commit()  # persist lazily created defaults
    return response


@web.post("/admin/age-groups")
async def age_group_create(
    request: Request, page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    form = await request.form()
    svc = AgeGroupService(db, ctx)
    raw = {k: form.get(k) for k in AGE_FIELDS}
    try:
        svc.create(raw)
    except ValidationFailed as exc:
        db.rollback()
        return _age_groups_page(page, svc, 422, errors=exc.errors, v=raw)
    db.commit()
    return redirect("/admin/age-groups", flash=("success", "common.saved"))


@web.post("/admin/age-groups/{group_id}")
async def age_group_update(
    group_id: str, request: Request, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    form = await request.form()
    svc = AgeGroupService(db, ctx)
    g = svc.repo.get(group_id)
    try:
        svc.update(g, {k: form.get(k) for k in AGE_FIELDS}, active=form.get("is_active") == "true")
    except ValidationFailed:
        db.rollback()
        return redirect("/admin/age-groups", flash=("error", "athletes.age_groups.invalid"))
    db.commit()
    return redirect("/admin/age-groups", flash=("success", "common.saved"))


# ---- web: member clubs admin tab ------------------------------------------------------

CLUB_FIELDS = ("name", "short_name", "city", "color", "sort_order", "notes")


def _clubs_page(
    page: Any, db: Any, ctx: ClubContext, *, errors: Mapping[str, str], v: Mapping[str, Any]
) -> Response:
    svc = MemberClubService(db, ctx)
    items = svc.list()
    counts = dict(
        db.execute(
            select(Athlete.member_club_id, func.count())
            .where(Athlete.club_id == ctx.club_id, Athlete.deleted_at.is_(None))
            .group_by(Athlete.member_club_id)
        ).all()
    )
    return page.render(
        "athletes/member_clubs.html",
        status_code=422 if errors else 200,
        tab="member_clubs",
        items=[(c, sorted(svc.coaches_of(c)), counts.get(c.id, 0)) for c in items],
        # With the athletes of deleted clubs, like the "without a club" tab of the list.
        unassigned=db.scalar(
            select(func.count())
            .select_from(Athlete)
            .where(
                Athlete.club_id == ctx.club_id,
                Athlete.deleted_at.is_(None),
                queries.in_clubs([queries.NO_CLUB]),
            )
        )
        or 0,
        coaches=svc.coaches(),
        colors=DISCIPLINE_COLORS,
        errors=dict(errors),
        v=v,
    )


@web.get("/admin/member-clubs")
def member_clubs_page(page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    return _clubs_page(page, db, ctx, errors={}, v={})


@web.post("/admin/member-clubs")
async def member_club_create(
    request: Request, page: PageDep, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    form = await request.form()
    raw = {k: form.get(k) for k in CLUB_FIELDS}
    try:
        MemberClubService(db, ctx).create(raw, [str(x) for x in form.getlist("coaches")])
    except ValidationFailed as exc:
        db.rollback()
        return _clubs_page(page, db, ctx, errors=exc.errors, v=raw)
    db.commit()
    return redirect("/admin/member-clubs", flash=("success", "athletes.flash.club_saved"))


@web.post("/admin/member-clubs/{club_id}")
async def member_club_update(
    club_id: str, request: Request, _admin: AdminActor, db: DbSession, ctx: ClubCtx
) -> Response:
    form = await request.form()
    svc = MemberClubService(db, ctx)
    c = svc.repo.get(club_id)
    raw = {k: form.get(k) for k in CLUB_FIELDS}
    try:
        svc.update(
            c,
            raw,
            active=form.get("is_active") == "true",
            coach_ids=[str(x) for x in form.getlist("coaches")],
        )
    except ValidationFailed:
        db.rollback()
        return redirect("/admin/member-clubs", flash=("error", "athletes.flash.club_invalid"))
    db.commit()
    return redirect("/admin/member-clubs", flash=("success", "athletes.flash.club_saved"))


@web.post("/admin/member-clubs/{club_id}/delete")
def member_club_delete(club_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx) -> Response:
    svc = MemberClubService(db, ctx)
    svc.delete(svc.repo.get(club_id))
    db.commit()
    return redirect("/admin/member-clubs", flash=("success", "athletes.flash.club_deleted"))


# ---- JSON API -------------------------------------------------------------------------


def _out(a: Athlete, perms: PermissionService, today: date) -> AthleteOut:
    data: dict[str, Any] = {
        "id": a.id,
        "age": age_on(a.birth_date, today),
        "minor": is_minor(a.birth_date, today),
        "deleted": a.deleted_at is not None,
        "has_photo": bool(a.photo_key),
        "updated_at": a.updated_at,
    }
    snap = snapshot(a)
    for group, fields in FIELD_GROUPS.items():
        if group == WEIGHT:
            if perms.can_read(WEIGHT):
                data["current_weight_kg"] = a.current_weight_kg
            continue
        if perms.can_read(group):
            for f in fields:
                if f not in ("photo", "consent_doc"):
                    data[f] = snap.get(f)
    if perms.can_read(DOCUMENTS):
        data["has_consent_doc"] = bool(a.consent_doc_key)
    if "disciplines" in data and not perms.actor.is_admin:
        data["disciplines"] = sorted(d.id for d in a.disciplines if d.is_active)
    return AthleteOut.model_validate(data)


def _api_result(
    result: SaveResult, perms: PermissionService, today: date, created: bool
) -> Response:
    if result.change is not None:
        body = ProposalOut(
            change_id=result.change.id,
            status=result.change.status,
            applied=result.applied,
            proposed=result.proposed,
            athlete_id=result.athlete.id if result.athlete else None,
        )
        return JSONResponse(body.model_dump(mode="json"), status_code=202)
    assert result.athlete is not None
    out = _out(result.athlete, perms, today)
    return JSONResponse(
        out.model_dump(mode="json", exclude_unset=True), status_code=201 if created else 200
    )


@api.get("", response_model=AthletePage, response_model_exclude_unset=True)
def api_list(
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AthletePage:
    perms.require(f"{CORE}.read")
    f = queries.restrict(
        queries.AthleteFilter.from_params(_params(request)), hidden_ui(db, ctx.actor)
    )
    f.deleted = False
    repo = AthleteService(db, ctx, perms, None).repo  # type: ignore[arg-type]
    today = ctx.today()
    stmt = queries.apply_filter(
        repo.query(), f, today, AgeGroupService(db, ctx).groups(), contacts=perms.can_read(CONTACTS)
    )
    total = repo.count(stmt)
    rows = repo.list(stmt.limit(size).offset((page - 1) * size))
    return AthletePage(
        items=[_out(a, perms, today) for a in rows], total=total, page=page, size=size
    )


@api.get("/{athlete_id}", response_model=AthleteOut, response_model_exclude_unset=True)
def api_get(athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> AthleteOut:
    perms.require(f"{CORE}.read")
    repo = AthleteService(db, ctx, perms, None).repo  # type: ignore[arg-type]
    return _out(repo.get(athlete_id), perms, ctx.today())


@api.post("", status_code=201, responses={202: {"model": ProposalOut}}, response_model=AthleteOut)
def api_create(
    body: AthleteIn, db: DbSession, ctx: ClubCtx, perms: Perms, storage: StorageDep
) -> Response:
    svc = _service(db, ctx, perms, storage, 0)
    result = svc.save(None, body.model_dump(exclude_unset=True, mode="json"))
    db.commit()
    return _api_result(result, perms, ctx.today(), created=True)


@api.patch("/{athlete_id}", responses={202: {"model": ProposalOut}}, response_model=AthleteOut)
def api_update(
    athlete_id: str, body: AthleteIn, db: DbSession, ctx: ClubCtx, perms: Perms, storage: StorageDep
) -> Response:
    svc = _service(db, ctx, perms, storage, 0)
    a = svc.repo.get(athlete_id)
    result = svc.save(a, body.model_dump(exclude_unset=True, mode="json"))
    db.commit()
    return _api_result(result, perms, ctx.today(), created=False)


@api.delete("/{athlete_id}", status_code=204)
def api_delete(
    athlete_id: str,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    svc = _service(db, ctx, perms, storage, 0)
    svc.delete(svc.repo.get(athlete_id))
    db.commit()
    return Response(status_code=204)


@api.post("/{athlete_id}/restore", response_model=AthleteOut, response_model_exclude_unset=True)
def api_restore(
    athlete_id: str,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> AthleteOut:
    svc = _service(db, ctx, perms, storage, 0)
    a = svc.repo.get(athlete_id, include_deleted=True)
    svc.restore(a)
    db.commit()
    return _out(a, perms, ctx.today())


@api.get("/{athlete_id}/weights", response_model=list[WeightOut])
def api_weights(athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> list[WeightOut]:
    perms.require(f"{WEIGHT}.read")
    svc = AthleteService(db, ctx, perms, None)  # type: ignore[arg-type]
    return [
        WeightOut.model_validate(w, from_attributes=True)
        for w in svc.weight_history(svc.repo.get(athlete_id))
    ]


@api.post(
    "/{athlete_id}/weights",
    status_code=201,
    responses={202: {"model": ProposalOut}},
    response_model=WeightOut,
)
def api_weight_add(
    athlete_id: str, body: WeightIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = AthleteService(db, ctx, perms, None)  # type: ignore[arg-type]
    a = svc.repo.get(athlete_id)
    out = svc.add_weight(a, body.measured_on, body.weight_kg, body.note)
    db.commit()
    if hasattr(out, "weight_kg"):
        w = WeightOut.model_validate(out, from_attributes=True)
        return JSONResponse(w.model_dump(mode="json"), status_code=201)
    body_out = ProposalOut(
        change_id=out.id, status=out.status, applied=[], proposed=["weight_kg"], athlete_id=a.id
    )
    return JSONResponse(body_out.model_dump(mode="json"), status_code=202)


@api_disciplines.get("", response_model=list[DisciplineOut])
def api_disciplines_list(db: DbSession, ctx: ClubCtx, perms: Perms) -> list[DisciplineOut]:
    perms.require(f"{CORE}.read")
    # Switched-off disciplines are listed for administrators only (to switch them on).
    items = DisciplineService(db, ctx).list(active_only=not ctx.actor.is_admin)
    db.commit()
    return [DisciplineOut.model_validate(d, from_attributes=True) for d in items]


@api_member_clubs.get("", response_model=list[MemberClubOut])
def api_member_clubs_list(db: DbSession, ctx: ClubCtx, perms: Perms) -> list[MemberClubOut]:
    """Member clubs visible to the caller (coaches limited to their assigned clubs)."""
    perms.require(f"{CORE}.read")
    return [
        MemberClubOut.model_validate(c, from_attributes=True)
        for c in MemberClubService(db, ctx).visible()
    ]

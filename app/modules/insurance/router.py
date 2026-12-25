"""Insurance: profile section, policies overview page, dashboard widget, scans and API."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Annotated, Any

from fastapi import File, Query, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile as StarletteUpload

from app.core.audit.service import record_download
from app.core.auth.deps import ClubCtx, DbSession, SettingsDep
from app.core.context import ClubContext
from app.core.db import read_once
from app.core.errors import ValidationFailed
from app.core.filters import Field, Option, Params, multi_params
from app.core.i18n import Translator
from app.core.names import fold_name, sort_key
from app.core.rbac.permissions import Decision
from app.core.storage import StorageDep, file_response
from app.core.storage.names import document_name
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.athletes.filters import PeopleBar, club_field, people_bar
from app.modules.athletes.models import Athlete, AthleteStatus, MemberClub
from app.modules.athletes.queries import NAMES_ONLY
from app.modules.athletes.record_routes import form_values, mount_record_routes
from app.modules.athletes.records import Saved
from app.modules.athletes.service import CORE, MemberClubService
from app.modules.insurance.models import InsurancePolicy
from app.modules.insurance.schemas import InsuranceIn, InsuranceOut
from app.modules.insurance.service import (
    EXPIRING_DAYS,
    INSURANCE,
    STATUS_BADGE,
    InsuranceService,
    InsuranceStatus,
    athlete_status,
    compared,
    dates_to_check,
    insurance_service,
    policies_by_athlete,
    policy_status,
)
from app.modules.insurance.uploads import StaffUploads

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["insurance"])

ANCHOR = "insurance"
WIDGET_LIMIT = 6
FILTERS = ("all", "valid", "expiring", "expired", "none")
# The whole list begins with those who need a new policy.
URGENCY = ("expired", "expiring", "none")


def _svc(db: Session, ctx: ClubContext) -> InsuranceService:
    return insurance_service(db, ctx)


# ---- profile section ------------------------------------------------------------------


def profile_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    svc = _svc(session, ctx)
    today = ctx.today()
    policies = svc.for_athlete(athlete)
    status, current = athlete_status(policies, today)
    can_tournaments = svc.perms.can_read("tournament")
    return {
        "policies": policies,
        "status": status.value,
        "current": current,
        "statuses": {p.id: policy_status(p, today).value for p in policies},
        "compared": {p.id: compared(p, p.tournament) for p in policies if dates_to_check(p, today)},
        "badges": {s.value: b for s, b in STATUS_BADGE.items()},
        "tournaments": svc.tournaments() if can_tournaments else [],
        "show_tournament_links": can_tournaments,
        "decision": svc.decision("create").value,
        "edit_decision": svc.decision("update").value,
        "can_upload": svc.can_upload(),
    }


# ---- overview page and widget ---------------------------------------------------------


def _overview(
    session: Session, ctx: ClubContext, today: date, names_only: bool = False
) -> list[dict[str, Any]]:
    """One row per visible active athlete with their overall insurance status."""
    svc = _svc(session, ctx)
    athletes = list(
        svc.athletes.list(
            svc.athletes.query()
            .where(Athlete.status == AthleteStatus.ACTIVE.value)
            .order_by(Athlete.sort_name, Athlete.id)
            .options(*(NAMES_ONLY if names_only else ()))
        )
    )
    by_athlete = policies_by_athlete(session, ctx, [a.id for a in athletes])
    rows = []
    for a in athletes:
        status, policy = athlete_status(by_athlete.get(a.id, []), today)
        rows.append({"a": a, "status": status.value, "policy": policy})
    return rows


def overview_once(session: Session, ctx: ClubContext, today: date) -> list[dict[str, Any]]:
    """``_overview`` with the names alone of the athletes, read once a request (the home page
    needs it twice). Do not change the rows."""
    key = ("insurance.rows", ctx.club_id, ctx.actor, ctx.include_deleted, today)
    return list(read_once(session, key, lambda: _overview(session, ctx, today, names_only=True)))


def _urgency(row: Mapping[str, Any]) -> tuple[int, date]:
    """Expired first, then what ends soon (the nearest day first), then nobody insured,
    then the rest in the order they came (by name)."""
    status = str(row["status"])
    if status not in URGENCY:
        return len(URGENCY), date.max
    policy = row["policy"]
    return URGENCY.index(status), policy.valid_until if policy is not None else date.max


def _list_fields(
    rows: list[dict[str, Any]], clubs: Sequence[MemberClub], t: Translator, params: Params
) -> list[Field]:
    """What the policy of a row says: its insurer and the day it ends."""
    out = club_field(clubs, t, params)
    insurers: dict[str, str] = {}  # one insurer typed in two ways is one choice
    for r in rows:
        if r["policy"] is not None:
            insurers.setdefault(fold_name(r["policy"].provider), r["policy"].provider)
    if insurers:
        names = sorted(insurers.items(), key=lambda i: sort_key(i[1]))
        label = t.gettext("insurance.field.provider")
        options = tuple(Option(folded, name) for folded, name in names)
        out.append(Field("insurer", label, "choice", options, place="papers"))
        label = t.gettext("insurance.field.valid_until")
        out.append(Field("until", label, "dates", place="papers"))
    return out


def _narrowed(db: Session, rows: list[dict[str, Any]], people: PeopleBar) -> list[dict[str, Any]]:
    bar = people.bar
    if (chosen := people.ids) is not None:
        ids = set(db.scalars(chosen))
        rows = [r for r in rows if r["a"].id in ids]
    if club := bar.one("club"):
        rows = [r for r in rows if r["a"].member_club_id == club]
    if insurer := bar.one("insurer"):
        rows = [r for r in rows if r["policy"] and fold_name(r["policy"].provider) == insurer]
    first, last = bar.days("until")
    if first or last:
        rows = [
            r
            for r in rows
            if r["policy"]
            and (first is None or r["policy"].valid_until >= first)
            and (last is None or r["policy"].valid_until <= last)
        ]
    return rows


@web.get("/insurance")
def insurance_page(
    page: PageDep, db: DbSession, ctx: ClubCtx, status: Annotated[str, Query()] = "all"
) -> Response:
    svc = _svc(db, ctx)
    svc.perms.require(f"{INSURANCE}.read")
    if status not in FILTERS:
        status = "all"
    today = ctx.today()
    everybody = _overview(db, ctx, today)
    params = multi_params(page.request.query_params.multi_items())
    clubs = MemberClubService(db, ctx).visible()
    # The state of the insurance is the tab.
    people = people_bar(
        db,
        ctx,
        svc.perms,
        page.t,
        page.request,
        "insurance",
        "/insurance",
        _list_fields(everybody, clubs, page.t, params),
        keep=[("status", "" if status == "all" else status)],
        skip=("insurance",),
    )
    rows = _narrowed(db, everybody, people)
    counts = {s: 0 for s in FILTERS}
    counts["all"] = len(rows)
    for r in rows:
        key = "valid" if r["status"] == InsuranceStatus.UPCOMING.value else r["status"]
        counts[key] = counts.get(key, 0) + 1
    if status != "all":
        rows = [
            r
            for r in rows
            if r["status"] == status
            or (status == "valid" and r["status"] == InsuranceStatus.UPCOMING.value)
        ]
    rows.sort(key=_urgency)
    pager = people.paginate(rows)
    uploads = StaffUploads(db, ctx, svc.perms, None).waiting()
    db.commit()
    return page.render(
        "insurance/list.html",
        uploads=uploads,
        rows=pager.rows,
        pager=pager,
        bar=people.bar,
        total=pager.total,
        counts=counts,
        filters=FILTERS,
        current=status,
        badges={s.value: b for s, b in STATUS_BADGE.items()},
        today=today,
        expiring_days=EXPIRING_DAYS,
        can_add_athlete=svc.perms.decision(f"{CORE}.create") != Decision.DENY,
    )


def expiry_widget(db: Session, ctx: ClubContext) -> dict[str, Any]:
    today = ctx.today()
    everyone = overview_once(db, ctx, today)
    rows = [
        {**r, "days": (r["policy"].valid_until - today).days}
        for r in everyone
        if r["status"] in (InsuranceStatus.EXPIRING.value, InsuranceStatus.EXPIRED.value)
    ]
    # Still-valid soonest first, then the most recently expired.
    rows.sort(key=lambda r: (r["days"] < 0, abs(r["days"])))
    missing = sum(1 for r in everyone if r["status"] == "none")
    return {
        "rows": rows[:WIDGET_LIMIT],
        "more": max(0, len(rows) - WIDGET_LIMIT),
        "missing": missing,
        "days": EXPIRING_DAYS,
    }


# ---- scans ----------------------------------------------------------------------------


async def _upload(request: Request, name: str = "scan") -> bytes | None:
    up = (await request.form()).get(name)
    if isinstance(up, StarletteUpload) and up.filename:
        data = await up.read()
        if not data:
            raise ValidationFailed({name: "error.upload.empty"})
        return data
    return None


def _back(athlete_id: str, kind: str, key: str) -> Response:
    return redirect(f"/athletes/{athlete_id}#{ANCHOR}", flash=(kind, key))


@web.post("/athletes/{athlete_id}/insurance")
async def insurance_web_create(
    athlete_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    """Add a policy; an attached scan is stored only when the actor writes directly."""
    svc = _svc(db, ctx)
    a = svc.athlete(athlete_id)
    form = await request.form()
    try:
        data = await _upload(request)
        saved: Saved[InsurancePolicy] = svc.create(a, form_values(form))
        if data and saved.record is not None:
            svc.attach_scan(saved.record, data, storage, max_mb=settings.max_upload_mb)
    except ValidationFailed as exc:
        db.rollback()
        return _back(a.id, "error", next(iter(exc.errors.values())))
    db.commit()
    if saved.proposed:
        return _back(a.id, "info", "athletes.flash.proposed")
    return _back(a.id, "success", "insurance.flash.saved")


@web.post("/athletes/{athlete_id}/insurance/{record_id}/scan")
async def insurance_web_scan(
    athlete_id: str,
    record_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    svc = _svc(db, ctx)
    a = svc.athlete(athlete_id)
    obj = svc.get(record_id, a)
    try:
        data = await _upload(request)
        if data is None:
            return _back(a.id, "error", "insurance.error.no_file")
        svc.attach_scan(obj, data, storage, max_mb=settings.max_upload_mb)
    except ValidationFailed as exc:
        db.rollback()
        return _back(a.id, "error", next(iter(exc.errors.values())))
    db.commit()
    return _back(a.id, "success", "insurance.flash.scan_saved")


@web.get("/athletes/{athlete_id}/insurance/{record_id}/scan")
def insurance_scan_download(
    athlete_id: str,
    record_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    storage: StorageDep,
) -> Response:
    svc = _svc(db, ctx)
    svc.perms.require(f"{INSURANCE}.read")
    obj = svc.get(record_id, svc.athlete(athlete_id))
    ext = (obj.scan_key or "").rsplit(".", 1)[-1]
    response = file_response(
        storage,
        obj.scan_key,
        download_name=document_name(obj.scan_key, "insurance.file.scan", obj.athlete.full_name),
        plain_name=f"insurance-{obj.id}.{ext}",
    )
    return record_download(db, request, response, "insurance_policy", obj.id)


# ---- API ------------------------------------------------------------------------------


def _out(p: InsurancePolicy, today: date) -> Mapping[str, Any]:
    return {
        "id": p.id,
        "athlete_id": p.athlete_id,
        "provider": p.provider,
        "policy_number": p.policy_number,
        "valid_from": p.valid_from,
        "valid_until": p.valid_until,
        "tournament_id": p.tournament_id,
        "event_name": p.event_name,
        "notes": p.notes,
        "status": policy_status(p, today).value,
        "has_scan": bool(p.scan_key),
    }


@api.put(
    "/athletes/{athlete_id}/insurance/{record_id}/scan",
    response_model=InsuranceOut,
    responses={403: {"description": "Direct write level required"}},
)
async def insurance_api_scan(
    athlete_id: str,
    record_id: str,
    file: Annotated[UploadFile, File()],
    db: DbSession,
    ctx: ClubCtx,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    svc = _svc(db, ctx)
    obj = svc.get(record_id, svc.athlete(athlete_id))
    svc.attach_scan(obj, await file.read(), storage, max_mb=settings.max_upload_mb)
    db.commit()
    return JSONResponse(InsuranceOut.model_validate(_out(obj, ctx.today())).model_dump(mode="json"))


@api.get("/athletes/{athlete_id}/insurance/{record_id}/scan", include_in_schema=True)
def insurance_api_scan_download(
    athlete_id: str,
    record_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    storage: StorageDep,
) -> Response:
    return insurance_scan_download(athlete_id, record_id, request, db, ctx, storage)


mount_record_routes(
    web,
    api,
    path="insurance",
    factory=_svc,
    anchor=ANCHOR,
    flash_prefix="insurance",
    schema_in=InsuranceIn,
    schema_out=InsuranceOut,
    out=_out,
    tag="insurance",
)

"""Medical web pages (list, form, detail with scan) and JSON API."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import File, Form, Request
from fastapi import UploadFile as FastUpload
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from starlette.datastructures import FormData, UploadFile

from app.core.audit.service import record_download
from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms, SettingsDep
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.filters import multi_params
from app.core.models import ChangeRequest
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionService
from app.core.storage import Storage, StorageDep, file_response
from app.core.storage.names import document_name
from app.core.tenancy import NotFound
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.filters import club_field, people_bar
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import CORE
from app.modules.medical import domain
from app.modules.medical.models import MedicalCertificate
from app.modules.medical.schemas import AthleteMedicalOut, CertificateOut, ProposalOut
from app.modules.medical.service import ENTITY, FIELDS, MEDICAL, TABS, MedicalService, SaveResult
from app.modules.medical.uploads import StaffUploads
from app.modules.portal.uploads import is_image

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/medical", tags=["medical"])


def _svc(
    db: Any, ctx: ClubContext, perms: PermissionService, storage: Storage, max_mb: int = 15
) -> MedicalService:
    return MedicalService(db, ctx, perms, storage, max_mb)


def _values(form: FormData) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in ("athlete_id", *FIELDS):
        v = form.get(k)
        if isinstance(v, str):
            out[k] = v
    return out


async def _file(form: FormData, name: str = "file") -> bytes | None:
    up = form.get(name)
    if isinstance(up, UploadFile) and up.filename:
        data = await up.read()
        if not data:
            raise ValidationFailed({name: "error.upload.empty"})
        return data
    return None


def _caps(perms: PermissionService) -> dict[str, Any]:
    return {
        "can_create": perms.decision(f"{MEDICAL}.create") != Decision.DENY,
        "can_update": perms.decision(f"{MEDICAL}.update") != Decision.DENY,
        "will_propose": perms.decision(f"{MEDICAL}.create") == Decision.PROPOSE,
    }


# ---- web --------------------------------------------------------------------------------


@web.get("/medical")
def list_page(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    perms.require(f"{MEDICAL}.read")
    svc = _svc(db, ctx, perms, storage)
    q = request.query_params
    tab = str(q.get("tab")) if q.get("tab") in TABS else "expiring"
    today = ctx.today()
    # The state of a certificate is the tab.
    people = people_bar(
        db,
        ctx,
        perms,
        page.t,
        request,
        "medical",
        "/medical",
        club_field(svc.clubs(), page.t, multi_params(q.multi_items())),
        keep=[("tab", tab)],
        skip=("medical_status",),
    )
    bar = people.bar
    all_rows = svc.rows(today, member_club_id=bar.one("club"), narrow=people.ids)
    counts = {t: sum(1 for r in all_rows if t == "all" or r.status == t) for t in TABS}
    rows = [r for r in all_rows if tab == "all" or r.status == tab]
    pager = people.paginate(rows)
    return page.render(
        "medical/list.html",
        rows=pager.rows,
        pager=pager,
        total=pager.total,
        bar=bar,
        counts=counts,
        tab=tab,
        tabs=TABS,
        uploads=StaffUploads(db, ctx, perms, storage).waiting(),
        badge=domain.STATUS_BADGE,
        today=today,
        can_add_athlete=perms.decision(f"{CORE}.create") != Decision.DENY,
        **_caps(perms),
    )


def _form_page(
    page: Page,
    svc: MedicalService,
    perms: PermissionService,
    values: dict[str, Any],
    errors: dict[str, str] | None = None,
    status: int = 200,
) -> Response:
    athlete = None
    if values.get("athlete_id"):
        try:
            athlete = svc.athlete(str(values["athlete_id"]))
        except NotFound:
            athlete = None
    return page.render(
        "medical/form.html",
        status_code=status,
        v=values,
        errors=errors or {},
        c=None,
        athlete=athlete,
        athletes=svc.choosable_athletes() if athlete is None else [],
        today=svc.ctx.today(),
        **_caps(perms),
    )


@web.get("/medical/new")
def new_page(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, storage: StorageDep
) -> Response:
    perms.require(f"{MEDICAL}.create", allow_propose=True)
    svc = _svc(db, ctx, perms, storage)
    values = {"athlete_id": request.query_params.get("athlete") or ""}
    return _form_page(page, svc, perms, values)


@web.post("/medical/new")
async def new_save(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    svc = _svc(db, ctx, perms, storage, settings.max_upload_mb)
    form = await request.form()
    values = _values(form)
    try:
        result = svc.save(values, None, file=await _file(form))
    except ValidationFailed as exc:
        db.rollback()
        return _form_page(page, svc, perms, values, exc.errors, 422)
    db.commit()
    if result.change:
        return redirect(
            f"/athletes/{values.get('athlete_id')}", flash=("info", "medical.flash.proposed")
        )
    assert result.cert is not None
    return redirect(f"/medical/{result.cert.id}", flash=("success", "medical.flash.saved"))


def _detail(
    page: Page,
    svc: MedicalService,
    perms: PermissionService,
    c: MedicalCertificate,
    errors: dict[str, str] | None = None,
    status: int = 200,
) -> Response:
    today = svc.ctx.today()
    st = domain.status(c, today)
    history = svc.history(c.athlete_id)
    return page.render(
        "medical/detail.html",
        status_code=status,
        c=c,
        v={},
        athlete=svc.athlete(c.athlete_id),
        st=st,
        badge=domain.STATUS_BADGE,
        is_image=is_image(c.file_key),
        history=[h for h in history if h.id != c.id],
        errors=errors or {},
        today=today,
        **_caps(perms),
    )


@web.get("/medical/{cert_id}")
def detail_page(
    cert_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, storage: StorageDep
) -> Response:
    perms.require(f"{MEDICAL}.read")
    svc = _svc(db, ctx, perms, storage)
    return _detail(page, svc, perms, svc.get(cert_id, include_deleted=ctx.actor.is_admin))


@web.post("/medical/{cert_id}")
async def detail_save(
    cert_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    svc = _svc(db, ctx, perms, storage, settings.max_upload_mb)
    c = svc.get(cert_id)
    form = await request.form()
    try:
        result = svc.save(_values(form), c, file=await _file(form))
    except ValidationFailed as exc:
        db.rollback()
        return _detail(page, svc, perms, svc.get(cert_id), exc.errors, 422)
    db.commit()
    key = "medical.flash.proposed" if result.change else "medical.flash.saved"
    return redirect(f"/medical/{c.id}", flash=("info" if result.change else "success", key))


@web.get("/medical/{cert_id}/file")
def cert_file(
    cert_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    perms.require(f"{MEDICAL}.read")
    c = _svc(db, ctx, perms, storage).get(cert_id, include_deleted=ctx.actor.is_admin)
    download = None
    if not is_image(c.file_key):
        athlete = db.get(Athlete, c.athlete_id)
        download = document_name(
            c.file_key, "medical.file.scan", athlete.full_name if athlete is not None else ""
        )
    response = file_response(
        storage, c.file_key, download_name=download, plain_name=f"medical-{c.id}.pdf"
    )
    return record_download(db, request, response, "medical_certificate", c.id, drawn=True)


@web.get("/medical/changes/{change_id}/file")
def proposal_file(
    change_id: str,
    request: Request,
    _admin: AdminActor,
    db: DbSession,
    ctx: ClubCtx,
    storage: StorageDep,
) -> Response:
    """The scan attached to a pending proposal, for the reviewing admin."""
    cr = db.scalar(
        select(ChangeRequest).where(
            ChangeRequest.id == change_id,
            ChangeRequest.club_id == ctx.club_id,
            ChangeRequest.entity_type == ENTITY,
        )
    )
    key = str(cr.payload.get("file_key") or "") if cr is not None else None
    # A PDF is saved, as everywhere: under the policy of the pages a browser may show it empty.
    download = None if is_image(key) else document_name(key, "medical.file.scan")
    response = file_response(
        storage, key, download_name=download, plain_name=f"medical-{change_id}.pdf"
    )
    return record_download(db, request, response, "change_request", change_id, drawn=True)


@web.post("/medical/{cert_id}/delete")
def delete_web(
    cert_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx, perms: Perms, storage: StorageDep
) -> Response:
    svc = _svc(db, ctx, perms, storage)
    c = svc.get(cert_id)
    svc.delete(c)
    db.commit()
    return redirect(f"/athletes/{c.athlete_id}", flash=("success", "medical.flash.deleted"))


@web.post("/medical/{cert_id}/restore")
def restore_web(
    cert_id: str, _admin: AdminActor, db: DbSession, ctx: ClubCtx, perms: Perms, storage: StorageDep
) -> Response:
    svc = _svc(db, ctx, perms, storage)
    c = svc.get(cert_id, include_deleted=True)
    svc.restore(c)
    db.commit()
    return redirect(f"/medical/{c.id}", flash=("success", "medical.flash.restored"))


# ---- JSON API ---------------------------------------------------------------------------


def _out(svc: MedicalService, c: MedicalCertificate, today: date) -> CertificateOut:
    a = svc.athlete(c.athlete_id)
    return CertificateOut(
        id=c.id,
        athlete_id=c.athlete_id,
        athlete_name=a.full_name,
        issued_on=c.issued_on,
        valid_until=c.valid_until,
        issuer=c.issuer,
        note=c.note,
        status=domain.status(c, today),
        has_file=bool(c.file_key),
        file_url=f"/medical/{c.id}/file" if c.file_key else None,
        deleted=c.deleted_at is not None,
    )


def _api_result(svc: MedicalService, result: SaveResult) -> Response:
    if result.change is not None:
        return JSONResponse(ProposalOut(change_id=result.change.id).model_dump(), 202)
    assert result.cert is not None
    body = _out(svc, result.cert, svc.ctx.today()).model_dump(mode="json")
    return JSONResponse(body, 201 if result.created else 200)


async def _upload(file: FastUpload | None) -> bytes | None:
    if file is None or not file.filename:
        return None
    return (await file.read()) or None


@api.get("", response_model=list[AthleteMedicalOut])
def api_list(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    tab: str = "all",
    club: str = "",
) -> list[AthleteMedicalOut]:
    perms.require(f"{MEDICAL}.read")
    svc = _svc(db, ctx, perms, storage)
    today = ctx.today()
    rows = svc.rows(today, tab=tab if tab in TABS else "all", member_club_id=club)
    return [
        AthleteMedicalOut(
            athlete_id=r.athlete.id,
            athlete_name=r.athlete.full_name,
            status=r.status,
            current=_out(svc, r.cert, today) if r.cert else None,
        )
        for r in rows
    ]


@api.get("/athletes/{athlete_id}", response_model=list[CertificateOut])
def api_athlete(
    athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, storage: StorageDep
) -> list[CertificateOut]:
    perms.require(f"{MEDICAL}.read")
    svc = _svc(db, ctx, perms, storage)
    svc.athlete(athlete_id)
    today = ctx.today()
    return [_out(svc, c, today) for c in svc.history(athlete_id)]


@api.get("/certificates/{cert_id}", response_model=CertificateOut)
def api_get(
    cert_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, storage: StorageDep
) -> CertificateOut:
    perms.require(f"{MEDICAL}.read")
    svc = _svc(db, ctx, perms, storage)
    return _out(svc, svc.get(cert_id, include_deleted=ctx.actor.is_admin), ctx.today())


@api.post(
    "/certificates",
    status_code=201,
    response_model=CertificateOut,
    responses={202: {"model": ProposalOut}},
)
async def api_create(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    athlete_id: Annotated[str, Form()],
    issued_on: Annotated[str, Form()],
    valid_until: Annotated[str, Form()],
    issuer: Annotated[str | None, Form()] = None,
    note: Annotated[str | None, Form()] = None,
    file: Annotated[FastUpload | None, File()] = None,
) -> Response:
    svc = _svc(db, ctx, perms, storage, settings.max_upload_mb)
    raw = {
        "athlete_id": athlete_id,
        "issued_on": issued_on,
        "valid_until": valid_until,
        "issuer": issuer,
        "note": note,
    }
    result = svc.save(raw, None, file=await _upload(file))
    db.commit()
    return _api_result(svc, result)


@api.patch(
    "/certificates/{cert_id}",
    response_model=CertificateOut,
    responses={202: {"model": ProposalOut}},
)
async def api_update(
    cert_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    settings: SettingsDep,
    issued_on: Annotated[str | None, Form()] = None,
    valid_until: Annotated[str | None, Form()] = None,
    issuer: Annotated[str | None, Form()] = None,
    note: Annotated[str | None, Form()] = None,
    file: Annotated[FastUpload | None, File()] = None,
) -> Response:
    svc = _svc(db, ctx, perms, storage, settings.max_upload_mb)
    c = svc.get(cert_id)
    given = {"issued_on": issued_on, "valid_until": valid_until, "issuer": issuer, "note": note}
    raw = {k: v for k, v in given.items() if v is not None}
    result = svc.save(raw, c, file=await _upload(file))
    db.commit()
    return _api_result(svc, result)


@api.delete("/certificates/{cert_id}", status_code=204)
def api_delete(
    cert_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, storage: StorageDep
) -> Response:
    perms.require(f"{MEDICAL}.delete")
    svc = _svc(db, ctx, perms, storage)
    svc.delete(svc.get(cert_id))
    db.commit()
    return Response(status_code=204)


@api.post("/certificates/{cert_id}/restore", response_model=CertificateOut)
def api_restore(
    cert_id: str, db: DbSession, ctx: ClubCtx, perms: Perms, storage: StorageDep
) -> CertificateOut:
    perms.require(f"{MEDICAL}.restore")
    svc = _svc(db, ctx, perms, storage)
    c = svc.get(cert_id, include_deleted=True)
    svc.restore(c)
    db.commit()
    return _out(svc, c, ctx.today())

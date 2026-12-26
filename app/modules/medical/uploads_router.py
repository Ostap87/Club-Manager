"""Photos of new certificates: the cabinet's page ("/my/medical"), the staff's page
("/medical/uploads/<id>") and the API of both."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, File, HTTPException, Request
from fastapi import UploadFile as FastUpload
from fastapi.responses import Response
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app.core.audit.service import record_download
from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.models import Role
from app.core.storage import StorageDep, file_response
from app.core.storage.names import document_name
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.models import Athlete
from app.modules.medical.models import CertificateUpload
from app.modules.medical.portal import card
from app.modules.medical.schemas import (
    CertificateOut,
    MyMedicalOut,
    MyUploadOut,
    UploadAcceptIn,
    UploadDeclineIn,
    UploadOut,
)
from app.modules.medical.uploads import CabinetUploads, StaffUploads
from app.modules.portal.pages import choose
from app.modules.portal.service import PortalService, cabinets_on
from app.modules.portal.uploads import NOTE_MAX, Waiting, is_image, read_file

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["medical"])


def _cabinets_open(db: DbSession, ctx: ClubCtx) -> None:
    if not cabinets_on(db, ctx.club_id):
        raise HTTPException(status_code=404)


CABINET = [Depends(_cabinets_open)]


# ---- the cabinet ----------------------------------------------------------------------


def _my_page(
    page: Page,
    db: Session,
    ctx: ClubContext,
    a: str,
    errors: dict[str, str] | None = None,
) -> Response:
    today = ctx.today()
    mine = PortalService(db, ctx).mine(today)
    current = choose(page, mine, a)
    if current is None:
        return redirect("/my")
    return page.render(
        "medical/my.html",
        status_code=422 if errors else 200,
        mine=mine,
        athlete=current.athlete,
        card=card(db, ctx.club_id, current.athlete, today),
        errors=errors or {},
    )


@web.get("/my/medical", dependencies=CABINET)
def my_medical(page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "") -> Response:
    if ctx.actor.role != Role.ATHLETE:
        return redirect("/medical")
    return _my_page(page, db, ctx, a)


@web.post("/my/medical", dependencies=CABINET)
async def my_medical_send(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    storage: StorageDep,
    settings: SettingsDep,
    a: str = "",
) -> Response:
    athlete = PortalService(db, ctx).my_athlete(a, ctx.today()).athlete
    athlete_id = athlete.id
    form: FormData = await request.form()
    data = await read_file(form.get("file"), settings.max_upload_mb)
    db.rollback()  # end the reading: the file is written under a lock of its own
    try:
        CabinetUploads(db, ctx, storage).send(athlete, data, settings.max_upload_mb)
    except ValidationFailed as exc:
        db.rollback()
        return _my_page(page, db, ctx, athlete_id, exc.errors)
    db.commit()
    return redirect(f"/my/medical?a={athlete_id}", flash=("success", "medical.upload.flash.sent"))


@web.post("/my/medical/withdraw", dependencies=CABINET)
def my_medical_withdraw(db: DbSession, ctx: ClubCtx, storage: StorageDep, a: str = "") -> Response:
    athlete = PortalService(db, ctx).my_athlete(a, ctx.today()).athlete
    athlete_id = athlete.id
    db.rollback()
    done = CabinetUploads(db, ctx, storage).withdraw(athlete)
    db.commit()
    if not done:
        return redirect(
            f"/my/medical?a={athlete_id}", flash=("info", "medical.upload.flash.checked")
        )
    return redirect(
        f"/my/medical?a={athlete_id}", flash=("success", "medical.upload.flash.withdrawn")
    )


# ---- the staff ------------------------------------------------------------------------


def _review(
    page: Page,
    w: Waiting[CertificateUpload],
    values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
) -> Response:
    return page.render(
        "medical/upload.html",
        status_code=422 if errors else 200,
        w=w,
        u=w.upload,
        athlete=w.athlete,
        is_image=is_image(w.upload.file_key),
        v=values or {},
        errors=errors or {},
        note_max=NOTE_MAX,
        today=page.today(),
    )


@web.get("/medical/uploads/{upload_id}")
def upload_page(
    upload_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, storage: StorageDep
) -> Response:
    return _review(page, StaffUploads(db, ctx, perms, storage).get(upload_id))


@web.get("/medical/uploads/{upload_id}/file")
def upload_file(
    upload_id: str,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    found = StaffUploads(db, ctx, perms, storage).get(upload_id)
    key = found.upload.file_key
    name = None
    if not is_image(key):
        name = document_name(key, "medical.file.scan", found.athlete.full_name)
    response = file_response(
        storage, key, download_name=name, plain_name=f"medical-{upload_id}.pdf"
    )
    return record_download(
        db, request, response, "medical_certificate_upload", upload_id, drawn=True
    )


@web.post("/medical/uploads/{upload_id}/{verdict}")
async def upload_decide(
    upload_id: str,
    verdict: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    if verdict not in ("accept", "decline"):
        raise HTTPException(status_code=404)
    form = await request.form()
    values = {k: v for k, v in form.items() if isinstance(v, str)}
    svc = StaffUploads(db, ctx, perms, storage)
    svc.require()
    db.rollback()
    try:
        if verdict == "accept":
            svc.accept(upload_id, values)
        else:
            svc.decline(upload_id, values.get("decision_note"))
    except ValidationFailed as exc:
        db.rollback()
        return _review(page, svc.get(upload_id), values, exc.errors)
    db.commit()
    done = "accepted" if verdict == "accept" else "declined"
    return redirect("/medical", flash=("success", f"medical.upload.flash.{done}"))


# ---- API ------------------------------------------------------------------------------


def _my_upload(u: CertificateUpload | None) -> MyUploadOut | None:
    return MyUploadOut.model_validate(u, from_attributes=True) if u is not None else None


@api.get("/my/athletes/{athlete_id}/medical", response_model=MyMedicalOut, dependencies=CABINET)
def api_my_medical(athlete_id: str, db: DbSession, ctx: ClubCtx) -> MyMedicalOut:
    """The certificate that counts and the photo of a new one on its way."""
    today = ctx.today()
    athlete: Athlete = PortalService(db, ctx).my_athlete(athlete_id, today).athlete
    c = card(db, ctx.club_id, athlete, today)
    return MyMedicalOut(
        status=c["status"],
        valid_until=c["cert"].valid_until if c["cert"] else None,
        upload=_my_upload(c["upload"]),
    )


@api.post(
    "/my/athletes/{athlete_id}/medical/upload",
    response_model=MyUploadOut,
    status_code=201,
    dependencies=CABINET,
)
async def api_my_medical_send(
    athlete_id: str,
    db: DbSession,
    ctx: ClubCtx,
    storage: StorageDep,
    settings: SettingsDep,
    file: Annotated[FastUpload, File()],
) -> MyUploadOut:
    """Send a photo (JPEG, PNG, WEBP) or a PDF of a new certificate. It counts after the
    staff has confirmed it; a photo that still waits is replaced."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    data = await read_file(file, settings.max_upload_mb)
    db.rollback()
    row = CabinetUploads(db, ctx, storage).send(athlete, data, settings.max_upload_mb)
    db.commit()
    return MyUploadOut.model_validate(row, from_attributes=True)


@api.delete("/my/athletes/{athlete_id}/medical/upload", status_code=204, dependencies=CABINET)
def api_my_medical_withdraw(
    athlete_id: str, db: DbSession, ctx: ClubCtx, storage: StorageDep
) -> Response:
    """Take the waiting photo back."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    db.rollback()
    CabinetUploads(db, ctx, storage).withdraw(athlete)
    db.commit()
    return Response(status_code=204)


@api.get("/medical/uploads", response_model=list[UploadOut])
def api_uploads(db: DbSession, ctx: ClubCtx, perms: Perms) -> list[UploadOut]:
    """Photos of new certificates that wait for a check, the oldest first."""
    svc = StaffUploads(db, ctx, perms, None)
    svc.require()
    return [
        UploadOut(
            id=w.upload.id,
            athlete_id=w.athlete.id,
            athlete_name=w.athlete.full_name,
            author_name=w.upload.author_name,
            created_at=w.upload.created_at,
            file_url=f"/medical/uploads/{w.upload.id}/file",
        )
        for w in svc.waiting()
    ]


@api.post("/medical/uploads/{upload_id}/accept", response_model=CertificateOut, status_code=201)
def api_upload_accept(
    upload_id: str,
    body: UploadAcceptIn,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> CertificateOut:
    """Enter the certificate; the sent file becomes its scan and the family is told."""
    svc = StaffUploads(db, ctx, perms, storage)
    svc.require()
    db.rollback()
    c = svc.accept(upload_id, body.model_dump())
    db.commit()
    from app.modules.medical.router import _out, _svc

    return _out(_svc(db, ctx, perms, storage), c, ctx.today())


@api.post("/medical/uploads/{upload_id}/decline", status_code=204)
def api_upload_decline(
    upload_id: str,
    body: UploadDeclineIn,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> Response:
    """Decline the photo with a reason the family will read; the file is removed."""
    svc = StaffUploads(db, ctx, perms, storage)
    svc.require()
    db.rollback()
    svc.decline(upload_id, body.note)
    db.commit()
    return Response(status_code=204)

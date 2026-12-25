"""Photos of new policies: the cabinet's page ("/my/insurance"), the staff's page
("/insurance/uploads/<id>") and the API of both."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, File, Form, HTTPException, Request
from fastapi import UploadFile as FastUpload
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.audit.service import record_download
from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.models import Role
from app.core.rbac.service import PermissionService
from app.core.storage import StorageDep, file_response
from app.core.storage.names import document_name
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.models import Athlete
from app.modules.competitions.models import Tournament
from app.modules.competitions.service import TOURNAMENT, TournamentService
from app.modules.insurance.models import PolicyUpload
from app.modules.insurance.portal import card
from app.modules.insurance.router import _out
from app.modules.insurance.schemas import (
    InsuranceIn,
    InsuranceOut,
    MyInsuranceOut,
    MyPolicyUploadOut,
    PolicyUploadDeclineIn,
    PolicyUploadOut,
)
from app.modules.insurance.uploads import CabinetUploads, StaffUploads
from app.modules.portal.pages import choose
from app.modules.portal.service import PortalService, cabinets_on
from app.modules.portal.uploads import NOTE_MAX, Waiting, is_image, read_file

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["insurance"])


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
    until: str = "",
) -> Response:
    today = ctx.today()
    mine = PortalService(db, ctx).mine(today)
    current = choose(page, mine, a)
    if current is None:
        return redirect("/my")
    return page.render(
        "insurance/my.html",
        status_code=422 if errors else 200,
        mine=mine,
        athlete=current.athlete,
        card=card(db, ctx.club_id, current.athlete, today),
        errors=errors or {},
        until=until,
    )


@web.get("/my/insurance", dependencies=CABINET)
def my_insurance(page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "") -> Response:
    if ctx.actor.role != Role.ATHLETE:
        return redirect("/insurance")
    return _my_page(page, db, ctx, a)


@web.post("/my/insurance", dependencies=CABINET)
async def my_insurance_send(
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
    form = await request.form()
    data = await read_file(form.get("file"), settings.max_upload_mb)
    until = str(form.get("valid_until") or "")
    db.rollback()  # end the reading: the file is written under a lock of its own
    try:
        CabinetUploads(db, ctx, storage).send_policy(athlete, data, until, settings.max_upload_mb)
    except ValidationFailed as exc:
        db.rollback()
        return _my_page(page, db, ctx, athlete_id, exc.errors, until)
    db.commit()
    return redirect(
        f"/my/insurance?a={athlete_id}", flash=("success", "insurance.upload.flash.sent")
    )


@web.post("/my/insurance/withdraw", dependencies=CABINET)
def my_insurance_withdraw(
    db: DbSession, ctx: ClubCtx, storage: StorageDep, a: str = ""
) -> Response:
    athlete = PortalService(db, ctx).my_athlete(a, ctx.today()).athlete
    athlete_id = athlete.id
    db.rollback()
    done = CabinetUploads(db, ctx, storage).withdraw(athlete)
    db.commit()
    if not done:
        return redirect(
            f"/my/insurance?a={athlete_id}", flash=("info", "insurance.upload.flash.checked")
        )
    return redirect(
        f"/my/insurance?a={athlete_id}", flash=("success", "insurance.upload.flash.withdrawn")
    )


# ---- the staff ------------------------------------------------------------------------


def _tournaments(db: Session, ctx: ClubContext, perms: PermissionService) -> list[Tournament]:
    """The coming ones a policy may have been bought for."""
    if not perms.can_read(TOURNAMENT):
        return []
    return TournamentService(db, ctx, perms).list(upcoming=True)


def _review(
    page: Page,
    w: Waiting[PolicyUpload],
    tournaments: list[Tournament],
    values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
) -> Response:
    said = w.upload.valid_until
    return page.render(
        "insurance/upload.html",
        status_code=422 if errors else 200,
        w=w,
        u=w.upload,
        athlete=w.athlete,
        is_image=is_image(w.upload.file_key),
        tournaments=tournaments,
        v=values if values is not None else {"valid_until": said.isoformat() if said else ""},
        errors=errors or {},
        note_max=NOTE_MAX,
    )


@web.get("/insurance/uploads/{upload_id}")
def upload_page(
    upload_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    found = StaffUploads(db, ctx, perms, None).get(upload_id)
    return _review(page, found, _tournaments(db, ctx, perms))


@web.get("/insurance/uploads/{upload_id}/file")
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
        name = document_name(key, "insurance.file.scan", found.athlete.full_name)
    response = file_response(
        storage, key, download_name=name, plain_name=f"insurance-{upload_id}.pdf"
    )
    return record_download(db, request, response, "insurance_policy_upload", upload_id, drawn=True)


@web.post("/insurance/uploads/{upload_id}/{verdict}")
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
        found = svc.get(upload_id)
        if verdict == "decline":  # the other form is as it was
            until = found.upload.valid_until
            values["valid_until"] = until.isoformat() if until else ""
        return _review(page, found, _tournaments(db, ctx, perms), values, exc.errors)
    db.commit()
    done = "accepted" if verdict == "accept" else "declined"
    return redirect("/insurance", flash=("success", f"insurance.upload.flash.{done}"))


# ---- API ------------------------------------------------------------------------------


@api.get("/my/athletes/{athlete_id}/insurance", response_model=MyInsuranceOut, dependencies=CABINET)
def api_my_insurance(athlete_id: str, db: DbSession, ctx: ClubCtx) -> MyInsuranceOut:
    """The policy that counts and the photo of a new one on its way."""
    today = ctx.today()
    athlete: Athlete = PortalService(db, ctx).my_athlete(athlete_id, today).athlete
    c = card(db, ctx.club_id, athlete, today)
    u = c["upload"]
    return MyInsuranceOut(
        status=c["status"],
        valid_until=c["policy"].valid_until if c["policy"] else None,
        upload=MyPolicyUploadOut.model_validate(u, from_attributes=True) if u else None,
    )


@api.post(
    "/my/athletes/{athlete_id}/insurance/upload",
    response_model=MyPolicyUploadOut,
    status_code=201,
    dependencies=CABINET,
)
async def api_my_insurance_send(
    athlete_id: str,
    db: DbSession,
    ctx: ClubCtx,
    storage: StorageDep,
    settings: SettingsDep,
    file: Annotated[FastUpload, File()],
    valid_until: Annotated[str, Form(description="ISO date, optional")] = "",
) -> MyPolicyUploadOut:
    """Send a photo (JPEG, PNG, WEBP) or a PDF of a new policy. It counts after the staff
    has confirmed it; a photo that still waits is replaced."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    data = await read_file(file, settings.max_upload_mb)
    db.rollback()
    row = CabinetUploads(db, ctx, storage).send_policy(
        athlete, data, valid_until, settings.max_upload_mb
    )
    db.commit()
    return MyPolicyUploadOut.model_validate(row, from_attributes=True)


@api.delete("/my/athletes/{athlete_id}/insurance/upload", status_code=204, dependencies=CABINET)
def api_my_insurance_withdraw(
    athlete_id: str, db: DbSession, ctx: ClubCtx, storage: StorageDep
) -> Response:
    """Take the waiting photo back."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    db.rollback()
    CabinetUploads(db, ctx, storage).withdraw(athlete)
    db.commit()
    return Response(status_code=204)


@api.get("/insurance/uploads", response_model=list[PolicyUploadOut])
def api_uploads(db: DbSession, ctx: ClubCtx, perms: Perms) -> list[PolicyUploadOut]:
    """Photos of new policies that wait for a check, the oldest first."""
    svc = StaffUploads(db, ctx, perms, None)
    svc.require()
    return [
        PolicyUploadOut(
            id=w.upload.id,
            athlete_id=w.athlete.id,
            athlete_name=w.athlete.full_name,
            author_name=w.upload.author_name,
            created_at=w.upload.created_at,
            valid_until=w.upload.valid_until,
            file_url=f"/insurance/uploads/{w.upload.id}/file",
        )
        for w in svc.waiting()
    ]


@api.post("/insurance/uploads/{upload_id}/accept", response_model=InsuranceOut, status_code=201)
def api_upload_accept(
    upload_id: str,
    body: InsuranceIn,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> InsuranceOut:
    """Enter the policy; the sent file becomes its scan and the family is told."""
    svc = StaffUploads(db, ctx, perms, storage)
    svc.require()
    db.rollback()
    policy = svc.accept(upload_id, body.model_dump())
    db.commit()
    return InsuranceOut.model_validate(_out(policy, ctx.today()))


@api.post("/insurance/uploads/{upload_id}/decline", status_code=204)
def api_upload_decline(
    upload_id: str,
    body: PolicyUploadDeclineIn,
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

"""``/contact-admin``: a coach writes to the administrator; ``/contact-admin/inbox``: the
messages, for the super-administrator only. API: ``POST /api/v1/contact-admin``."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from app.core.auth.deps import ActorDep, ClubCtx, DbSession, SettingsDep
from app.core.errors import ValidationFailed
from app.core.web.templating import PageDep, redirect
from app.modules.admin_contact.models import SENT
from app.modules.admin_contact.schemas import AdminContactIn, AdminContactOut
from app.modules.admin_contact.service import (
    INBOX_PATH,
    PATH,
    SUBJECT_MAX,
    TEXT_MAX,
    AdminContactService,
    TooMany,
    require_superadmin,
    require_writer,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["contact-admin"])

SENT_FLASH = ("success", "admin_contact.flash.sent")
FAILED_FLASH = ("error", "admin_contact.flash.failed")


def _form(
    page: PageDep, values: dict[str, str], errors: dict[str, str], status: int = 200
) -> Response:
    return page.render(
        "admin_contact/form.html",
        status_code=status,
        v=values,
        errors=errors,
        subject_max=SUBJECT_MAX,
        text_max=TEXT_MAX,
    )


@web.get(PATH)
def contact_page(page: PageDep, actor: ActorDep) -> Response:
    require_writer(actor)
    return _form(page, {"subject": "", "text": ""}, {})


@web.post(PATH)
async def contact_send(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> Response:
    require_writer(ctx.actor)
    form = await request.form()
    values = {k: str(form.get(k) or "") for k in ("subject", "text")}
    try:
        message = AdminContactService(db, ctx, settings).send(values)
    except ValidationFailed as exc:
        db.rollback()
        return _form(page, values, exc.errors, status=429 if isinstance(exc, TooMany) else 422)
    db.commit()
    return redirect(PATH, flash=SENT_FLASH if message.status == SENT else FAILED_FLASH)


@web.get(INBOX_PATH)
def inbox_page(page: PageDep, db: DbSession, ctx: ClubCtx, settings: SettingsDep) -> Response:
    require_superadmin(ctx.actor)
    rows = AdminContactService(db, ctx, settings).inbox()
    return page.render("admin_contact/inbox.html", rows=rows)


@api.post("/contact-admin", response_model=AdminContactOut)
def api_send(
    body: AdminContactIn, db: DbSession, ctx: ClubCtx, settings: SettingsDep
) -> AdminContactOut | JSONResponse:
    require_writer(ctx.actor)
    try:
        message = AdminContactService(db, ctx, settings).send(body.model_dump())
    except TooMany as exc:
        db.rollback()
        return JSONResponse({"detail": "too_many", "errors": exc.errors}, status_code=429)
    db.commit()
    return AdminContactOut(status="sent" if message.status == SENT else "failed")

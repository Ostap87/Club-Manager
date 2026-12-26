"""Club page: ``/club`` for everyone signed in, ``/club/edit`` for administrators, and
the JSON API under ``/api/v1/club``."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from fastapi import Request
from fastapi.responses import Response
from starlette.datastructures import FormData

from app.core.auth.deps import AdminActor, ClubCtx, DbSession
from app.core.errors import ValidationFailed
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.clubinfo.schemas import ClubInfoIn, ClubInfoOut
from app.modules.clubinfo.service import (
    MAX_CONTACTS,
    ClubInfoService,
    ClubPage,
    link_text,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["club"])

FIELDS = (
    "name",
    "about",
    "history",
    "address",
    "phone",
    "phone2",
    "email",
    "website",
    "telegram",
    "instagram",
    "facebook",
    "youtube",
    "viber",
)


def _form_values(form: FormData) -> dict[str, Any]:
    values: dict[str, Any] = {k: str(form.get(k) or "") for k in FIELDS}
    names = [str(v) for v in form.getlist("contact_name")]
    roles = [str(v) for v in form.getlist("contact_role")]
    phones = [str(v) for v in form.getlist("contact_phone")]
    values["contacts"] = [
        {
            "name": name,
            "role": roles[i] if i < len(roles) else "",
            "phone": phones[i] if i < len(phones) else "",
        }
        for i, name in enumerate(names)
    ]
    return values


def _edit(
    page: Page, values: dict[str, Any], errors: dict[str, str], status: int = 200
) -> Response:
    # Filled rows plus two empty ones: saving reveals more, up to the limit.
    rows = [c for c in values.get("contacts", []) if any(c.values())]
    blank = {"name": "", "role": "", "phone": ""}
    rows += [blank] * max(0, min(MAX_CONTACTS, len(rows) + 2) - len(rows))
    return page.render(
        "clubinfo/form.html",
        status_code=status,
        v=values,
        rows=rows,
        errors=errors,
        max_contacts=MAX_CONTACTS,
    )


@web.get("/club")
def club_page(page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    svc = ClubInfoService(db, ctx)
    return page.render(
        "clubinfo/view.html",
        info=svc.page(),
        can_edit=svc.can_edit,
        link_text=link_text,
    )


@web.get("/club/edit")
def club_edit(page: PageDep, db: DbSession, ctx: ClubCtx, _admin: AdminActor) -> Response:
    return _edit(page, asdict(ClubInfoService(db, ctx).page()), {})


@web.post("/club/edit")
async def club_save(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> Response:
    values = _form_values(await request.form())
    try:
        ClubInfoService(db, ctx).save(values)
    except ValidationFailed as exc:
        db.rollback()
        return _edit(page, values, exc.errors, status=422)
    db.commit()
    return redirect("/club", flash=("success", "common.saved"))


def _out(info: ClubPage, can_edit: bool) -> ClubInfoOut:
    return ClubInfoOut(**asdict(info), can_edit=can_edit)


@api.get("/club", response_model=ClubInfoOut)
def api_club(db: DbSession, ctx: ClubCtx) -> ClubInfoOut:
    svc = ClubInfoService(db, ctx)
    return _out(svc.page(), svc.can_edit)


@api.put("/club", response_model=ClubInfoOut)
def api_club_save(body: ClubInfoIn, db: DbSession, ctx: ClubCtx, _admin: AdminActor) -> ClubInfoOut:
    svc = ClubInfoService(db, ctx)
    info = svc.save(body.model_dump())
    db.commit()
    return _out(info, svc.can_edit)

"""The scanner of a signed-in person: the page «Сканер», its button beside the club's mark
and the API. The person at the reception, a coach or an administrator reads the visitors'
codes with a phone of their own; whoever has the right ``attendance.scan`` may."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.context import ClubContext
from app.core.i18n import get_translator
from app.core.modules.registry import TopbarPanel
from app.core.rbac.service import PermissionService
from app.core.web.templating import PageDep
from app.modules.attendance import qr
from app.modules.attendance.qr_routes import SCAN_LOCK, answer
from app.modules.attendance.router import api, web
from app.modules.attendance.service import ATTENDANCE

SCANNER_PATH = "/attendance/scan"
# The core's default forbids the camera; the scanner may use it, for itself only.
CAMERA = {"Permissions-Policy": "camera=(self), microphone=(), geolocation=()"}


class ScanClubOut(BaseModel):
    id: str
    label: str


class ScanIn(BaseModel):
    # Any QR code there is (at most 7089 digits): a foreign one is an unknown code, not a
    # request with an error in it.
    code: str = Field(max_length=8000, description="What the QR code says")
    member_club_id: str | None = Field(
        default=None,
        max_length=26,
        description="Where the visitor came; may be left out when there is only one club",
    )


class ScanOut(BaseModel):
    result: str = Field(
        description="marked, already, no_training, other_club, inactive, unknown, by_coach, "
        "cancelled, moved or rate_limited; only the first writes a mark"
    )
    tone: Literal["success", "info", "warning", "error"]
    name: str
    message: str
    training: str
    notice: str = Field(description="Not empty: ask the visitor to see the coach")


@web.get(SCANNER_PATH)
def scanner_page(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{qr.SCAN}.create")
    return page.render(
        "attendance/scan.html", headers=dict(CAMERA), clubs=list(qr.scan_clubs(db, ctx))
    )


@api.get("/scan/clubs", response_model=list[ScanClubOut])
def api_scan_clubs(db: DbSession, ctx: ClubCtx, perms: Perms) -> list[ScanClubOut]:
    """The member clubs the person may scan visitors at."""
    perms.require(f"{qr.SCAN}.create")
    return [ScanClubOut(id=c.id, label=c.label) for c in qr.scan_clubs(db, ctx)]


@api.post("/scan", response_model=ScanOut)
def api_scan(
    body: ScanIn,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
) -> Any:
    """A visitor's QR code read at the entrance: marks the athlete present at the training
    of their groups that is on now at this member club (from 30 minutes before the start
    to the end). Needs the right ``attendance.scan``; no other right is asked for, and
    the answer holds nothing but the name, the training and the result."""
    perms.require(f"{qr.SCAN}.create")
    t = get_translator(settings.default_locale)
    if not qr.limiter.allow(f"user:{ctx.actor.user_id}"):
        return JSONResponse(
            answer(t, qr.ScanOutcome(qr.RATE_LIMITED), staff=True),
            status_code=429,
            headers={"Retry-After": str(int(qr.RATE_WINDOW))},
        )
    with SCAN_LOCK:
        try:
            outcome = qr.scan_by_person(db, ctx, perms, body.member_club_id, body.code)
            db.commit()
        except IntegrityError:
            # The coach saved the same mark at the same moment; see ``_device_scan``.
            db.rollback()
            qr.record_person_conflict(db, ctx, body.member_club_id)
            db.commit()
            raise HTTPException(409, "conflict") from None
    return answer(t, outcome, staff=True)


# ---- the button and the start page -------------------------------------------------------


def _panel(session: Session, ctx: ClubContext) -> dict[str, Any] | None:
    return {"href": SCANNER_PATH} if qr.may_scan(PermissionService(session, ctx.actor)) else None


PANEL = TopbarPanel("scanner", "attendance/_scan_button.html", _panel, order=50)


def starts_here(session: Session, ctx: ClubContext) -> bool:
    """``HomePage.when``: somebody who scans the visitors and has no attendance to look at
    (the person at the reception) starts on the scanner."""
    perms = PermissionService(session, ctx.actor)
    return qr.may_scan(perms) and not perms.can_read(ATTENDANCE)

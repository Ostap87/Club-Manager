"""Relationships between athletes: the cabinet's pages ("/my/family"), the staff's page
("/athletes/{id}/family") and the API of both.

What the QR code says is an address, ``/my/family/join/<token>``: the phone's own camera
opens it, and the page «Зчитати код» finds the token in it. Reading a code changes nothing:
the page asks, the button answers. The access log shows ``/my/family/join/***``."""

from __future__ import annotations

import logging
import re
from datetime import date
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from markupsafe import Markup
from sqlalchemy.orm import Session

from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.config import Settings
from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.i18n import Translator, get_translator
from app.core.invitations.service import aware
from app.core.models import Role
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.domain import age_on
from app.modules.athletes.extensions import FAMILY_PANEL, ProfileSection
from app.modules.athletes.models import Athlete
from app.modules.attendance.qr import qr_svg
from app.modules.family import rules
from app.modules.family.models import CONFIRMED, WAITING
from app.modules.family.options import by_admin
from app.modules.family.schemas import (
    AnswerIn,
    CodeIn,
    ConfirmIn,
    CreateIn,
    FamilyOut,
    InviteIn,
    InviteOut,
    OfferOut,
    PersonOut,
    ReadOut,
    RelativeOut,
    StaffFamilyOut,
    StaffRelativeOut,
)
from app.modules.family.service import (
    CODE_LIVES,
    JOIN_PATH,
    CabinetFamily,
    Relative,
    StaffFamily,
    StaffRow,
    relatives,
    token_of,
)
from app.modules.portal.pages import choose
from app.modules.portal.service import Mine, PortalService, cabinets_on

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["family"])

HOME = "/my/family"
CODE_COOKIE = "scm_family_code"
# The core's default forbids the camera; the page that reads a code may use it, for itself.
CAMERA = {"Permissions-Policy": "camera=(self), microphone=(), geolocation=()"}
# A page with a code, or opened by one, stays in no cache and names itself to nobody.
SECRET = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _cabinets_open(db: DbSession, ctx: ClubCtx) -> None:
    if not cabinets_on(db, ctx.club_id) or ctx.actor.role != Role.ATHLETE:
        raise HTTPException(status_code=404)


CABINET = [Depends(_cabinets_open)]


# ---- the token stays out of the access log --------------------------------------------------

# Also inside ``/login?next=...``, plain or percent-encoded.
_TOKEN_IN_PATH = re.compile(r"(family(?:/|%(?:25)*2F)+join(?:/|%(?:25)*2F)+)[^/?#&\s\"]+", re.I)


class MaskFamilyToken(logging.Filter):
    """``GET /my/family/join/<token>`` in the access log becomes ``.../join/***``."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                _TOKEN_IN_PATH.sub(r"\1***", a) if isinstance(a, str) else a for a in record.args
            )
        if isinstance(record.msg, str):
            record.msg = _TOKEN_IN_PATH.sub(r"\1***", record.msg)
        return True


def install_log_mask() -> None:
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, MaskFamilyToken) for f in logger.filters):
        logger.addFilter(MaskFamilyToken())


# ---- the cabinet ----------------------------------------------------------------------------


def _join_url(request: Request, settings: Settings, token: str) -> str:
    return f"{(settings.public_url or str(request.base_url)).rstrip('/')}{JOIN_PATH}{token}"


def _family_page(
    page: Page,
    db: Session,
    ctx: ClubContext,
    a: str,
    errors: dict[str, str] | None = None,
    values: dict[str, str] | None = None,
) -> Response:
    svc = CabinetFamily(db, ctx)
    mine = PortalService(db, ctx).mine(ctx.today())
    current = choose(page, mine, a)
    if current is None:
        return redirect("/my")
    token = page.request.cookies.get(CODE_COOKIE) or ""
    invite = svc.shown(current.athlete, token) if token else None
    code = None
    if invite is not None:
        code = {
            "invite": invite,
            "svg": Markup(qr_svg(_join_url(page.request, page.settings, token))),  # noqa: S704 - drawn by segno
            "minutes": max(1, round((aware(invite.expires_at) - utcnow()).total_seconds() / 60)),
        }
    found = svc.family(current.athlete)
    return page.render(
        "family/my.html",
        status_code=422 if errors else 200,
        headers=dict(SECRET),
        mine=mine,
        current=current,
        athlete=current.athlete,
        family=[(r, svc.may_end(current, r)) for r in found if r.relation.status == CONFIRMED],
        waiting=[(r, svc.may_end(current, r)) for r in found if r.relation.status == WAITING],
        open_cabinets={m.athlete.id for m in mine},
        choices=svc.choices(current),
        documents=by_admin(db, ctx.club_id),
        others=[m for m in mine if m.athlete.id != current.athlete.id],
        code=code,
        refused=invite is None and svc.was_refused(current.athlete, token),
        lives=int(CODE_LIVES.total_seconds() // 60),
        errors=errors or {},
        v=values or {},
    )


@web.get(HOME, dependencies=CABINET)
def my_family(page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "") -> Response:
    return _family_page(page, db, ctx, a)


@web.post(f"{HOME}/code", dependencies=CABINET)
async def my_family_code(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, a: str = ""
) -> Response:
    form = await request.form()
    choice = str(form.get("choice") or "")
    try:
        _row, token = CabinetFamily(db, ctx).invite(a, choice)
    except ValidationFailed as exc:
        db.rollback()
        return _family_page(page, db, ctx, a, exc.errors, {"choice": choice})
    db.commit()
    response = redirect(f"{HOME}?a={a}#code")
    # The token must not travel in the address of this page: a cookie carries it over.
    response.set_cookie(
        CODE_COOKIE,
        token,
        max_age=int(CODE_LIVES.total_seconds()),
        path=HOME,
        httponly=True,
        secure=page.settings.secure_cookies,
        samesite="strict",
    )
    return response


@web.post(f"{HOME}/own", dependencies=CABINET)
async def my_family_own(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, a: str = ""
) -> Response:
    """Two athletes of one account: no code is needed."""
    form = await request.form()
    values = {k: str(form.get(k) or "") for k in ("own_choice", "other_id")}
    try:
        CabinetFamily(db, ctx).pair_own(a, values["other_id"], values["own_choice"])
    except ValidationFailed as exc:
        db.rollback()
        errors = {("own_choice" if k == "choice" else "own"): e for k, e in exc.errors.items()}
        return _family_page(page, db, ctx, a, errors, values)
    db.commit()
    return redirect(f"{HOME}?a={a}", flash=("success", "family.flash.asked"))


@web.get(f"{HOME}/scan", dependencies=CABINET)
def my_family_scan(page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    if not PortalService(db, ctx).mine(ctx.today()):
        return redirect("/my")
    return page.render("family/scan.html", headers=dict(CAMERA))


def _join_page(
    page: Page,
    db: Session,
    ctx: ClubContext,
    token: str,
    errors: dict[str, str] | None = None,
    chosen: str = "",
) -> Response:
    try:
        offer = CabinetFamily(db, ctx).offer(token)
    except NotFound:
        return page.render("family/gone.html", status_code=404, headers=dict(SECRET))
    return page.render(
        "family/join.html",
        status_code=422 if errors else 200,
        headers=dict(SECRET),
        offer=offer,
        token=token,
        word=offer.word_of_asker(),
        parental=offer.invite.choice not in (rules.SIBLING, rules.RELATIVE),
        documents=by_admin(db, ctx.club_id),
        errors=errors or {},
        chosen=chosen,
    )


@web.get(JOIN_PATH + "{token}", dependencies=CABINET)
def my_family_join(token: str, page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    return _join_page(page, db, ctx, token)


@web.post(JOIN_PATH + "{token}", dependencies=CABINET)
async def my_family_answer(
    token: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx
) -> Response:
    form = await request.form()
    svc = CabinetFamily(db, ctx)
    chosen = str(form.get("athlete_id") or "")
    try:
        if form.get("answer") == "refuse":
            svc.refuse(token)
            db.commit()
            return redirect(HOME, flash=("info", "family.flash.refused"))
        if form.get("answer") != "agree":
            return _join_page(page, db, ctx, token)
        svc.agree(token, chosen)
    except NotFound:
        db.rollback()
        return page.render("family/gone.html", status_code=404, headers=dict(SECRET))
    except ValidationFailed as exc:
        db.rollback()
        return _join_page(page, db, ctx, token, exc.errors, chosen)
    db.commit()
    return redirect(f"{HOME}?a={chosen}", flash=("success", "family.flash.asked"))


@web.post(HOME + "/relations/{relation_id}/end", dependencies=CABINET)
def my_family_end(
    relation_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, a: str = ""
) -> Response:
    try:
        row = CabinetFamily(db, ctx).end(a, relation_id)
    except ValidationFailed as exc:
        db.rollback()
        return _family_page(page, db, ctx, a, exc.errors)
    db.commit()
    key = "family.flash.ended" if row.ended_at else "family.flash.withdrawn"
    return redirect(f"{HOME}?a={a}", flash=("success", key))


def portal_card(
    session: Session, club_id: str, athlete: Athlete, _today: date
) -> dict[str, Any] | None:
    """The confirmed family on «Особисті дані»; no card without one."""
    found = relatives(session, club_id, athlete)
    return {"family": found, "athlete": athlete} if found else None


# ---- the staff --------------------------------------------------------------------------------


def _staff_path(athlete_id: str) -> str:
    return f"/athletes/{athlete_id}/family"


def _panels(
    db: Session, ctx: ClubContext, perms: PermissionService, athlete: Athlete
) -> list[tuple[ProfileSection, dict[str, Any]]]:
    """What other modules say about the family to this person (``athlete.family_panel``)."""
    access = ModuleAccess(db, ctx.club_id)
    found = [
        (item, item.context(db, ctx, athlete))
        for module, item in registry.extensions(FAMILY_PANEL)
        if isinstance(item, ProfileSection)
        and access.is_enabled(module)
        and perms.can_read(item.resource)
    ]
    return [(item, shown) for item, shown in found if shown]


def _staff_page(
    page: Page,
    db: Session,
    ctx: ClubContext,
    perms: PermissionService,
    athlete: Athlete,
    errors: dict[str, str] | None = None,
    values: dict[str, str] | None = None,
) -> Response:
    svc = StaffFamily(db, ctx, perms)
    rows = svc.of(athlete)
    today = ctx.today()
    return page.render(
        "family/staff.html",
        status_code=422 if errors else 200,
        athlete=athlete,
        rows=rows,
        panels=_panels(db, ctx, perms, athlete),
        ages={r.relative.other.id: age_on(r.relative.other.birth_date, today) for r in rows},
        guardian_gap=rules.GUARDIAN_GAP,
        can_edit=svc.can_edit(),
        choices=svc.choices(athlete),
        parents=svc.adds_parents(),
        documents=svc.asks_documents(),
        candidates=svc.candidates(athlete),
        errors=errors or {},
        v=values or {},
    )


@web.get("/athletes/{athlete_id}/family")
def staff_family(
    athlete_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    athlete = StaffFamily(db, ctx, perms).athlete(athlete_id)
    return _staff_page(page, db, ctx, perms, athlete)


@web.post("/athletes/{athlete_id}/family")
async def staff_family_add(
    athlete_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = StaffFamily(db, ctx, perms)
    form = await request.form()
    values = {k: str(form.get(k) or "") for k in ("other_id", "choice", "checked", "documents")}
    ticked = bool(values["checked"]), bool(values["documents"])
    try:
        svc.create(athlete_id, values["other_id"], values["choice"], *ticked)
    except ValidationFailed as exc:
        db.rollback()
        errors = {("add" if k == "_" else k): e for k, e in exc.errors.items()}
        return _staff_page(page, db, ctx, perms, svc.athlete(athlete_id), errors, values)
    db.commit()
    return redirect(_staff_path(athlete_id), flash=("success", "family.flash.added"))


VERDICTS = {
    "confirm": "family.flash.confirmed",
    "decline": "family.flash.declined",
    "end": "family.flash.ended",
}


@web.post("/athletes/{athlete_id}/family/{relation_id}/{verdict}")
async def staff_family_answer(
    athlete_id: str,
    relation_id: str,
    verdict: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    if verdict not in VERDICTS:
        raise NotFound(verdict)
    svc = StaffFamily(db, ctx, perms)
    form = await request.form()
    try:
        if verdict == "confirm":
            ticked = bool(form.get("checked")), bool(form.get("documents"))
            svc.confirm(athlete_id, relation_id, *ticked)
        elif verdict == "decline":
            svc.decline(athlete_id, relation_id)
        else:
            svc.end(athlete_id, relation_id)
    except ValidationFailed as exc:
        db.rollback()
        errors = {"_": next(iter(exc.errors.values()))}
        return _staff_page(page, db, ctx, perms, svc.athlete(athlete_id), errors)
    db.commit()
    return redirect(_staff_path(athlete_id), flash=("success", VERDICTS[verdict]))


def profile_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any] | None:
    """The block «Родина» of the athlete's card; none for a reader with nothing to read."""
    perms = PermissionService(session, ctx.actor)
    svc = StaffFamily(session, ctx, perms)
    rows = svc.of(athlete)
    manage = (
        svc.can_edit()
        or any(r.may_answer or r.may_end for r in rows)
        or bool(_panels(session, ctx, perms, athlete))
    )
    if not rows and not manage:
        return None
    waiting = sum(1 for r in rows if r.relative.relation.status == WAITING)
    return {
        "athlete": athlete,
        "family": [r for r in rows if r.relative.relation.status == CONFIRMED],
        "waiting": waiting,
        "manage": manage or waiting,
    }


# ---- API --------------------------------------------------------------------------------------


def _out(r: Relative, may_end: bool, t: Translator) -> RelativeOut:
    club = r.other.live_club
    return RelativeOut(
        id=r.relation.id,
        athlete_id=r.athlete.id,
        other_id=r.other.id,
        other_name=r.other.short_name,
        word=t.gettext(r.word),
        kind=r.relation.kind,
        other_is_child=r.parental and r.child.id == r.other.id,
        status=r.relation.status,
        member_club=club.label if club is not None else None,
        disciplines=[d.name for d in r.other.disciplines],
        may_end=may_end,
    )


@api.get("/my/athletes/{athlete_id}/family", response_model=FamilyOut, dependencies=CABINET)
def api_my_family(athlete_id: str, db: DbSession, ctx: ClubCtx) -> FamilyOut:
    """The athlete's family in the club: the confirmed ones and those that wait."""
    svc = CabinetFamily(db, ctx)
    mine: Mine = svc.my(athlete_id)
    t = get_translator("uk")
    return FamilyOut(
        choices=list(svc.choices(mine)),
        relatives=[_out(r, svc.may_end(mine, r), t) for r in svc.family(mine.athlete)],
    )


@api.post(
    "/my/athletes/{athlete_id}/family/code",
    response_model=InviteOut,
    status_code=201,
    dependencies=CABINET,
)
def api_my_family_code(
    athlete_id: str,
    body: InviteIn,
    request: Request,
    db: DbSession,
    ctx: ClubCtx,
    settings: SettingsDep,
) -> Response:
    """A QR code for the other person: ten minutes, one use. The one made before stops
    working."""
    row, token = CabinetFamily(db, ctx).invite(athlete_id, body.choice)
    db.commit()
    out = InviteOut(url=_join_url(request, settings, token), expires_at=aware(row.expires_at))
    return JSONResponse(
        out.model_dump(mode="json"), status_code=201, headers={"Cache-Control": "no-store"}
    )


@api.post("/my/family/read", response_model=ReadOut, dependencies=CABINET)
def api_my_family_read(body: CodeIn, db: DbSession, ctx: ClubCtx) -> ReadOut:
    """What the camera of the page «Зчитати код» has read: the address of the question, or
    in words why there is none. Changes nothing."""
    t = get_translator("uk")
    token = token_of(body.code)
    if token is None:
        return ReadOut(result="unknown", tone="error", message=t.gettext("family.scan.foreign"))
    try:
        CabinetFamily(db, ctx).offer(token)
    except NotFound:
        return ReadOut(result="unknown", tone="error", message=t.gettext("family.scan.gone"))
    return ReadOut(
        result="found",
        tone="success",
        message=t.gettext("family.scan.found"),
        href=f"{JOIN_PATH}{token}",
    )


def _token(code: str) -> str:
    token = token_of(code)
    if token is None:
        raise NotFound("FamilyInvite")
    return token


@api.post("/my/family/offer", response_model=OfferOut, dependencies=CABINET)
def api_my_family_offer(body: CodeIn, db: DbSession, ctx: ClubCtx) -> OfferOut:
    """Who asks by this code and as whom. 404: it does not work any more."""
    offer = CabinetFamily(db, ctx).offer(_token(body.code))
    return OfferOut(
        asker_name=offer.asker.short_name,
        word=get_translator("uk").gettext(offer.word_of_asker()),
        expires_at=aware(offer.invite.expires_at),
        athletes=[PersonOut(id=a.id, name=a.short_name) for a in offer.fits],
        problem=offer.problem,
    )


@api.post("/my/family/answer", status_code=204, dependencies=CABINET)
def api_my_family_answer(body: AnswerIn, db: DbSession, ctx: ClubCtx) -> Response:
    """Agree (then the staff confirms) or refuse; the code is used up either way."""
    svc = CabinetFamily(db, ctx)
    if body.agree:
        svc.agree(_token(body.code), body.athlete_id)
    else:
        svc.refuse(_token(body.code))
    db.commit()
    return Response(status_code=204)


@api.delete("/my/athletes/{athlete_id}/family/{relation_id}", status_code=204, dependencies=CABINET)
def api_my_family_end(athlete_id: str, relation_id: str, db: DbSession, ctx: ClubCtx) -> Response:
    """Take a request back or end a relation. A confirmed parent's one is ended by the
    parent, a child of age, or the staff."""
    CabinetFamily(db, ctx).end(athlete_id, relation_id)
    db.commit()
    return Response(status_code=204)


def _staff_out(r: StaffRow, t: Translator) -> StaffRelativeOut:
    row = r.relative.relation
    return StaffRelativeOut(
        **_out(r.relative, r.may_end, t).model_dump(),
        asked_name=row.asked_name,
        agreed_name=row.agreed_name,
        gives_access=r.gives_access,
        access=r.access,
        may_answer=r.may_answer,
        waits_for=r.waits_for,
        needs_documents=r.needs_documents,
        documents_seen=row.documents_seen,
        problem=r.problem,
        child_alone=row.child_alone,
        doubt=r.doubt,
    )


def _staff_answer(
    db: Session, ctx: ClubContext, perms: PermissionService, aid: str
) -> StaffFamilyOut:
    svc = StaffFamily(db, ctx, perms)
    t = get_translator("uk")
    return StaffFamilyOut(
        can_edit=svc.can_edit(),
        relatives=[_staff_out(r, t) for r in svc.of(svc.athlete(aid))],
    )


@api.get("/athletes/{athlete_id}/family", response_model=StaffFamilyOut)
def api_family(athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> StaffFamilyOut:
    """The athlete's family in the club. Those with ``may_answer`` need your answer; who
    answers the others that wait is in ``waits_for``."""
    return _staff_answer(db, ctx, perms, athlete_id)


@api.post("/athletes/{athlete_id}/family", response_model=StaffFamilyOut, status_code=201)
def api_family_add(
    athlete_id: str, body: CreateIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> StaffFamilyOut:
    """Write a relation down: confirmed at once, both cards must be yours to see. A
    parent's own account gets the cabinet of a child under 18."""
    ticked = body.checked, body.documents
    StaffFamily(db, ctx, perms).create(athlete_id, body.other_id, body.choice, *ticked)
    db.commit()
    return _staff_answer(db, ctx, perms, athlete_id)


@api.post("/athletes/{athlete_id}/family/{relation_id}/confirm", response_model=StaffFamilyOut)
def api_family_confirm(
    athlete_id: str, relation_id: str, body: ConfirmIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> StaffFamilyOut:
    """It is true. A parent's own account gets the cabinet of a child under 18."""
    StaffFamily(db, ctx, perms).confirm(athlete_id, relation_id, body.checked, body.documents)
    db.commit()
    return _staff_answer(db, ctx, perms, athlete_id)


@api.post("/athletes/{athlete_id}/family/{relation_id}/decline", response_model=StaffFamilyOut)
def api_family_decline(
    athlete_id: str, relation_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> StaffFamilyOut:
    StaffFamily(db, ctx, perms).decline(athlete_id, relation_id)
    db.commit()
    return _staff_answer(db, ctx, perms, athlete_id)


@api.delete("/athletes/{athlete_id}/family/{relation_id}", status_code=204)
def api_family_end(
    athlete_id: str, relation_id: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """End a confirmed relation, with the access that came from it."""
    StaffFamily(db, ctx, perms).end(athlete_id, relation_id)
    db.commit()
    return Response(status_code=204)

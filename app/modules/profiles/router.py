"""Profiles: own profile ("/me"), coach cards ("/coaches"), the admin tab "Тренери" and
the JSON API."""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import File, Form, Request, UploadFile
from fastapi.responses import Response
from starlette.datastructures import FormData
from starlette.datastructures import UploadFile as StarletteUpload

from app.core.audit.service import record
from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms, SettingsDep
from app.core.contact_ways import (
    FORM_FIELD,
    MOBILE_NEEDED,
    WayLink,
    left_out,
    way_links,
    ways_from_form,
)
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.models import User
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.storage import StorageDep, file_response
from app.core.storage.images import CropBox
from app.core.tenancy import NotFound
from app.core.vcard import Contact
from app.core.watch import count_export
from app.core.web.contacts import (
    CONTACT_RESPONSES,
    ContactFormat,
    contact_page,
    contact_response,
)
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.domain import format_phone
from app.modules.athletes.service import CORE as ATHLETE_CORE
from app.modules.athletes.service import DisciplineService, MemberClubService
from app.modules.profiles import families
from app.modules.profiles.extensions import profile_tabs
from app.modules.profiles.models import CoachAssignment, UserProfile
from app.modules.profiles.schemas import (
    AssignmentIn,
    AssignmentOut,
    CoachCardOut,
    CoachContactStateOut,
    CoachDetailOut,
    NamedRef,
    ProfileIn,
    ProfileOut,
)
from app.modules.profiles.service import (
    COACH,
    PROFILE,
    CoachCard,
    CoachService,
    PhotoUpload,
    ProfileService,
    profile_of,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["profiles"])


def _profiles(db: Any, ctx: ClubContext, storage: Any, settings: Any) -> ProfileService:
    return ProfileService(
        db,
        ctx,
        storage,
        max_upload_mb=settings.max_upload_mb,
        region=settings.phone_default_region,
    )


def photo_url(user_id: str, profile: UserProfile | None, size: str = "") -> str | None:
    if profile is None or not profile.photo_key:
        return None
    version = f"{profile.updated_at:%Y%m%d%H%M%S}" if profile.updated_at else "0"
    suffix = "&size=thumb" if size == "thumb" else ""
    return f"/profiles/{user_id}/photo?v={version}{suffix}"


def _crop(form: FormData) -> CropBox | None:
    try:
        x, y, size = (
            int(float(str(form.get(k) or "0"))) for k in ("crop_x", "crop_y", "crop_size")
        )
    except ValueError:
        return None
    return CropBox(x, y, size) if size > 0 else None


async def _file(form: FormData, name: str) -> bytes | None:
    f = form.get(name)
    if isinstance(f, StarletteUpload) and f.filename:
        data = await f.read()
        if not data:
            raise ValidationFailed({name: "error.upload.empty"})
        return data
    return None


def _can_see_contacts(perms: PermissionService, user_id: str) -> bool:
    return perms.actor.user_id == user_id or perms.can_read(PROFILE)


def _ways(p: UserProfile | None) -> list[WayLink]:
    """The ways to reach a colleague; the chat of the program is with the cabinets only."""
    if p is None:
        return []
    return way_links(
        p.contact_ways,
        phone=p.phone,
        email=p.public_email,
        telegram=p.telegram_username,
        in_app="",
    )


# ---- web: own profile ---------------------------------------------------------------------


def _me_page(
    page: Page,
    db: Any,
    ctx: ClubContext,
    profile: UserProfile,
    values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
    status: int = 200,
) -> Response:
    v = values or {
        "bio": profile.bio or "",
        "hobbies": profile.hobbies or "",
        "phone": format_phone(profile.phone),
        "public_email": profile.public_email or "",
        "birth_date": profile.birth_date.isoformat() if profile.birth_date else "",
        "contact_ways": profile.contact_ways or [],
        "shown_to_families": profile.shown_to_families_at is not None,
        "telegram_username": profile.telegram_username or "",
    }
    return page.render(
        "profiles/me.html",
        status_code=status,
        v=v,
        errors=errors or {},
        profile=profile,
        photo=photo_url(ctx.actor.user_id or "", profile),
        families=families.asked(db, ctx, profile),
        family_state=families.state_of(profile).value,
        families_every_club=families.in_several_clubs(db, ctx),
        first=page.request.query_params.get("first") == "1",
        tabs=profile_tabs(db, ctx.actor, page.request.url.path),
    )


@web.get("/me")
def me_page(
    page: PageDep, db: DbSession, ctx: ClubCtx, storage: StorageDep, settings: SettingsDep
) -> Response:
    return _me_page(page, db, ctx, _profiles(db, ctx, storage, settings).mine())


@web.post("/me")
async def me_save(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    storage: StorageDep,
    settings: SettingsDep,
) -> Response:
    svc = _profiles(db, ctx, storage, settings)
    form = await request.form()
    values: dict[str, Any] = {
        k: v
        for k, v in form.items()
        if isinstance(v, str) and k not in ("csrf_token", "shown_to_families")
    }
    if form.get(f"{FORM_FIELD}1") is not None:
        values["contact_ways"] = ways_from_form(form.get)
    if form.get("families_asked") == "1":  # an unticked box sends nothing
        values["shown_to_families"] = form.get("shown_to_families") == "1"
    try:
        data = await _file(form, "photo")
        svc.save(
            values,
            photo=PhotoUpload(data, _crop(form)) if data else None,
            remove_photo=form.get("photo_remove") == "1",
        )
    except ValidationFailed as exc:
        db.rollback()
        return _me_page(page, db, ctx, svc.mine(), values, exc.errors, 422)
    db.commit()
    lost = left_out(
        values.get("contact_ways"),
        phone=values.get("phone"),
        telegram=values.get("telegram_username"),
    )
    flash = ("warning", MOBILE_NEEDED) if lost else ("success", "profiles.flash.saved")
    return redirect("/me", flash=flash)


@web.get("/profiles/{user_id}/photo")
def profile_photo(
    user_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    size: str = "",
) -> Response:
    """A user's photo, for members of the same club: self, admins, or with coach.read."""
    svc = CoachService(db, ctx)
    if not svc.is_member(user_id):
        raise NotFound(user_id)
    if not (ctx.actor.user_id == user_id or perms.can_read(COACH)):
        perms.require(f"{COACH}.read")
    profile = profile_of(db, user_id)
    if profile is None:
        return Response(status_code=404)
    return file_response(storage, profile.photo_thumb_key if size == "thumb" else profile.photo_key)


# ---- web: coaches --------------------------------------------------------------------------


@web.get("/coaches")
def coaches_page(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{COACH}.read")
    former = request.query_params.get("former") == "1"
    cards = CoachService(db, ctx).cards(ctx.today(), former=former)
    return page.render(
        "profiles/coaches.html",
        cards=cards,
        former=former,
        thumb=lambda c: photo_url(c.user.id, c.profile, "thumb"),
    )


@web.get("/coaches/{user_id}")
def coach_page(user_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{COACH}.read")
    svc = CoachService(db, ctx)
    card = svc.card(user_id, ctx.today())
    clubs = {a.member_club_id: a.member_club for a in card.current}
    return page.render(
        "profiles/coach.html",
        card=card,
        photo=photo_url(user_id, card.profile),
        contacts=_can_see_contacts(perms, user_id),
        phone=format_phone(card.profile.phone) if card.profile else "",
        ways=_ways(card.profile) if _can_see_contacts(perms, user_id) else [],
        counts=svc.athlete_counts(clubs.values(), perms.can_read(ATHLETE_CORE)),
        clubs=list(clubs.values()),
        upcoming=card.upcoming,
    )


def _coach_contact(
    db: Any, ctx: ClubContext, perms: PermissionService, user_id: str, what: str
) -> Contact:
    """The coach's contact for a phone's address book: what the card shows to this viewer
    (the phone and the public e-mail of the profile, never the e-mail of the account)."""
    perms.require(f"{COACH}.read")
    if not _can_see_contacts(perms, user_id):
        raise PermissionDenied(f"{PROFILE}.read")
    card = CoachService(db, ctx).card(user_id, ctx.today())
    if card.profile is None or not card.profile.phone:
        raise NotFound(f"phone of coach {user_id}")
    contact = Contact(
        name=card.user.display_name,
        phone=card.profile.phone,
        email=card.profile.public_email or "",
    )
    record(db, "export", "user_profile", card.profile.id, summary=f"contact {what}")
    count_export(db, 1)
    db.commit()
    return contact


@web.get("/coaches/{user_id}/contact")
def coach_contact(
    user_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    contact = _coach_contact(db, ctx, perms, user_id, "qr")
    return contact_page(
        page,
        contact,
        vcf=f"/coaches/{user_id}/contact.vcf",
        back=f"/coaches/{user_id}",
        shown_phone=format_phone(contact.phone),
    )


@web.get("/coaches/{user_id}/contact.vcf")
def coach_contact_file(user_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    return contact_response(_coach_contact(db, ctx, perms, user_id, "vcf"), "vcf")


# ---- web: admin tab "Тренери" --------------------------------------------------------------


def _admin_page(
    page: Page,
    db: Any,
    ctx: ClubContext,
    *,
    values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
    edit: CoachAssignment | None = None,
    status: int = 200,
) -> Response:
    svc = CoachService(db, ctx)
    today = ctx.today()
    rows = svc.assignments(include_deleted=True)
    users = {u.id: u for u in svc.club_users()}
    v = values
    if v is None and edit is not None:
        v = {
            "user_id": edit.user_id,
            "member_club_id": edit.member_club_id,
            "disciplines": [d.id for d in edit.disciplines],
            "groups": "\n".join(edit.groups or []),
            "since": edit.since.isoformat(),
            "until": edit.until.isoformat() if edit.until else "",
            "note": edit.note or "",
        }
    return page.render(
        "profiles/admin_coaches.html",
        status_code=status,
        rows=rows,
        family_states=families.states(db, ctx),
        users=users,
        user_names={**{u.id: u.display_name for u in users.values()}},
        clubs=MemberClubService(db, ctx).list(),
        disciplines=DisciplineService(db, ctx).list(),
        today=today,
        v=v or {"since": today.isoformat(), "disciplines": []},
        errors=errors or {},
        edit=edit,
    )


def _form_values(form: FormData) -> dict[str, Any]:
    values: dict[str, Any] = {
        k: v for k, v in form.items() if isinstance(v, str) and k not in ("csrf_token",)
    }
    values["disciplines"] = [str(d) for d in form.getlist("disciplines")]
    return values


@web.get("/admin/coaches")
def admin_coaches(page: PageDep, db: DbSession, ctx: ClubCtx, _admin: AdminActor) -> Response:
    return _admin_page(page, db, ctx)


@web.post("/admin/coaches")
async def admin_coach_create(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> Response:
    values = _form_values(await request.form())
    try:
        CoachService(db, ctx).create(values)
    except ValidationFailed as exc:
        db.rollback()
        return _admin_page(page, db, ctx, values=values, errors=exc.errors, status=422)
    db.commit()
    return redirect("/admin/coaches", flash=("success", "profiles.flash.assignment_saved"))


@web.get("/admin/coaches/{assignment_id}")
def admin_coach_edit(
    assignment_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> Response:
    a = CoachService(db, ctx).get(assignment_id)
    return _admin_page(page, db, ctx, edit=a)


@web.post("/admin/coaches/{assignment_id}")
async def admin_coach_update(
    assignment_id: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    _admin: AdminActor,
) -> Response:
    svc = CoachService(db, ctx)
    a = svc.get(assignment_id)
    values = _form_values(await request.form())
    try:
        svc.update(a, values)
    except ValidationFailed as exc:
        db.rollback()
        a = svc.get(assignment_id)
        return _admin_page(page, db, ctx, values=values, errors=exc.errors, edit=a, status=422)
    db.commit()
    return redirect("/admin/coaches", flash=("success", "profiles.flash.assignment_saved"))


@web.post("/admin/coaches/{assignment_id}/close")
def admin_coach_close(
    assignment_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> Response:
    svc = CoachService(db, ctx)
    svc.close(svc.get(assignment_id), ctx.today())
    db.commit()
    return redirect("/admin/coaches", flash=("success", "profiles.flash.closed"))


@web.post("/admin/coaches/{assignment_id}/delete")
def admin_coach_delete(
    assignment_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> Response:
    svc = CoachService(db, ctx)
    svc.delete(svc.get(assignment_id))
    db.commit()
    return redirect("/admin/coaches", flash=("success", "common.deleted"))


@web.post("/admin/coaches/{assignment_id}/restore")
def admin_coach_restore(
    assignment_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> Response:
    svc = CoachService(db, ctx)
    svc.restore(svc.get(assignment_id, include_deleted=True))
    db.commit()
    return redirect("/admin/coaches", flash=("success", "common.restored"))


# ---- API -------------------------------------------------------------------------------------


def _profile_out(user: User | None, p: UserProfile | None, *, contacts: bool) -> ProfileOut:
    uid = user.id if user else (p.user_id if p else "")
    out = ProfileOut(
        user_id=uid,
        display_name=user.display_name if user else "",
        username=user.username if user else None,
        bio=p.bio if p else None,
        hobbies=p.hobbies if p else None,
        photo_url=photo_url(uid, p),
        thumb_url=photo_url(uid, p, "thumb"),
    )
    if contacts and p is not None:
        out.phone = p.phone
        out.public_email = p.public_email
        out.birth_date = p.birth_date
        out.contact_ways = list(p.contact_ways or [])
        out.preferred_channel = next(iter(out.contact_ways), None)
        out.telegram_username = p.telegram_username
    return out


def _own_out(db: Any, ctx: ClubContext, p: UserProfile | None) -> ProfileOut:
    out = _profile_out(db.get(User, ctx.actor.user_id), p, contacts=True)
    out.shown_to_families = p is not None and p.shown_to_families_at is not None
    return out


@api.get("/profiles/me", response_model=ProfileOut)
def api_me(db: DbSession, ctx: ClubCtx, storage: StorageDep, settings: SettingsDep) -> ProfileOut:
    return _own_out(db, ctx, _profiles(db, ctx, storage, settings).of(ctx.actor.user_id or ""))


@api.patch("/profiles/me", response_model=ProfileOut)
def api_me_update(
    body: ProfileIn, db: DbSession, ctx: ClubCtx, storage: StorageDep, settings: SettingsDep
) -> ProfileOut:
    svc = _profiles(db, ctx, storage, settings)
    p = svc.save(body.model_dump(exclude_unset=True), partial=True)
    db.commit()
    return _own_out(db, ctx, p)


@api.put("/profiles/me/photo", response_model=ProfileOut)
async def api_me_photo(
    db: DbSession,
    ctx: ClubCtx,
    storage: StorageDep,
    settings: SettingsDep,
    file: UploadFile = File(...),
    crop_x: int = Form(0),
    crop_y: int = Form(0),
    crop_size: int = Form(0),
) -> ProfileOut:
    svc = _profiles(db, ctx, storage, settings)
    data = await file.read()
    crop = CropBox(crop_x, crop_y, crop_size) if crop_size > 0 else None
    p = svc.save({}, photo=PhotoUpload(data, crop), partial=True)
    db.commit()
    return _own_out(db, ctx, p)


@api.delete("/profiles/me/photo", response_model=ProfileOut)
def api_me_photo_delete(
    db: DbSession, ctx: ClubCtx, storage: StorageDep, settings: SettingsDep
) -> ProfileOut:
    svc = _profiles(db, ctx, storage, settings)
    p = svc.save({}, remove_photo=True, partial=True)
    db.commit()
    return _own_out(db, ctx, p)


def _ref(id_: str, name: str) -> NamedRef:
    return NamedRef(id=id_, name=name)


def _assignment_out(a: CoachAssignment, names: dict[str, str], today: date) -> AssignmentOut:
    return AssignmentOut(
        id=a.id,
        user_id=a.user_id,
        user_name=names.get(a.user_id, ""),
        member_club=_ref(a.member_club_id, a.member_club.label),
        disciplines=[_ref(d.id, d.name) for d in a.disciplines if d.is_active],
        groups=list(a.groups or []),
        since=a.since,
        until=a.until,
        note=a.note,
        is_current=a.is_current(today),
        deleted=a.deleted_at is not None,
    )


def _card_out(c: CoachCard) -> CoachCardOut:
    return CoachCardOut(
        user_id=c.user.id,
        display_name=c.user.display_name,
        is_current=c.is_current,
        since=c.since,
        until=c.until,
        disciplines=[_ref(d.id, d.name) for d in c.disciplines],
        groups=c.groups,
        clubs=[_ref(m.id, m.label) for m in c.clubs],
        thumb_url=photo_url(c.user.id, c.profile, "thumb"),
    )


@api.get("/coaches", response_model=list[CoachCardOut])
def api_coaches(
    db: DbSession, ctx: ClubCtx, perms: Perms, former: bool = False
) -> list[CoachCardOut]:
    perms.require(f"{COACH}.read")
    return [_card_out(c) for c in CoachService(db, ctx).cards(ctx.today(), former=former)]


@api.get("/coaches/{user_id}", response_model=CoachDetailOut)
def api_coach(user_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> CoachDetailOut:
    perms.require(f"{COACH}.read")
    svc = CoachService(db, ctx)
    today = ctx.today()
    c = svc.card(user_id, today)
    names = {c.user.id: c.user.display_name}
    clubs = {a.member_club_id: a.member_club for a in c.current}
    out = CoachDetailOut(
        **_card_out(c).model_dump(),
        bio=c.profile.bio if c.profile else None,
        hobbies=c.profile.hobbies if c.profile else None,
        current=[_assignment_out(a, names, today) for a in c.current],
        past=[_assignment_out(a, names, today) for a in c.past],
        athlete_counts=svc.athlete_counts(clubs.values(), perms.can_read(ATHLETE_CORE)),
    )
    if c.profile and _can_see_contacts(perms, user_id):
        out.phone = c.profile.phone
        out.public_email = c.profile.public_email
        out.telegram_username = c.profile.telegram_username
        out.contact_ways = list(c.profile.contact_ways or [])
    return out


@api.get("/coach-contacts", response_model=list[CoachContactStateOut])
def api_coach_contacts(
    db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> list[CoachContactStateOut]:
    """Whose number families see: the coaches of the groups and the private trainings ahead.
    The numbers themselves are not in the answer."""
    return [
        CoachContactStateOut(
            user_id=s.user.id, display_name=s.user.display_name, state=s.state.value
        )
        for s in families.states(db, ctx)
    ]


@api.get("/coaches/{user_id}/contact.{fmt}", response_class=Response, responses=CONTACT_RESPONSES)
def api_coach_contact(
    user_id: str, fmt: ContactFormat, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """The coach's contact for a phone: ``vcf`` (vCard 3.0) or ``svg`` (its QR code)."""
    what = "vcf" if fmt == "vcf" else "qr"
    return contact_response(_coach_contact(db, ctx, perms, user_id, what), fmt)


def _names(svc: CoachService) -> dict[str, str]:
    return {u.id: u.display_name for u in svc.club_users()}


@api.get("/coach-assignments", response_model=list[AssignmentOut])
def api_assignments(
    db: DbSession, ctx: ClubCtx, _admin: AdminActor, include_deleted: bool = False
) -> list[AssignmentOut]:
    svc = CoachService(db, ctx)
    today = ctx.today()
    names = _names(svc)
    return [
        _assignment_out(a, names, today) for a in svc.assignments(include_deleted=include_deleted)
    ]


@api.post("/coach-assignments", response_model=AssignmentOut, status_code=201)
def api_assignment_create(
    body: AssignmentIn, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> AssignmentOut:
    svc = CoachService(db, ctx)
    a = svc.create(body.model_dump(exclude_unset=True))
    db.commit()
    return _assignment_out(a, _names(svc), ctx.today())


@api.get("/coach-assignments/{assignment_id}", response_model=AssignmentOut)
def api_assignment(
    assignment_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> AssignmentOut:
    svc = CoachService(db, ctx)
    return _assignment_out(svc.get(assignment_id), _names(svc), ctx.today())


@api.patch("/coach-assignments/{assignment_id}", response_model=AssignmentOut)
def api_assignment_update(
    assignment_id: str, body: AssignmentIn, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> AssignmentOut:
    svc = CoachService(db, ctx)
    a = svc.update(svc.get(assignment_id), body.model_dump(exclude_unset=True))
    db.commit()
    return _assignment_out(a, _names(svc), ctx.today())


@api.post("/coach-assignments/{assignment_id}/close", response_model=AssignmentOut)
def api_assignment_close(
    assignment_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> AssignmentOut:
    svc = CoachService(db, ctx)
    a = svc.close(svc.get(assignment_id), ctx.today())
    db.commit()
    return _assignment_out(a, _names(svc), ctx.today())


@api.delete("/coach-assignments/{assignment_id}", status_code=204)
def api_assignment_delete(
    assignment_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> Response:
    svc = CoachService(db, ctx)
    svc.delete(svc.get(assignment_id))
    db.commit()
    return Response(status_code=204)


@api.post("/coach-assignments/{assignment_id}/restore", response_model=AssignmentOut)
def api_assignment_restore(
    assignment_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> AssignmentOut:
    svc = CoachService(db, ctx)
    a = svc.get(assignment_id, include_deleted=True)
    svc.restore(a)
    db.commit()
    return _assignment_out(a, _names(svc), ctx.today())

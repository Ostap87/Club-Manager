"""Athletes: create and edit, the reference pages of the settings, and the JSON API.

The list lives in ``list_routes.py``, the profile in ``profile_routes.py``."""

from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Annotated, Any

from fastapi import Query, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select
from starlette.datastructures import FormData, UploadFile

from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms, SettingsDep
from app.core.config import Settings
from app.core.contact_ways import FIELD as WAYS_FIELD
from app.core.contact_ways import FORM_FIELD, MOBILE_NEEDED, ways_from_form
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import get_translator
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.storage import StorageDep
from app.core.storage.held import held, hold, release
from app.core.storage.images import CropBox, document, square_photo
from app.core.ui import hidden_ui
from app.core.watch import count_card, count_cards
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.athletes import history, queries
from app.modules.athletes.disciplines import expand_ids
from app.modules.athletes.domain import age_on, is_minor
from app.modules.athletes.duplicates import PossibleDuplicates
from app.modules.athletes.models import (
    MAX_PARENTS,
    Athlete,
    AthleteStatus,
    Attire,
    IdDocType,
    Sex,
)
from app.modules.athletes.schemas import (
    AthleteIn,
    AthleteOut,
    AthletePage,
    DisciplineOut,
    DuplicatesOut,
    HistoryOut,
    MemberClubOut,
    ParentOut,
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
    RELATIONS,
    WEIGHT,
    AgeGroupService,
    AthleteService,
    DisciplineService,
    MemberClubService,
    PhotoUpload,
    SaveResult,
    form_parents,
    messenger_left_out,
    parents_from_form,
    snapshot,
)
from app.modules.athletes.views import _discipline_choices, _params, _service

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix="/athletes", tags=["athletes"])
api_disciplines = APIRouter(prefix="/disciplines", tags=["athletes"])
api_member_clubs = APIRouter(prefix="/member-clubs", tags=["athletes"])


# ---- web: create / edit ---------------------------------------------------------------


def _form_context(
    db: Any,
    ctx: ClubContext,
    svc: AthleteService,
    athlete: Athlete | None,
    values: Mapping[str, Any],
    errors: Mapping[str, str] | None = None,
    kept: Mapping[str, Mapping[str, str]] | None = None,
    *,
    photo_removed: bool = False,
    needs: PossibleDuplicates | None = None,
) -> dict[str, Any]:
    create = athlete is None
    decisions = svc.decisions(create=create)
    groups = {g: d.value for g, d in decisions.items()}
    today = ctx.today()
    return {
        "athlete": athlete,
        "v": {**values, **form_parents(values)},
        "relations": RELATIONS,
        "max_parents": MAX_PARENTS,
        "errors": dict(errors or {}),
        "kept": dict(kept or {}),
        "photo_removed": photo_removed,
        "needs": needs,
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
        elif f == "parents":
            if any(k.startswith("parent_") for k in form):
                raw[f] = parents_from_form(form.get)
        elif f == WAYS_FIELD:
            if form.get(f"{FORM_FIELD}1") is not None:
                raw[f] = ways_from_form(form.get)
        else:
            v = form.get(f)
            raw[f] = v if isinstance(v, str) else ""
    return raw


async def _file(form: FormData, name: str) -> bytes | None:
    up = form.get(name)
    if isinstance(up, UploadFile) and up.filename:
        return await up.read()  # an empty file is an error of its own, not "no file"
    return None


def _crop(form: FormData) -> CropBox | None:
    try:
        x, y, size = (int(float(str(form.get(k) or ""))) for k in ("crop_x", "crop_y", "crop_size"))
    except ValueError:
        return None
    return CropBox(x, y, size) if size > 0 else None


# ---- files kept while the form is shown again with errors (app.core.storage.held) -----

# The form's file fields and the permission group each belongs to.
_KEPT_FIELDS = {"photo": CORE, "consent_doc": DOCUMENTS}


@dataclass
class _Uploads:
    """The files of one submit: chosen now, or kept from the previous attempt."""

    photo: PhotoUpload | None = None
    consent_doc: bytes | None = None
    # field -> token of a kept file this submit uses (released once it is saved)
    used: dict[str, str] = field(default_factory=dict)


async def _uploads(form: FormData, ctx: ClubContext, settings: Settings) -> _Uploads:
    """A file chosen now wins; otherwise a token of a kept one (``<field>_held``) is taken.
    An unknown, foreign or expired token is ignored: the field is simply empty."""
    out = _Uploads()
    user = ctx.actor.user_id
    photo = await _file(form, "photo")
    if photo is not None:
        out.photo = PhotoUpload(photo, _crop(form))
    doc = await _file(form, "consent_doc")
    if doc is not None:
        out.consent_doc = doc
    for name in _KEPT_FIELDS:
        token = form.get(f"{name}_held")
        if not isinstance(token, str) or not token:
            continue
        if getattr(out, name) is not None:
            # A new file replaces the kept one: that one is not needed any more.
            release(settings.data_dir, ctx.club_id, user, token)
            continue
        got = held(settings.data_dir, ctx.club_id, user, token)
        if got is None:
            continue
        out.used[name] = token
        if name == "photo":
            out.photo = PhotoUpload(got[0])  # already cropped when it was kept
        else:
            out.consent_doc = got[0]
    return out


def _keep(
    svc: AthleteService,
    ctx: ClubContext,
    settings: Settings,
    uploads: _Uploads,
    errors: dict[str, str],
    *,
    create: bool,
) -> dict[str, dict[str, str]]:
    """Keep the files of a refused submit for the next one: ``{field: {"token", "ext",
    "preview"}}`` for the page. A file is validated and re-encoded exactly as a save
    would; a bad one is not kept and its message joins ``errors``."""
    decisions = svc.decisions(create=create)
    user = ctx.actor.user_id
    kept: dict[str, dict[str, str]] = {}
    for name, group in _KEPT_FIELDS.items():
        if decisions.get(group, Decision.DENY) == Decision.DENY:
            continue
        token = uploads.used.get(name)
        try:
            if name == "photo" and uploads.photo is not None:
                processed = square_photo(
                    uploads.photo.data, crop=uploads.photo.crop, max_mb=svc.max_upload_mb
                )
                if token is None:
                    token = hold(settings, ctx.club_id, user, processed.full, "jpg")
                if token:
                    preview = base64.b64encode(processed.thumb).decode("ascii")
                    kept[name] = {
                        "token": token,
                        "ext": "jpg",
                        "preview": f"data:image/jpeg;base64,{preview}",
                    }
            elif name == "consent_doc" and uploads.consent_doc is not None:
                data, ext = document(
                    uploads.consent_doc, max_mb=svc.max_upload_mb, field="consent_doc"
                )
                if token is None:
                    token = hold(settings, ctx.club_id, user, data, ext)
                if token:
                    kept[name] = {"token": token, "ext": ext, "preview": ""}
        except ValidationFailed as exc:
            for f, key in exc.errors.items():
                if f == name:
                    errors.setdefault(f, key)
    return kept


def _release(ctx: ClubContext, settings: Settings, uploads: _Uploads) -> None:
    for token in uploads.used.values():
        release(settings.data_dir, ctx.club_id, ctx.actor.user_id, token)


def _confirmed(form: FormData) -> str:
    """The token of «Це інша людина» (empty: an ordinary save)."""
    token = form.get("confirm_duplicate")
    return token if isinstance(token, str) else ""


def _refusal(exc: ValidationFailed) -> tuple[PossibleDuplicates | None, dict[str, str]]:
    """What the form shows again with: a warning to confirm, or the errors of fields."""
    if isinstance(exc, PossibleDuplicates):
        return exc, {}
    return None, dict(exc.errors)


def _saved_redirect(result: SaveResult, fallback: str, raw: dict[str, Any]) -> Response:
    proposed = result.change is not None
    target = f"/athletes/{result.athlete.id}" if result.athlete is not None else fallback
    if proposed and not result.applied:
        target = f"/athletes/{result.athlete.id}" if result.athlete is not None else "/changes"
        flash = ("info", "athletes.flash.proposed")
    elif proposed:
        flash = ("info", "athletes.flash.partly_proposed")
    else:
        flash = ("success", "athletes.flash.saved")
    if messenger_left_out(raw):
        flash = ("warning", MOBILE_NEEDED)
    return redirect(target, flash=flash)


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
    uploads = await _uploads(form, ctx, settings)
    try:
        result = svc.save(
            None,
            raw,
            photo=uploads.photo,
            consent_doc=uploads.consent_doc,
            confirm_duplicate=_confirmed(form),
        )
    except ValidationFailed as exc:
        db.rollback()
        needs, errors = _refusal(exc)
        kept = _keep(svc, ctx, settings, uploads, errors, create=True)
        return page.render(
            "athletes/form.html",
            status_code=409 if needs else 422,
            **_form_context(db, ctx, svc, None, raw, errors, kept, needs=needs),
        )
    db.commit()
    _release(ctx, settings, uploads)
    return _saved_redirect(result, "/athletes", raw)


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
    response = page.render("athletes/form.html", **_form_context(db, ctx, svc, a, snapshot(a)))
    count_card(db, athlete_id)
    return response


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
    if not svc.can_edit():
        raise PermissionDenied(f"{CORE}.update")
    form = await request.form()
    raw = _form_values(form, svc.editable_fields(create=False))
    uploads = await _uploads(form, ctx, settings)
    remove_photo = form.get("photo_remove") == "1"
    try:
        result = svc.save(
            a,
            raw,
            photo=uploads.photo,
            remove_photo=remove_photo,
            consent_doc=uploads.consent_doc,
            confirm_duplicate=_confirmed(form),
        )
    except ValidationFailed as exc:
        db.rollback()
        a = svc.repo.get(athlete_id)
        needs, errors = _refusal(exc)
        kept = _keep(svc, ctx, settings, uploads, errors, create=False)
        return page.render(
            "athletes/form.html",
            status_code=409 if needs else 422,
            **_form_context(
                db,
                ctx,
                svc,
                a,
                {**snapshot(a), **raw},
                errors,
                kept,
                photo_removed=remove_photo and "photo" not in kept,
                needs=needs,
            ),
        )
    db.commit()
    _release(ctx, settings, uploads)
    if not result.applied and not result.proposed:
        nothing = (
            ("warning", MOBILE_NEEDED)
            if messenger_left_out(raw)
            else ("info", "athletes.flash.unchanged")
        )
        return redirect(f"/athletes/{a.id}", flash=nothing)
    return _saved_redirect(result, f"/athletes/{a.id}", raw)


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
    if perms.can_read(CONTACTS):
        data["parents"] = [ParentOut.model_validate(p) for p in a.parents]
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
    page: Annotated[int, Query(ge=1, le=1_000_000)] = 1,
    size: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AthletePage:
    perms.require(f"{CORE}.read")
    f = queries.restrict(
        queries.AthleteFilter.from_params(_params(request)), hidden_ui(db, ctx.actor)
    )
    # As in the web list: a filter (or sort) on data the actor may not read does nothing,
    # so the answer cannot reveal hidden values.
    queries.drop_unreadable(f, weight=perms.can_read(WEIGHT), documents=perms.can_read(DOCUMENTS))
    f.deleted = False
    repo = AthleteService(db, ctx, perms, None).repo  # type: ignore[arg-type]
    today = ctx.today()
    ids = expand_ids(db, ctx, f.disciplines) if f.disciplines else None
    stmt = queries.apply_filter(
        repo.query(),
        f,
        today,
        AgeGroupService(db, ctx).groups(),
        contacts=perms.can_read(CONTACTS),
        discipline_ids=ids,
    )
    total = repo.count(stmt)
    rows = repo.list(stmt.limit(size).offset((page - 1) * size))
    items = [_out(a, perms, today) for a in rows]
    if perms.can_read(CONTACTS):  # full cards; a list without contacts is like the web one
        count_cards(db, [i.id for i in items])
    return AthletePage(items=items, total=total, page=page, size=size)


@api.get("/{athlete_id}", response_model=AthleteOut, response_model_exclude_unset=True)
def api_get(athlete_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> AthleteOut:
    perms.require(f"{CORE}.read")
    repo = AthleteService(db, ctx, perms, None).repo  # type: ignore[arg-type]
    out = _out(repo.get(athlete_id), perms, ctx.today())
    count_card(db, athlete_id)
    return out


_SAVE_RESPONSES: dict[int | str, dict[str, Any]] = {
    202: {"model": ProposalOut},
    409: {"model": DuplicatesOut, "description": "Possible duplicates: nothing was saved"},
}
ConfirmDuplicate = Annotated[
    bool, Query(description="Save although the club has a possible duplicate (409)")
]


@api.post("", status_code=201, responses=_SAVE_RESPONSES, response_model=AthleteOut)
def api_create(
    body: AthleteIn,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    confirm_duplicate: ConfirmDuplicate = False,
) -> Response:
    """409 when the club has an athlete (a deleted one too) with the same phone, e-mail or
    name and birth date; `confirm_duplicate=true` saves all the same."""
    svc = _service(db, ctx, perms, storage, 0)
    raw = body.model_dump(exclude_unset=True, mode="json")
    result = svc.save(None, raw, confirm_duplicate=confirm_duplicate)
    db.commit()
    return _api_result(result, perms, ctx.today(), created=True)


@api.patch("/{athlete_id}", responses=_SAVE_RESPONSES, response_model=AthleteOut)
def api_update(
    athlete_id: str,
    body: AthleteIn,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    confirm_duplicate: ConfirmDuplicate = False,
) -> Response:
    """409 when a changed phone, e-mail, name or birth date matches another athlete of the
    club; `confirm_duplicate=true` saves all the same."""
    svc = _service(db, ctx, perms, storage, 0)
    a = svc.repo.get(athlete_id)
    raw = body.model_dump(exclude_unset=True, mode="json")
    result = svc.save(a, raw, confirm_duplicate=confirm_duplicate)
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


@api.post(
    "/{athlete_id}/parents/{parent_id}/verify",
    response_model=AthleteOut,
    response_model_exclude_unset=True,
)
def api_parent_verify(
    athlete_id: str,
    parent_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> AthleteOut:
    """Mark a parent's (guardian's) contact as confirmed by the coach or administrator:
    they phoned the number or met the parents. Changing the name or the phone clears it."""
    svc = _service(db, ctx, perms, storage, 0)
    a = svc.repo.get(athlete_id)
    svc.set_parent_verified(a, parent_id, True)
    db.commit()
    return _out(a, perms, ctx.today())


@api.delete(
    "/{athlete_id}/parents/{parent_id}/verify",
    response_model=AthleteOut,
    response_model_exclude_unset=True,
)
def api_parent_unverify(
    athlete_id: str,
    parent_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
) -> AthleteOut:
    svc = _service(db, ctx, perms, storage, 0)
    a = svc.repo.get(athlete_id)
    svc.set_parent_verified(a, parent_id, False)
    db.commit()
    return _out(a, perms, ctx.today())


@api.get("/{athlete_id}/history", response_model=HistoryOut)
def api_history(
    athlete_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    storage: StorageDep,
    kind: str = "",
    n: int = history.PAGE,
) -> HistoryOut:
    """What happened and when, newest first; `n` lines, by twenty; `kind` is one of `kinds`.
    Only what the caller may read on the pages of the modules."""
    perms.require(f"{CORE}.read")
    a = _service(db, ctx, perms, storage, 0).repo.get(athlete_id)
    return HistoryOut.of(history.staff(db, ctx, perms, a, get_translator("uk"), kind, str(n)))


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

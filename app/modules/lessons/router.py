"""Video lessons: the staff's library ("/lessons"), the cabinet's page ("/my/lessons")
and the API of both."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.filters import QUICK, Field, FilterBar, Option, Params, back_to, multi_params
from app.core.i18n import Translator, get_translator
from app.core.models import Role
from app.core.names import finder
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.athletes.disciplines import expand_ids
from app.modules.athletes.extensions import PortalBrief
from app.modules.athletes.models import Athlete
from app.modules.lessons.models import Lesson, LessonSection
from app.modules.lessons.schemas import (
    AudienceOptionOut,
    AudienceOut,
    BulkIn,
    BulkLineOut,
    BulkOut,
    LessonIn,
    LessonOut,
    LessonPatch,
    MyLessonOut,
    SectionIn,
    SectionOut,
    SectionPatch,
    StaffLessonOut,
)
from app.modules.lessons.service import (
    BULK_MAX,
    BULK_TEXT_MAX,
    DESCRIPTION_MAX,
    LESSON,
    LEVELS,
    TITLE_MAX,
    BulkResult,
    LessonService,
    lesson_for,
    lessons_for,
    mark_watched,
    newest_for,
    watched_by,
)
from app.modules.portal.pages import choose
from app.modules.portal.service import PortalService, cabinets_on

NEWS_FOR = timedelta(days=14)  # how long a lesson is news on the first page of the cabinet

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["lessons"])

FIELDS = (
    "title",
    "description",
    "url",
    "section_id",
    "discipline_id",
    "level",
    "duration_min",
    "sort_order",
    "target",
)


def _cabinets_open(db: DbSession, ctx: ClubCtx) -> None:
    """The cabinet's side exists only while the cabinets do."""
    if not cabinets_on(db, ctx.club_id):
        raise HTTPException(status_code=404)


CABINET = [Depends(_cabinets_open)]


# ---- the staff: the library -----------------------------------------------------------

NO_SECTION = "none"


def _bar(
    page: Any,
    svc: LessonService,
    params: Params,
    lessons: Sequence[Lesson],
    sections: Sequence[LessonSection],
    show_all: bool,
) -> FilterBar:
    """The filters of the library, each when its lessons differ by it."""
    text = page.t.gettext
    fields = []
    used: set[str | None] = {x.section_id for x in lessons}
    named = [Option(s.id, s.name) for s in sections if s.id in used]
    if named and used - {o.value for o in named}:
        named.append(Option(NO_SECTION, text("lessons.section.none")))
    if len(named) > 1:
        label = text("lessons.field.section")
        fields.append(Field("section", label, "choice", tuple(named), place=QUICK))
    used = {x.discipline_id for x in lessons}
    if len(used) > 1:
        items = svc.disciplines()
        # A discipline is offered also when only its variants have lessons.
        used |= {d.parent_id for d in items if d.id in used}
        known = tuple(Option(d.id, d.name, d.color) for d in items if d.id in used)
        if known:
            label = text("lessons.field.discipline")
            fields.append(Field("discipline", label, "choice", known, place=QUICK))
    used = {x.level for x in lessons}
    if len(used) > 1:
        levels = tuple(Option(v, text(f"lessons.level.{v}")) for v in LEVELS if v in used)
        label = text("lessons.field.level")
        fields.append(Field("level", label, "multi", levels, place="training"))
    keep = [("show", "all" if show_all else "")]
    return FilterBar("lessons", "/lessons", fields, params, page.t, text("lessons.search"), keep)


def _chosen(
    svc: LessonService,
    bar: FilterBar,
    lessons: Sequence[Lesson],
    sections: Sequence[LessonSection],
) -> list[Lesson]:
    titled, section, levels = finder(bar.q), bar.one("section"), bar.many("level")
    known = {s.id for s in sections}
    asked = bar.many("discipline")
    disciplines = set(expand_ids(svc.session, svc.ctx, asked)) if asked else None
    return [
        x
        for x in lessons
        if titled(x.title)
        and section in ("", x.section_id if x.section_id in known else NO_SECTION)
        and (disciplines is None or x.discipline_id in disciplines)
        and (not levels or x.level in levels)
    ]


def _library(page: Any, svc: LessonService, params: Params, *, show_all: bool = False) -> Response:
    lessons = svc.library(include_inactive=show_all)
    sections = svc.section_list(include_inactive=True)
    bar = _bar(page, svc, params, lessons, sections, show_all)
    rows = svc.library_rows(_chosen(svc, bar, lessons, sections), page.t)
    by_section: dict[str | None, list[Any]] = {}
    for row in rows:
        by_section.setdefault(row.lesson.section_id, []).append(row)
    known = {s.id for s in sections}
    loose = [r for sid, items in by_section.items() if sid not in known for r in items]
    shared = svc.shared_sections()
    return page.render(  # type: ignore[no-any-return]
        "lessons/library.html",
        rows=rows,
        sections=sections,
        by_section=by_section,
        loose=loose,
        bar=bar,
        show_all=show_all,
        can_write=svc.can_write(),
        is_admin=svc.ctx.actor.is_admin,
        # Sections the viewer may rename, reorder and take off (see the service).
        own_sections={s.id for s in sections if svc.may_manage_section(s, shared)},
    )


@web.get("/lessons")
def library(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, show: str = ""
) -> Response:
    perms.require(f"{LESSON}.read")
    svc = LessonService(db, ctx)
    params = multi_params(request.query_params.multi_items())
    return _library(page, svc, params, show_all=show == "all" and svc.can_write())


def _form(
    page: Any,
    svc: LessonService,
    lesson: Lesson | None,
    values: dict[str, Any],
    errors: dict[str, str] | None = None,
) -> Response:
    return page.render(  # type: ignore[no-any-return]
        "lessons/form.html",
        status_code=422 if errors else 200,
        lesson=lesson,
        v=values,
        errors=errors or {},
        sections=svc.section_list(include_inactive=lesson is not None),
        disciplines=svc.disciplines(),
        levels=LEVELS,
        choices=svc.audience_choices(),
        kept=svc.kept_target(lesson, page.t) if lesson is not None else None,
        title_max=TITLE_MAX,
        description_max=DESCRIPTION_MAX,
    )


async def _values(request: Request) -> dict[str, Any]:
    form = await request.form()
    return {k: str(form.get(k) or "") for k in FIELDS}


@web.get("/lessons/new")
def lesson_new(
    page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, section: str = ""
) -> Response:
    perms.require(f"{LESSON}.create")
    return _form(page, LessonService(db, ctx), None, {"section_id": section})


@web.post("/lessons/new")
async def lesson_create(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{LESSON}.create")
    svc = LessonService(db, ctx)
    values = await _values(request)
    try:
        svc.create(values)
    except ValidationFailed as exc:
        db.rollback()
        return _form(page, svc, None, values, exc.errors)
    db.commit()
    return redirect("/lessons", flash=("success", "lessons.flash.created"))


def _bulk_page(
    page: Any,
    svc: LessonService,
    *,
    text: str = "",
    target: str = "",
    result: BulkResult | None = None,
    errors: dict[str, str] | None = None,
) -> Response:
    return page.render(  # type: ignore[no-any-return]
        "lessons/bulk.html",
        status_code=422 if errors else 200,
        text=text,
        target=target,
        result=result,
        errors=errors or {},
        choices=svc.audience_choices(),
        bulk_max=BULK_MAX,
    )


@web.get("/lessons/bulk")
def bulk_form(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    perms.require(f"{LESSON}.create")
    return _bulk_page(page, LessonService(db, ctx))


@web.post("/lessons/bulk")
async def bulk_send(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """ "Переглянути" shows what would be created; "Створити" creates the good lines."""
    perms.require(f"{LESSON}.create")
    svc = LessonService(db, ctx)
    form = await request.form()
    text, target = str(form.get("text") or ""), str(form.get("target") or "")
    dry_run = form.get("action") != "create"
    try:
        result = svc.bulk(text, target, dry_run=dry_run)
    except ValidationFailed as exc:
        db.rollback()
        # A text refused for its length is not sent back: the answer stays small.
        kept = text if len(text) <= BULK_TEXT_MAX else ""
        return _bulk_page(page, svc, text=kept, target=target, errors=exc.errors)
    if dry_run:
        db.rollback()
        return _bulk_page(page, svc, text=text, target=target, result=result)
    db.commit()
    if result.refused:  # show what was left out, the good lines are in
        return _bulk_page(page, svc, text=text, target=target, result=result)
    return redirect("/lessons", flash=("success", "lessons.flash.bulk_created"))


@web.get("/lessons/{lesson_id}/edit")
def lesson_edit(
    lesson_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{LESSON}.update")
    svc = LessonService(db, ctx)
    lesson = svc.managed(lesson_id)
    return _form(page, svc, lesson, svc.values_of(lesson))


@web.post("/lessons/{lesson_id}/edit")
async def lesson_update(
    lesson_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{LESSON}.update")
    svc = LessonService(db, ctx)
    lesson = svc.managed(lesson_id)
    values = await _values(request)
    try:
        svc.change(lesson, values)
    except ValidationFailed as exc:
        db.rollback()
        return _form(page, svc, lesson, values, exc.errors)
    db.commit()
    return redirect("/lessons", flash=("success", "lessons.flash.saved"))


@web.post("/lessons/{lesson_id}/active")
async def lesson_active(
    lesson_id: str, request: Request, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """Take a lesson off the cabinets or put it back."""
    perms.require(f"{LESSON}.update")
    svc = LessonService(db, ctx)
    lesson = svc.managed(lesson_id)
    on = (await request.form()).get("active") == "1"
    svc.set_active(lesson, on)
    db.commit()
    flash = "lessons.flash.restored" if on else "lessons.flash.taken_off"
    back = back_to(request, "/lessons")
    if not on and "show=all" not in back:  # the lesson taken off stays in sight
        back += "&show=all" if "?" in back else "?show=all"
    return redirect(back, flash=("success", flash))


@web.post("/lessons/{lesson_id}/delete")
def lesson_delete(lesson_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor) -> Response:
    svc = LessonService(db, ctx)
    svc.remove(svc.get(lesson_id))
    db.commit()
    return redirect("/lessons", flash=("success", "lessons.flash.deleted"))


# ---- the staff: sections --------------------------------------------------------------


@web.post("/lessons/sections")
async def section_create(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{LESSON}.create")
    form = await request.form()
    try:
        LessonService(db, ctx).add_section(form.get("name"), form.get("sort_order"))
    except ValidationFailed as exc:
        db.rollback()
        return redirect("/lessons", flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    return redirect("/lessons", flash=("success", "lessons.flash.section_created"))


@web.post("/lessons/sections/{section_id}")
async def section_update(
    section_id: str, request: Request, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """Rename or reorder a section, or take it off / put it back (the field sent). A
    section with somebody else's lessons in it is the administrator's (403)."""
    perms.require(f"{LESSON}.update")
    svc = LessonService(db, ctx)
    section = svc.managed_section(section_id)
    form = await request.form()
    raw: dict[str, Any] = {k: form.get(k) for k in ("name", "sort_order") if k in form}
    if "active" in form:
        raw["is_active"] = form.get("active") == "1"
    try:
        svc.update_section(section, raw)
    except ValidationFailed as exc:
        db.rollback()
        return redirect("/lessons", flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    return redirect("/lessons", flash=("success", "lessons.flash.section_saved"))


@web.post("/lessons/sections/{section_id}/delete")
def section_delete(section_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor) -> Response:
    svc = LessonService(db, ctx)
    svc.remove_section(svc.section(section_id))
    db.commit()
    return redirect("/lessons", flash=("success", "lessons.flash.section_deleted"))


# ---- the cabinet ----------------------------------------------------------------------


@web.get("/my/lessons", dependencies=CABINET)
def cabinet_lessons(
    page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "", q: str = ""
) -> Response:
    if ctx.actor.role != Role.ATHLETE:
        return redirect("/lessons")
    today = ctx.today()
    mine = PortalService(db, ctx).mine(today)
    current = choose(page, mine, a)
    if current is None:
        return redirect("/my")
    athlete = current.athlete
    rows = lessons_for(db, ctx.club_id, athlete, today, q)
    groups: list[tuple[LessonSection | None, list[Lesson]]] = []
    for lesson, section in rows:
        if groups and (groups[-1][0] is section):
            groups[-1][1].append(lesson)
        else:
            groups.append((section, [lesson]))
    return page.render(  # type: ignore[no-any-return]
        "lessons/my.html",
        mine=mine,
        athlete=athlete,
        groups=groups,
        q=q,
        watched=watched_by(db, ctx.club_id, ctx.actor.user_id, athlete),
        any_lessons=bool(rows) or bool(q),
    )


@web.post("/my/lessons/{lesson_id}/watched", dependencies=CABINET)
async def cabinet_watched(
    lesson_id: str, request: Request, db: DbSession, ctx: ClubCtx, a: str = ""
) -> Response:
    today = ctx.today()
    athlete = PortalService(db, ctx).my_athlete(a, today).athlete
    lesson = lesson_for(db, ctx.club_id, athlete, today, lesson_id)
    on = (await request.form()).get("watched") == "1"
    mark_watched(db, ctx.club_id, ctx.actor.user_id, athlete, lesson, on)
    db.commit()
    return redirect(f"/my/lessons?a={athlete.id}#lesson-{lesson.id}")


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)  # SQLite keeps no zone


def portal_brief(
    session: Session, ctx: ClubContext, athlete: Athlete, _card: dict[str, Any], t: Translator
) -> list[PortalBrief]:
    """The first page of the cabinet: the newest lesson, while it is new and not watched."""
    since = utcnow() - NEWS_FOR
    seen = watched_by(session, ctx.club_id, ctx.actor.user_id, athlete)
    for lesson in newest_for(session, ctx.club_id, athlete, ctx.today()):
        if lesson.id not in seen and _aware(lesson.created_at) >= since:
            text = t.gettext("lessons.portal.brief", title=lesson.title)
            return [PortalBrief(text, "accent", "/my/lessons")]
    return []


# ---- API: the staff -------------------------------------------------------------------


def _out(lesson: Lesson) -> LessonOut:
    return LessonOut.model_validate(lesson, from_attributes=True)


def _section_out(section: LessonSection, can_manage: bool) -> SectionOut:
    return SectionOut(
        id=section.id,
        name=section.name,
        sort_order=section.sort_order,
        is_active=section.is_active,
        can_manage=can_manage,
    )


@api.get("/lessons", response_model=list[StaffLessonOut])
def api_lessons(
    db: DbSession, ctx: ClubCtx, perms: Perms, q: str = "", inactive: bool = False
) -> list[StaffLessonOut]:
    """The library: active lessons (with ``inactive`` also those taken off, for writers)."""
    perms.require(f"{LESSON}.read")
    svc = LessonService(db, ctx)
    lessons = svc.library(include_inactive=inactive and svc.can_write())
    titled = finder(q)
    rows = svc.library_rows([x for x in lessons if titled(x.title)], get_translator("uk"))
    return [
        StaffLessonOut(**_out(r.lesson).model_dump(), watched=r.watched, can_manage=r.can_manage)
        for r in rows
    ]


@api.get("/lessons/audiences", response_model=list[AudienceOut])
def api_audiences(db: DbSession, ctx: ClubCtx, perms: Perms) -> list[AudienceOut]:
    """Whom the caller may address a lesson to."""
    perms.require(f"{LESSON}.update")
    return [
        AudienceOut(
            kind=kind,
            options=[AudienceOptionOut(target=f"{kind}:{i}", name=name) for i, name in options]
            or [AudienceOptionOut(target=kind, name="")],
        )
        for kind, _label, options in LessonService(db, ctx).audience_choices()
    ]


@api.post("/lessons", response_model=LessonOut, status_code=201)
def api_create(body: LessonIn, db: DbSession, ctx: ClubCtx, perms: Perms) -> LessonOut:
    perms.require(f"{LESSON}.create")
    lesson = LessonService(db, ctx).create(body.model_dump())
    db.commit()
    return _out(lesson)


@api.post("/lessons/bulk", response_model=BulkOut)
def api_bulk(
    body: BulkIn, db: DbSession, ctx: ClubCtx, perms: Perms, dry_run: bool = False
) -> BulkOut:
    """Many lessons at once, one per line "title | link | section". Wrong lines are
    reported and skipped; with ``dry_run`` nothing is created."""
    perms.require(f"{LESSON}.create")
    result = LessonService(db, ctx).bulk(body.text, body.target, dry_run=dry_run)
    if dry_run:
        db.rollback()
    else:
        db.commit()
    return BulkOut(
        rows=[
            BulkLineOut(
                line=r.line,
                title=r.title,
                url=r.url,
                section=r.section,
                new_section=r.new_section,
                error=r.error,
            )
            for r in result.rows
        ],
        created=result.created,
    )


@api.get("/lessons/{lesson_id}", response_model=LessonOut)
def api_lesson(lesson_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> LessonOut:
    perms.require(f"{LESSON}.read")
    return _out(LessonService(db, ctx).get(lesson_id))


@api.patch("/lessons/{lesson_id}", response_model=LessonOut)
def api_update(
    lesson_id: str, body: LessonPatch, db: DbSession, ctx: ClubCtx, perms: Perms
) -> LessonOut:
    """Change the fields that are sent."""
    perms.require(f"{LESSON}.update")
    svc = LessonService(db, ctx)
    lesson = svc.managed(lesson_id)
    values = svc.values_of(lesson)
    values.update(
        {k: "" if v is None else v for k, v in body.model_dump(exclude_unset=True).items()}
    )
    if "is_active" in body.model_fields_set:
        values["is_active"] = bool(body.is_active)
    svc.change(lesson, values)
    db.commit()
    return _out(lesson)


@api.delete("/lessons/{lesson_id}", status_code=204)
def api_delete(lesson_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor) -> Response:
    """Delete a lesson (administrators; a coach takes it off instead). It goes to the
    trash, the "watched" marks stay with it."""
    svc = LessonService(db, ctx)
    svc.remove(svc.get(lesson_id))
    db.commit()
    return Response(status_code=204)


@api.get("/lesson-sections", response_model=list[SectionOut])
def api_sections(
    db: DbSession, ctx: ClubCtx, perms: Perms, inactive: bool = False
) -> list[SectionOut]:
    perms.require(f"{LESSON}.read")
    svc = LessonService(db, ctx)
    shared = svc.shared_sections()
    return [
        _section_out(s, svc.may_manage_section(s, shared))
        for s in svc.section_list(include_inactive=inactive)
    ]


@api.post("/lesson-sections", response_model=SectionOut, status_code=201)
def api_section_create(body: SectionIn, db: DbSession, ctx: ClubCtx, perms: Perms) -> SectionOut:
    perms.require(f"{LESSON}.create")
    svc = LessonService(db, ctx)
    section = svc.add_section(body.name, body.sort_order)
    db.commit()
    return _section_out(section, svc.may_manage_section(section))


@api.patch("/lesson-sections/{section_id}", response_model=SectionOut)
def api_section_update(
    section_id: str, body: SectionPatch, db: DbSession, ctx: ClubCtx, perms: Perms
) -> SectionOut:
    """Rename or reorder a section, or take it off / put it back. A coach may do it
    while every lesson in the section is one the coach may change; otherwise 403."""
    perms.require(f"{LESSON}.update")
    svc = LessonService(db, ctx)
    section = svc.update_section(
        svc.managed_section(section_id), body.model_dump(exclude_unset=True)
    )
    db.commit()
    return _section_out(section, True)


@api.delete("/lesson-sections/{section_id}", status_code=204)
def api_section_delete(
    section_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor
) -> Response:
    """Delete a section (administrators); its lessons stay, without a section. The
    section goes to the trash and comes back from it empty."""
    svc = LessonService(db, ctx)
    svc.remove_section(svc.section(section_id))
    db.commit()
    return Response(status_code=204)


# ---- API: the cabinet -----------------------------------------------------------------


def _my_out(lesson: Lesson, section: LessonSection | None, watched: set[str]) -> MyLessonOut:
    return MyLessonOut(
        id=lesson.id,
        title=lesson.title,
        description=lesson.description,
        url=lesson.url,
        provider=lesson.provider,
        section=section.name if section is not None else None,
        level=lesson.level,
        duration_min=lesson.duration_min,
        watched=lesson.id in watched,
    )


@api.get(
    "/my/athletes/{athlete_id}/lessons", response_model=list[MyLessonOut], dependencies=CABINET
)
def api_my_lessons(athlete_id: str, db: DbSession, ctx: ClubCtx, q: str = "") -> list[MyLessonOut]:
    """Lessons for the account's athlete, by section."""
    today = ctx.today()
    athlete = PortalService(db, ctx).my_athlete(athlete_id, today).athlete
    watched = watched_by(db, ctx.club_id, ctx.actor.user_id, athlete)
    return [
        _my_out(lesson, s, watched) for lesson, s in lessons_for(db, ctx.club_id, athlete, today, q)
    ]


def _my_mark(athlete_id: str, lesson_id: str, db: Session, ctx: ClubContext, on: bool) -> None:
    today = ctx.today()
    athlete = PortalService(db, ctx).my_athlete(athlete_id, today).athlete
    lesson = lesson_for(db, ctx.club_id, athlete, today, lesson_id)
    mark_watched(db, ctx.club_id, ctx.actor.user_id, athlete, lesson, on)
    db.commit()


@api.put(
    "/my/athletes/{athlete_id}/lessons/{lesson_id}/watched",
    status_code=204,
    dependencies=CABINET,
)
def api_my_watched(athlete_id: str, lesson_id: str, db: DbSession, ctx: ClubCtx) -> Response:
    """Mark the lesson as watched by the account for this athlete."""
    _my_mark(athlete_id, lesson_id, db, ctx, True)
    return Response(status_code=204)


@api.delete(
    "/my/athletes/{athlete_id}/lessons/{lesson_id}/watched",
    status_code=204,
    dependencies=CABINET,
)
def api_my_unwatched(athlete_id: str, lesson_id: str, db: DbSession, ctx: ClubCtx) -> Response:
    _my_mark(athlete_id, lesson_id, db, ctx, False)
    return Response(status_code=204)

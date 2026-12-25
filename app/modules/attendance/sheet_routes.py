"""The marking pages of «Відвідуваність»: a day with its trainings, one sheet, a tap per
athlete; the same under ``/api/v1/attendance``. Today's trainings have a tab of their own
(``app.modules.today``), which draws the same sheet."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated, Any

from fastapi import Form, Request
from fastapi.responses import Response

from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.errors import ValidationFailed
from app.core.i18n import Translator, get_translator
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied
from app.core.tenancy import NotFound
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.attendance.marking import (
    DAY,
    ROOT,
    UNMARK,
    MarkingService,
    Rest,
    Sheet,
    SheetKey,
    own_address,
    tabs,
)
from app.modules.attendance.models import MarkStatus
from app.modules.attendance.schemas import (
    ClosedOut,
    FlagOut,
    KeyIn,
    RestOut,
    SheetAthleteOut,
    SheetMarkIn,
    SheetOut,
    SheetRestIn,
    SkippedOut,
)
from app.modules.attendance.service import ATTENDANCE, MIN_DAY, AttendanceService, parse_date

web = APIRouter(include_in_schema=False)
api = APIRouter()


# ---- web ------------------------------------------------------------------------------


STALE = "attendance.error.changed"  # the mark on the screen is not the mark any more


@web.get(ROOT)
def attendance_page(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """The way in: without a choice the first tab of the section, else the sheet."""
    perms.require(f"{ATTENDANCE}.read")
    q = request.query_params
    key = SheetKey.read(q, ctx.today())
    if not key.chosen:
        if q.get("date"):
            return redirect(f"{DAY}?date={key.day.isoformat()}")
        return redirect(tabs(db, ctx)[0].href)
    other = own_address(db, ctx, key)
    if other is not None:
        return redirect(other)
    try:
        sheet = MarkingService(db, ctx, perms).sheet(key, page.t)
    except ValidationFailed as exc:  # an address with an hour that is none
        return refused(page, db, exc, f"{DAY}?date={key.day.isoformat()}")
    except NotFound:
        if key.session:
            raise
        # The group or the member club is not the viewer's (any more): the day still is.
        return redirect(f"{DAY}?date={key.day.isoformat()}")
    return sheet_page(
        page,
        sheet,
        base=ROOT,
        fields=key.fields(),
        back=(f"{DAY}?date={sheet.day.isoformat()}", "attendance.tab.day_back"),
    )


def sheet_page(
    page: Page,
    sheet: Sheet,
    *,
    base: str,
    fields: dict[str, str],
    back: tuple[str, str],
    actions: list[Any] | None = None,
) -> Response:
    """The marking sheet. ``base``: where its marks go (``<base>/mark``,
    ``<base>/rest`` and ``<base>/note``); ``fields``: what the forms name the sheet with."""
    return page.render(
        "attendance/sheet.html",
        sheet=sheet,
        post_base=base,
        fields=fields,
        back_href=back[0],
        back_label=back[1],
        actions=actions or [],
        # The name of an athlete opens the window with the card and the phones for
        # whoever has the section of the athletes.
        opens_athlete=page.in_menu("/athletes"),
    )


def row_page(
    page: Page,
    sheet: Sheet,
    athlete_id: str,
    *,
    base: str,
    fields: dict[str, str],
    stale: bool = False,
) -> Response:
    """The row after a tap. Whoever left the group is on the list by the mark only: without
    it the row goes. ``stale``: the tap was not written, somebody had changed the mark."""
    if all(r.athlete.id != athlete_id for r in sheet.rows):
        return Response("", media_type="text/html")
    response = page.render(
        "attendance/_row.html",
        sheet=sheet,
        row=sheet.row(athlete_id),
        post_base=base,
        fields=fields,
        opens_athlete=page.in_menu("/athletes"),
    )
    return page.toast(response, STALE, "warning") if stale else response


@web.get(DAY)
def day_page(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    """The trainings of any day up to today, and the lists that belong to no group."""
    perms.require(f"{ATTENDANCE}.read")
    svc = AttendanceService(db, ctx, perms)
    today = ctx.today()
    bar = tabs(db, ctx)
    # Beside «Сьогодні» the other day starts with yesterday; alone, with today.
    start = today if bar[0].key == "day" else today - timedelta(days=1)
    day = max(min(parse_date(request.query_params.get("date")) or start, today), MIN_DAY)
    trainings = [t for t in svc.trainings(day, every=True) if t.source]
    has_schedule = svc.has_schedule()
    return page.render(
        "attendance/day.html",
        tabs=bar,
        tab="day",
        day=day,
        today=today,
        before=day - timedelta(days=1) if day > MIN_DAY else None,
        after=day + timedelta(days=1) if day < today else None,
        trainings=trainings,
        # A closed training whose hour another one of the group took has no page.
        live={(t.source, t.time) for t in trainings if t.closed is None},
        href=lambda source, time: SheetKey(day, source=source, time=time).href(),
        has_schedule=has_schedule,
        clubs=list(svc.clubs()),
        disciplines=list(svc.disciplines()),
    )


async def _key(request: Request, ctx: ClubCtx, perms: Perms) -> SheetKey:
    """The training a form names. Who may only read is refused before the form is looked at."""
    if not any(
        perms.decision(f"{ATTENDANCE}.{action}") != Decision.DENY for action in ("create", "update")
    ):
        raise PermissionDenied(f"{ATTENDANCE}.create")
    form = await request.form()
    if not form.get("session") and parse_date(form.get("date")) is None:
        raise ValidationFailed({"date": "attendance.error.date"})
    return SheetKey.read(form, ctx.today())


def refused(page: Page, db: DbSession, exc: ValidationFailed, back: str) -> Response:
    db.rollback()
    key = next(iter(exc.errors.values()))
    if page.is_htmx:
        return page.toast(Response(status_code=204), key, "error")
    return redirect(back, flash=("error", key))


def rest_flash(rest: Rest) -> tuple[str, str]:
    key = "attendance.flash.rest" + ("_excused" if rest.excused else "")
    return ("warning", f"{key}_left") if rest.left else ("success", key)


@web.post(f"{ROOT}/mark")
async def mark(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    athlete_id: Annotated[str, Form(max_length=26)],
    status: Annotated[str, Form(max_length=16)],
    was: Annotated[str, Form(max_length=16)] = "",
) -> Response:
    svc = MarkingService(db, ctx, perms)
    key = SheetKey(ctx.today())
    try:
        key = await _key(request, ctx, perms)
        fresh = svc.mark(key, athlete_id, status, was=was)
    except ValidationFailed as exc:
        return refused(page, db, exc, key.href() if key.chosen else DAY)
    db.commit()
    if not page.is_htmx:
        flash = None if fresh else ("warning", STALE)
        return redirect(f"{key.href()}#a-{athlete_id}", flash=flash)
    sheet = svc.sheet(key, page.t)
    return row_page(page, sheet, athlete_id, base=ROOT, fields=key.fields(), stale=not fresh)


@web.post(f"{ROOT}/rest")
async def mark_rest(
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    status: Annotated[str, Form(max_length=16)],
    twice: Annotated[str, Form(max_length=1)] = "",
) -> Response:
    key = SheetKey(ctx.today())
    try:
        key = await _key(request, ctx, perms)
        rest = MarkingService(db, ctx, perms).mark_rest(key, status, page.t, twice=twice == "1")
    except ValidationFailed as exc:
        return refused(page, db, exc, key.href() if key.chosen else DAY)
    db.commit()
    return redirect(key.href() + ("#marks-left" if rest.left else ""), flash=rest_flash(rest))


@web.post(f"{ROOT}/note")
async def write_note(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    key = SheetKey(ctx.today())
    try:
        key = await _key(request, ctx, perms)
        note = str((await request.form()).get("note") or "")
        MarkingService(db, ctx, perms).write_note(key, note)
    except ValidationFailed as exc:
        return refused(page, db, exc, key.href() if key.chosen else DAY)
    db.commit()
    return redirect(key.href(), flash=("success", "common.saved"))


# ---- JSON API -------------------------------------------------------------------------


def _day_of(body: KeyIn) -> SheetKey:
    return SheetKey(
        body.day,
        source=body.source or "",
        time=body.time or "",
        club=body.club or "",
        discipline=body.discipline or "",
        session=body.session or "",
    )


def flags_out(flags: list[Any]) -> list[FlagOut]:
    return [FlagOut(label=f.label, color=f.color, title=f.title, icon=f.icon) for f in flags]


def sheet_values(sheet: Sheet) -> dict[str, Any]:
    """The fields of ``SheetOut``, for the schemas built on it."""
    training = sheet.training
    return {
        "source": training.source,
        "time": training.time,
        "label": training.label,
        "day": sheet.day,
        "session_id": sheet.session.id if sheet.session else None,
        "can_mark": sheet.can_mark,
        "closed": ClosedOut.model_validate(training.closed) if training.closed else None,
        "present": sheet.present,
        "unmarked": sheet.unmarked,
        "athletes": [
            SheetAthleteOut(
                id=r.athlete.id,
                name=r.athlete.full_name,
                status=MarkStatus(r.status) if r.status else None,
                flags=flags_out(r.flags),
                notice=r.notice,
                elsewhere=r.elsewhere,
            )
            for r in sheet.rows
        ],
    }


def rest_values(sheet: Sheet, rest: Rest) -> dict[str, list[SkippedOut]]:
    """The fields ``RestOut`` adds to a sheet."""

    def named(found: list[tuple[str, str]]) -> list[SkippedOut]:
        return [
            SkippedOut(id=i, name=sheet.row(i).athlete.full_name, reason=why) for i, why in found
        ]

    return {"skipped": named(rest.left), "excused": named(rest.excused)}


def _t(settings: SettingsDep) -> Translator:
    return get_translator(settings.default_locale)


@api.get("/sheet", response_model=SheetOut)
def api_sheet(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    settings: SettingsDep,
    day: date | None = None,
    source: str = "",
    time: str = "",
    club: str = "",
    discipline: str = "",
    session: str = "",
) -> SheetOut:
    """A marking sheet with the marks, the badges and who said they will not come. Name it
    by ``session``, by ``source`` and ``time``, or by ``club`` (and ``discipline``); an
    athlete nobody has marked has no status."""
    key = SheetKey(day or ctx.today(), source, time, club, discipline, session)
    return SheetOut(**sheet_values(MarkingService(db, ctx, perms).sheet(key, _t(settings))))


@api.post("/marks", response_model=SheetOut)
def api_mark(
    body: SheetMarkIn, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> SheetOut:
    """Mark one athlete, or take the mark back (``status`` null); the other marks stay.
    Refused (422) when the marks of that day need an approval: send them together with
    ``POST`` or ``PATCH`` of ``/attendance/sessions``."""
    svc, key = MarkingService(db, ctx, perms), _day_of(body)
    status = body.status.value if body.status else UNMARK
    if not svc.mark(key, body.athlete_id, status, was=body.shown):
        raise ValidationFailed({"was": STALE})
    db.commit()
    return SheetOut(**sheet_values(svc.sheet(key, _t(settings))))


@api.post("/rest", response_model=RestOut)
def api_rest(
    body: SheetRestIn, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> RestOut:
    """Give everybody who has no mark yet the same one. ``skipped``: those left without a
    mark for the coach to decide (a notice of absence; for `present` also whoever may not
    train now, or who is present on another sheet of the day unless ``twice`` is sent).
    ``excused``: those who may not train and got `excused`, not `absent`."""
    svc, key, t = MarkingService(db, ctx, perms), _day_of(body), _t(settings)
    rest = svc.mark_rest(key, body.status.value, t, twice=body.twice)
    db.commit()
    sheet = svc.sheet(key, t)
    return RestOut(**sheet_values(sheet), **rest_values(sheet, rest))

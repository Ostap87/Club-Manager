"""``/today``: the trainings of the day, the marks of one training, the coach's scanner;
the same under ``/api/v1/today``."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import Form
from fastapi.responses import Response

from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.errors import ValidationFailed
from app.core.i18n import Translator, get_translator
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.attendance.marking import UNMARK, Rest, Sheet, tabs
from app.modules.attendance.service import ATTENDANCE, parse_date
from app.modules.attendance.sheet_routes import (
    STALE,
    flags_out,
    refused,
    rest_flash,
    rest_values,
    row_page,
    sheet_page,
    sheet_values,
)
from app.modules.today.schemas import (
    ActionOut,
    DayOut,
    ExtraOut,
    MarkIn,
    PersonOut,
    RestIn,
    ScanIn,
    ScanOut,
    SheetOut,
    TrainingOut,
)
from app.modules.today.service import (
    PATH,
    SCAN_ALREADY,
    SCAN_MARKED,
    SCAN_NOT_LISTED,
    SCAN_UNKNOWN,
    Action,
    TodayService,
    training_href,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(prefix=PATH, tags=["today"])

SCAN_TONES = {
    SCAN_MARKED: "success",
    SCAN_ALREADY: "info",
    SCAN_NOT_LISTED: "warning",
    SCAN_UNKNOWN: "error",
}
# The core's default forbids the camera; the scanner may use it, for itself only.
CAMERA = {"Permissions-Policy": "camera=(self), microphone=(), geolocation=()"}

Source = Annotated[str, Form(max_length=64)]
Time = Annotated[str, Form(max_length=5)]
Day = Annotated[str, Form(max_length=10)]


# ---- web ------------------------------------------------------------------------------


@web.get(PATH)
def today_page(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    svc = TodayService(db, ctx, perms)
    trainings = svc.trainings()
    # The coach's own ones in the order of the day, the private among those of the groups.
    mine: list[tuple[str, Any, Any]] = [(t.time, t, None) for t in trainings if t.own]
    mine += [(x.training.time, x.training, x) for x in svc.extras(page.t)]
    empty = not mine and not trainings
    return page.render(
        "today/index.html",
        tabs=tabs(db, ctx),
        tab="today",
        mine=[(t, x) for _time, t, x in sorted(mine, key=lambda m: m[0])],
        others=[(t, None) for t in trainings if not t.own],
        href=training_href,
        live={(t.source, t.time) for t in trainings if t.closed is None},
        has_trainings=svc.has_trainings(),
        no_clubs=empty and not svc.attendance.clubs(),
        upcoming=svc.upcoming() if empty else None,
        today=ctx.today(),
    )


@web.get(PATH + "/training")
def training_page(
    page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, source: str = "", time: str = ""
) -> Response:
    if not source:  # signing in again brings here without the query
        return redirect(PATH)
    svc = TodayService(db, ctx, perms)
    sheet = svc.sheet(source, time, page.t)
    actions = svc.actions(sheet)
    if sheet.can_mark:
        scan = training_href(source, time, "scan")
        actions.insert(0, Action("scan", "today.scan", "camera", scan))
    return sheet_page(
        page,
        sheet,
        base=PATH,
        fields=_fields(sheet),
        back=(PATH, "nav.today"),
        actions=actions,
    )


def _fields(sheet: Sheet) -> dict[str, str]:
    """What the forms of the sheet name the training with; the day only tells that it is
    still today."""
    t = sheet.training
    return {"source": t.source, "time": t.time, "day": sheet.day.isoformat()}


def _day(raw: str) -> date | None:
    """The day the page was opened on. Something unreadable is not "not given"."""
    day = parse_date(raw)
    if raw and day is None:
        raise ValidationFailed({"day": "today.error.day"})
    return day


@web.post(PATH + "/mark")
def mark(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    source: Source,
    time: Time,
    athlete_id: Annotated[str, Form(max_length=26)],
    status: Annotated[str, Form(max_length=16)],
    day: Day = "",
    was: Annotated[str, Form(max_length=16)] = "",
) -> Response:
    svc = TodayService(db, ctx, perms)
    try:
        fresh = svc.mark(source, time, athlete_id, status, _day(day), was)
    except ValidationFailed as exc:
        return refused(page, db, exc, PATH)
    db.commit()
    if not page.is_htmx:
        flash = None if fresh else ("warning", STALE)
        return redirect(f"{training_href(source, time)}#a-{athlete_id}", flash=flash)
    sheet = svc.sheet(source, time, page.t)
    return row_page(page, sheet, athlete_id, base=PATH, fields=_fields(sheet), stale=not fresh)


@web.post(PATH + "/rest")
def mark_rest(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    source: Source,
    time: Time,
    status: Annotated[str, Form(max_length=16)],
    day: Day = "",
    twice: Annotated[str, Form(max_length=1)] = "",
) -> Response:
    try:
        rest = TodayService(db, ctx, perms).mark_rest(
            source, time, status, _day(day), page.t, twice == "1"
        )
    except ValidationFailed as exc:
        return refused(page, db, exc, PATH)
    db.commit()
    return redirect(
        training_href(source, time) + ("#marks-left" if rest.left else ""), flash=rest_flash(rest)
    )


@web.post(PATH + "/note")
def write_note(
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    source: Source,
    time: Time,
    note: Annotated[str, Form(max_length=500)] = "",
    day: Day = "",
) -> Response:
    try:
        TodayService(db, ctx, perms).write_note(source, time, note, _day(day))
    except ValidationFailed as exc:
        return refused(page, db, exc, PATH)
    db.commit()
    return redirect(training_href(source, time), flash=("success", "common.saved"))


@web.get(PATH + "/scan")
def scan_page(
    page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, source: str = "", time: str = ""
) -> Response:
    if not source:
        return redirect(PATH)
    if perms.decision(f"{ATTENDANCE}.create") == Decision.DENY:
        raise PermissionDenied(f"{ATTENDANCE}.create")
    sheet = TodayService(db, ctx, perms).sheet(source, time, page.t)
    if sheet.training.closed is not None:
        return redirect(training_href(source, time))
    return page.render(
        "today/scan.html",
        headers=dict(CAMERA),
        sheet=sheet,
        back=training_href(source, time),
        scan_body={"source": source, "time": time, "day": sheet.day.isoformat()},
    )


# ---- API ------------------------------------------------------------------------------


def _sheet_out(
    svc: TodayService, sheet: Sheet, t: Translator, rest: Rest | None = None
) -> SheetOut:
    return SheetOut(
        **sheet_values(sheet),
        actions=[
            ActionOut(key=a.key, label=t.gettext(a.label_key), href=a.href)
            for a in svc.actions(sheet)
        ],
        **rest_values(sheet, rest or Rest()),
    )


@api.get("", response_model=DayOut)
def api_today(db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep) -> DayOut:
    """Today's trainings of the groups the user may see, the user's own first, and the
    user's own private trainings."""
    t = get_translator(settings.default_locale)
    svc = TodayService(db, ctx, perms)
    fields = TrainingOut.model_fields
    return DayOut(
        day=ctx.today(),
        trainings=[
            TrainingOut.model_validate({k: getattr(item, k) for k in fields})
            for item in svc.trainings()
        ],
        extra=[
            ExtraOut(
                key=x.training.key,
                time=x.training.time,
                end=x.training.end,
                label=t.gettext(x.training.label_key),
                note=x.training.note,
                status=x.training.status,
                href=x.training.href,
                athletes=[
                    PersonOut(id=r.athlete.id, name=r.athlete.full_name, flags=flags_out(r.flags))
                    for r in x.rows
                ],
                others=x.training.others,
            )
            for x in svc.extras(t)
        ],
    )


@api.get("/training", response_model=SheetOut)
def api_training(
    source: str, time: str, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> SheetOut:
    """One training of today: its athletes, their marks and badges. A badge the user has
    no right to see is absent."""
    t = get_translator(settings.default_locale)
    svc = TodayService(db, ctx, perms)
    return _sheet_out(svc, svc.sheet(source, time, t), t)


@api.post("/marks", response_model=SheetOut)
def api_mark(
    body: MarkIn, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> SheetOut:
    """Mark one athlete, or take the mark back (``status`` null); the other marks of the
    training stay as they are."""
    t = get_translator(settings.default_locale)
    svc = TodayService(db, ctx, perms)
    status = body.status.value if body.status else UNMARK
    if not svc.mark(body.source, body.time, body.athlete_id, status, body.day, body.shown):
        raise ValidationFailed({"was": STALE})
    db.commit()
    return _sheet_out(svc, svc.sheet(body.source, body.time, t), t)


@api.post("/rest", response_model=SheetOut)
def api_rest(
    body: RestIn, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> SheetOut:
    """Give everybody who has no mark yet the same one. ``skipped``: those left without a
    mark for the coach to decide (a notice of absence; for `present` also whoever may not
    train now). ``excused``: those who may not train and got `excused`, not `absent`."""
    t = get_translator(settings.default_locale)
    svc = TodayService(db, ctx, perms)
    rest = svc.mark_rest(body.source, body.time, body.status.value, body.day, t, body.twice)
    db.commit()
    return _sheet_out(svc, svc.sheet(body.source, body.time, t), t, rest)


@api.post("/scan", response_model=ScanOut)
def api_scan(
    body: ScanIn, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> dict[str, Any]:
    """The QR code of an athlete's card, read by the coach's phone at this training."""
    t = get_translator(settings.default_locale)
    svc = TodayService(db, ctx, perms)
    try:
        result, name = svc.scan(body.source, body.time, body.code, body.day)
    except ValidationFailed as exc:
        db.rollback()
        message = t.gettext(next(iter(exc.errors.values())))
        return {
            "result": "refused",
            "tone": "error",
            "name": "",
            "message": message,
        }
    db.commit()
    return {
        "result": result,
        "tone": SCAN_TONES[result],
        "name": name,
        "message": t.gettext(f"today.scan.{result}"),
    }

"""``/today``: the trainings of the day, the marks of one training, the coach's scanner;
the same under ``/api/v1/today``."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Form
from fastapi.responses import Response

from app.core.auth.deps import ClubCtx, DbSession, Perms, SettingsDep
from app.core.errors import ValidationFailed
from app.core.i18n import Translator, get_translator
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied
from app.core.web.templating import Page, PageDep, redirect
from app.modules.attendance.models import MarkStatus
from app.modules.attendance.service import ATTENDANCE, parse_date
from app.modules.today.schemas import (
    ActionOut,
    AthleteOut,
    ClosedOut,
    DayOut,
    ExtraOut,
    FlagOut,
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
    Row,
    Sheet,
    TodayService,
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


def training_href(source: str, time: str, page: str = "training") -> str:
    return f"{PATH}/{page}?{urlencode({'source': source, 'time': time})}"


# ---- web ------------------------------------------------------------------------------


@web.get(PATH)
def today_page(page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms) -> Response:
    svc = TodayService(db, ctx, perms)
    trainings = svc.trainings()
    # The coach's own ones in the order of the day, the private among those of the groups.
    mine = [(t.time, t, None) for t in trainings if t.own]
    mine += [(x.training.time, x.training, x) for x in svc.extras(page.t)]
    return page.render(
        "today/index.html",
        mine=[(t, x) for _time, t, x in sorted(mine, key=lambda m: m[0])],
        others=[(t, None) for t in trainings if not t.own],
        href=training_href,
        live={(t.source, t.time) for t in trainings if t.closed is None},
        has_trainings=svc.has_trainings(),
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
    return page.render(
        "today/training.html",
        sheet=sheet,
        actions=svc.actions(sheet),
        scan_href=training_href(source, time, "scan"),
    )


def _day(raw: str) -> date | None:
    """The day the page was opened on. Something unreadable is not "not given"."""
    day = parse_date(raw)
    if raw and day is None:
        raise ValidationFailed({"day": "today.error.day"})
    return day


def _refused(page: Page, db: DbSession, exc: ValidationFailed) -> Response:
    db.rollback()
    key = next(iter(exc.errors.values()))
    if page.is_htmx:
        return page.toast(Response(status_code=204), key, "error")
    return redirect(PATH, flash=("error", key))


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
) -> Response:
    svc = TodayService(db, ctx, perms)
    try:
        svc.mark(source, time, athlete_id, status, _day(day))
    except ValidationFailed as exc:
        return _refused(page, db, exc)
    db.commit()
    if not page.is_htmx:
        return redirect(f"{training_href(source, time)}#a-{athlete_id}")
    sheet = svc.sheet(source, time, page.t)
    return page.render("today/_row.html", sheet=sheet, row=sheet.row(athlete_id))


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
) -> Response:
    try:
        TodayService(db, ctx, perms).mark_rest(source, time, status, _day(day))
    except ValidationFailed as exc:
        return _refused(page, db, exc)
    db.commit()
    return redirect(training_href(source, time), flash=("success", "today.flash.rest"))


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


def _flags_out(row: Row) -> list[FlagOut]:
    return [FlagOut(label=f.label, color=f.color, title=f.title, icon=f.icon) for f in row.flags]


def _sheet_out(svc: TodayService, sheet: Sheet, t: Translator) -> SheetOut:
    return SheetOut(
        source=sheet.training.source,
        time=sheet.training.time,
        label=sheet.training.label,
        day=sheet.day,
        session_id=sheet.session.id if sheet.session else None,
        can_mark=sheet.can_mark,
        closed=ClosedOut.model_validate(sheet.training.closed) if sheet.training.closed else None,
        present=sheet.present,
        unmarked=sheet.unmarked,
        athletes=[
            AthleteOut(
                id=r.athlete.id,
                name=r.athlete.full_name,
                status=MarkStatus(r.status) if r.status else None,
                flags=_flags_out(r),
            )
            for r in sheet.rows
        ],
        actions=[
            ActionOut(key=a.key, label=t.gettext(a.label_key), href=a.href)
            for a in svc.actions(sheet)
        ],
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
                    PersonOut(id=r.athlete.id, name=r.athlete.full_name, flags=_flags_out(r))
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
    """Mark one athlete; the other marks of the training stay as they are."""
    t = get_translator(settings.default_locale)
    svc = TodayService(db, ctx, perms)
    svc.mark(body.source, body.time, body.athlete_id, body.status.value, body.day)
    db.commit()
    return _sheet_out(svc, svc.sheet(body.source, body.time, t), t)


@api.post("/rest", response_model=SheetOut)
def api_rest(
    body: RestIn, db: DbSession, ctx: ClubCtx, perms: Perms, settings: SettingsDep
) -> SheetOut:
    """Give everybody who has no mark yet the same one."""
    t = get_translator(settings.default_locale)
    svc = TodayService(db, ctx, perms)
    svc.mark_rest(body.source, body.time, body.status.value, body.day)
    db.commit()
    return _sheet_out(svc, svc.sheet(body.source, body.time, t), t)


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

"""Routes of the monthly summary: the page, «Надіслати зараз» and the JSON API."""

from __future__ import annotations

from datetime import date

from fastapi import Form
from fastapi.responses import Response

from app.core.auth.deps import ClubCtx, DbSession, SettingsDep
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.rbac.service import PermissionService
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.summary import delivery
from app.modules.summary.schemas import SectionOut, SendOut, SummaryOut
from app.modules.summary.service import (
    BadMonth,
    Summary,
    SummaryService,
    add_months,
    default_month,
    month_key,
    offered_months,
    parse_month,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["summary"])

BAD_MONTH = "summary.error.month"


def _month_or_422(raw: str, today: date) -> date:
    try:
        return parse_month(raw, today)
    except BadMonth:
        raise ValidationFailed({"month": BAD_MONTH}) from None


def _out(summary: Summary, t: Translator) -> SummaryOut:
    return SummaryOut(
        month=month_key(summary.month),
        previous=month_key(summary.previous),
        empty=summary.empty,
        sections=[
            SectionOut(key=s.key, title=t.gettext(s.title_key), data=s.data)
            for s in summary.sections
        ],
    )


# ---- web ----------------------------------------------------------------------------------


@web.get("/summary")
def summary_page(page: PageDep, db: DbSession, ctx: ClubCtx, month: str = "") -> Response:
    svc = SummaryService(db, ctx)
    svc.require_read()
    today = page.today()
    try:
        first = parse_month(month, today)
    except BadMonth:
        first = default_month(today)
    months = offered_months(today)
    data = svc.build(first)
    return page.render(
        "summary/page.html",
        s=data,
        month=month_key(first),
        months=[(month_key(m), delivery.month_label(page.t, m)) for m in months],
        prev=month_key(add_months(first, -1)) if first > months[-1] else "",
        next=month_key(add_months(first, 1)) if first < months[0] else "",
        label=delivery.month_label(page.t, first),
        previous_label=delivery.month_label(page.t, data.previous),
        can_send=ctx.actor.is_admin,
    )


@web.post("/summary/send")
def summary_send(
    db: DbSession, ctx: ClubCtx, settings: SettingsDep, month: str = Form("")
) -> Response:
    PermissionService(db, ctx.actor).require_admin()
    try:
        first = parse_month(month, ctx.today())
    except BadMonth:
        first = default_month(ctx.today())
    result = delivery.send_now(db, settings, ctx, first)
    key = "summary.sent" if result.sent else "summary.sent_none"
    level = "success" if result.sent else "warning"
    return redirect(f"/summary?month={month_key(first)}", flash=(level, key))


# ---- API ----------------------------------------------------------------------------------


def _build(db: DbSession, ctx: ClubContext, month: str) -> Summary:
    svc = SummaryService(db, ctx)
    svc.require_read()
    return svc.build(_month_or_422(month, ctx.today()))


@api.get("/summary", response_model=SummaryOut)
def api_summary(page: PageDep, db: DbSession, ctx: ClubCtx, month: str = "") -> SummaryOut:
    """The month's summary as on the page: ``month`` is ``YYYY-MM`` (default: the
    previous full month in the club's time zone; the current month and the 24 before it
    are offered). Every figure is limited to what the caller may see."""
    return _out(_build(db, ctx, month), page.t)


@api.post("/summary/send", response_model=SendOut)
def api_send(db: DbSession, ctx: ClubCtx, settings: SettingsDep, month: str = "") -> SendOut:
    """Administrators: send the month's summary to the recipients of the club option
    now (e-mail through the club's mail, Telegram through the notifications), whether or
    not the letter of the 1st went. Recorded in the change log."""
    PermissionService(db, ctx.actor).require_admin()
    first = _month_or_422(month, ctx.today())
    result = delivery.send_now(db, settings, ctx, first)
    return SendOut(
        month=month_key(first),
        letters=len(result.letters),
        emails=result.emails,
        telegram=result.telegrams,
    )

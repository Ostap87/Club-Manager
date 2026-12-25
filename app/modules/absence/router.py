"""Absence notices: the cabinet's pages ("/my/absence"), the staff's pages ("/absences")
and the API of both."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.clock import club_local_now
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.filters import QUICK, Field, Option
from app.core.i18n import Translator
from app.core.models import Role
from app.core.names import sort_key
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.absence.schemas import AbsenceIn, AbsenceOut, ComingOut, StaffAbsenceOut
from app.modules.absence.service import (
    AHEAD_DAYS,
    MAX_DAYS,
    NOTE_MAX,
    REASONS,
    CabinetAbsence,
    Said,
    StaffAbsence,
    StaffRow,
    coming,
)
from app.modules.athletes.extensions import PortalAction, PortalTraining
from app.modules.athletes.filters import people_bar
from app.modules.athletes.models import Athlete
from app.modules.groups.service import sheet_href
from app.modules.portal.pages import choose
from app.modules.portal.service import PortalService, cabinets_on

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["absence"])

CARD_ROWS = 3  # trainings on the card; the page lists them all


def _cabinets_open(db: DbSession, ctx: ClubCtx) -> None:
    if not cabinets_on(db, ctx.club_id):
        raise HTTPException(status_code=404)


CABINET = [Depends(_cabinets_open)]


# ---- the cabinet ----------------------------------------------------------------------


def portal_card(
    session: Session, club_id: str, athlete: Athlete, _today: date
) -> dict[str, Any] | None:
    """The nearest trainings with "I will not come"; no card without any."""
    now = club_local_now(session, club_id)
    rows = coming(session, club_id, athlete, now)
    if not rows:
        return None
    return {
        "athlete": athlete,
        "rows": rows[:CARD_ROWS],
        "more": len(rows) - CARD_ROWS,
        "today": now.date(),
    }


def training_action(
    _athlete: Athlete, card: dict[str, Any], training: PortalTraining, t: Translator
) -> PortalAction | None:
    """ "I will not come" beside the next training on the first page of the cabinet."""
    row = next((c for c in card["rows"] if c.key == training.key), None)
    if row is None:  # of no group, or it has begun
        return None
    if row.notice is not None:
        return PortalAction(
            t.gettext("absence.told"), "/my/absence", t.gettext("absence.withdraw"), done=True
        )
    when = f"{training.day:%d.%m}, {training.starts_at}"
    return PortalAction(
        t.gettext("absence.skip"),
        f"/my/absence/new?t={row.key}",
        t.gettext("absence.skip_label", when=when),
    )


def card_out(card: dict[str, Any]) -> dict[str, Any]:
    return {
        "trainings": [
            {
                "key": c.key,
                "group": c.group.name,
                "day": c.training.day.isoformat(),
                "starts_at": c.training.starts_at,
                "ends_at": c.training.ends_at,
                "told": c.notice is not None,
            }
            for c in card["rows"]
        ]
    }


@web.get("/my/absence", dependencies=CABINET)
def my_absence(page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "") -> Response:
    if ctx.actor.role != Role.ATHLETE:
        return redirect("/absences")
    mine = PortalService(db, ctx).mine(ctx.today())
    current = choose(page, mine, a)
    if current is None:
        return redirect("/my")
    svc = CabinetAbsence(db, ctx)
    return page.render(
        "absence/my.html",
        mine=mine,
        athlete=current.athlete,
        rows=svc.coming(current.athlete),
        notices=svc.active(current.athlete),
        in_group=svc.in_group(current.athlete),
        today=ctx.today(),
    )


def _form(
    page: Any,
    svc: CabinetAbsence,
    athlete: Athlete,
    key: str,
    *,
    errors: dict[str, str] | None = None,
    values: dict[str, str] | None = None,
) -> Response:
    today = svc.ctx.today()
    training = next((c for c in svc.coming(athlete) if c.key == key), None) if key else None
    if key and (training is None or (training.notice is not None and not errors)):
        # It has begun, was cancelled, or somebody of the family has said it already.
        told = training is not None
        return redirect(
            f"/my/absence?a={athlete.id}",
            flash=("info", "absence.error.told" if told else "absence.error.training"),
        )
    return page.render(  # type: ignore[no-any-return]
        "absence/form.html",
        status_code=422 if errors else 200,
        athlete=athlete,
        training=training,
        key=key,
        reasons=REASONS,
        note_max=NOTE_MAX,
        today=today,
        latest=today + timedelta(days=MAX_DAYS),
        errors=errors or {},
        v=values or {},
    )


@web.get("/my/absence/new", dependencies=CABINET)
def my_absence_form(
    page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "", t: str = ""
) -> Response:
    if ctx.actor.role != Role.ATHLETE:
        return redirect("/absences")
    athlete = PortalService(db, ctx).my_athlete(a, ctx.today()).athlete
    return _form(page, CabinetAbsence(db, ctx), athlete, t)


@web.post("/my/absence/new", dependencies=CABINET)
async def my_absence_send(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, a: str = "", t: str = ""
) -> Response:
    athlete = PortalService(db, ctx).my_athlete(a, ctx.today()).athlete
    athlete_id = athlete.id
    svc = CabinetAbsence(db, ctx)
    form = await request.form()
    v = {k: str(form.get(k) or "") for k in ("reason", "note", "first_on", "last_on")}
    try:
        if t:
            svc.skip(athlete, t, v["reason"], v["note"])
        else:
            svc.skip_days(athlete, v["first_on"], v["last_on"], v["reason"], v["note"])
    except ValidationFailed as exc:
        db.rollback()
        return _form(page, svc, athlete, t, errors=exc.errors, values=v)
    db.commit()
    return redirect(f"/my/absence?a={athlete_id}", flash=("success", "absence.flash.sent"))


@web.post("/my/absence/{notice_id}/withdraw", dependencies=CABINET)
def my_absence_withdraw(notice_id: str, db: DbSession, ctx: ClubCtx, a: str = "") -> Response:
    athlete = PortalService(db, ctx).my_athlete(a, ctx.today()).athlete
    url = f"/my/absence?a={athlete.id}"
    try:
        CabinetAbsence(db, ctx).withdraw(athlete, notice_id)
    except ValidationFailed as exc:
        db.rollback()
        return redirect(url, flash=("error", exc.errors["_"]))
    db.commit()
    return redirect(url, flash=("success", "absence.flash.withdrawn"))


# ---- the staff ------------------------------------------------------------------------


@web.get("/absences")
def staff_absences(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = StaffAbsence(db, ctx)
    svc.require()
    today, rows = ctx.today(), svc.upcoming()
    text = page.t.gettext
    fields = []
    groups = {g.id: g for r in rows for g in r.groups}
    if len(groups) > 1:
        named = sorted(groups.values(), key=lambda g: (sort_key(g.name), g.id))
        options = tuple(Option(g.id, g.name) for g in named)
        fields.append(Field("group", text("absence.staff.group"), "choice", options, place=QUICK))
    near = {today: "absence.today", today + timedelta(days=1): "absence.tomorrow"}
    coming_days = (today + timedelta(days=n) for n in range(AHEAD_DAYS + 1))
    if days := [d for d in coming_days if any(r.first_on <= d <= r.last_on for r in rows)]:
        options = tuple(
            Option(d.isoformat(), text(near[d]) if d in near else d.strftime("%d.%m.%Y"))
            for d in days
        )
        fields.append(Field("day", text("absence.staff.day"), "choice", options, place=QUICK))
    people = people_bar(
        db, ctx, perms, page.t, request, "absences", "/absences", fields, filters_of_people=False
    )
    bar = people.bar
    named_ids = set(db.scalars(people.ids)) if people.ids is not None else None
    on = date.fromisoformat(bar.one("day")) if bar.one("day") else None
    group = bar.one("group")
    rows = [
        r
        for r in rows
        if (named_ids is None or r.athlete.id in named_ids)
        and (on is None or r.first_on <= on <= r.last_on)
        and (not group or group in {g.id for g in r.groups})
    ]
    pager = people.paginate(rows)
    return page.render("absence/staff.html", bar=bar, pager=pager, rows=pager.rows, today=today)


@web.get("/absences/{notice_id}")
def staff_absence(notice_id: str, page: PageDep, db: DbSession, ctx: ClubCtx) -> Response:
    svc = StaffAbsence(db, ctx)
    svc.require()
    return page.render(
        "absence/detail.html", row=svc.get(notice_id), today=ctx.today(), sheet_href=sheet_href
    )


def home_today(session: Session, ctx: ClubContext) -> list[tuple[str, str | None]]:
    """Who said they will not come today, in the groups whose sheet the viewer opens."""
    return [(a.short_name, "/absences") for a in StaffAbsence(session, ctx).missing_on(ctx.today())]


# ---- API ------------------------------------------------------------------------------


def _out(s: Said) -> AbsenceOut:
    n = s.notice
    return AbsenceOut(
        id=n.id,
        athlete_id=n.athlete_id,
        group_id=n.group_id,
        first_on=s.first_on,
        last_on=s.last_on,
        starts_at=s.starts_at,
        reason=n.reason,
        note=n.note,
        author_name=n.author_name,
        created_at=n.created_at,
        withdrawn_at=n.withdrawn_at,
    )


def _staff_out(r: StaffRow) -> StaffAbsenceOut:
    out = StaffAbsenceOut(
        **_out(r).model_dump(),
        athlete_name=r.athlete.full_name,
        groups=[g.name for g in r.groups],
        held=r.notice.days or r.training is not None,
    )
    if out.withdrawn_at is not None:  # nobody needs to know why any more
        out.reason = out.note = None
    return out


@api.get(
    "/my/athletes/{athlete_id}/trainings", response_model=list[ComingOut], dependencies=CABINET
)
def api_my_trainings(athlete_id: str, db: DbSession, ctx: ClubCtx) -> list[ComingOut]:
    """The trainings of today and the next two weeks that have not begun."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    return [
        ComingOut(
            key=c.key,
            group_id=c.group.id,
            group_name=c.group.name,
            day=c.training.day,
            starts_at=c.training.starts_at,
            ends_at=c.training.ends_at,
            place=c.training.place or None,
            notice_id=c.notice.id if c.notice is not None else None,
        )
        for c in CabinetAbsence(db, ctx).coming(athlete)
    ]


@api.get(
    "/my/athletes/{athlete_id}/absences", response_model=list[AbsenceOut], dependencies=CABINET
)
def api_my_absences(athlete_id: str, db: DbSession, ctx: ClubCtx) -> list[AbsenceOut]:
    """The notices that can still be taken back."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    return [_out(n) for n in CabinetAbsence(db, ctx).active(athlete)]


@api.post(
    "/my/athletes/{athlete_id}/absences",
    response_model=AbsenceOut,
    status_code=201,
    dependencies=CABINET,
)
def api_my_absence_send(
    athlete_id: str, body: AbsenceIn, db: DbSession, ctx: ClubCtx
) -> AbsenceOut:
    """Say that the athlete will not come. The coach reads it by the name on the marking
    sheet; nobody is marked by it."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    svc = CabinetAbsence(db, ctx)
    if body.training:
        notice = svc.skip(athlete, body.training, body.reason, body.note)
    else:
        notice = svc.skip_days(athlete, body.first_on, body.last_on, body.reason, body.note)
    db.commit()
    return _out(svc.said(notice))


@api.post(
    "/my/athletes/{athlete_id}/absences/{notice_id}/withdraw",
    response_model=AbsenceOut,
    dependencies=CABINET,
)
def api_my_absence_withdraw(
    athlete_id: str, notice_id: str, db: DbSession, ctx: ClubCtx
) -> AbsenceOut:
    """Take the notice back, until its last training begins."""
    athlete = PortalService(db, ctx).my_athlete(athlete_id, ctx.today()).athlete
    svc = CabinetAbsence(db, ctx)
    notice = svc.withdraw(athlete, notice_id)
    db.commit()
    return _out(svc.said(notice))


@api.get("/absences", response_model=list[StaffAbsenceOut])
def api_absences(db: DbSession, ctx: ClubCtx) -> list[StaffAbsenceOut]:
    """The notices of today and the next two weeks in the groups whose marking sheet the
    caller may open."""
    svc = StaffAbsence(db, ctx)
    svc.require()
    return [_staff_out(r) for r in svc.upcoming()]


@api.get("/absences/{notice_id}", response_model=StaffAbsenceOut)
def api_absence(notice_id: str, db: DbSession, ctx: ClubCtx) -> StaffAbsenceOut:
    svc = StaffAbsence(db, ctx)
    svc.require()
    return _staff_out(svc.get(notice_id))

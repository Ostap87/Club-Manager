"""Private trainings: the list, a training with its form and quick statuses, the block of
the athlete profile and ``/api/v1/private-trainings``."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import date
from typing import Any

from fastapi import Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.auth.deps import AdminActor, ClubCtx, DbSession, Perms
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.filters import QUICK, Field, Option
from app.core.web.release import APIRouter
from app.core.web.templating import Page, PageDep, redirect
from app.modules.athletes.filters import people_bar
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.membership.trainings import CHARGED, OVER
from app.modules.private_training.models import PrivateTraining, TrainingStatus
from app.modules.private_training.schemas import (
    ChargeState,
    ParticipantOut,
    PrivateTrainingIn,
    PrivateTrainingOut,
    PrivateTrainingPatch,
)
from app.modules.private_training.service import (
    DEFAULT_LENGTH,
    MAX_LENGTH,
    MIN_LENGTH,
    NOTE_MAX,
    PATH,
    PLACE_MAX,
    PRIVATE,
    STATUS_TONE,
    STATUSES,
    Participant,
    PrivateTrainingService,
    TrainingFilter,
    TrainingRow,
)

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["private-trainings"])

FORM_FIELDS = (
    "discipline_id",
    "held_on",
    "starts_at",
    "duration_min",
    "place",
    "note",
    "status",
)


# ---- web ----------------------------------------------------------------------------------


def _shared(svc: PrivateTrainingService) -> dict[str, Any]:
    return {
        "tones": STATUS_TONE,
        "today": svc.ctx.today(),
        "can_update": svc.perms.can(f"{PRIVATE}.update"),
        "is_admin": svc.ctx.actor.is_admin,
        "memberships_on": svc.memberships_on(),
        "can_open_athlete": svc.perms.can("athlete.core.read"),
    }


@web.get(PATH)
def list_page(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = PrivateTrainingService(db, ctx, perms)
    text = page.t.gettext
    statuses = tuple(Option(s, text(f"private_training.status.{s}")) for s in STATUSES)
    fields = [
        Field("status", text("private_training.field.status"), "choice", statuses, place=QUICK),
        Field(
            "dates",
            text("private_training.filter.dates"),
            "dates",
            place="training",
            ends=("from", "to"),
            chip="{value}",
        ),
    ]
    if coaches := tuple(Option(u.id, u.display_name) for u in svc.filter_coaches()):
        label = text("private_training.field.coach")
        fields.insert(1, Field("coach", label, "choice", coaches, place=QUICK))
    people = people_bar(
        db, ctx, perms, page.t, request, "private", PATH, fields, filters_of_people=False
    )
    bar = people.bar
    first, last = bar.days("dates")
    asked = {
        "from": first.isoformat() if first else "",
        "to": last.isoformat() if last else "",
        "status": bar.one("status"),
        "coach": bar.one("coach"),
    }
    f = replace(TrainingFilter.parse(asked, ctx.today()), athletes=people.ids)
    # Whoever is looked for by name is looked for among all trainings, not in these weeks.
    all_time = bool(bar.q) and not (first or last)
    if all_time:
        f = replace(f, date_from=date.min, date_to=date.max)
    elif first or last:  # one end alone leaves the other open
        f = replace(f, date_from=first or date.min, date_to=last or date.max)
    pager = people.paginate(svc.ids(f))
    return page.render(
        "private_training/list.html",
        bar=bar,
        pager=pager,
        rows=svc.of_ids(pager.rows),
        f=f,
        all_time=all_time,
        open_end=bool(first) != bool(last),
        can_create=perms.can(f"{PRIVATE}.create"),
        **_shared(svc),
    )


def _form_page(
    page: Page,
    svc: PrivateTrainingService,
    values: Mapping[str, Any],
    training: PrivateTraining | None = None,
    errors: dict[str, str] | None = None,
) -> Response:
    row = svc.view([training])[0] if training is not None else None
    return page.render(
        "private_training/form.html",
        status_code=422 if errors else 200,
        v=values,
        errors=errors or {},
        r=row,
        athletes=svc.athletes(training),
        coaches=svc.coaches(training) if svc.ctx.actor.is_admin else [],
        coach_hidden=svc.coach_hidden(training),
        is_admin_form=svc.ctx.actor.is_admin,
        disciplines=svc.disciplines(training),
        statuses=STATUSES,
        limits={"place": PLACE_MAX, "note": NOTE_MAX, "min": MIN_LENGTH, "max": MAX_LENGTH},
    )


async def _submitted(request: Request, admin: bool) -> dict[str, Any]:
    form = await request.form()
    values: dict[str, Any] = {k: str(form.get(k) or "") for k in FORM_FIELDS}
    values["athlete_ids"] = [str(x) for x in form.getlist("athlete_id")]
    if admin:
        values["coach_user_id"] = str(form.get("coach_user_id") or "")
    return values


@web.get(f"{PATH}/new")
def new_page(
    page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms, athlete: str = ""
) -> Response:
    perms.require(f"{PRIVATE}.create")
    values = {
        "coach_user_id": ctx.actor.user_id,
        "held_on": ctx.today().isoformat(),
        "duration_min": DEFAULT_LENGTH,
        "status": TrainingStatus.PLANNED.value,
        "athlete_ids": [athlete[:26]] if athlete else [],
    }
    return _form_page(page, PrivateTrainingService(db, ctx, perms), values)


@web.post(f"{PATH}/new")
async def create(
    request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{PRIVATE}.create")
    values = await _submitted(request, ctx.actor.is_admin)
    svc = PrivateTrainingService(db, ctx, perms)
    try:
        training = svc.create(values)
    except ValidationFailed as exc:
        db.rollback()
        return _form_page(page, svc, values, errors=exc.errors)
    db.commit()
    return redirect(f"{PATH}/{training.id}", flash=("success", "private_training.flash.created"))


@web.get(PATH + "/{training_id}")
def detail_page(
    training_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    svc = PrivateTrainingService(db, ctx, perms)
    return page.render("private_training/detail.html", r=svc.row(training_id), **_shared(svc))


@web.get(PATH + "/{training_id}/edit")
def edit_page(
    training_id: str, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{PRIVATE}.update")
    svc = PrivateTrainingService(db, ctx, perms)
    t = svc.get(training_id)
    values: dict[str, Any] = {k: getattr(t, k) or "" for k in FORM_FIELDS}
    values["held_on"] = t.held_on.isoformat()
    values["coach_user_id"] = t.coach_user_id or ""
    values["athlete_ids"] = svc.live_ids(t)
    return _form_page(page, svc, values, t)


@web.post(PATH + "/{training_id}/edit")
async def save(
    training_id: str, request: Request, page: PageDep, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{PRIVATE}.update")
    values = await _submitted(request, ctx.actor.is_admin)
    # The status has its own buttons: a form opened before somebody marked the training
    # held must not take that back.
    del values["status"]
    svc = PrivateTrainingService(db, ctx, perms)
    training = svc.get(training_id)
    try:
        svc.update(training, values)
    except ValidationFailed as exc:
        db.rollback()
        return _form_page(page, svc, values, svc.get(training_id), exc.errors)
    db.commit()
    return redirect(f"{PATH}/{training_id}", flash=("success", "private_training.flash.saved"))


@web.post(PATH + "/{training_id}/status")
async def set_status(
    training_id: str, request: Request, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{PRIVATE}.update")
    form = await request.form()
    raw = str(form.get("next") or "")
    # Only back to the list or to this training: never to an address from the outside.
    back = raw if raw == PATH or raw.startswith(f"{PATH}?") else f"{PATH}/{training_id}"
    svc = PrivateTrainingService(db, ctx, perms)
    try:
        # An empty status is no status here (a form that sends none changes nothing).
        svc.update(svc.get(training_id), {"status": str(form.get("status") or "") or "?"})
    except ValidationFailed as exc:
        db.rollback()
        return redirect(back, flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    return redirect(back, flash=("success", "private_training.flash.status"))


@web.post(PATH + "/{training_id}/delete")
def delete(training_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor) -> Response:
    svc = PrivateTrainingService(db, ctx)
    svc.delete(svc.get(training_id))
    db.commit()
    return redirect(PATH, flash=("success", "common.deleted"))


def profile_context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    svc = PrivateTrainingService(session, ctx)
    return {
        "rows": svc.of_athlete(athlete),
        "counts": svc.counts_of(athlete),
        "athlete": athlete,
        "tones": STATUS_TONE,
        "can_create": svc.perms.can(f"{PRIVATE}.create")
        and athlete.deleted_at is None
        and athlete.status != AthleteStatus.LEFT.value,
    }


# ---- API ----------------------------------------------------------------------------------


def _charge_state(p: Participant, r: TrainingRow) -> ChargeState | None:
    if r.training.status == TrainingStatus.CANCELLED.value:
        return "cancelled"
    if p.charge is None:
        return None
    if not r.charge_details and p.charge.state != CHARGED:
        return "not_charged"
    return p.charge.state  # type: ignore[return-value]


def _participant_out(p: Participant, r: TrainingRow) -> ParticipantOut:
    out = ParticipantOut(
        athlete_id=p.athlete.id, athlete_name=p.athlete.full_name, charge=_charge_state(p, r)
    )
    if p.charge is not None and r.charge_details:
        out.membership_id = p.charge.membership_id or None
        out.plan_name = p.charge.plan or None
        if p.charge.state in (CHARGED, OVER):
            out.sessions_left = p.charge.left
            out.sessions_total = p.charge.total
    return out


def _out(r: TrainingRow) -> PrivateTrainingOut:
    t = r.training
    return PrivateTrainingOut(
        id=t.id,
        coach_user_id=t.coach_user_id,
        coach_name=r.coach.display_name if r.coach else None,
        discipline_id=t.discipline_id,
        discipline_name=r.discipline or None,
        held_on=t.held_on,
        starts_at=t.starts_at,
        ends_at=r.ends_at,
        duration_min=t.duration_min,
        place=t.place,
        note=t.note,
        status=TrainingStatus(t.status),
        participants=[_participant_out(p, r) for p in r.participants],
        hidden_participants=r.hidden,
        deleted_participants=r.deleted,
        created_at=t.created_at,
    )


@api.get(PATH, response_model=list[PrivateTrainingOut])
def api_list(
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    date_from: str = "",
    date_to: str = "",
    status: str = "",
    coach_user_id: str = "",
) -> list[PrivateTrainingOut]:
    """The private trainings of a period (default: 30 days back and 30 ahead). Everybody
    but an administrator gets only the trainings they coach."""
    params = {"from": date_from, "to": date_to, "status": status, "coach": coach_user_id}
    f = TrainingFilter.parse(params, ctx.today())
    return [_out(r) for r in PrivateTrainingService(db, ctx, perms).rows(f)]


@api.post(PATH, response_model=PrivateTrainingOut, status_code=201)
def api_create(
    body: PrivateTrainingIn, db: DbSession, ctx: ClubCtx, perms: Perms
) -> PrivateTrainingOut:
    svc = PrivateTrainingService(db, ctx, perms)
    training = svc.create(body.model_dump(mode="json"))
    db.commit()
    return _out(svc.view([training])[0])


@api.get(PATH + "/{training_id}", response_model=PrivateTrainingOut)
def api_get(training_id: str, db: DbSession, ctx: ClubCtx, perms: Perms) -> PrivateTrainingOut:
    return _out(PrivateTrainingService(db, ctx, perms).row(training_id))


@api.patch(PATH + "/{training_id}", response_model=PrivateTrainingOut)
def api_update(
    training_id: str, body: PrivateTrainingPatch, db: DbSession, ctx: ClubCtx, perms: Perms
) -> PrivateTrainingOut:
    perms.require(f"{PRIVATE}.update")
    svc = PrivateTrainingService(db, ctx, perms)
    training = svc.get(training_id)
    # A null status or length means "leave it", not the default of a new training: a status
    # "planned" would give trainings back.
    raw = body.model_dump(mode="json", exclude_unset=True)
    for name in ("status", "duration_min"):
        if raw.get(name, "") is None:
            del raw[name]
    svc.update(training, raw)
    db.commit()
    return _out(svc.view([training])[0])


@api.delete(PATH + "/{training_id}", status_code=204)
def api_delete(training_id: str, db: DbSession, ctx: ClubCtx, _admin: AdminActor) -> Response:
    svc = PrivateTrainingService(db, ctx)
    svc.delete(svc.get(training_id))
    db.commit()
    return Response(status_code=204)

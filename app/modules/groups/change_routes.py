"""One training of the schedule ("/schedule/groups/<id>/trainings/<slot>/<date>"): its
change, the notice about it, and their API."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi import Request
from fastapi.responses import Response

from app.core.auth.deps import ClubCtx, DbSession, Perms
from app.core.errors import ValidationFailed
from app.core.models import User
from app.core.tenancy import NotFound
from app.core.web.release import APIRouter
from app.core.web.templating import PageDep, redirect
from app.modules.groups.changes import FIELDS, NOTICE_MAX, REASON_MAX, ChangeService, Target
from app.modules.groups.models import TrainingSessionChange
from app.modules.groups.schemas import (
    NoticeIn,
    NoticeOut,
    SessionChangeIn,
    SessionChangeOut,
)
from app.modules.groups.service import GROUP, PLACE_MAX, in_range
from app.modules.groups.sessions import KINDS

web = APIRouter(include_in_schema=False)
api = APIRouter(tags=["groups"])

PAGE = "/schedule/groups/{group_id}/trainings/{slot_id}/{day}"
API_PATH = "/groups/{group_id}/trainings/{slot_id}/{day}/change"
LIST_DAYS = 366  # the longest period the API lists at once


def _target(svc: ChangeService, group_id: str, slot_id: str, day: str) -> Target:
    try:
        return svc.target(group_id, slot_id, date.fromisoformat(day))
    except ValueError:
        raise NotFound(day) from None


def _url(target: Target) -> str:
    return f"/schedule/groups/{target.group.id}/trainings/{target.slot.id}/{target.day.isoformat()}"


def _values(target: Target) -> dict[str, Any]:
    """The form as the change has it; a new one starts from the plan."""
    slot, change = target.slot, target.change
    plan = {
        "kind": "",
        "new_date": target.day.isoformat(),
        "new_starts_at": slot.starts_at,
        "new_ends_at": slot.ends_at,
        "new_place": slot.place or "",
        "substitute_user_id": "",
        "reason": "",
    }
    if change is None:
        return plan
    own = {k: getattr(change, k) for k in FIELDS}
    if change.new_date is not None:
        own["new_date"] = change.new_date.isoformat()
        own["new_place"] = change.new_place or ""
    else:
        own["new_place"] = None
    return {k: v if own[k] is None else own[k] for k, v in plan.items()}


def _page(
    page: Any,
    svc: ChangeService,
    target: Target,
    *,
    values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
    notice_text: str | None = None,
) -> Response:
    errors = errors or {}
    people = svc.groups.people(
        [target.change.substitute_user_id if target.change is not None else None]
    )
    subject = target.subject
    hidden = svc.hidden_substitute(target.change)
    notice = svc.notice(target)
    sender = (
        svc.session.get(User, subject.notified_by)
        if notice is not None and notice.sent and subject is not None and subject.notified_by
        else None
    )
    choices = svc.groups.substitutes(target.group)
    own = people.get(target.change.substitute_user_id or "") if target.change is not None else None
    if own is not None and not hidden and own.id not in {u.id for u in choices}:
        choices.append(own)  # no longer works with the club: the choice stays as it is
    return page.render(  # type: ignore[no-any-return]
        "groups/training.html",
        status_code=422 if errors else 200,
        target=target,
        group=target.group,
        slot=target.slot,
        change=target.change,
        subject=subject,
        coach=svc.groups.coach_names([target.group]),
        people=people,
        kinds=KINDS,
        substitutes=choices,
        hidden_substitute=people.get(target.change.substitute_user_id or "")
        if hidden and target.change is not None
        else None,
        v=values or _values(target),
        errors=errors,
        notice=notice,
        notice_text=notice_text
        if notice_text is not None
        else (notice.text if notice is not None else ""),
        sender=sender if sender is not None and not sender.is_superadmin else None,
        reason_max=REASON_MAX,
        notice_max=NOTICE_MAX,
        place_max=PLACE_MAX,
        url=_url(target),
        day=target.day.isoformat(),
        can_write=svc.groups.can_write(),
    )


@web.get(PAGE)
def training_page(
    group_id: str,
    slot_id: str,
    day: str,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    svc = ChangeService(db, ctx, perms)
    return _page(page, svc, _target(svc, group_id, slot_id, day))


@web.post(PAGE)
async def training_change(
    group_id: str,
    slot_id: str,
    day: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    perms.require(f"{GROUP}.update")
    svc = ChangeService(db, ctx, perms)
    target = _target(svc, group_id, slot_id, day)
    form = await request.form()
    raw = {k: str(form.get(k) or "") for k in FIELDS}
    try:
        svc.save(target, raw)
    except ValidationFailed as exc:
        db.rollback()
        target = _target(svc, group_id, slot_id, day)
        return _page(page, svc, target, values=raw, errors=exc.errors)
    db.commit()
    return redirect(_url(target) + "#notice", flash=("success", "groups.flash.change_saved"))


@web.post(PAGE + "/withdraw")
def training_withdraw(
    group_id: str, slot_id: str, day: str, db: DbSession, ctx: ClubCtx, perms: Perms
) -> Response:
    perms.require(f"{GROUP}.update")
    svc = ChangeService(db, ctx, perms)
    target = _target(svc, group_id, slot_id, day)
    try:
        svc.withdraw(target)
    except ValidationFailed as exc:
        db.rollback()
        return redirect(_url(target), flash=("error", next(iter(exc.errors.values()))))
    db.commit()
    return redirect(_url(target), flash=("success", "groups.flash.change_withdrawn"))


@web.post(PAGE + "/notice")
async def training_notice(
    group_id: str,
    slot_id: str,
    day: str,
    request: Request,
    page: PageDep,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> Response:
    perms.require(f"{GROUP}.update")
    svc = ChangeService(db, ctx, perms)
    target = _target(svc, group_id, slot_id, day)
    form = await request.form()
    text = str(form.get("notice_text") or "")
    raw_version = str(form.get("version") or "")
    try:
        svc.send(target, text, int(raw_version) if raw_version.isdecimal() else 0)
    except ValidationFailed as exc:
        db.rollback()
        target = _target(svc, group_id, slot_id, day)
        notice = svc.notice(target)
        if notice is None or not notice.can_send:  # sent already, or there is nobody to tell
            return redirect(
                _url(target) + "#notice", flash=("error", next(iter(exc.errors.values())))
            )
        return _page(page, svc, target, errors=exc.errors, notice_text=text)
    db.commit()
    return redirect(_url(target) + "#notice", flash=("success", "groups.flash.notice_sent"))


# ---- API ------------------------------------------------------------------------------


def change_out(change: TrainingSessionChange) -> SessionChangeOut:
    return SessionChangeOut(
        id=change.id,
        group_id=change.group_id,
        slot_id=change.slot_id,
        held_on=change.held_on,
        kind=change.kind,
        new_date=change.new_date,
        new_starts_at=change.new_starts_at,
        new_ends_at=change.new_ends_at,
        new_place=change.new_place,
        substitute_user_id=change.substitute_user_id,
        reason=change.reason,
        withdrawn=change.withdrawn_at is not None,
        version=change.version,
        notified=change.notified_version == change.version,
        notified_at=change.notified_at,
    )


def _notice_out(svc: ChangeService, target: Target) -> NoticeOut:
    notice, change = svc.notice(target), target.subject
    if notice is None or change is None:
        raise NotFound(f"TrainingSessionChange {target.slot.id} {target.day}")
    return NoticeOut(
        change_id=change.id,
        version=change.version,
        text=notice.text,
        sent=notice.sent,
        can_send=notice.can_send,
        accounts=notice.reach.accounts if notice.reach else 0,
        telegram=notice.reach.telegram if notice.reach else 0,
        email=notice.reach.email if notice.reach else 0,
        quiet_until=notice.reach.quiet_until if notice.reach else None,
    )


@api.get("/groups/{group_id}/changes", response_model=list[SessionChangeOut])
def api_changes(
    group_id: str,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
    first: date | None = None,
    last: date | None = None,
) -> list[SessionChangeOut]:
    """The changes in force of single trainings of the group: those whose planned day or
    new date is from ``first`` (default: today) to ``last`` (default: 90 days later; a
    year at most)."""
    perms.require(f"{GROUP}.read")
    svc = ChangeService(db, ctx, perms)
    group = svc.groups.get(group_id)
    start = first or ctx.today()
    if not in_range(start):
        raise ValidationFailed({"first": "groups.error.date"})
    end = last or start + timedelta(days=90)
    if not start <= end <= start + timedelta(days=LIST_DAYS):
        raise ValidationFailed({"last": "groups.error.date"})
    return [change_out(c) for c in svc.list(group, start, end)]


@api.get(API_PATH, response_model=SessionChangeOut)
def api_change(
    group_id: str, slot_id: str, day: date, db: DbSession, ctx: ClubCtx, perms: Perms
) -> SessionChangeOut:
    """The change of the training the slot ``slot_id`` has on ``day`` (its planned day);
    404 when it takes place as planned."""
    svc = ChangeService(db, ctx, perms)
    target = svc.target(group_id, slot_id, day)
    if target.change is None:
        raise NotFound(f"TrainingSessionChange {slot_id} {day}")
    return change_out(target.change)


@api.put(API_PATH, response_model=SessionChangeOut)
def api_change_save(
    group_id: str,
    slot_id: str,
    day: date,
    body: SessionChangeIn,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> SessionChangeOut:
    """Cancel or move one training, or name a substitute; the weekly schedule stays. A
    training has one change: sending another replaces it. A training that is marked
    already cannot be cancelled or moved (422, ``groups.error.change_marked``). Nobody is
    told: see ``POST .../change/notice``."""
    perms.require(f"{GROUP}.update")
    svc = ChangeService(db, ctx, perms)
    change = svc.save(svc.target(group_id, slot_id, day), body.model_dump(mode="json"))
    db.commit()
    return change_out(change)


@api.post(API_PATH + "/withdraw", response_model=SessionChangeOut)
def api_change_withdraw(
    group_id: str, slot_id: str, day: date, db: DbSession, ctx: ClubCtx, perms: Perms
) -> SessionChangeOut:
    """Call the change off: the training is back as planned."""
    perms.require(f"{GROUP}.update")
    svc = ChangeService(db, ctx, perms)
    change = svc.withdraw(svc.target(group_id, slot_id, day))
    db.commit()
    return change_out(change)


@api.get(API_PATH + "/notice", response_model=NoticeOut)
def api_notice(
    group_id: str, slot_id: str, day: date, db: DbSession, ctx: ClubCtx, perms: Perms
) -> NoticeOut:
    """The notice about the change: the suggested text and how many cabinets it reaches.
    Nothing is sent. Also about a change that was withdrawn after the group was told."""
    perms.require(f"{GROUP}.update")
    svc = ChangeService(db, ctx, perms)
    return _notice_out(svc, svc.target(group_id, slot_id, day))


@api.post(API_PATH + "/notice", response_model=NoticeOut)
def api_notice_send(
    group_id: str,
    slot_id: str,
    day: date,
    body: NoticeIn,
    db: DbSession,
    ctx: ClubCtx,
    perms: Perms,
) -> NoticeOut:
    """Send the notice to the cabinets of the group's athletes and parents: in the
    application, and in Telegram and by e-mail for those who switched them on. Once per
    version of the change: a second call answers 422 (``groups.error.notice_sent``)."""
    perms.require(f"{GROUP}.update")
    svc = ChangeService(db, ctx, perms)
    target = svc.target(group_id, slot_id, day)
    reach = svc.send(target, body.text, body.version)
    db.commit()
    out = _notice_out(svc, target)
    return out.model_copy(
        update={
            "accounts": reach.accounts,
            "telegram": reach.telegram,
            "email": reach.email,
            "quiet_until": reach.quiet_until,
        }
    )

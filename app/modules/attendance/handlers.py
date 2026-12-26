"""Change-request handler: how proposed attendance edits are displayed and applied."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.changes.handlers import ChangeHandler
from app.core.context import ClubContext
from app.core.db import savepoint
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.models import ChangeRequest
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound
from app.modules.athletes.handlers import found_by_id
from app.modules.athletes.models import Athlete, Discipline, MemberClub
from app.modules.attendance.models import AttendanceSession
from app.modules.attendance.service import (
    ENTITY,
    SAME_TRAINING,
    AttendanceService,
    lock_marks,
    parse_time,
    snapshot,
)


def _service(session: Session, ctx: ClubContext) -> AttendanceService:
    return AttendanceService(session, ctx, PermissionService(session, ctx.actor))


class AttendanceChangeHandler(ChangeHandler):
    entity_type = ENTITY
    links = frozenset({"source", "marks"})
    label_key = "attendance.entity"

    def _session(
        self, session: Session, ctx: ClubContext, cr: ChangeRequest
    ) -> AttendanceSession | None:
        if not cr.entity_id:
            return None
        try:
            return _service(session, ctx).get(cr.entity_id, include_deleted=True)
        except NotFound:
            return None

    def title(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        return self.titles(session, ctx, [cr])[cr.id]

    def titles(
        self, session: Session, ctx: ClubContext, crs: Sequence[ChangeRequest]
    ) -> dict[str, str]:
        now = self.currents(session, ctx, crs)
        ids = {str((now[cr.id] or cr.payload).get("member_club_id") or "") for cr in crs}
        clubs = session.scalars(select(MemberClub).where(MemberClub.id.in_(ids - {""}))).all()
        named = {club.id: club.label for club in clubs}
        return {cr.id: self._named(now[cr.id] or cr.payload, named) for cr in crs}

    @staticmethod
    def _named(data: Mapping[str, Any], clubs: Mapping[str, str]) -> str:
        club = clubs.get(str(data.get("member_club_id") or ""), "—")
        try:
            day = date.fromisoformat(str(data.get("held_on"))).strftime("%d.%m.%Y")
        except ValueError:
            day = "—"
        return f"{club} · {day}"

    def current(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> dict[str, Any]:
        return self.currents(session, ctx, [cr])[cr.id]

    def currents(
        self, session: Session, ctx: ClubContext, crs: Sequence[ChangeRequest]
    ) -> dict[str, dict[str, Any]]:
        repo = _service(session, ctx).repo
        found = {s.id: s for s in found_by_id(repo, (cr.entity_id for cr in crs))}
        return {cr.id: snapshot(found.get(cr.entity_id or "")) for cr in crs}

    def field_label_key(self, field: str) -> str:
        return f"attendance.field.{field}"

    def format_value(
        self, session: Session, ctx: ClubContext, field: str, value: Any, t: Translator
    ) -> str:
        if value in (None, "", [], {}):
            return "—"
        if field == "held_on":
            try:
                return date.fromisoformat(str(value)).strftime("%d.%m.%Y")
            except ValueError:
                return str(value)
        if field == "member_club_id":
            club = session.get(MemberClub, str(value))
            return club.label if club else "?"
        if field == "discipline_id":
            d = session.get(Discipline, str(value))
            return d.name if d else "?"
        if field == "source":
            listed = _service(session, ctx).source_roster(str(value))  # its name today
            return listed.label if listed else "?"
        if field == "marks" and isinstance(value, dict):
            names = {
                a.id: a.short_name
                for a in session.scalars(select(Athlete).where(Athlete.id.in_(list(value))))
            }
            return "; ".join(
                f"{names.get(aid, '?')}: {t.gettext(f'attendance.status.{st}')}"
                for aid, st in sorted(value.items(), key=lambda kv: names.get(kv[0], ""))
            )
        return super().format_value(session, ctx, field, value, t)

    def apply(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        """Under the lock of the marks, like every other way to write a sheet: a coach
        may be marking the same training while the administrator approves."""
        svc = _service(session, ctx)
        today = ctx.today()
        raw: dict[str, Any] = dict(cr.payload)
        try:
            with savepoint(session):
                if cr.action == "create":
                    lock_marks(session, str(raw.get("member_club_id")))
                    # Someone may have recorded the same session meanwhile: merge into it.
                    existing = svc.find(
                        str(raw.get("member_club_id")),
                        date.fromisoformat(str(raw.get("held_on"))),
                        raw.get("discipline_id"),
                        parse_time(raw.get("start_time")),
                        raw.get("source"),
                    )
                    if existing is not None and not raw.get("note"):
                        raw.pop("note", None)  # nothing was written: the note there stays
                else:
                    existing = self._session(session, ctx, cr)
                    if existing is None or existing.deleted_at is not None:
                        raise NotFound(f"AttendanceSession {cr.entity_id}")
                    lock_marks(session, existing.member_club_id)
                    svc.reread(existing)
                data = svc.clean(raw, existing, today)
                return svc.apply(data, existing, by=cr.requested_by).id
        except IntegrityError:
            raise ValidationFailed({"_": SAME_TRAINING}) from None

    def url(self, cr: ChangeRequest) -> str | None:
        return f"/attendance/sessions/{cr.entity_id}" if cr.entity_id else None

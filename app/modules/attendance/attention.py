"""«Потребує уваги»: a training of a group that has two live sheets (``app/core/attention.py``).

The unique index lets no second sheet of a training be written. Sheets doubled before it
came (two requests at the same moment) were left as they are by the migration, marked
``twin``: every athlete present on both has used up two trainings of the membership.
Which marks are right is for a person to say, so the administrator is shown the
training until one sheet of it is left."""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import select
from sqlalchemy.orm import aliased

from app.core.attention import AttentionItem, AttentionQuery, AttentionSource
from app.modules.attendance.models import AttendanceSession
from app.modules.attendance.service import ATTENDANCE, AttendanceService, took_place


def twin_sheets(q: AttentionQuery) -> Iterator[AttentionItem]:
    """One item per training. A doubled sheet that says nothing (no mark, no note) counts
    nobody twice and is not shown."""
    marked = select(AttendanceSession.id).where(
        AttendanceSession.club_id == q.ctx.club_id,
        AttendanceSession.deleted_at.is_(None),
        AttendanceSession.twin.is_(True),
    )
    if q.session.scalar(marked.limit(1)) is None:  # nearly always: nothing more is read
        return
    twin = aliased(AttendanceSession)
    doubled = (
        select(twin.id)
        .where(
            twin.club_id == q.ctx.club_id,
            twin.deleted_at.is_(None),
            twin.twin.is_(True),
            twin.member_club_id == AttendanceSession.member_club_id,
            twin.source == AttendanceSession.source,
            twin.held_on == AttendanceSession.held_on,
            twin.start_time.is_not_distinct_from(AttendanceSession.start_time),
        )
        .exists()
    )
    sheets = q.session.scalars(
        select(AttendanceSession)
        .where(
            AttendanceSession.club_id == q.ctx.club_id,
            AttendanceSession.deleted_at.is_(None),
            AttendanceSession.source.is_not(None),
            took_place(),
            doubled,
        )
        .order_by(AttendanceSession.held_on.desc(), AttendanceSession.id)
    ).all()
    if not sheets:
        return
    trainings: dict[tuple[str, str, str, str], list[AttendanceSession]] = {}
    for s in sheets:
        hour = s.start_time.strftime("%H:%M") if s.start_time else ""
        key = (s.member_club_id, s.source or "", s.held_on.isoformat(), hour)
        trainings.setdefault(key, []).append(s)
    svc = AttendanceService(q.session, q.ctx, q.perms)
    clubs = {c.id: c.label for c in svc.clubs()}
    for (club_id, source, day, hour), found in trainings.items():
        if len(found) < 2:
            continue
        first = found[0]
        listed = svc.source_roster(source, first.held_on)
        name = listed.label if listed is not None else clubs.get(club_id, "")
        yield AttentionItem(
            key=":".join((club_id, source, day, hour)),
            occurrence=",".join(sorted(s.id for s in found)),
            title=q.t.gettext("attendance.attention.twins"),
            subject=" · ".join(p for p in (name, first.held_on.strftime("%d.%m.%Y"), hour) if p),
            detail=q.t.gettext("attendance.attention.twins.detail", count=len(found)),
            since=first.held_on,
            href=f"/attendance/sessions?club={club_id}&from={day}&to={day}",
            action_key="attendance.attention.twins.open",
        )


SOURCES = [
    AttentionSource(
        "attendance.twin_sheets",
        "attendance.attention.title",
        twin_sheets,
        icon="check",
        order=35,
        permissions=(ATTENDANCE,),
        # Only an administrator deletes a sheet.
        admin_right="admin.trash",
    )
]

"""What the attendance puts on «Потребує уваги» (``app/core/attention.py``).

**Who has stopped coming** (``absent.py`` counts): a row per athlete with a button that
leads to where one writes to the parents. The row says nothing of a membership, a freeze or
an illness: whoever reads the attendance may have no right to those. It names no phone
number either; the contacts are on the page behind the button.

**A training of a group that has two live sheets.** The unique index lets no second sheet of a
training be written. Sheets doubled before it came (two requests at the same moment) were left
as they are by the migration, marked ``twin``: every athlete present on both has used up two
trainings of the membership. Which marks are right is for a person to say, so the administrator
is shown the training until one sheet of it is left."""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import exists, select
from sqlalchemy.orm import aliased

from app.core.attention import DEFAULT_ACTION, AttentionItem, AttentionQuery, AttentionSource
from app.core.auth.service import sign
from app.core.config import get_settings
from app.core.ui import blocked_path
from app.modules.athletes.coach_contacts import staff_threads
from app.modules.athletes.domain import is_minor
from app.modules.athletes.extensions import Viewer
from app.modules.athletes.models import Athlete, AthleteParent, AthleteStatus
from app.modules.athletes.queries import scoped
from app.modules.athletes.service import CONTACTS, CORE
from app.modules.athletes.training import may_read_visits
from app.modules.attendance.absent import Missing, long_absent
from app.modules.attendance.models import AttendanceSession
from app.modules.attendance.options import missed_in_a_row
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


PARENT = "parent"


def absent(q: AttentionQuery) -> Iterator[AttentionItem]:
    """One item per athlete who missed the club's number of trainings in a row."""
    need = missed_in_a_row(q.session, q.ctx.club_id)
    who = scoped(
        select(Athlete.id).where(
            Athlete.club_id == q.ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status == AthleteStatus.ACTIVE.value,
        ),
        q.ctx,
    )
    viewer = Viewer(q.ctx, q.perms)
    missing = long_absent(q.session, q.ctx.club_id, who, need, q.today, viewer)
    found = {m.athlete_id: m for m in missing}
    if not found:
        return
    ids = sorted(found)
    secret = get_settings().resolved_secret_key()
    # The groups are of the member club of the athlete, whom the viewer sees.
    named = AttendanceService(q.session, q.ctx, q.perms).named_sources()
    private = may_read_visits(q.session, q.ctx, q.perms, private=True)
    threads = staff_threads(q.session, q.ctx, q.perms, ids)
    profile = q.perms.can_read(CORE) and not blocked_path(q.session, q.ctx.actor, "/athletes")
    contacts = profile and q.perms.can_read(CONTACTS)
    parent = exists().where(
        AthleteParent.athlete_id == Athlete.id, AthleteParent.deleted_at.is_(None)
    )
    for i in range(0, len(ids), 500):
        people = q.session.execute(
            select(Athlete.id, Athlete.last_name, Athlete.first_name, Athlete.birth_date, parent)
            .where(Athlete.id.in_(ids[i : i + 500]))
            .order_by(Athlete.sort_name, Athlete.id)
        )
        for athlete_id, last_name, first_name, born, has_parents in people:
            m = found[athlete_id]
            thread, readers = threads.get(athlete_id, ("", frozenset()))
            to_parents = is_minor(born, q.today) or PARENT in readers or (contacts and has_parents)
            action = f"attendance.attention.write.{'parents' if to_parents else 'athlete'}"
            if thread and (PARENT in readers or not to_parents):
                href = thread
            elif contacts:
                href = f"/athletes/{athlete_id}#{'parents' if to_parents else 'contacts'}"
            else:  # nothing to write by: the figures of the attendance, or no button
                href, action = f"/athletes/{athlete_id}" if profile else "", DEFAULT_ACTION
            groups = [name for source, name in m.groups if source.partition(":")[0] in named]
            # The coach checks the list before writing to anybody.
            silent = q.t.gettext("attendance.attention.silent", count=m.silent) if m.silent else ""
            yield AttentionItem(
                key=athlete_id,
                # The row of misses, not its length: one more is the same matter. Signed: the
                # fingerprint is sent to every reader, and a day is quickly guessed.
                occurrence=sign(secret, f"attendance.absent:{athlete_id}:{m.before}"),
                title=q.t.ngettext("attendance.attention.missed", m.missed),
                subject=f"{last_name} {first_name}",
                athlete_id=athlete_id,
                detail=" · ".join(p for p in (_last_visit(q, m, private), silent, *groups) if p),
                since=m.first,
                href=href,
                action_key=action,
                quiet=m.told,
            )


def _last_visit(q: AttentionQuery, m: Missing, private: bool) -> str:
    """When the athlete was last seen; nothing when it was at a private training this
    viewer is not told of (``athletes.training.private_visits``)."""
    day, visit = m.last_mark, m.last_private
    if visit is not None and (day is None or visit.on > day):
        own = visit.coach_user_id and visit.coach_user_id == q.ctx.actor.user_id
        if not (private and (q.ctx.actor.is_admin or own)):
            return ""
        day = visit.on
    if day is None:
        return q.t.gettext("attendance.attention.never")
    return q.t.gettext("attendance.attention.last", date=day.strftime("%d.%m.%Y"))


SOURCES = [
    AttentionSource(
        "attendance.absent",
        "attendance.attention.absent",
        absent,
        icon="user",
        order=34,
        permissions=(ATTENDANCE,),
    ),
    AttentionSource(
        "attendance.twin_sheets",
        "attendance.attention.title",
        twin_sheets,
        icon="check",
        order=35,
        permissions=(ATTENDANCE,),
        # Only an administrator deletes a sheet.
        admin_right="admin.trash",
    ),
]

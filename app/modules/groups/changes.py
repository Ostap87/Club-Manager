"""Changes of one training of the schedule: cancel it, move it, name a substitute, call
the change off, and tell the group (only when somebody confirms the text).

Who may: the write level of ``training.group``, for the groups the viewer sees
(``GroupService``). What a change does to the schedule, the attendance sheet, the QR
scan and the cabinets: ``app/modules/groups/sessions.py``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.audit.service import record
from app.core.config import get_settings
from app.core.context import ClubContext
from app.core.db import savepoint, utcnow
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.i18n import Translator, get_translator
from app.core.rbac.admin_rights import kept_hidden
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.modules.attendance.models import AttendanceSession
from app.modules.attendance.service import lock_marks, took_place
from app.modules.groups import sessions
from app.modules.groups.extensions import NoticeReach, notice_reach
from app.modules.groups.models import TrainingGroup, TrainingSessionChange, TrainingSlot
from app.modules.groups.service import (
    GROUP,
    PLACE_MAX,
    GroupService,
    in_range,
    parse_hhmm,
    source_of,
)
from app.modules.groups.sessions import (
    CANCELLED,
    KINDS,
    MOVED,
    SUBSTITUTE,
    Occurrence,
    SessionChanged,
    SessionNoticeSent,
)

REASON_MAX, NOTICE_MAX = 300, 1000
UPCOMING_DAYS = 14  # what the group page lists ahead
CHANGE_TABLE = "training_session_change"
FIELDS = (
    "kind",
    "new_date",
    "new_starts_at",
    "new_ends_at",
    "new_place",
    "substitute_user_id",
    "reason",
)


@dataclass(frozen=True)
class Target:
    """One training of the schedule, by its slot and its planned day."""

    group: TrainingGroup
    slot: TrainingSlot
    day: date
    change: TrainingSessionChange | None  # the one in force
    called_off: TrainingSessionChange | None = None  # withdrawn after the group was told

    @property
    def subject(self) -> TrainingSessionChange | None:
        """What the group can be told about."""
        return self.change or self.called_off


@dataclass(frozen=True)
class Notice:
    """The notice about a change, before or after it is sent."""

    text: str
    sent: bool  # the group was told about this version
    past: bool  # the training is over: nothing to tell
    reach: NoticeReach | None  # None: notices cannot be sent now

    @property
    def can_send(self) -> bool:
        return not self.sent and not self.past and bool(self.reach and self.reach.accounts)


def _translator() -> Translator:
    return get_translator(get_settings().default_locale)


def day_text(t: Translator, day: date) -> str:
    """«Пн 22.12» without the year: the trainings are near."""
    return f"{t.gettext(f'groups.weekday.short.{day.isoweekday()}')} {day.strftime('%d.%m')}"


def off_note(t: Translator, training: Occurrence) -> str:
    """Why a crossed-out training is off, in a few words."""
    change = training.change
    if change is None or not training.struck:
        return ""
    if change.kind == MOVED and change.new_date is not None:
        when = f"{day_text(t, change.new_date)}, {change.new_starts_at}"
        return t.gettext("groups.change.moved_to", when=when)
    if change.reason:
        return t.gettext("groups.change.cancelled_because", reason=change.reason)
    return t.gettext("groups.change.cancelled")


class _ChangeRepo(TenantRepository[TrainingSessionChange]):
    model = TrainingSessionChange


class ChangeService:
    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.groups = GroupService(session, ctx, perms)
        self.repo = _ChangeRepo(session, ctx)

    # ---- reading ------------------------------------------------------------------------

    def target(self, group_id: str, slot_id: str, day: date) -> Target:
        """The training, for a viewer who sees the group; ``NotFound`` when the schedule
        has none that day."""
        self.perms.require(f"{GROUP}.read")
        group = self.groups.get(group_id)
        slot = self.groups.slot_repo.get(slot_id)
        if (
            slot.group_id != group.id
            or not group.is_active
            or not in_range(day)
            or slot.weekday != day.isoweekday()
            or not slot.live_on(day)
        ):
            raise NotFound(f"Training {slot_id} {day}")
        rows = self.repo.list(
            self.repo.query()
            .where(TrainingSessionChange.slot_id == slot.id, TrainingSessionChange.held_on == day)
            .order_by(TrainingSessionChange.created_at.desc(), TrainingSessionChange.id.desc())
        )
        live = next((c for c in rows if c.withdrawn_at is None), None)
        # The group heard of a change that is called off now: it has to hear that too.
        # The last one it heard of, whatever was changed and called off silently since.
        heard = [c for c in rows if c.notified_at is not None] if live is None else []
        last = max(heard, key=lambda c: (c.notified_at, c.id), default=None)
        return Target(group, slot, day, live, last)

    def upcoming(self, group: TrainingGroup) -> list[Occurrence]:
        """The trainings of the next two weeks, and later ones that are changed."""
        today = self.ctx.today()
        if not group.is_active:
            return []
        changes = sessions.changes_of(self.session, self.ctx.club_id, [group.id], today, None)
        near = today + timedelta(days=UPCOMING_DAYS - 1)
        last = max([near, *(max(c.held_on, c.new_date or c.held_on) for c in changes)])
        slots = sessions.slots_of(self.session, self.ctx.club_id, [group.id])
        return [
            o
            for o in sessions.expand(slots, changes, today, last)
            if o.day <= near or o.change is not None
        ]

    def list(self, group: TrainingGroup, first: date, last: date) -> list[TrainingSessionChange]:
        self.perms.require(f"{GROUP}.read")
        return sessions.live_changes_of(self.session, self.ctx.club_id, group.id, first, last)

    def hidden_substitute(self, change: TrainingSessionChange | None) -> bool:
        """The substitute is somebody the viewer may not see: the form says so by keeping
        the choice empty, and an empty choice keeps the substitute."""
        user_id = change.substitute_user_id if change is not None else None
        return bool(user_id and kept_hidden(self.session, self.ctx.actor, [user_id]))

    # ---- writing ------------------------------------------------------------------------

    def save(self, target: Target, raw: Mapping[str, Any]) -> TrainingSessionChange:
        """Make the change of this training, or edit the one it has.

        A training that is marked is not cancelled or moved, and one that is cancelled
        is not marked: the two look at each other's records. So the change waits for
        whoever writes marks at the member club (``lock_marks``) before it looks for a
        sheet, and a mark that comes next finds the change."""
        self.perms.require(f"{GROUP}.update")
        with savepoint(self.session):
            lock_marks(self.session, target.group.member_club_id)
            data = self._clean(target, raw)
            change = target.change
            if change is None:
                change = TrainingSessionChange(
                    group_id=target.group.id, slot_id=target.slot.id, held_on=target.day, **data
                )
                try:
                    with savepoint(self.session):
                        self.repo.add(change)
                        self.session.flush()
                except IntegrityError:
                    # Somebody changed the same training at the same moment.
                    raise ValidationFailed({"kind": "groups.error.change_exists"}) from None
            else:
                if all(getattr(change, k) == v for k, v in data.items()):
                    return change
                self.repo.update(change, {**data, "version": change.version + 1})
                self.session.flush()
            self._publish(change)
        return change

    def withdraw(self, target: Target) -> TrainingSessionChange:
        """Call the change off: the training is back as the schedule has it."""
        self.perms.require(f"{GROUP}.update")
        change = target.change
        if change is None:
            raise NotFound(f"TrainingSessionChange {target.slot.id} {target.day}")
        planned = (target.day, target.slot.starts_at)
        with savepoint(self.session):
            lock_marks(self.session, target.group.member_club_id)  # as ``save`` does
            if self._key(target) != planned:
                # Also after a cancellation: another training may have been moved to the hour.
                self._refuse_marked(target, "_")
                if self._taken(target, *planned):
                    raise ValidationFailed({"_": "groups.error.change_time_taken"})
            self.repo.update(change, {"withdrawn_at": utcnow(), "version": change.version + 1})
            self.session.flush()
            self._publish(change)
        return change

    def _publish(self, change: TrainingSessionChange) -> None:
        bus.publish(
            self.session,
            SessionChanged(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                change_id=change.id,
                group_id=change.group_id,
                slot_id=change.slot_id,
                kind=change.kind,
                held_on=change.held_on,
                new_date=change.new_date,
                withdrawn=change.withdrawn_at is not None,
            ),
        )

    # ---- validation ---------------------------------------------------------------------

    def _clean(self, target: Target, raw: Mapping[str, Any]) -> dict[str, Any]:
        errors: dict[str, str] = {}
        data: dict[str, Any] = dict.fromkeys(FIELDS)
        kind = str(raw.get("kind") or "")
        if kind not in KINDS:
            raise ValidationFailed({"kind": "groups.error.change_kind"})
        data["kind"] = kind
        reason = " ".join(str(raw.get("reason") or "").split())
        if len(reason) > REASON_MAX:
            errors["reason"] = "groups.error.reason_long"
        elif kind == CANCELLED and not reason:
            errors["reason"] = "groups.error.reason"
        data["reason"] = reason or None
        if kind != CANCELLED:
            data["substitute_user_id"] = self._substitute(target, kind, raw, errors)
        if kind == MOVED:
            self._new_time(target, raw, data, errors)
        if errors:
            raise ValidationFailed(errors)
        before = self._key(target)
        after = (
            None
            if kind == CANCELLED
            else (data["new_date"], data["new_starts_at"])
            if kind == MOVED
            else (target.day, target.slot.starts_at)
        )
        if after != before:
            self._refuse_marked(target, "kind")
        if (
            after is not None
            and after != before
            and (self._taken(target, *after) or self._sheet_at(target, *after))
        ):
            field = "new_starts_at" if kind == MOVED else "kind"
            raise ValidationFailed({field: "groups.error.change_time_taken"})
        return data

    def _substitute(
        self, target: Target, kind: str, raw: Mapping[str, Any], errors: dict[str, str]
    ) -> str | None:
        user_id = str(raw.get("substitute_user_id") or "")
        change = target.change
        own = change.substitute_user_id if change is not None else None
        if not user_id and self.hidden_substitute(change):
            return own
        if not user_id:
            if kind == SUBSTITUTE:
                errors["substitute_user_id"] = "groups.error.substitute"
            return None
        if user_id == own:
            return user_id  # as saved: the group or its coach may have changed since
        if user_id == target.group.coach_user_id:
            errors["substitute_user_id"] = "groups.error.substitute_same"
        elif user_id not in {u.id for u in self.groups.substitutes(target.group)}:
            errors["substitute_user_id"] = "groups.error.substitute_unknown"
        return user_id

    def _new_time(
        self,
        target: Target,
        raw: Mapping[str, Any],
        data: dict[str, Any],
        errors: dict[str, str],
    ) -> None:
        """The date, the hours and the place of a moved training. What is not sent stays
        as planned; without an end the training keeps its length."""
        slot, today = target.slot, self.ctx.today()
        day: date | None = target.day
        if raw.get("new_date") is not None:
            try:
                day = date.fromisoformat(str(raw["new_date"]))
            except ValueError:
                day = None
        if day is None or not in_range(day):
            errors["new_date"] = "groups.error.date"
        elif day < today <= target.day and (target.change is None or day != target.change.new_date):
            errors["new_date"] = "groups.error.new_date_past"
        sent_start = raw.get("new_starts_at")
        start = parse_hhmm(slot.starts_at if sent_start is None else sent_start)
        if start is None:
            errors["new_starts_at"] = "groups.error.time"
        end: str | None
        if str(raw.get("new_ends_at") or "").strip():
            end = parse_hhmm(raw["new_ends_at"])
        else:
            end = _same_length(slot, start) if start is not None else slot.ends_at
        if end is None:
            errors["new_ends_at"] = "groups.error.time"
        elif start is not None and end <= start:
            errors["new_ends_at"] = "groups.error.time_order"
        # None: not sent, the place stays; an empty text takes it off.
        sent = raw.get("new_place")
        place = slot.place if sent is None else (" ".join(str(sent).split()) or None)
        if place and len(place) > PLACE_MAX:
            errors["new_place"] = "groups.error.place_long"
        if not errors and (day, start, end, place) == (
            target.day,
            slot.starts_at,
            slot.ends_at,
            slot.place,
        ):
            errors["new_date"] = "groups.error.change_nothing"
        data.update(new_date=day, new_starts_at=start, new_ends_at=end, new_place=place)

    @staticmethod
    def _key(target: Target) -> tuple[date, str] | None:
        """Under which day and hour the training is marked now; None: not at all."""
        change = target.change
        if change is None or change.kind == SUBSTITUTE:
            return target.day, target.slot.starts_at
        if change.kind == CANCELLED:
            return None
        return change.new_date or target.day, change.new_starts_at or target.slot.starts_at

    def _others(self, target: Target, day: date) -> list[Occurrence]:
        """The other trainings of the group that take place on ``day``."""
        found = sessions.trainings_between(
            self.session, self.ctx.club_id, [target.group.id], day, day
        )
        mine = (target.slot.id, target.day)
        return [
            o
            for o in found
            if not o.struck and (o.slot.id, o.change.held_on if o.change else o.day) != mine
        ]

    def _taken(self, target: Target, day: date, start: str) -> bool:
        return any(o.starts_at == start for o in self._others(target, day))

    def _sheets(self, target: Target, day: date) -> list[AttendanceSession]:
        return list(
            self.session.scalars(
                select(AttendanceSession).where(
                    AttendanceSession.club_id == self.ctx.club_id,
                    AttendanceSession.deleted_at.is_(None),
                    AttendanceSession.source == source_of(target.group.id),
                    AttendanceSession.held_on == day,
                    took_place(),
                )
            )
        )

    def _sheet_at(self, target: Target, day: date, start: str) -> bool:
        """An extra training of the group is marked at this hour already: a training
        moved here would take over its marks. So would the only training of a day with
        the sheet saved without an hour (``_refuse_marked`` counts it as marked)."""
        alone = not self._others(target, day)
        return any(
            alone if s.start_time is None else s.start_time.strftime("%H:%M") == start
            for s in self._sheets(target, day)
        )

    def _refuse_marked(self, target: Target, field: str) -> None:
        """The training has an attendance sheet already: it did take place, and its marks
        are counted against the memberships. The sheet is deleted first."""
        key = self._key(target)
        if key is None:
            return
        day, start = key
        alone = not self._others(target, day)
        for sheet in self._sheets(target, day):
            at = sheet.start_time.strftime("%H:%M") if sheet.start_time else ""
            # The only training of the day: whatever hour its sheet was saved with.
            if at == start or alone:
                raise ValidationFailed({field: "groups.error.change_marked"})

    # ---- the notice ---------------------------------------------------------------------

    def notice(self, target: Target) -> Notice | None:
        """The notice about the change of this training: the suggested text (the sent one
        once it is sent) and whom it reaches; None when there is nothing to tell."""
        change = target.subject
        if change is None:
            return None
        sent = change.notified_version == change.version
        today = self.ctx.today()
        past = max(change.held_on, change.new_date or change.held_on) < today
        return Notice(
            text=(change.notice_text or "") if sent else self.suggested(target),
            sent=sent,
            past=past,
            reach=None if sent or past else self._reach(target),
        )

    def _reach(self, target: Target) -> NoticeReach | None:
        today = self.ctx.today()
        ids = sessions.athletes_of(self.session, self.ctx.club_id, target.group.id, today)
        return notice_reach(self.session, self.ctx.club_id, ids, today)

    def suggested(self, target: Target) -> str:
        change = target.subject
        assert change is not None
        t = _translator()
        what = {
            "group": target.group.name,
            "day": day_text(t, target.day),
            "time": target.slot.starts_at,
        }
        if change.withdrawn_at is not None:
            return t.gettext("groups.notice.withdrawn", **what)
        lines = [t.gettext(f"groups.notice.{change.kind}", **what)]
        if change.kind == MOVED and change.new_date is not None:
            lines.append(
                t.gettext(
                    "groups.notice.new_time",
                    day=day_text(t, change.new_date),
                    start=change.new_starts_at,
                    end=change.new_ends_at,
                )
            )
            if change.new_place:
                lines.append(t.gettext("groups.notice.place", place=change.new_place))
        coach = self.groups.people([change.substitute_user_id]).get(change.substitute_user_id or "")
        if coach is not None:
            lines.append(t.gettext("groups.notice.coach", name=coach.display_name))
        if change.reason:
            lines.append(t.gettext("groups.notice.reason", reason=change.reason))
        return "\n".join(lines)

    def send(self, target: Target, text: Any, version: int | None = None) -> NoticeReach:
        """Tell the group, once per version of the change. The caller is the confirmation:
        nothing else sends anything. ``version``: the one the sender read; a change that
        was edited meanwhile is refused, so nobody confirms a text about something else.
        An empty text means the suggested one only when none was given (``None``)."""
        self.perms.require(f"{GROUP}.update")
        subject = target.subject
        if subject is None:
            raise NotFound(f"TrainingSessionChange {target.slot.id} {target.day}")
        with savepoint(self.session):
            # Two presses of «Надіслати» wait for each other here; the second one finds
            # the version told.
            change = self.session.scalars(
                select(TrainingSessionChange)
                .where(TrainingSessionChange.id == subject.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).one()
            if version is not None and version != change.version:
                raise ValidationFailed({"notice_text": "groups.error.notice_stale"})
            body = self.suggested(target) if text is None else _lines(text)
            if not body:
                raise ValidationFailed({"notice_text": "groups.error.notice_text"})
            if len(body) > NOTICE_MAX:
                raise ValidationFailed({"notice_text": "groups.error.notice_long"})
            notice = self.notice(target)
            assert notice is not None
            if notice.sent:
                raise ValidationFailed({"notice_text": "groups.error.notice_sent"})
            if notice.past:
                raise ValidationFailed({"notice_text": "groups.error.notice_past"})
            if not notice.can_send or notice.reach is None:
                raise ValidationFailed({"notice_text": "groups.error.notice_nobody"})
            self.repo.update(
                change,
                {
                    "notified_version": change.version,
                    "notified_at": utcnow(),
                    "notified_by": self.ctx.actor.user_id,
                    "notice_text": body,
                },
            )
            self.session.flush()
            self._record_notice(target, change, body, notice.reach)
            bus.publish(
                self.session,
                SessionNoticeSent(
                    club_id=self.ctx.club_id,
                    actor_id=self.ctx.actor.user_id,
                    change_id=change.id,
                    version=change.version,
                ),
            )
        return notice.reach

    def _record_notice(
        self, target: Target, change: TrainingSessionChange, body: str, reach: NoticeReach
    ) -> None:
        """The change log: one entry about the notice, and one per athlete told about."""
        record(
            self.session,
            "session_notice",
            CHANGE_TABLE,
            change.id,
            changes={
                "notice_text": [None, body],
                "athletes": [None, len(reach.athlete_ids)],
                "accounts": [None, reach.accounts],
            },
        )
        for athlete_id in reach.athlete_ids:
            record(
                self.session,
                "session_notice",
                "athlete",
                athlete_id,
                changes={
                    "training_group": [None, target.group.name],
                    "session_held_on": [None, change.held_on.isoformat()],
                },
            )


def _lines(text: Any) -> str:
    """A text as typed, without the spaces around its lines."""
    return "\n".join(line.strip() for line in str(text or "").strip().splitlines())


def _same_length(slot: TrainingSlot, start: str) -> str:
    """The end of a training that starts at ``start`` and is as long as planned, no later
    than 23:59."""

    def minutes(hhmm: str) -> int:
        return int(hhmm[:2]) * 60 + int(hhmm[3:])

    last = min(minutes(start) + minutes(slot.ends_at) - minutes(slot.starts_at), 23 * 60 + 59)
    return f"{last // 60:02d}:{last % 60:02d}"

"""The administrator's trash: deleted records of the modules in one place, with a restore.

Every delete in the application is a soft delete, so a record deleted by mistake is still
in the database. A module names the kinds of records it wants shown here through the
``trash.kind`` extension point; core lists what is deleted and puts it back. It is opt-in
on purpose: some tables are private to one user (helpers, mailboxes) or hold secrets, and
those have no business in a list the whole club's administrators read.

Removal for good ("purge") goes through the module too: a kind is purgeable only when
its module gave it a ``purge`` (the athlete's takes the medical certificates and
insurance policies along, with their scans, through ``athlete.files``). Core never
invents one: a kind without it is listed and restored here, and stays until its module
says how it goes. Three ways lead to the same ``purge`` of a kind:

* one record, by an administrator (``TrashService.purge``);
* everything that can go, by an administrator (``TrashService.purge_all``);
* the daily job (``run_retention``): per club whose option is on
  (``core.trash_purge``, ``core.trash_days``: 90 days unless the club chose 30-365),
  the records deleted that many days ago, by the club's clock. Seven days before, the
  club's administrators are told once (``TrashPurgeSoon`` when a module subscribes to
  it, and a letter through ``app.core.mailer`` when the club has mail; a letter that
  could not be sent is made up for by the next one).

Nothing goes unannounced. The first time the job sees a club, and every time it finds
that the club changed the option (switched it on again, or chose other days), it holds
its hand for ``NOTICE_DAYS`` days (``TrashService.hold_until``; the mark is an audit
entry): the backlog that would have gone at once is announced that day and goes when
the hold ends, so the administrators have the same seven days as for any other record.
A day the job did not run loses no notice either: the next notice counts everything
that goes within seven days and was not announced yet. A notice counts only when it
reached somebody: the event is marked only when a module subscribes to it, the letter
only when it went out. A record goes only when a notice of at least seven days ago told
about it. When none did (the job did not run for more than a week, the mail failed, the
club has no way to be told), the job removes nothing; as soon as a notice can go out it
holds its hand again (a new mark for the same choice), announces them and removes them
a week later.

The same hold begins when something becomes removable that no notice could have told
about: a kind of records the club did not have before (its function was switched off, or
a newer version gave the kind a purge), and a record that was kept on purpose and is kept
no longer (``TrashKind.purge_kept``: the debt was paid, the thing returned). The mark of
the hold remembers the kinds and the kept records the job has seen (``_kinds``,
``_kept``); what is new against it is announced and waits its seven days.

A record that must stay (an athlete with payments: ``purge_kept``) is not removed by any
of the three ways, is not counted by the notice, and the page shows why it stays instead
of the day it goes; the job counts it as kept and goes on with the others.

A hold and the notices given in it count only while the job runs day after day. After more
than three days without it (``app.core.audit.retention.MAX_GAP_DAYS``), a restored copy of
the database or a clock that was ahead (the same rule as for the change log,
``app.core.audit.retention.trusted``) a new hold begins and everything is announced again.
Marks of days that have not come are not looked at.

The page says that a record is removed automatically only when that is true: the
club's option is on, the kind has a purge, the job is known to the scheduler
(``job_scheduled``) and the club's administrators can be told (``can_notify``).

Files leave the disk after the commit only (``delete_after_commit`` in the module's
purge); backups made earlier are not touched and still hold the record.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any

from sqlalchemy import ColumnElement, func, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import clock
from app.core.audit.retention import AuditKeep, ran, trusted
from app.core.audit.service import bind_actor, record
from app.core.config import Settings, get_settings
from app.core.context import Actor, ClubContext, acting_as
from app.core.db import Base, BusinessModel, savepoint
from app.core.errors import ValidationFailed
from app.core.events.bus import DomainEvent, bus
from app.core.i18n import get_translator
from app.core.jobs import ScheduledJob, find_job, partly_failed, session_job
from app.core.mailer import mailer_for
from app.core.models import AuditLog, Club, Role, TrashRetentionRun, User, UserClub
from app.core.modules.registry import ModuleAccess, registry
from app.core.options import TRASH_DAYS, TRASH_PURGE, ClubOptions
from app.core.purge import PurgeKept
from app.core.rbac.service import PermissionDenied
from app.core.tenancy import NotFound, TenantRepository

log = logging.getLogger(__name__)

TRASH_EXTENSION_POINT = "trash.kind"
# A module that tells the club's administrators about ``TrashPurgeSoon`` (notifications)
# contributes ``callable(session, club_id) -> int``: how many of them its notice would
# reach now. The notice counts only when it reaches somebody.
TRASH_NOTICE_EXTENSION_POINT = "trash.notice"

# Records the API gives at most, and those of one page; the newest deletions come first.
PAGE_SIZE = 200
PAGE_ROWS = 50
PAGE = "/admin/trash"
# Records asked about, or looked for, in one query.
CHUNK = 500

# The administrators are told this many days before records go for good.
NOTICE_DAYS = 7
# Who the audit log names for what the daily job removed: the page "Журнал змін"
# prints the name as it is, so it is a text of the interface (a locale key).
AUTO_ACTOR_KEY = "trash.auto.actor"
JOB_ID = "core.trash_retention"
AUDIT_ENTITY = "trash"
AUDIT_NOTICE = "notice"
# The mark of a hold: its ``entity_id`` is the day the hold began, its ``changes`` say
# for which choice of the club ({"days": [None, 90]}; None: switched off) and what the job
# knew then: the kinds it may purge (``_kinds``) and the records it keeps on purpose
# (``_kept``, as "kind:id"). A mark with the same day as the one before it only brings
# that knowledge up to date: no new hold.
AUDIT_HOLD = "retention"
MARK_KINDS = "_kinds"
MARK_KEPT = "_kept"
# A notice is said in two ways, each with its own mark of the day.
NOTICE_EVENT = "event"
NOTICE_MAIL = "mail"
SOURCE_AUTO = "automatic"
SOURCE_ALL = "manual, all"


@dataclass(frozen=True)
class TrashKind:
    """One kind of record the trash shows, contributed through
    ``extensions={TRASH_EXTENSION_POINT: [...]}``.

    ``title`` tells a person which record it is ("Shevchenko Taras · Kyiv Cup"); it gets
    rows that are deleted and whose relatives may be deleted too, so it must not rely on
    scoped queries. ``parents`` are (foreign key attribute, model) pairs of the records the
    row belongs to: while one of them is deleted itself the row cannot be restored, since
    it would stay invisible. ``restore`` replaces the plain restore when the module has to
    do more (publish an event, recount something) or to refuse: the database stops a second
    copy only where it has a unique index, so a module that keeps "one live record" by a
    check of its own repeats that check here and raises ``TrashError`` (or its usual
    ``ValidationFailed``).

    ``purge`` removes the record for good, by the module's own path (rows that belong to
    it, files through ``delete_after_commit``, events); ``purge_row`` is the plain one
    for a record nothing else hangs on. A kind without ``purge`` cannot be removed from
    the trash, by hand or by the daily job. ``purge_note`` is one sentence for the
    confirm dialog about what goes with the record ("medical certificates: 2"); it
    gets the language's translator. ``purge_refusal`` says in words why the record must
    not go yet (empty: it may); the page shows it instead of the button, and ``purge``
    itself raises ``PurgeKept`` for the same reason.

    ``purge_kept(session, ctx, ids)`` answers for many deleted records at once which of
    them must stay for now, each with the reason (a locale key): the rule by which the
    kind's ``purge`` raises ``PurgeKept``. Core needs it where it counts: such a record
    is not in the notice, not in the number of «Очистити все», has no day on the page,
    and the day it is kept no longer it is announced like a new one.
    """

    key: str
    model: type[BusinessModel]
    label_key: str
    title: Callable[[Session, Any], str]
    parents: tuple[tuple[str, type[BusinessModel]], ...] = ()
    restore: Callable[[Session, ClubContext, Any], None] | None = None
    order: int = 100
    purge: Callable[[Session, ClubContext, Any], None] | None = None
    purge_note: Callable[[Session, ClubContext, Any, Any], str] | None = None
    purge_refusal: Callable[[Session, ClubContext, Any, Any], str] | None = None
    purge_kept: Callable[[Session, ClubContext, Sequence[str]], Mapping[str, str]] | None = None


@dataclass(frozen=True)
class Deleted:
    """A deleted record as the list finds it: not what it is, only where and when."""

    kind: TrashKind
    id: str
    at: datetime
    by: str | None

    @property
    def key(self) -> tuple[str, str]:
        return (self.kind.key, self.id)


def _by_kind(found: Sequence[Deleted]) -> list[tuple[TrashKind, list[str]]]:
    kinds: dict[str, tuple[TrashKind, list[str]]] = {}
    for d in found:
        kinds.setdefault(d.kind.key, (d.kind, []))[1].append(d.id)
    return list(kinds.values())


@dataclass(frozen=True)
class TrashItem:
    kind: TrashKind
    id: str
    title: str
    deleted_at: datetime
    deleted_by: str | None
    # Label of the deleted record this one belongs to; None when it can be restored.
    blocked_by: str | None = None
    # The kind has a purge: the record can be removed for good, by hand and by the job.
    purgeable: bool = False
    # The day the job removes it (the club's calendar) and the days until then; None
    # when it is not removed automatically (the option is off, the kind has no purge, or
    # the scheduler does not have the job).
    purge_on: date | None = None
    days_left: int | None = None
    # What goes with the record when it is purged, in words (when a translator was given).
    purge_note: str = ""
    # Why the record is kept for now, in words; ``purgeable`` is False then.
    purge_refusal: str = ""


@dataclass(frozen=True)
class Retention:
    """What the club chose for its deleted records."""

    enabled: bool
    days: int


@dataclass
class PurgeReport:
    """What a purge of many records did: removed records by kind, how many failed and how
    many are ``kept`` on purpose (``purge.PurgeKept``)."""

    counts: dict[str, int] = field(default_factory=dict)
    failed: int = 0
    kept: int = 0

    @property
    def total(self) -> int:
        return sum(self.counts.values())


@dataclass(frozen=True, kw_only=True)
class TrashPurgeSoon(DomainEvent):
    """``count`` deleted records of the club go for good by ``purge_on``, within
    ``days`` days (on a usual day: exactly then). Published once a day at most and each
    record is counted once; a module that tells people (notifications) subscribes and
    tells the club's administrators, linking to ``PAGE``."""

    count: int
    days: int
    purge_on: date


class TrashError(Exception):
    """A restore the trash refuses; ``key`` is an i18n key of the reason."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


def restore_row(session: Session, ctx: ClubContext, row: BusinessModel) -> None:
    """The plain restore (administrators only), for a module's own ``restore``."""
    repo: TenantRepository[Any] = TenantRepository(session, ctx)
    repo.model = type(row)
    repo.restore(row)


def purge_row(session: Session, ctx: ClubContext, row: BusinessModel) -> None:
    """The plain removal for good (administrators only), for a module's own ``purge``:
    the row alone, audited as ``purge``. A record with files or with rows of its own
    needs more than this."""
    repo: TenantRepository[Any] = TenantRepository(session, ctx)
    repo.model = type(row)
    repo.purge(row)


def retention(session: Session, club_id: str) -> Retention:
    options = ClubOptions(session, club_id)
    return Retention(bool(options.get(TRASH_PURGE)), int(options.get(TRASH_DAYS)))


def job_scheduled() -> bool:
    """Does the scheduler know the daily job? Without it nothing is removed
    automatically, whatever the club's option says, and the page must not promise it."""
    return find_job(registry, JOB_ID) is not None


def notice_reach(session: Session, club_id: str) -> int:
    """How many of the club's administrators the ``TrashPurgeSoon`` notice reaches now:
    the sum of what the modules of ``TRASH_NOTICE_EXTENSION_POINT`` answer. 0 (a module
    switched off for the club, administrators who turned that channel off, no module at
    all) means the event tells nobody, and it does not count as a notice."""
    total = 0
    for name, reach in registry.extensions(TRASH_NOTICE_EXTENSION_POINT):
        try:
            total += max(int(reach(session, club_id)), 0)
        except Exception as e:
            log.error("Trash: module %s did not say whom it tells: %s", name, type(e).__name__)
    return total


def auto_actor_name(settings: Settings | None = None) -> str:
    """The name the audit log shows for the daily job, in the installation's language."""
    settings = settings or get_settings()
    return get_translator(settings.default_locale).gettext(AUTO_ACTOR_KEY)


def _utc(moment: datetime) -> datetime:
    """A moment in UTC: SQLite gives a stored one back without its (UTC) offset, and a
    moment sent by a client may carry any offset (SQLite compares the stored text, so a
    bound moment must be the UTC one)."""
    return moment.astimezone(UTC) if moment.tzinfo else moment.replace(tzinfo=UTC)


def _day_start(day: date, zone: tzinfo) -> datetime:
    """The moment a day of the club begins, as a stored (UTC) moment."""
    return datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)


def purge_day(deleted_at: datetime, days: int, zone: tzinfo) -> date:
    """The day of the club's calendar a record deleted at ``deleted_at`` goes for good."""
    return _utc(deleted_at).astimezone(zone).date() + timedelta(days=days)


def join(*parts: object) -> str:
    """A title out of the parts that are not empty: ``join(name, day)``."""
    return " · ".join(str(p) for p in parts if p not in (None, ""))


def day(value: Any) -> str:
    return value.strftime("%d.%m.%Y") if value else ""


class TrashService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        if not ctx.actor.is_admin:
            raise PermissionDenied("trash")
        self.session = session
        self.ctx = ctx
        self._retention: Retention | None = None
        self._automatic: bool | None = None
        self._hold: date | None = None
        self._kept_reasons: dict[tuple[str, str], str | None] = {}

    @property
    def retention(self) -> Retention:
        if self._retention is None:
            self._retention = retention(self.session, self.ctx.club_id)
        return self._retention

    @property
    def automatic(self) -> bool:
        """Are deleted records of this club removed by the daily job at all? The option
        is on, the scheduler has the job, some kind of the club can be purged and the
        administrators can be told before (the job removes nothing unannounced)."""
        if self._automatic is None:
            self._automatic = (
                self.retention.enabled
                and any(k.purge is not None for k in self.kinds())
                and job_scheduled()
                and self.can_notify()
            )
        return self._automatic

    def can_notify(self, settings: Settings | None = None) -> bool:
        """Is there a way to tell the club's administrators: a module's notice reaches at
        least one of them, or the club has mail?"""
        if notice_reach(self.session, self.ctx.club_id):
            return True
        try:
            return (
                mailer_for(self.session, settings or get_settings(), self.ctx.club_id) is not None
            )
        except Exception as e:
            log.error("Trash: no answer about the club's mail: %s", type(e).__name__)
            return False

    def hold_until(
        self, today: date | None = None, *, start: bool = False, renew: bool = False
    ) -> date:
        """The first day the job removes anything for this club. The job holds its hand
        for ``NOTICE_DAYS`` days from the day it first sees the club's present choice
        (its first run ever, the option switched on again, other days chosen), so that
        whatever that choice makes due at once is announced first. A hold it cannot trust
        (``trusted``) counts anew too.

        The same when something became removable that the mark does not know: a kind
        the job could not purge before, or a record that was kept on purpose and is kept
        no longer.

        ``start`` (the job only): write the mark when the choice is new. Without it a
        choice the job has not seen yet counts from today: the earliest it can be.
        ``renew`` (with ``start``): begin a new hold today for the same choice (the job
        found records whose day came while nobody was told about them)."""
        if self._hold is not None and not start:
            return self._hold
        today = today or self.ctx.today()
        keep = self.retention
        state = keep.days if keep.enabled else None
        mark = self.session.execute(
            select(AuditLog.entity_id, AuditLog.changes, AuditLog.created_at)
            .where(
                AuditLog.club_id == self.ctx.club_id,
                AuditLog.action == AUDIT_HOLD,
                AuditLog.entity_type == AUDIT_ENTITY,
                AuditLog.entity_id <= today.isoformat(),
            )
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .limit(1)
        ).first()
        began = None
        why = ", missed notices" if renew else ""
        known: Mapping[str, Any] = (mark.changes or {}) if mark is not None else {}
        seen: tuple[list[str], list[str]] | None = None  # the kinds and the kept, now
        if (
            not (start and renew)
            and mark is not None
            and known.get("days", [None, None])[1] == state
            # Switched off, nothing goes: the hold begins when it is switched on.
            and (
                state is None
                or trusted(
                    self.session, TrashRetentionRun, self.ctx.club_id, mark.created_at, today
                )
            )
        ):
            try:
                began = date.fromisoformat(mark.entity_id or "")
            except ValueError:
                began = None
            if began is not None and state is not None:
                seen = self._seen(today)
                old_kinds, old_kept = known.get(MARK_KINDS), known.get(MARK_KEPT)
                if isinstance(old_kinds, list) and set(seen[0]) - set(old_kinds):
                    began, why = None, ", new kinds"
                elif isinstance(old_kept, list) and self._freed(old_kept, seen[1]):
                    began, why = None, ", kept no longer"
                elif start and (old_kinds != seen[0] or (old_kept or []) != seen[1]):
                    # A mark of an older version, a kind that is gone, other kept records:
                    # the same hold, the knowledge of today.
                    self._mark_hold(began, state, state, seen, ", seen")
        if began is None:
            began = today
            if start:
                before = known.get("days", [None, None])[1] if mark else None
                if state is not None and seen is None:
                    seen = self._seen(today)
                self._mark_hold(today, before, state, seen, why)
        self._hold = began + timedelta(days=NOTICE_DAYS)
        return self._hold

    def _mark_hold(
        self,
        began: date,
        before: int | None,
        state: int | None,
        seen: tuple[list[str], list[str]] | None,
        why: str,
    ) -> None:
        changes: dict[str, Any] = {"days": [before, state]}
        if seen is not None:
            changes[MARK_KINDS], changes[MARK_KEPT] = seen
        record(
            self.session,
            AUDIT_HOLD,
            AUDIT_ENTITY,
            began.isoformat(),
            summary=f"days={state if state is not None else 'off'}{why}",
            changes=changes,
            club_id=self.ctx.club_id,
        )

    def _seen(self, today: date) -> tuple[list[str], list[str]]:
        """What a mark remembers: the kinds the job may purge for this club now, and the
        records it keeps on purpose among those a notice would be about by now (their
        day has come or comes within ``NOTICE_DAYS`` days), as "kind:id"."""
        kinds = [k for k in self.kinds() if k.purge is not None]
        before = _day_start(
            today + timedelta(days=NOTICE_DAYS - self.retention.days + 1), self._zone()
        )
        kept = [
            f"{kind.key}:{id_}"
            for kind in kinds
            if kind.purge_kept is not None
            for id_ in self._kept(kind, self._deleted_ids(kind, before))
        ]
        return sorted(k.key for k in kinds), sorted(kept)

    def _freed(self, old: list[Any], now: list[str]) -> bool:
        """Is a record the mark knew as kept still deleted, of a kind the job may purge,
        and kept no longer? (One that was restored or removed is simply not there.)"""
        gone: dict[str, list[str]] = {}
        for entry in set(map(str, old)) - set(now):
            key, _, id_ = entry.partition(":")
            gone.setdefault(key, []).append(id_)
        for kind in self.kinds():
            ids = gone.get(kind.key) or []
            if kind.purge is None or not ids:
                continue
            for i in range(0, len(ids), CHUNK):
                still = select(kind.model.id).where(
                    kind.model.club_id == self.ctx.club_id,
                    kind.model.deleted_at.is_not(None),
                    kind.model.id.in_(ids[i : i + CHUNK]),
                )
                if self.session.scalar(still.limit(1)) is not None:
                    return True
        return False

    def _deleted_ids(
        self, kind: TrashKind, before: datetime | None = None, since: datetime | None = None
    ) -> list[str]:
        stmt = select(kind.model.id).where(
            kind.model.club_id == self.ctx.club_id, kind.model.deleted_at.is_not(None)
        )
        if before is not None:
            stmt = stmt.where(kind.model.deleted_at < before)
        if since is not None:
            stmt = stmt.where(kind.model.deleted_at >= since)
        return list(self.session.scalars(stmt))

    def _kept(self, kind: TrashKind, ids: Sequence[str]) -> dict[str, str]:
        """Those of the deleted records ``ids`` that must stay, with the reason (a locale
        key); asked once for a record. When the module cannot answer, all of them stay:
        nothing is removed on a guess."""
        if kind.purge_kept is None:
            return {}
        ask = [i for i in ids if (kind.key, i) not in self._kept_reasons]
        for start in range(0, len(ask), CHUNK):
            chunk = ask[start : start + CHUNK]
            try:
                found = dict(kind.purge_kept(self.session, self.ctx, chunk))
            except Exception as e:
                log.error("Trash: %s did not say what it keeps: %s", kind.key, type(e).__name__)
                found = dict.fromkeys(chunk, "trash.error.failed")
            for id_ in chunk:
                self._kept_reasons[(kind.key, id_)] = found.get(id_)
        reasons = ((i, self._kept_reasons.get((kind.key, i))) for i in ids)
        return {i: reason for i, reason in reasons if reason}

    def kinds(self) -> list[TrashKind]:
        """Kinds of the modules that are switched on for the administrator."""
        access = ModuleAccess(self.session, self.ctx.club_id)
        found = [
            kind
            for name, kind in registry.extensions(TRASH_EXTENSION_POINT)
            if access.is_enabled(name, self.ctx.actor.role)
        ]
        return sorted(found, key=lambda k: (k.order, k.key))

    def kind(self, key: str) -> TrashKind:
        for kind in self.kinds():
            if kind.key == key:
                return kind
        raise NotFound(f"trash kind {key}")

    def counts(self) -> dict[str, int]:
        return {
            kind.key: int(
                self.session.scalar(
                    select(func.count())
                    .select_from(kind.model)
                    .where(
                        kind.model.club_id == self.ctx.club_id,
                        kind.model.deleted_at.is_not(None),
                    )
                )
                or 0
            )
            for kind in self.kinds()
        }

    def items(
        self, key: str | None = None, limit: int = PAGE_SIZE, t: Any = None
    ) -> list[TrashItem]:
        """Deleted records, the latest first; of one kind when ``key`` is given. With a
        translator ``t`` every purgeable record also says what goes with it."""
        return self.load(self.deleted(key)[:limit], t)

    def deleted(self, key: str | None = None) -> list[Deleted]:
        """Every deleted record (of one kind), the latest first, without what it is."""
        found = [
            Deleted(kind, id_, at, by)
            for kind in ([self.kind(key)] if key else self.kinds())
            for id_, at, by in self.session.execute(
                select(kind.model.id, kind.model.deleted_at, kind.model.deleted_by).where(
                    kind.model.club_id == self.ctx.club_id, kind.model.deleted_at.is_not(None)
                )
            )
            if at is not None
        ]
        return sorted(found, key=lambda d: (d.at, d.id), reverse=True)

    def load(self, found: Sequence[Deleted], t: Any = None) -> list[TrashItem]:
        """What the page says of these records, in the same order."""
        for kind, ids in _by_kind(found):  # one question for the kind, not one for every row
            self._kept(kind, ids)
        names = self.names({d.by for d in found if d.by}, t)
        rows, _held = self._rows(found)
        return [
            self._item(d.kind, rows[d.key], names.get(d.by) if d.by else None, t)
            for d in found
            if d.key in rows
        ]

    def titles(self, found: Sequence[Deleted]) -> dict[tuple[str, str], str]:
        """What the records are called, by kind and id: to search in them."""
        rows, _held = self._rows(found)
        return {d.key: self._title(d.kind, rows[d.key]) for d in found if d.key in rows}

    def _rows(self, found: Sequence[Deleted]) -> tuple[dict[tuple[str, str], Any], list[Any]]:
        """The records, and the records they belong to: a title and "blocked by" take those
        from the session without a query, as long as somebody holds them."""
        rows: dict[tuple[str, str], Any] = {}
        held: list[Any] = []
        for kind, ids in _by_kind(found):
            own = self._read(kind.model, ids)
            # One may have been restored since it was found: it is no longer of the trash.
            rows.update({(kind.key, r.id): r for r in own if r.deleted_at is not None})
            relatives = self._relatives(own)
            held += [*relatives, *self._relatives(relatives)]
        return rows, held

    def _read(self, model: Any, ids: Sequence[str]) -> list[Any]:
        return [
            row
            for i in range(0, len(ids), CHUNK)
            for row in self.session.scalars(
                select(model).where(model.id.in_(ids[i : i + CHUNK]))
            ).unique()
        ]

    def _relatives(self, rows: Sequence[Any]) -> list[Any]:
        """The records the foreign keys of ``rows`` name."""
        models = {m.local_table: m.class_ for m in Base.registry.mappers}
        ask: dict[Any, set[str]] = {}
        for model in {type(row) for row in rows}:
            mapper = sa_inspect(model)
            for column in mapper.local_table.columns:
                target = next((models.get(fk.column.table) for fk in column.foreign_keys), None)
                if target is None or target is Club or not hasattr(target, "id"):
                    continue
                name = mapper.get_property_by_column(column).key
                values = {getattr(r, name) for r in rows if type(r) is model}
                ask.setdefault(target, set()).update(v for v in values if v)
        return [row for model, ids in ask.items() for row in self._read(model, sorted(ids))]

    def purgeable_counts(self) -> dict[str, int]:
        """How many records «Очистити все» removes, by kind (kinds with a purge only;
        without the records that are kept on purpose)."""
        found: dict[str, int] = {}
        for kind in self.kinds():
            if kind.purge is None:
                continue
            ids = self._deleted_ids(kind)
            if count := len(ids) - len(self._kept(kind, ids)):
                found[kind.key] = count
        return found

    def purge(self, key: str, id_: str) -> TrashItem:
        """Remove one deleted record for good, by its kind's own purge."""
        kind = self.kind(key)
        row = self._deleted(kind, id_)
        if kind.purge is None:
            raise TrashError("trash.error.not_purgeable")
        item = self._item(kind, row, None)
        try:
            self._purge(kind, row)
        except (PermissionDenied, NotFound):
            raise
        except ValidationFailed as e:
            raise TrashError(next(iter(e.errors.values()), "trash.error.purge")) from e
        except IntegrityError as e:
            # Something that is not deleted still refers to the record.
            raise TrashError("trash.error.purge") from e
        except Exception as e:
            # Whatever else a module's purge stumbles on: the savepoint put the record
            # back whole, and the page says so instead of failing. The type only: a
            # message may carry personal data.
            log.error("Trash: %s %s was not purged: %s", kind.key, id_, type(e).__name__)
            raise TrashError("trash.error.failed") from e
        return item

    def purge_cutoff(self) -> datetime | None:
        """The moment the latest purgeable record was deleted: what «Очистити все» shows
        is everything deleted up to it. None when nothing can go."""
        latest: datetime | None = None
        for kind in self.kinds():
            if kind.purge is None:
                continue
            found = self.session.scalar(
                select(func.max(kind.model.deleted_at)).where(
                    kind.model.club_id == self.ctx.club_id, kind.model.deleted_at.is_not(None)
                )
            )
            if found is not None and (latest is None or _utc(found) > latest):
                latest = _utc(found)
        return latest

    def purge_all(self, until: datetime) -> PurgeReport:
        """«Очистити все»: every deleted record whose kind has a purge and that was
        deleted at ``until`` or earlier (``purge_cutoff`` when the administrator saw the
        count): a record deleted after the confirm was shown is not taken along. One
        record that cannot go does not keep the others. One audit entry with the counts,
        next to the entries of the records themselves."""
        return self._purge_many(None, SOURCE_ALL, until=_utc(until))

    def purge_expired(self, today: date | None = None) -> PurgeReport:
        """The daily job for this club: the records whose day has come (deleted
        ``retention.days`` days ago or earlier, by the club's calendar). Nothing when the
        club switched the removal off, and nothing while the hold lasts (``hold_until``;
        this is where a new choice of the club is marked). Doing it twice removes nothing
        more."""
        keep = self.retention
        today = today or self.ctx.today()
        hold = self.hold_until(today, start=True)
        ran(self.session, TrashRetentionRun, self.ctx.club_id, today)
        if not keep.enabled or today < hold:
            return PurgeReport()
        if self._unannounced(today):
            # Records whose day has come were not announced a week ago: the job did not
            # run for longer than a week, the mail failed, or nobody could be told. They
            # get their week too: a new hold begins (the page shows it) when a notice can
            # go out today and none went out within the week; otherwise the job waits.
            if (
                not self._told_since(today - timedelta(days=NOTICE_DAYS - 1), today)
                and self.can_notify()
            ):
                self.hold_until(today, start=True, renew=True)
            return PurgeReport()
        # Deleted on the day ``today - days`` or before: the first moment that stays is
        # the start of the next day.
        before = _day_start(today - timedelta(days=keep.days - 1), self._zone())
        return self._purge_many(before, f"{SOURCE_AUTO}, {keep.days} days")

    def expiring(self, today: date | None = None, channel: str = NOTICE_EVENT) -> int:
        """How many records the next notice of ``channel`` is about: those that go
        within ``NOTICE_DAYS`` days and were not announced there yet. On a usual day
        these are the records that go in exactly ``NOTICE_DAYS`` days; after days the
        job did not run (or the letter could not be sent), also those of the missed
        days; the first notice ever is about all that goes within those days; on the
        day a hold begins, about the whole backlog that goes when it ends."""
        keep = self.retention
        if not keep.enabled:
            return 0
        today = today or self.ctx.today()
        last = today + timedelta(days=NOTICE_DAYS)
        # Days up to ``told`` were announced (or are past): a notice of the day D
        # covers what goes up to D + NOTICE_DAYS.
        told = today
        said = self._last_notice(channel, today)
        if said is not None:
            told = min(last - timedelta(days=1), max(said + timedelta(days=NOTICE_DAYS), today))
        hold = self.hold_until(today)
        if hold > last:
            return 0
        zone = self._zone()
        # A record goes on the later of its own day and the end of the hold. Its own
        # day is ``days`` after its deletion, so "goes by ``last``" is "deleted before
        # the day after ``last - days``". When the hold ends inside the days not
        # announced yet, everything older goes with it.
        before = _day_start(last - timedelta(days=keep.days - 1), zone)
        since = None
        if not told < hold <= last:
            since = _day_start(told - timedelta(days=keep.days - 1), zone)
        return self._count_deleted(before, since)

    def _unannounced(self, today: date) -> bool:
        """Are there records whose day has come (by ``today``) that no notice told about
        at least ``NOTICE_DAYS`` days ago? A notice of the day D covers everything that
        goes by D + ``NOTICE_DAYS`` and was not announced before (``expiring``), so the
        latest notice of a day up to ``today - NOTICE_DAYS`` covers all that may go
        today. Only a notice that reached somebody counts: the event is marked only when
        a module receives it, the letter only when it went out. A hold is no notice, and
        a notice from before the present hold spoke of other records."""
        began = self.hold_until(today) - timedelta(days=NOTICE_DAYS)
        said = [
            d
            for d in (
                self._last_notice(c, today - timedelta(days=NOTICE_DAYS))
                for c in (NOTICE_EVENT, NOTICE_MAIL)
            )
            if d and d >= began
        ]
        through = max(said) + timedelta(days=NOTICE_DAYS) if said else None
        if through is not None and through >= today:
            return False
        days = self.retention.days
        zone = self._zone()
        since = _day_start(through - timedelta(days=days - 1), zone) if through else None
        return self._count_deleted(_day_start(today - timedelta(days=days - 1), zone), since) > 0

    def _count_deleted(self, before: datetime, since: datetime | None) -> int:
        """Deleted records of the purgeable kinds, deleted before ``before`` (and not
        before ``since``), without those that are kept on purpose: they do not go."""
        total = 0
        for kind in self.kinds():
            if kind.purge is None:
                continue
            if kind.purge_kept is not None:
                ids = self._deleted_ids(kind, before, since)
                total += len(ids) - len(self._kept(kind, ids))
                continue
            stmt = (
                select(func.count())
                .select_from(kind.model)
                .where(kind.model.club_id == self.ctx.club_id, kind.model.deleted_at < before)
            )
            if since is not None:
                stmt = stmt.where(kind.model.deleted_at >= since)
            total += int(self.session.scalar(stmt) or 0)
        return total

    def notify_expiring(self, today: date | None = None) -> int:
        """Tell the administrators, once a day at most, that records go for good within
        ``NOTICE_DAYS`` days. Returns how many records the notice is about (0: nothing
        was said). The audit entry of the day is the mark that it was said: a second run,
        or a second worker, finds it. Nothing is published and nothing is marked while the
        notice would reach nobody (``notice_reach``). The caller commits; the event
        goes out then."""
        today = today or self.ctx.today()
        if self._last_notice(NOTICE_EVENT, today) == today or not notice_reach(
            self.session, self.ctx.club_id
        ):
            return 0
        count = self.expiring(today, NOTICE_EVENT)
        if not count:
            return 0
        self._mark_notice(today, NOTICE_EVENT, count)
        bus.publish(
            self.session,
            TrashPurgeSoon(
                club_id=self.ctx.club_id,
                count=count,
                days=NOTICE_DAYS,
                purge_on=today + timedelta(days=NOTICE_DAYS),
            ),
        )
        return count

    def mail_expiring(self, settings: Settings, today: date | None = None) -> int:
        """The same notice as a letter to the club's administrators, when the club has
        mail (``app.core.mailer``); once a day at most. It keeps its own mark, written
        only when a letter went out: after a day the mail did not work, the next letter
        is also about that day's records. Returns the number of records the letter was
        about. Never raises and never logs an address; the caller commits."""
        today = today or self.ctx.today()
        try:
            mailer = mailer_for(self.session, settings, self.ctx.club_id)
            if mailer is None or self._last_notice(NOTICE_MAIL, today) == today:
                return 0
            count = self.expiring(today, NOTICE_MAIL)
            if not count:
                return 0
            t = get_translator(settings.default_locale)
            link = f"{settings.public_url.rstrip('/')}{PAGE}" if settings.public_url else ""
            text = "\n".join(
                line
                for line in (
                    t.ngettext("trash.notice.text", count, days=NOTICE_DAYS),
                    t.gettext("trash.notice.where"),
                    link,
                )
                if line
            )
            addresses = self.session.scalars(
                select(User.email)
                .join(UserClub, UserClub.user_id == User.id)
                .where(
                    UserClub.club_id == self.ctx.club_id,
                    UserClub.role == Role.ADMIN.value,
                    User.deleted_at.is_(None),
                    User.is_active.is_(True),
                    User.email.is_not(None),
                )
            )
            subject = t.gettext("trash.notice.subject")
            sent = [
                mailer.send(self.session, settings, self.ctx.club_id, to, subject, text)
                for to in sorted({a for a in addresses if a})
            ]
            if not any(sent):
                if sent:
                    log.warning(
                        "Trash notice was not mailed for club %s: it is sent with the next one",
                        self.ctx.club_id,
                    )
                return 0
            self._mark_notice(today, NOTICE_MAIL, count)
            return count
        except Exception as e:
            log.error(
                "Trash notice was not mailed for club %s: %s", self.ctx.club_id, type(e).__name__
            )
            return 0

    def _mark_notice(self, today: date, channel: str, count: int) -> None:
        record(
            self.session,
            AUDIT_NOTICE,
            AUDIT_ENTITY,
            today.isoformat(),
            summary=f"{channel}: {count} record(s) go for good within {NOTICE_DAYS} days",
            changes={"channel": [None, channel], "count": [None, count]},
            club_id=self.ctx.club_id,
        )

    def _told_since(self, first: date, today: date) -> bool:
        """Did a notice reach somebody on the day ``first`` or later, up to ``today``?"""
        return any(
            (d := self._last_notice(c, today)) is not None and d >= first
            for c in (NOTICE_EVENT, NOTICE_MAIL)
        )

    def _last_notice(self, channel: str, until: date) -> date | None:
        """The day of the club's latest notice of this channel up to ``until`` (today or
        before: a mark of a day to come was written by a clock that was ahead)."""
        stmt = select(AuditLog.entity_id, AuditLog.changes).where(
            AuditLog.club_id == self.ctx.club_id,
            AuditLog.action == AUDIT_NOTICE,
            AuditLog.entity_type == AUDIT_ENTITY,
            # The mark's ``entity_id`` is the day in ISO form: it sorts as the day does.
            AuditLog.entity_id <= until.isoformat(),
        )
        rows = self.session.execute(
            stmt.order_by(AuditLog.entity_id.desc().nulls_last()).limit(4 * NOTICE_DAYS)
        )
        for day_, changes in rows:
            if (changes or {}).get("channel", [None, None])[1] != channel:
                continue
            try:
                return date.fromisoformat(day_ or "")
            except ValueError:
                continue
        return None

    def restore(self, key: str, id_: str) -> TrashItem:
        kind = self.kind(key)
        row = self._deleted(kind, id_)
        if self._blocked_by(kind, row) is not None:
            raise TrashError("trash.error.parent")
        item = self._item(kind, row, None)
        try:
            # A savepoint: a refused restore must not take the caller's transaction along.
            with savepoint(self.session):
                if kind.restore is not None:
                    kind.restore(self.session, self.ctx, row)
                else:
                    restore_row(self.session, self.ctx, row)
                self.session.flush()
        except ValidationFailed as e:
            # The module's own rule, in the module's own words.
            raise TrashError(next(iter(e.errors.values()), "trash.error.conflict")) from e
        except IntegrityError as e:
            # A record like this one was made again after the delete (same athlete in the
            # same team, for example): the database refuses the second one.
            raise TrashError("trash.error.conflict") from e
        return item

    # ---- helpers ------------------------------------------------------------------------

    def _zone(self) -> tzinfo:
        return self.ctx.zone or clock.club_timezone(self.session, self.ctx.club_id)

    def _deleted(self, kind: TrashKind, id_: str) -> Any:
        """The deleted record of this club, or ``NotFound``: another club's record, and
        one that is not deleted, are not there."""
        row = self.session.scalar(
            select(kind.model).where(
                kind.model.id == id_,
                kind.model.club_id == self.ctx.club_id,
                kind.model.deleted_at.is_not(None),
            )
        )
        if row is None:
            raise NotFound(f"{kind.key} {id_}")
        return row

    def _item(self, kind: TrashKind, row: Any, deleted_by: str | None, t: Any = None) -> TrashItem:
        keep = self.retention
        purge_on = days_left = None
        note = refusal = ""
        kept = self._kept(kind, [row.id]).get(row.id) if kind.purge is not None else None
        if t is not None and kind.purge is not None:
            # The module's own words (which thing is not returned), else the reason.
            refusal = self._words(kind, kind.purge_refusal, row, t)
            if kept and not refusal:
                refusal = t.gettext(kept)
            note = "" if refusal else self._words(kind, kind.purge_note, row, t)
        if kind.purge is not None and self.automatic and not refusal and not kept:
            purge_on = max(purge_day(row.deleted_at, keep.days, self._zone()), self.hold_until())
            days_left = max(0, (purge_on - self.ctx.today()).days)
        return TrashItem(
            kind=kind,
            id=row.id,
            title=self._title(kind, row),
            deleted_at=row.deleted_at,
            deleted_by=deleted_by,
            blocked_by=self._blocked_by(kind, row),
            purgeable=kind.purge is not None and not refusal and not kept,
            purge_on=purge_on,
            days_left=days_left,
            purge_note=note,
            purge_refusal=refusal,
        )

    def _words(self, kind: TrashKind, say: Any, row: Any, t: Any) -> str:
        if say is None:
            return ""
        try:
            return say(self.session, self.ctx, row, t) or ""
        except Exception:
            log.exception("Trash: no purge note for %s %s", kind.key, row.id)
            return ""

    def _purge(self, kind: TrashKind, row: Any) -> None:
        """In a savepoint: a purge that fails takes nothing along, and the files it asked
        to remove stay (``delete_after_commit`` drops what a rolled back savepoint
        asked for)."""
        assert kind.purge is not None
        with savepoint(self.session):
            kind.purge(self.session, self.ctx, row)
            self.session.flush()

    def _purge_many(
        self, before: datetime | None, source: str, until: datetime | None = None
    ) -> PurgeReport:
        report = PurgeReport()
        # In the order of the page: an athlete goes before the records that belong to
        # them, and takes with them what the module's purge takes.
        for kind in self.kinds():
            if kind.purge is None:
                continue
            stmt = select(kind.model.id).where(
                kind.model.club_id == self.ctx.club_id, kind.model.deleted_at.is_not(None)
            )
            if before is not None:
                stmt = stmt.where(kind.model.deleted_at < before)
            if until is not None:
                stmt = stmt.where(kind.model.deleted_at <= until)
            for id_ in list(self.session.scalars(stmt.order_by(kind.model.deleted_at))):
                try:
                    # Read again: an earlier purge may have taken this one along.
                    row = self._deleted(kind, id_)
                except NotFound:
                    continue
                try:
                    self._purge(kind, row)
                except PurgeKept:
                    report.kept += 1
                    continue
                except Exception as e:
                    # The type only: a message may carry personal data.
                    log.error("Trash: %s %s was not purged: %s", kind.key, id_, type(e).__name__)
                    report.failed += 1
                    record(
                        self.session,
                        "purge",
                        AUDIT_ENTITY,
                        id_,
                        summary=f"{source}: failed, {kind.key}, {type(e).__name__}",
                        club_id=self.ctx.club_id,
                    )
                    continue
                report.counts[kind.key] = report.counts.get(kind.key, 0) + 1
        if report.total or report.failed:
            parts = [f"{key}={n}" for key, n in sorted(report.counts.items())]
            record(
                self.session,
                "purge",
                AUDIT_ENTITY,
                summary=f"{source}: {', '.join(parts) or 'nothing'}; failed={report.failed}"
                + (f"; kept={report.kept}" if report.kept else ""),
                club_id=self.ctx.club_id,
            )
        return report

    def _title(self, kind: TrashKind, row: Any) -> str:
        try:
            return kind.title(self.session, row) or str(row.id)
        except Exception:
            # One record that cannot name itself must not close the whole page.
            log.exception("Trash: no title for %s %s", kind.key, row.id)
            return str(row.id)

    def _blocked_by(self, kind: TrashKind, row: Any) -> str | None:
        """Label key of the deleted (or lost) record ``row`` belongs to, if any."""
        for attr, model in kind.parents:
            parent_id = getattr(row, attr, None)
            if not parent_id:
                continue
            parent = self.session.get(model, parent_id)
            if parent is None or parent.deleted_at is not None:
                return self._label_of(model)
        return None

    def _label_of(self, model: type[BusinessModel]) -> str:
        for _name, kind in registry.extensions(TRASH_EXTENSION_POINT):
            if kind.model is model:
                return str(kind.label_key)
        return "trash.parent.other"

    def names(self, ids: set[str], t: Any = None) -> dict[str, str]:
        """Who deleted the records. The super-administrator is never named to anyone
        else: another reader sees the neutral word, as in the change log."""
        if not ids:
            return {}
        rows = self.session.execute(
            select(User.id, User.display_name, User.is_superadmin).where(User.id.in_(ids))
        )
        if self.ctx.actor.is_superadmin:
            return {user_id: name for user_id, name, _head in rows}
        gettext = (t or get_translator(get_settings().default_locale)).gettext
        neutral = gettext("trash.deleted_by.admin")
        return {user_id: neutral if head else name for user_id, name, head in rows}


# ---- the daily job ------------------------------------------------------------------------


def run_retention(session: Session, settings: Settings | None = None) -> dict[str, PurgeReport]:
    """The ``core.trash_retention`` job: for every club whose option is on, remove for
    good the deleted records whose day has come (by the club's own clock) and tell the
    administrators about those that go in ``NOTICE_DAYS`` days.

    Each club is its own transaction: a club that fails is logged and the next one goes
    on, and a restart loses nothing, since what was removed is committed and what was
    not is found again by the next run. Returns the reports by club id."""
    settings = settings or get_settings()
    reports: dict[str, PurgeReport] = {}
    for club_id in list(session.scalars(select(Club.id).order_by(Club.id))):
        try:
            report = _club_retention(session, settings, club_id)
        except Exception as e:
            session.rollback()
            log.error("Trash retention failed for club %s: %s", club_id, type(e).__name__)
            partly_failed(e)
            continue
        if report is not None:
            reports[club_id] = report
    return reports


def _club_retention(session: Session, settings: Settings, club_id: str) -> PurgeReport | None:
    # Purges are for administrators: the job acts as one that has no user, and the audit
    # log names it instead of a person.
    actor = Actor(None, auto_actor_name(settings), club_id, Role.ADMIN)
    before = session.info.get("actor")
    bind_actor(session, actor)
    try:
        with acting_as(actor):
            svc = TrashService(session, clock.club_context(session, club_id, actor))
            # Also for a club that switched the removal off: the mark of it is what
            # makes the job hold its hand when the club switches it on again.
            report = svc.purge_expired()
            session.commit()
            if not svc.retention.enabled:
                return None
            svc.notify_expiring()
            session.commit()
            svc.mail_expiring(settings)
            session.commit()
    finally:
        if before is None:
            session.info.pop("actor", None)
        else:
            session.info["actor"] = before
    if report.total or report.failed or report.kept:
        log.info(
            "Trash retention, club %s: %d removed, %d failed, %d kept on purpose",
            club_id,
            report.total,
            report.failed,
            report.kept,
        )
    return report


def _audit_marks(session: Session, club_id: str, today: date) -> ColumnElement[bool]:
    """The entries this module reads as its state (``hold_until``, ``_last_notice``): the
    latest hold, and the notices of the last weeks. Without the hold the job would begin a
    new one; without the notices it would take announced records for unannounced."""
    of_trash = (
        AuditLog.club_id == club_id,
        AuditLog.entity_type == AUDIT_ENTITY,
        AuditLog.entity_id <= today.isoformat(),
    )
    hold = session.scalars(
        select(AuditLog.id)
        .where(*of_trash, AuditLog.action == AUDIT_HOLD)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(1)
    )
    # A day has a notice per channel at most. ``_last_notice`` looks through 4 weeks of
    # them, for the notices up to a week ago too: the latest 8 weeks hold them all.
    notices = session.scalars(
        select(AuditLog.id)
        .where(*of_trash, AuditLog.action == AUDIT_NOTICE)
        .order_by(AuditLog.entity_id.desc().nulls_last())
        .limit(8 * NOTICE_DAYS)
    )
    return AuditLog.id.in_([*hold, *notices])


AUDIT_KEEP = AuditKeep("core.trash", _audit_marks)


def _retention_job(session: Session) -> None:
    run_retention(session)


# Core is not a module and cannot contribute through ``scheduler.job``: the scheduler
# (``app.core.jobs.collect_jobs``) has to take these next to the jobs of the modules.
JOBS = [
    ScheduledJob(
        JOB_ID,
        session_job(_retention_job),
        {"hour": 4, "minute": 10},
        description="Remove deleted records for good after the club's retention (90 days)",
    ),
]

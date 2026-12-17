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
  club's administrators are told once (``TrashPurgeSoon``, and a letter through
  ``app.core.mailer`` when the club has mail).

Files leave the disk after the commit only (``delete_after_commit`` in the module's
purge); backups made earlier are not touched and still hold the record.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import clock
from app.core.audit.service import bind_actor, record
from app.core.config import Settings, get_settings
from app.core.context import Actor, ClubContext, acting_as
from app.core.db import BusinessModel, savepoint
from app.core.errors import ValidationFailed
from app.core.events.bus import DomainEvent, bus
from app.core.i18n import get_translator
from app.core.jobs import ScheduledJob, session_job
from app.core.mailer import mailer_for
from app.core.models import AuditLog, Club, Role, User, UserClub
from app.core.modules.registry import ModuleAccess, registry
from app.core.options import TRASH_DAYS, TRASH_PURGE, ClubOptions
from app.core.rbac.service import PermissionDenied
from app.core.tenancy import NotFound, TenantRepository

log = logging.getLogger(__name__)

TRASH_EXTENSION_POINT = "trash.kind"

# Rows of one kind shown on the page; the newest deletions come first.
PAGE_SIZE = 200
PAGE = "/admin/trash"

# The administrators are told this many days before records go for good.
NOTICE_DAYS = 7
# Who the audit log names for what the daily job removed.
AUTO_ACTOR_NAME = "automatic removal"
AUDIT_ENTITY = "trash"
AUDIT_NOTICE = "notice"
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
    gets the language's translator.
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
    # when it is not removed automatically (the option is off, or the kind has no purge).
    purge_on: date | None = None
    days_left: int | None = None
    # What goes with the record when it is purged, in words (when a translator was given).
    purge_note: str = ""


@dataclass(frozen=True)
class Retention:
    """What the club chose for its deleted records."""

    enabled: bool
    days: int


@dataclass
class PurgeReport:
    """What a purge of many records did: removed records by kind, and how many failed."""

    counts: dict[str, int] = field(default_factory=dict)
    failed: int = 0

    @property
    def total(self) -> int:
        return sum(self.counts.values())


@dataclass(frozen=True, kw_only=True)
class TrashPurgeSoon(DomainEvent):
    """``count`` deleted records of the club go for good on ``purge_on``, in ``days``
    days. Published once a day at most; a module that tells people (notifications)
    subscribes and tells the club's administrators, linking to ``PAGE``."""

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


def _utc(moment: datetime) -> datetime:
    """A stored moment: SQLite gives it back without its (UTC) offset."""
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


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

    @property
    def retention(self) -> Retention:
        if self._retention is None:
            self._retention = retention(self.session, self.ctx.club_id)
        return self._retention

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
        kinds = [self.kind(key)] if key else self.kinds()
        found: list[tuple[TrashKind, Any]] = []
        for kind in kinds:
            rows = self.session.scalars(
                select(kind.model)
                .where(
                    kind.model.club_id == self.ctx.club_id,
                    kind.model.deleted_at.is_not(None),
                )
                .order_by(kind.model.deleted_at.desc())
                .limit(limit)
            )
            found.extend((kind, row) for row in rows)
        found.sort(key=lambda pair: pair[1].deleted_at, reverse=True)
        found = found[:limit]
        names = self._names({row.deleted_by for _kind, row in found if row.deleted_by})
        return [
            self._item(kind, row, names.get(row.deleted_by) if row.deleted_by else None, t)
            for kind, row in found
        ]

    def purgeable_counts(self) -> dict[str, int]:
        """How many records «Очистити все» removes, by kind (kinds with a purge only)."""
        counts = self.counts()
        return {k.key: counts[k.key] for k in self.kinds() if k.purge and counts.get(k.key)}

    def purge(self, key: str, id_: str) -> TrashItem:
        """Remove one deleted record for good, by its kind's own purge."""
        kind = self.kind(key)
        row = self._deleted(kind, id_)
        if kind.purge is None:
            raise TrashError("trash.error.not_purgeable")
        item = self._item(kind, row, None)
        try:
            self._purge(kind, row)
        except ValidationFailed as e:
            raise TrashError(next(iter(e.errors.values()), "trash.error.purge")) from e
        except IntegrityError as e:
            # Something that is not deleted still refers to the record.
            raise TrashError("trash.error.purge") from e
        return item

    def purge_all(self) -> PurgeReport:
        """«Очистити все»: every deleted record whose kind has a purge. One record that
        cannot go does not keep the others. One audit entry with the counts, next to the
        entries of the records themselves."""
        return self._purge_many(None, SOURCE_ALL)

    def purge_expired(self, today: date | None = None) -> PurgeReport:
        """The daily job for this club: the records whose day has come (deleted
        ``retention.days`` days ago or earlier, by the club's calendar). Nothing when the
        club switched the removal off. Doing it twice removes nothing more."""
        keep = self.retention
        if not keep.enabled:
            return PurgeReport()
        today = today or self.ctx.today()
        # Deleted on the day ``today - days`` or before: the first moment that stays is
        # the start of the next day.
        before = _day_start(today - timedelta(days=keep.days - 1), self._zone())
        return self._purge_many(before, f"{SOURCE_AUTO}, {keep.days} days")

    def expiring(self, today: date | None = None, ahead: int = NOTICE_DAYS) -> int:
        """How many records the job removes in exactly ``ahead`` days."""
        keep = self.retention
        if not keep.enabled:
            return 0
        today = today or self.ctx.today()
        first = today + timedelta(days=ahead - keep.days)
        start = _day_start(first, self._zone())
        end = _day_start(first + timedelta(days=1), self._zone())
        total = 0
        for kind in self.kinds():
            if kind.purge is None:
                continue
            total += int(
                self.session.scalar(
                    select(func.count())
                    .select_from(kind.model)
                    .where(
                        kind.model.club_id == self.ctx.club_id,
                        kind.model.deleted_at >= start,
                        kind.model.deleted_at < end,
                    )
                )
                or 0
            )
        return total

    def notify_expiring(self, today: date | None = None) -> int:
        """Tell the administrators, once a day at most, that records go for good in
        ``NOTICE_DAYS`` days. Returns how many records the notice is about (0: nothing
        was said). The audit entry of the day is the mark that it was said: a second run,
        or a second worker, finds it. The caller commits; the event goes out then."""
        today = today or self.ctx.today()
        count = self.expiring(today)
        if not count:
            return 0
        said = self.session.scalar(
            select(AuditLog.id)
            .where(
                AuditLog.club_id == self.ctx.club_id,
                AuditLog.action == AUDIT_NOTICE,
                AuditLog.entity_type == AUDIT_ENTITY,
                AuditLog.entity_id == today.isoformat(),
            )
            .limit(1)
        )
        if said is not None:
            return 0
        record(
            self.session,
            AUDIT_NOTICE,
            AUDIT_ENTITY,
            today.isoformat(),
            summary=f"{count} record(s) go for good in {NOTICE_DAYS} days",
            club_id=self.ctx.club_id,
        )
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
        if kind.purge is not None and keep.enabled:
            purge_on = purge_day(row.deleted_at, keep.days, self._zone())
            days_left = max(0, (purge_on - self.ctx.today()).days)
        return TrashItem(
            kind=kind,
            id=row.id,
            title=self._title(kind, row),
            deleted_at=row.deleted_at,
            deleted_by=deleted_by,
            blocked_by=self._blocked_by(kind, row),
            purgeable=kind.purge is not None,
            purge_on=purge_on,
            days_left=days_left,
            purge_note=self._note(kind, row, t) if t is not None else "",
        )

    def _note(self, kind: TrashKind, row: Any, t: Any) -> str:
        if kind.purge is None or kind.purge_note is None:
            return ""
        try:
            return kind.purge_note(self.session, self.ctx, row, t) or ""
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

    def _purge_many(self, before: datetime | None, source: str) -> PurgeReport:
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
            for id_ in list(self.session.scalars(stmt.order_by(kind.model.deleted_at))):
                try:
                    # Read again: an earlier purge may have taken this one along.
                    row = self._deleted(kind, id_)
                except NotFound:
                    continue
                try:
                    self._purge(kind, row)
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
                summary=f"{source}: {', '.join(parts) or 'nothing'}; failed={report.failed}",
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

    def _names(self, ids: set[str]) -> dict[str, str]:
        if not ids:
            return {}
        rows = self.session.execute(select(User.id, User.display_name).where(User.id.in_(ids)))
        return {user_id: name for user_id, name in rows}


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
            continue
        if report is not None:
            reports[club_id] = report
    return reports


def _club_retention(session: Session, settings: Settings, club_id: str) -> PurgeReport | None:
    if not retention(session, club_id).enabled:
        return None
    # Purges are for administrators: the job acts as one that has no user, and the audit
    # log names it instead of a person.
    actor = Actor(None, AUTO_ACTOR_NAME, club_id, Role.ADMIN)
    before = session.info.get("actor")
    bind_actor(session, actor)
    try:
        with acting_as(actor):
            svc = TrashService(session, clock.club_context(session, club_id, actor))
            report = svc.purge_expired()
            session.commit()
            count = svc.notify_expiring()
            session.commit()
            if count:
                _mail_notice(session, settings, club_id, count)
    finally:
        if before is None:
            session.info.pop("actor", None)
        else:
            session.info["actor"] = before
    if report.total or report.failed:
        log.info(
            "Trash retention, club %s: %d removed, %d failed", club_id, report.total, report.failed
        )
    return report


def _mail_notice(session: Session, settings: Settings, club_id: str, count: int) -> None:
    """The notice as a letter to the club's administrators, when the club has mail
    (``app.core.mailer``). Never raises and never logs an address."""
    try:
        mailer = mailer_for(session, settings, club_id)
        if mailer is None:
            return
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
        addresses = session.scalars(
            select(User.email)
            .join(UserClub, UserClub.user_id == User.id)
            .where(
                UserClub.club_id == club_id,
                UserClub.role == Role.ADMIN.value,
                User.deleted_at.is_(None),
                User.is_active.is_(True),
                User.email.is_not(None),
            )
        )
        for to in sorted({a for a in addresses if a}):
            mailer.send(session, settings, club_id, to, t.gettext("trash.notice.subject"), text)
    except Exception as e:
        log.error("Trash notice was not mailed for club %s: %s", club_id, type(e).__name__)


def _retention_job(session: Session) -> None:
    run_retention(session)


# Core is not a module and cannot contribute through ``scheduler.job``: the scheduler
# (``app.core.jobs.collect_jobs``) has to take these next to the jobs of the modules.
JOBS = [
    ScheduledJob(
        "core.trash_retention",
        session_job(_retention_job),
        {"hour": 4, "minute": 10},
        description="Remove deleted records for good after the club's retention (90 days)",
    ),
]

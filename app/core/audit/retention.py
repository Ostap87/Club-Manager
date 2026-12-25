"""How long the change log is kept, and the one path by which an entry leaves it.

Two terms, both the club's options (``core.audit_days``, ``core.audit_important_days``),
which only the super-administrator sees and changes: ordinary entries 90 days (90 to 730),
important ones 365 days (365 to 1825, never shorter than the ordinary term). The class of
an entry is decided when it is written (``kinds.is_important``) and stored with it.

The daily job (``core.audit_retention``) removes, club by club and by the club's own
clock, the entries whose day has come: an entry of the day D goes on the day D + term. The
entries that belong to no club (a refused sign-in of an unknown login) go the same way, by
the longest terms any club chose. Every removal writes one entry with how many went and up
to which day, in the same transaction.

**Nothing goes unannounced.** The first time the job sees a club, and every time it finds
other terms than before, it holds its hand for ``HOLD_DAYS`` days, as the trash does
(``app.core.trash``): the mark is an entry of the log. Until then the page «Журнал змін»,
the row of the option and «Потребує уваги» say how many entries will go and when, so a term
lowered by mistake can be put back before anything is lost.

**A mark is trusted only while the job runs day after day.** ``audit_retention_run`` holds
the day of its last run for each club. A server that was off for more than ``MAX_GAP_DAYS``
days, a clock that jumped, a database restored from a copy: the notice was not on the pages
for the days before, so a new hold begins (``trusted``, also for the trash).

**What the program itself reads from the log** stays while it is needed, whatever the
terms: ``AuditKeep``, contributed under ``AUDIT_KEEP_EXTENSION_POINT`` (core's own: the marks
of the trash and of this job). A module that reads ``audit_log`` as its state contributes
one, unless it looks back less than ``AUDIT_DAYS_MIN`` days.

**Append-only for everything else.** The database refuses an UPDATE, and a DELETE of any
entry that is younger than the shortest term or is not named in ``audit_removal``
(core_0018). This module is the only code that writes that table; no page and no API calls
it (``tests/unit/test_audit_coverage.py``).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any

from sqlalchemy import ColumnElement, delete, func, insert, or_, select, true
from sqlalchemy.orm import Session

from app.core import clock, timezones
from app.core.audit.service import bind_actor, record
from app.core.config import Settings, get_settings
from app.core.context import Actor, acting_as
from app.core.db import begin_write, utcnow
from app.core.i18n import Translator, get_translator
from app.core.jobs import ScheduledJob, partly_failed, session_job
from app.core.models import AuditLog, AuditRemoval, AuditRetentionRun, Club, TrashRetentionRun
from app.core.modules.registry import registry
from app.core.options import (
    AUDIT_DAYS,
    AUDIT_DAYS_MIN,
    AUDIT_IMPORTANT_DAYS,
    AUDIT_IMPORTANT_MIN,
    ClubOptions,
    OptionInvalid,
    OptionValue,
    reset_cache,
)

log = logging.getLogger(__name__)

AUDIT_KEEP_EXTENSION_POINT = "audit.keep"
ENTITY = "audit_log"
HOLD = "retention"  # the mark of a hold: ``entity_id`` is the day it began
REMOVED = "purge"
HOLD_DAYS = 7
# The longest break between two runs of the job (in days of the calendar) that a hold
# survives: shorter than the hold itself, or a server that is off for exactly the week of
# the notice would remove on its first run what nobody could read about. Three: a computer
# that rests over a weekend (Friday's run, then Monday's) keeps its hold, and the notice
# was on the pages on the day the hold began and at least every third day after it.
MAX_GAP_DAYS = 3
JOB_ID = "core.audit_retention"
AUTO_ACTOR_KEY = "trash.auto.actor"
# Entries removed in one transaction (with the entry that tells about them): the database
# is free for others in between.
CHUNK = 5000
ERROR_LONGER = "audit.retention.error.longer"
ERROR_SHORTER = "audit.retention.error.shorter"


@dataclass(frozen=True)
class AuditKeep:
    """Entries the program reads as its state: they stay while ``rows`` matches them.

    ``rows(session, club_id, today)`` gives the condition on ``AuditLog`` (None: nothing to
    keep for this club). Keep as little as the reader needs."""

    key: str
    rows: Callable[[Session, str, date], ColumnElement[bool] | None]


@dataclass(frozen=True)
class Terms:
    days: int
    important_days: int

    @property
    def state(self) -> list[int]:
        return [self.days, self.important_days]


@dataclass(frozen=True)
class Pending:
    """Entries that go for good on ``on``, when the hold ends."""

    ordinary: int
    important: int
    on: date

    @property
    def count(self) -> int:
        return self.ordinary + self.important


def terms(session: Session, club_id: str) -> Terms:
    options = ClubOptions(session, club_id)
    days = max(int(options.get(AUDIT_DAYS)), AUDIT_DAYS_MIN)
    important = max(int(options.get(AUDIT_IMPORTANT_DAYS)), AUDIT_IMPORTANT_MIN, days)
    return Terms(days, important)


RunDay = type[AuditRetentionRun] | type[TrashRetentionRun]


def trusted(session: Session, run: RunDay, scope: str, since: datetime, today: date) -> bool:
    """Whether the days since ``since``, when a hold began, were days on which the job
    of ``run`` worked and the pages told what will go: no long gap since its last run (nor
    a run in the future), and no copy of the database restored since."""
    last = session.scalar(select(run.last_day).where(run.scope == scope))
    if last is None or not 0 <= (today - last).days <= MAX_GAP_DAYS:
        return False
    restored = select(AuditLog.id).where(
        AuditLog.club_id.is_(None),
        AuditLog.entity_type == "backup",
        AuditLog.action == "backup",
        AuditLog.summary == "restored",
        AuditLog.created_at >= since,
        AuditLog.created_at <= utcnow(),
    )
    return session.scalar(restored.limit(1)) is None


def ran(session: Session, run: RunDay, scope: str, today: date) -> None:
    """The job of ``run`` worked today."""
    session.merge(run(scope=scope, last_day=today))
    session.flush()


def _keeps() -> list[AuditKeep]:
    from app.core.trash import AUDIT_KEEP as TRASH_KEEP  # it imports the options and jobs

    out = [TRASH_KEEP]
    for module, item in registry.extensions(AUDIT_KEEP_EXTENSION_POINT):
        if not isinstance(item, AuditKeep):
            raise TypeError(f"{module}: {AUDIT_KEEP_EXTENSION_POINT} items must be AuditKeep")
        out.append(item)
    return out


class AuditRetention:
    """The retention of one club's entries; ``club_id`` None: the entries of no club."""

    def __init__(self, session: Session, club_id: str | None) -> None:
        self.session = session
        self.club_id = club_id
        self._terms: Terms | None = None

    @property
    def terms(self) -> Terms:
        if self._terms is None:
            if self.club_id is not None:
                self._terms = terms(self.session, self.club_id)
            else:
                every = [terms(self.session, c) for c in self.session.scalars(select(Club.id))]
                self._terms = Terms(
                    max((t.days for t in every), default=AUDIT_DAYS_MIN),
                    max((t.important_days for t in every), default=AUDIT_IMPORTANT_MIN),
                )
        return self._terms

    def _zone(self) -> tzinfo:
        if self.club_id is None:
            return timezones.installation_zone()
        return clock.club_timezone(self.session, self.club_id)

    def today(self) -> date:
        if self.club_id is None:
            return clock.local_now_in(timezones.installation_zone()).date()
        return clock.club_today(self.session, self.club_id)

    def _club(self) -> ColumnElement[bool]:
        if self.club_id is None:
            return AuditLog.club_id.is_(None)
        return AuditLog.club_id == self.club_id

    # ---- the hold -----------------------------------------------------------------------

    def _mark(self, today: date) -> Any:
        """The latest hold. One dated after today was written by a clock that was ahead."""
        return self.session.execute(
            select(AuditLog.id, AuditLog.entity_id, AuditLog.changes, AuditLog.created_at)
            .where(
                self._club(),
                AuditLog.action == HOLD,
                AuditLog.entity_type == ENTITY,
                AuditLog.entity_id <= today.isoformat(),
            )
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .limit(1)
        ).first()

    @property
    def _scope(self) -> str:
        return self.club_id or ""

    def hold_until(self, today: date | None = None, *, start: bool = False) -> date:
        """The first day entries are removed under the terms chosen now. Terms the job has
        not seen yet, and a mark it cannot trust, count from today; ``start`` (the job
        only) writes the mark."""
        today = today or self.today()
        chosen = self.terms
        mark = self._mark(today)
        changes = (mark.changes or {}) if mark is not None else {}
        before = [(changes.get(k) or [None, None])[1] for k in ("retention_days", "important_days")]
        if (
            mark is not None
            and before == chosen.state
            and trusted(self.session, AuditRetentionRun, self._scope, mark.created_at, today)
        ):
            try:
                return date.fromisoformat(mark.entity_id or "") + timedelta(days=HOLD_DAYS)
            except ValueError:
                pass
        if start:
            record(
                self.session,
                HOLD,
                ENTITY,
                today.isoformat(),
                changes={
                    "retention_days": [before[0], chosen.days],
                    "important_days": [before[1], chosen.important_days],
                },
                club_id=self.club_id,
            )
        return today + timedelta(days=HOLD_DAYS)

    def pending(self, today: date | None = None) -> Pending | None:
        """What goes when the present hold ends; None when nothing waits for it."""
        today = today or self.today()
        # Mostly nothing is that old yet: one short look, the rest is not asked for.
        latest = self._before(today + timedelta(days=HOLD_DAYS), self.terms.days)
        old = select(AuditLog.id).where(self._club(), AuditLog.created_at < latest).limit(1)
        if self.session.scalar(old) is None:
            return None
        on = self.hold_until(today)
        if today >= on:
            return None
        found = {
            bool(important): int(n)
            for important, n in self.session.execute(
                select(AuditLog.important, func.count())
                .where(self._expired(on))
                .group_by(AuditLog.important)
            )
        }
        return Pending(found.get(False, 0), found.get(True, 0), on) if found else None

    # ---- the removal --------------------------------------------------------------------

    def _before(self, today: date, days: int) -> datetime:
        """Entries made before this moment have been kept for ``days`` days by ``today``."""
        first_kept = today - timedelta(days=days - 1)
        return datetime.combine(first_kept, time.min, tzinfo=self._zone()).astimezone(UTC)

    def _expired(self, today: date) -> ColumnElement[bool]:
        chosen = self.terms
        ordinary = self._before(today, chosen.days)
        important = self._before(today, chosen.important_days)
        kept: list[ColumnElement[bool]] = []
        mark = self._mark(today)
        if mark is not None:
            kept.append(AuditLog.id == mark.id)
        if self.club_id is not None:
            for keep in _keeps():
                rows = keep.rows(self.session, self.club_id, today)
                if rows is not None:
                    kept.append(rows)
        return (
            self._club()
            & (AuditLog.created_at < ordinary)
            & (AuditLog.important.is_(False) | (AuditLog.created_at < important))
            # A condition that is unknown (a NULL column) keeps nothing.
            & (~func.coalesce(or_(*kept), False) if kept else true())
        )

    def remove_expired(self, today: date | None = None) -> int:
        """The day's work: how many entries went. Marks new terms and removes nothing
        while the hold lasts. Commits after every ``CHUNK`` entries; a second run of the
        day finds nothing more."""
        today = today or self.today()
        begin_write(self.session)
        on = self.hold_until(today, start=True)
        ran(self.session, AuditRetentionRun, self._scope, today)
        self.session.commit()
        if today < on:
            return 0
        total = 0
        while removed := self._remove_chunk(today):
            total += removed
        return total

    def _remove_chunk(self, today: date) -> int:
        begin_write(self.session)
        # The terms may have been changed since the run began, in another process too.
        # Read again under the write lock, so that no change comes in between.
        for club_id in [self.club_id] if self.club_id else self.session.scalars(select(Club.id)):
            reset_cache(club_id)
        self._terms = None
        if today < self.hold_until(today, start=True):
            self.session.commit()
            return 0
        rows = self.session.execute(
            select(AuditLog.id)
            .where(self._expired(today))
            .order_by(AuditLog.created_at)
            .limit(CHUNK)
        ).all()
        if not rows:
            self.session.rollback()
            return 0
        self.session.execute(insert(AuditRemoval), [{"entry_id": r.id} for r in rows])
        ordinary, important = self._delete_named(False), self._delete_named(True)
        if not ordinary + important:  # somebody else's run took them
            self.session.rollback()
            return 0
        self.session.execute(delete(AuditRemoval).execution_options(synchronize_session=False))
        changes: dict[str, Any] = {}
        if ordinary:
            changes["removed"] = [None, ordinary]
            changes["removed_until"] = [None, _day(today, self.terms.days)]
        if important:
            changes["removed_important"] = [None, important]
            changes["removed_important_until"] = [None, _day(today, self.terms.important_days)]
        record(self.session, REMOVED, ENTITY, changes=changes, club_id=self.club_id)
        self.session.commit()
        return ordinary + important

    def _delete_named(self, important: bool) -> int:
        """Delete the named entries of one class: how many really went."""
        done = self.session.execute(
            delete(AuditLog)
            .where(
                AuditLog.id.in_(select(AuditRemoval.entry_id)),
                AuditLog.important.is_(important),
            )
            .execution_options(synchronize_session=False)
        )
        return int(done.rowcount)  # type: ignore[attr-defined]


def _day(today: date, days: int) -> str:
    """The last day whose entries are gone."""
    return (today - timedelta(days=days)).isoformat()


# ---- the options --------------------------------------------------------------------------


def check_days(session: Session, club_id: str, value: OptionValue) -> None:
    longest = int(ClubOptions(session, club_id).get(AUDIT_IMPORTANT_DAYS))
    if int(value) > longest:
        raise OptionInvalid(ERROR_LONGER, days=longest)


def check_important_days(session: Session, club_id: str, value: OptionValue) -> None:
    shortest = int(ClubOptions(session, club_id).get(AUDIT_DAYS))
    if int(value) < shortest:
        raise OptionInvalid(ERROR_SHORTER, days=shortest)


def pending_text(
    session: Session, club_id: str, t: Translator, *, important: bool | None = None
) -> str:
    """How many entries go when the present hold ends, and on which day; empty when none
    does. ``important``: of this class alone."""
    found = AuditRetention(session, club_id).pending()
    if found is None:
        return ""
    count = found.count
    if important is not None:
        count = found.important if important else found.ordinary
    if not count:
        return ""
    return t.ngettext("audit.retention.pending", count, day=found.on.strftime("%d.%m.%Y"))


def kept_text(session: Session, club_id: str, t: Translator) -> str:
    """How long the club's entries are kept, in one sentence."""
    chosen = terms(session, club_id)
    return t.gettext(
        "audit.retention.kept",
        days=t.ngettext("audit.retention.days_n", chosen.days),
        important=t.ngettext("audit.retention.days_n", chosen.important_days),
    )


# ---- the daily job ------------------------------------------------------------------------


def run_retention(session: Session, settings: Settings | None = None) -> dict[str | None, int]:
    """The ``core.audit_retention`` job. Each club stands alone: one that fails is logged
    and the next goes on. Returns how many entries went, by club (None: of no club)."""
    settings = settings or get_settings()
    name = get_translator(settings.default_locale).gettext(AUTO_ACTOR_KEY)
    out: dict[str | None, int] = {}
    before = session.info.get("actor")
    for club_id in [*session.scalars(select(Club.id).order_by(Club.id)), None]:
        actor = Actor(None, name, club_id, None)
        bind_actor(session, actor)
        try:
            with acting_as(actor):
                out[club_id] = AuditRetention(session, club_id).remove_expired()
        except Exception as e:
            session.rollback()
            log.error("Change log retention failed for %s: %s", club_id, type(e).__name__)
            partly_failed(e)
        finally:
            if before is None:
                session.info.pop("actor", None)
            else:
                session.info["actor"] = before
    return out


def _job(session: Session) -> None:
    run_retention(session)


JOBS = [
    ScheduledJob(
        JOB_ID,
        session_job(_job),
        {"hour": 4, "minute": 40},
        description="Remove entries of the change log after the club's retention",
    ),
]

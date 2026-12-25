"""«Потребує уваги»: collects the items of every source the viewer may see and keeps what
the viewer postponed or marked as solved.

What a mark means (docs/architecture.md, "What needs attention"):

* it is personal: it takes the item off the page of the person who made it, of nobody
  else;
* it is about one *occurrence* of the cause: the item is shown again at once when the
  cause becomes another matter (the certificate that was running out has run out, the
  debt has another amount);
* a postponed item is also shown again on its day;
* a cause that went away takes its mark with it (``sweep``), so the same cause coming
  back later is news again;
* "solved" does not change the record: while the cause stays, the item is on the tab
  «Вирішені», from where it can be returned.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.attention import (
    ATTENTION_EXTENSION_POINT,
    DANGER,
    AttentionItem,
    AttentionQuery,
    AttentionSource,
)
from app.core.clock import club_context
from app.core.config import get_settings
from app.core.context import Actor, ClubContext
from app.core.db import savepoint, utcnow
from app.core.errors import ValidationFailed
from app.core.i18n import Translator, get_translator
from app.core.jobs import partly_failed
from app.core.models import STAFF_ROLES, User
from app.core.modules.registry import ModuleAccess, registry
from app.core.options import ClubOptions
from app.core.rbac.admin_rights import has_admin_right
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.core.ui import blocked_path, module_hidden
from app.modules.attention.models import AttentionMark, MarkState
from app.modules.attention.options import REQUEST_HOURS

log = logging.getLogger(__name__)

MODULE = "attention"
OPEN = "open"
STATES = (OPEN, MarkState.SNOOZED.value, MarkState.RESOLVED.value)
ACTIVE_MARKS = (MarkState.SNOOZED.value, MarkState.RESOLVED.value)
SNOOZE_MAX_DAYS = 365
KEY_MAX = 120

ERROR_UNTIL = "attention.error.until"
ERROR_CHANGED = "attention.error.changed"


def fingerprint(occurrence: str) -> str:
    """The occurrence as it is stored and sent: short, and it tells nobody the amount of
    a debt or the state of a certificate."""
    return hashlib.sha256(occurrence.encode()).hexdigest()[:32]


@dataclass(frozen=True)
class Entry:
    """An item with what the viewer decided about it."""

    source: AttentionSource
    item: AttentionItem
    occurrence: str  # the fingerprint a decision is stored with
    # What the page sends back: it also changes with the item's ``moment``.
    version: str
    state: str
    until: date | None
    # The page of the item; empty when the viewer cannot open it.
    href: str

    @property
    def order(self) -> tuple[bool, date, str]:
        """Most urgent first: what is broken or overdue, then the earliest day."""
        day = self.item.due or self.item.since or date.max
        return (self.item.tone != DANGER, day, self.item.subject.casefold())


@dataclass
class Group:
    source: AttentionSource
    entries: list[Entry]

    @property
    def urgent(self) -> int:
        """How many are broken or overdue."""
        return sum(e.item.tone == DANGER for e in self.entries)


@dataclass
class Overview:
    entries: list[Entry] = field(default_factory=list)
    # Every source the viewer has, in the order of the page.
    sources: list[AttentionSource] = field(default_factory=list)
    # The sources that could not answer just now.
    failed: list[AttentionSource] = field(default_factory=list)
    # The entries nobody is shown now (``AttentionItem.quiet``), for ``sweep`` alone.
    quiet: list[Entry] = field(default_factory=list)
    _by_athlete: dict[str, list[Entry]] | None = field(default=None, repr=False)

    def in_state(self, state: str) -> list[Entry]:
        return sorted((e for e in self.entries if e.state == state), key=lambda e: e.order)

    def counts(self) -> dict[str, int]:
        out = dict.fromkeys(STATES, 0)
        for e in self.entries:
            out[e.state] += 1
        return out

    def failed_names(self, t: Translator) -> str:
        return ", ".join(t.gettext(s.label_key) for s in self.failed)

    def groups(self, state: str) -> list[Group]:
        entries = self.in_state(state)
        out = []
        for s in self.sources:
            mine = [e for e in entries if e.source.key == s.key]
            if mine:
                out.append(Group(s, mine))
        return out

    def also(self, entry: Entry) -> list[Entry]:
        """What else waits about the same athlete, one entry of each other kind."""
        if not entry.item.athlete_id:
            return []
        if self._by_athlete is None:
            self._by_athlete = {}
            for e in self.in_state(OPEN):
                if e.item.athlete_id:
                    self._by_athlete.setdefault(e.item.athlete_id, []).append(e)
        found: dict[str, Entry] = {}
        for e in self._by_athlete.get(entry.item.athlete_id, []):
            if e.source.key != entry.source.key:
                found.setdefault(e.source.key, e)
        return list(found.values())


class MarkRepository(TenantRepository[AttentionMark]):
    model = AttentionMark


def installed_sources() -> list[tuple[str, AttentionSource]]:
    """(module, source) of every installed module, in the order of the page."""
    out = []
    for module, source in registry.extensions(ATTENTION_EXTENSION_POINT):
        if not isinstance(source, AttentionSource):
            raise TypeError(f"{module}: {ATTENTION_EXTENSION_POINT} items must be AttentionSource")
        out.append((module, source))
    return sorted(out, key=lambda x: (x[1].order, x[1].key))


def viewer_sources(
    session: Session, actor: Actor, perms: PermissionService, access: ModuleAccess
) -> Iterator[AttentionSource]:
    """One by one, so that who needs only the first does not pay for the rest."""
    if actor.role is None or actor.role.value not in STAFF_ROLES:
        return
    for module, source in installed_sources():
        if (
            access.is_enabled(module, actor.role)
            and not module_hidden(session, actor, module)
            and _allowed(session, actor, perms, source)
        ):
            yield source


def _allowed(
    session: Session, actor: Actor, perms: PermissionService, source: AttentionSource
) -> bool:
    if source.superadmin_only and not actor.is_superadmin:
        return False
    if source.admin_right and not (
        actor.is_admin and has_admin_right(session, actor, source.admin_right)
    ):
        return False
    return (
        all(perms.can_read(r) for r in source.permissions)
        and all(perms.decision(a) == Decision.ALLOW for a in source.actions)
        and all(perms.decision(a) != Decision.DENY for a in source.or_proposals)
    )


class AttentionService:
    def __init__(
        self, session: Session, ctx: ClubContext, perms: PermissionService, t: Translator
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.t = t
        self.marks = MarkRepository(session, ctx)

    # ---- reading ------------------------------------------------------------------------

    def sources(self) -> list[AttentionSource]:
        """The sources of the modules that are on for the viewer, not hidden from them,
        whose records they may read."""
        access = ModuleAccess(self.session, self.ctx.club_id)
        return list(viewer_sources(self.session, self.ctx.actor, self.perms, access))

    def _my_marks(self) -> dict[tuple[str, str], AttentionMark]:
        stmt = self.marks.query().where(
            AttentionMark.user_id == self.ctx.actor.user_id,
            AttentionMark.state.in_(ACTIVE_MARKS),
        )
        return {(m.source, m.item): m for m in self.marks.list(stmt)}

    def _href(self, href: str) -> str:
        """The item's page, or nothing when its section is hidden from the viewer."""
        if href and blocked_path(self.session, self.ctx.actor, urlsplit(href).path):
            return ""
        return href

    def overview(self, only: Iterable[str] | None = None) -> Overview:
        """Every item the viewer may see, with their own marks. ``only``: the keys of the
        sources to ask."""
        wanted = None if only is None else set(only)
        out = Overview(sources=self.sources())
        hours = int(ClubOptions(self.session, self.ctx.club_id).get(REQUEST_HOURS))
        query = AttentionQuery(self.session, self.ctx, self.perms, self.t, hours)
        marks = self._my_marks() if out.sources else {}
        today = self.ctx.today()
        for source in out.sources:
            if wanted is not None and source.key not in wanted:
                continue
            try:
                items = list(source.items(query))
            except Exception as e:  # one broken source must not take the others with it
                # The type only: the message may carry personal data or a server's answer.
                log.error("Attention source %s failed: %s", source.key, type(e).__name__)
                # PostgreSQL refuses every query after a failed one until this. Nothing is
                # lost: the items are worked out before anything is written.
                self.session.rollback()
                out.failed.append(source)
                continue
            seen: set[str] = set()
            for item in items:
                if item.key in seen or len(item.key) > KEY_MAX:
                    log.error("Attention source %s: a repeated or too long key", source.key)
                    continue
                seen.add(item.key)
                occurrence = fingerprint(item.occurrence)
                mark = marks.get((source.key, item.key))
                in_force = mark is not None and _in_force(mark, item, occurrence, today)
                moment = item.moment
                version = (
                    fingerprint(f"{item.occurrence}@{_aware(moment).isoformat()}")
                    if moment
                    else occurrence
                )
                (out.quiet if item.quiet else out.entries).append(
                    Entry(
                        source,
                        item,
                        occurrence,
                        version,
                        mark.state if mark is not None and in_force else OPEN,
                        mark.until if mark is not None and in_force else None,
                        self._href(item.href),
                    )
                )
        return out

    # ---- the viewer's decisions -----------------------------------------------------------

    def _entry(self, source: str, key: str, occurrence: str | None) -> Entry:
        """The item as the viewer sees it now. Somebody else's item does not exist; an
        item that has changed since the page was opened is not decided on blindly."""
        found = next((e for e in self.overview([source]).entries if e.item.key == key), None)
        if found is None:
            raise NotFound(f"attention item {source}")
        if occurrence and occurrence != found.version:
            raise ValidationFailed({"occurrence": ERROR_CHANGED})
        return found

    def _set(self, entry: Entry, state: MarkState, until: date | None) -> Entry:
        user_id = self.ctx.actor.user_id
        if user_id is None:
            raise PermissionDenied("attention")
        values = {"occurrence": entry.occurrence, "state": state.value, "until": until}
        stmt = self.marks.query().where(
            AttentionMark.user_id == user_id,
            AttentionMark.source == entry.source.key,
            AttentionMark.item == entry.item.key,
        )
        mark = self.session.scalar(stmt)
        if mark is None:
            try:
                with savepoint(self.session):
                    self.marks.add(
                        AttentionMark(
                            user_id=user_id,
                            source=entry.source.key,
                            item=entry.item.key,
                            **values,
                        )
                    )
                    self.session.flush()
            except IntegrityError:  # the same button pressed twice at once
                mark = self.session.scalar(stmt)
                if mark is None:
                    raise
        if mark is not None:
            self.marks.update(mark, values)
            # Also when nothing else changed: "solved" again, about something newer.
            mark.updated_at = utcnow()
            self.session.flush()
        shown = OPEN if state is MarkState.CLEARED else state.value
        return replace(entry, state=shown, until=until)

    def snooze(
        self, source: str, key: str, until: date | None, occurrence: str | None = None
    ) -> Entry:
        """Put the item aside until ``until``: from tomorrow, at most a year ahead."""
        today = self.ctx.today()
        if until is None or not today < until <= today + timedelta(days=SNOOZE_MAX_DAYS):
            raise ValidationFailed({"until": ERROR_UNTIL})
        return self._set(self._entry(source, key, occurrence), MarkState.SNOOZED, until)

    def resolve(self, source: str, key: str, occurrence: str | None = None) -> Entry:
        return self._set(self._entry(source, key, occurrence), MarkState.RESOLVED, None)

    def reopen(self, source: str, key: str) -> Entry:
        """Return a postponed or solved item to the list."""
        entry = self._entry(source, key, None)
        if entry.state == OPEN:
            return entry
        return self._set(entry, MarkState.CLEARED, None)


def has_sources(
    session: Session, actor: Actor, perms: PermissionService, access: ModuleAccess
) -> bool:
    """Whether the page can ever show this person anything (``NavItem.useful``)."""
    return next(viewer_sources(session, actor, perms, access), None) is not None


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _in_force(mark: AttentionMark, item: AttentionItem, occurrence: str, today: date) -> bool:
    if mark.occurrence != occurrence:
        return False
    if item.moment is not None and _aware(item.moment) > _aware(mark.updated_at):
        return False  # something newer than the decision
    if mark.state == MarkState.SNOOZED.value:
        return mark.until is not None and mark.until > today
    return mark.state == MarkState.RESOLVED.value


# ---- the job ------------------------------------------------------------------------------


def sweep(session: Session) -> int:
    """Clear the marks that are no longer in force: the day has come, the cause went away
    or became another matter. Without it a debt paid and made again to the same amount
    would stay hidden under last month's "solved". Each person's items are worked out with
    their own rights; a mark whose source the person cannot ask now (the module is off,
    the right was taken, the source failed) is left alone. Commits; returns the count."""
    pairs = session.execute(
        select(AttentionMark.club_id, AttentionMark.user_id)
        .where(AttentionMark.state.in_(ACTIVE_MARKS), AttentionMark.deleted_at.is_(None))
        .distinct()
        .order_by(AttentionMark.club_id, AttentionMark.user_id)
    ).all()
    cleared = 0
    t = get_translator(get_settings().default_locale)
    for club_id, user_id in pairs:
        try:
            cleared += _sweep_person(session, club_id, user_id, t)
            session.commit()
        except Exception as e:  # one person's trouble must not leave the others unswept
            session.rollback()
            log.error("Attention sweep failed for one person: %s", type(e).__name__)
            partly_failed(e)
    return cleared


def _sweep_person(session: Session, club_id: str, user_id: str, t: Translator) -> int:
    user = session.get(User, user_id)
    if user is None or not user.is_active or user.deleted_at is not None:
        return 0
    if not ModuleAccess(session, club_id).is_enabled(MODULE):
        return 0
    actor = Actor(user_id, user.display_name, club_id, user.role_in(club_id), user.is_superadmin)
    ctx = club_context(session, club_id, actor)
    svc = AttentionService(session, ctx, PermissionService(session, actor), t)
    before = {place: (m.id, _decision(m)) for place, m in svc._my_marks().items()}
    overview = svc.overview({source for source, _key in before})
    asked = {s.key for s in overview.sources} - {s.key for s in overview.failed}
    found = [*overview.entries, *overview.quiet]
    in_force = {(e.source.key, e.item.key) for e in found if e.state != OPEN}
    cleared = 0
    for place, (mark_id, decision) in before.items():
        if place[0] not in asked or place in in_force:
            continue
        # Read again: the person may have decided anew while the items were worked out.
        mark = session.scalar(
            svc.marks.query()
            .where(AttentionMark.id == mark_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if mark is not None and _decision(mark) == decision:
            svc.marks.update(mark, {"state": MarkState.CLEARED.value, "until": None})
            cleared += 1
    return cleared


def _decision(mark: AttentionMark) -> tuple[str, date | None, str, datetime]:
    return mark.state, mark.until, mark.occurrence, _aware(mark.updated_at)

"""Personal data past its period: what the club could let go of, for a person to decide.

A module names a kind of records that lose their purpose with time under the extension
point ``retention.kind``::

    extensions={RETENTION_EXTENSION_POINT: [RetentionKind("medical_certificate", ...)]}

The page ``/admin/personal-data`` shows each kind with its period and how many records are
past it. **Nothing goes by itself**: a person with the right opens the list, chooses
records and confirms. What is chosen is deleted by the module's own service into the trash
(``app.core.trash``), from where it can be brought back, and leaves for good only there,
with the trash's own days, notice and hold.

Records other things rest on are kept: ``retention.keep`` lets a module say which athletes
have something that must outlive the card (payments, a thing of the club not returned).
Such records are counted and named with the reason, and cannot be chosen.

The same providers hold a card that is already deleted: the removal for good of an athlete
(the trash's daily job, «Видалити назавжди», «Очистити все») asks them and refuses with
the provider's reason (``AthleteService.purge``), since the database would take the
payments along with the card. A provider whose reason is only about the card's period
(``for_good=False``: a trial not long ago) does not hold a card somebody deleted by hand.

The periods are the club's (``Club.settings["personal_data"]``). They are a suggestion of
the program, not a statement about any law.
"""

from __future__ import annotations

import calendar
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.core.audit.service import audit_batch, record
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.ids import new_id
from app.core.models import Club
from app.core.modules.registry import ModuleAccess, registry
from app.core.rbac.service import PermissionDenied
from app.core.tenancy import NotFound
from app.core.watch import number, stored

RETENTION_EXTENSION_POINT = "retention.kind"
KEEP_EXTENSION_POINT = "retention.keep"

AUDIT_ENTITY = "personal_data"
MONTHS_MIN = 6
MONTHS_MAX = 240
# How many records one page shows and one confirmation removes: a list a person can read.
PAGE_SIZE = 100


@dataclass(frozen=True)
class RetentionRow:
    id: str
    title: str
    # The day the period is counted from (the expiry, the last change of the card).
    since: date
    # Whose record it is, for ``retention.keep``; only the athletes' own kind sets it.
    athlete_id: str = ""
    # Why it is kept, a locale key; such a record cannot be chosen.
    kept_key: str = ""


@dataclass(frozen=True)
class RetentionKind:
    """``rows(session, ctx, before)``: the live records of the club whose day is before
    ``before``, the oldest first. ``remove(session, ctx, id)``: the module's ordinary
    deletion of one of them (into the trash)."""

    key: str  # the same as the kind of the trash: stored with the club's period
    label_key: str
    # One sentence: from when the period counts and what is deleted.
    hint_key: str
    months: int  # the period until the club chooses its own
    rows: Callable[[Session, ClubContext, date], Sequence[RetentionRow]]
    remove: Callable[[Session, ClubContext, str], None]
    order: int = 100


@dataclass(frozen=True)
class RetentionKeep:
    """``athletes(session, club_id, ids)``: those of ``ids`` whose card must stay. It is
    asked about deleted athletes too, so it reads by club and athlete only."""

    reason_key: str
    athletes: Callable[[Session, str, Sequence[str]], Iterable[str]]
    # Also keeps a deleted card from being removed for good: what it speaks of (money, a
    # thing of the club) would go with the card or lose whose it is.
    for_good: bool = True


@dataclass(frozen=True)
class RetentionState:
    kind: RetentionKind
    months: int
    before: date
    rows: Sequence[RetentionRow]

    @property
    def removable(self) -> list[RetentionRow]:
        return [r for r in self.rows if not r.kept_key]

    @property
    def kept(self) -> list[RetentionRow]:
        return [r for r in self.rows if r.kept_key]


def months_before(day: date, months: int) -> date:
    """The same day ``months`` earlier (the last day of a shorter month)."""
    total = day.year * 12 + day.month - 1 - months
    year, month = divmod(total, 12)
    last = calendar.monthrange(year, month + 1)[1]
    return date(year, month + 1, min(day.day, last))


def period_key(kind: str) -> str:
    return f"months_{kind}"


def kind_months(session: Session, club_id: str, kind: RetentionKind) -> int:
    """The period of a kind in a club: its own or the suggested one."""
    values = stored(session.get(Club, club_id))
    return number(values, period_key(kind.key), kind.months, MONTHS_MIN, MONTHS_MAX)


class RetentionService:
    """For the super-administrator only; every query is the club's of ``ctx``."""

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        if not ctx.actor.is_superadmin or ctx.actor.club_id != ctx.club_id:
            raise PermissionDenied("personal_data")
        self.session = session
        self.ctx = ctx

    def kinds(self) -> list[RetentionKind]:
        access = ModuleAccess(self.session, self.ctx.club_id)
        found = [
            kind
            for name, kind in registry.extensions(RETENTION_EXTENSION_POINT)
            if access.is_enabled(name, self.ctx.actor.role)
        ]
        return sorted(found, key=lambda k: (k.order, k.key))

    def kind(self, key: str) -> RetentionKind:
        for kind in self.kinds():
            if kind.key == key:
                return kind
        raise NotFound(f"retention kind {key}")

    def months(self, kind: RetentionKind) -> int:
        return kind_months(self.session, self.ctx.club_id, kind)

    def state(self, kind: RetentionKind) -> RetentionState:
        months = self.months(kind)
        before = months_before(self.ctx.today(), months)
        rows = list(kind.rows(self.session, self.ctx, before))
        return RetentionState(kind, months, before, self._with_reasons(rows))

    def states(self) -> list[RetentionState]:
        return [self.state(kind) for kind in self.kinds()]

    def _with_reasons(self, rows: list[RetentionRow]) -> list[RetentionRow]:
        ids = [r.athlete_id for r in rows if r.athlete_id]
        if not ids:
            return rows
        reasons: dict[str, str] = {}
        # Every module's, switched on or not: its records are there either way.
        for _module, keep in registry.extensions(KEEP_EXTENSION_POINT):
            for start in range(0, len(ids), 500):
                for athlete_id in keep.athletes(
                    self.session, self.ctx.club_id, ids[start : start + 500]
                ):
                    reasons.setdefault(athlete_id, keep.reason_key)
        return [replace(r, kept_key=reasons.get(r.athlete_id, r.kept_key)) for r in rows]

    def remove(self, key: str, ids: Sequence[str], *, confirmed: bool, t: Translator) -> int:
        """Delete the chosen records into the trash: all of them or none. Refused without
        the confirmation, and when one of them is not (or no longer) in the list of what
        may go: somebody changed it since the list was shown. The caller commits."""
        kind = self.kind(key)
        chosen = list(dict.fromkeys(ids))
        if not chosen:
            raise ValidationFailed({"ids": "personal.error.none"})
        if len(chosen) > PAGE_SIZE:
            raise ValidationFailed({"ids": "personal.error.many"})
        if not confirmed:
            raise ValidationFailed({"confirmed": "personal.error.confirm"})
        allowed = {r.id for r in self.state(kind).removable}
        if any(i not in allowed for i in chosen):
            raise ValidationFailed({"ids": "personal.error.changed"})
        batch = new_id()
        with audit_batch(self.session, AUDIT_ENTITY, batch):
            for row_id in chosen:
                kind.remove(self.session, self.ctx, row_id)
        record(
            self.session,
            "delete",
            AUDIT_ENTITY,
            batch,
            summary=t.gettext(
                "personal.audit.removed", kind=t.gettext(kind.label_key), n=len(chosen)
            ),
        )
        return len(chosen)


def save(session: Session, ctx: ClubContext, raw: dict[str, Any], t: Translator) -> list[str]:
    """Store the numbers of the page (limits of the warnings and periods), all or none.
    Unknown names are refused by the callers' forms; returns what changed, in words."""
    from app.core.watch import LIMITS, SETTINGS_KEY

    service = RetentionService(session, ctx)
    fields = {x.key: (x.default, x.min, x.max, f"watch.limit.{x.key}") for x in LIMITS}
    for kind in service.kinds():
        fields[period_key(kind.key)] = (kind.months, MONTHS_MIN, MONTHS_MAX, kind.label_key)
    club = session.get(Club, ctx.club_id)
    assert club is not None
    values, errors, changed = stored(club), {}, []
    for name, (default, low, high, label_key) in fields.items():
        if name not in raw:
            continue
        text = str(raw[name]).strip()
        if not text.isascii() or not text.isdigit() or not low <= int(text[:9]) <= high:
            errors[name] = "personal.error.number"
            continue
        old, new = number(values, name, default, low, high), int(text)
        if old != new:
            values[name] = new
            changed.append(f"{t.gettext(label_key)}: {old} \u2192 {new}")
    if errors:
        raise ValidationFailed(errors)
    if changed:
        club.settings = {**(club.settings or {}), SETTINGS_KEY: values}
        record(session, "update", AUDIT_ENTITY, None, summary="; ".join(changed)[:300])
    return changed

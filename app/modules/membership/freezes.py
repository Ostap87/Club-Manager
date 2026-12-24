"""Freeze periods of a membership: adding, correcting, ending, removing.

A freeze is a period with a first and a last day (``MembershipFreeze``). Its days are
not days of the term: the membership is valid that many days longer (computed, see
``domain.ends_on``; the entered end date, the price and the payments never change) and
no training of those days is charged to it (``membership.trainings``).

The rules:

* The periods of one membership never overlap; a period without a last day is open
  (frozen until somebody ends it) and is always the latest one.
* Only the first day of a period must lie inside the term, as the earlier periods have
  already made it; its last day may pass the entered end date.
* **Ending** a freeze makes yesterday its last frozen day: the day the athlete is back
  is a day of the membership again. A period that started today has frozen no day yet
  and cannot get a last day before its first one, so ending it takes it away instead:
  it goes to the trash like a removed one. A period that is still to come is not
  running, so there is nothing to end: it is corrected, or removed by an administrator.
* A later period may fit the term only because of an earlier one (it starts in the days
  the earlier one added). Then the earlier one cannot be made shorter, ended or removed
  until the later one is corrected or removed: the refusal names it.
* Who: adding, correcting and ending need the right to change memberships
  (``membership.update``); a coach who may only propose sends a change request, as for
  the other fields of a membership. Removing a period is a delete: administrators only,
  restored from the trash.
* The club option ``membership.freeze``: when it is off nobody adds, corrects, removes
  or restores a period. The periods that exist stay in force and a running one can
  still be ended, or it would freeze the membership for ever.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.core.changes.service import ChangeRequestService
from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.models import ChangeRequest
from app.core.options import ClubOptions
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import TenantRepository
from app.core.trash import restore_row
from app.modules.membership import domain
from app.modules.membership.domain import Span
from app.modules.membership.models import Membership, MembershipFreeze
from app.modules.membership.options import FREEZE
from app.modules.membership.service import (
    MEMBERSHIP,
    MembershipRepository,
    parse_date,
    visible_athletes,
)

ENTITY = "membership_freeze"
END = "end"  # the action of a change request that ends a freeze
REASON_LENGTH = 300
OFF = "membership.error.freeze_off"
# Which rule of ``domain.check_spans`` is broken -> (field, text).
RULES = {
    "order": ("end_date", "membership.error.freeze_order"),
    "overlap": ("start_date", "membership.error.freeze_overlap"),
    "outside": ("start_date", "membership.error.freeze_outside"),
}
# The change is fine by itself but would leave another period outside the term.
LEAVES_OUTSIDE = "membership.error.freeze_leaves_outside"
# The same while freezing is switched off in the club: that period cannot be corrected
# or removed first, so the text says who can switch freezing on, and where.
LEAVES_OUTSIDE_OFF = "membership.error.freeze_leaves_outside_off"
NOT_STARTED = "membership.error.freeze_not_started"
NAMED = "_named"  # the same text with the period named: "{period}"


class FreezeRefused(ValidationFailed):
    """A change refused because of *another* period of the membership. ``errors`` are
    the usual keys (texts without parameters, safe wherever a ``ValidationFailed`` is
    shown); ``named`` the same fields with texts that name the period, and ``period``
    the period they name, for a screen that can say which one."""

    def __init__(self, errors: dict[str, str], period: Span) -> None:
        super().__init__(errors)
        self.named = {field: key + NAMED for field, key in errors.items()}
        self.period = period


def enabled(session: Session, club_id: str) -> bool:
    """Freezing memberships is switched on in the club."""
    return bool(ClubOptions(session, club_id).get(FREEZE))


def live(m: Membership) -> list[MembershipFreeze]:
    """The periods of a membership that count, the earliest first."""
    return sorted(
        (f for f in m.freezes if f.deleted_at is None), key=lambda f: (f.start_date, f.id)
    )


def span(f: MembershipFreeze) -> Span:
    return Span(f.start_date, f.end_date)


def snapshot(f: MembershipFreeze | None) -> dict[str, Any]:
    if f is None:
        return {}
    return {
        "start_date": f.start_date.isoformat(),
        "end_date": f.end_date.isoformat() if f.end_date else None,
        "reason": f.reason,
    }


CURRENT, PLANNED, PAST = "current", "planned", "past"


@dataclass(frozen=True)
class Period:
    """A freeze period as a screen or the API shows it."""

    freeze: MembershipFreeze
    days: int  # frozen days so far (an open period: through yesterday)
    state: str  # CURRENT (it freezes today), PLANNED (still to come) or PAST


@dataclass(frozen=True)
class Overview:
    """The freeze periods of a membership and what they do to its term on ``today``."""

    periods: list[Period]
    days: int  # all frozen days so far
    entered_end: date  # the end date as it was entered
    end: date  # the last day with the frozen days
    current: Period | None  # the period that freezes the membership today

    @property
    def extended(self) -> bool:
        return self.end != self.entered_end


def period(f: MembershipFreeze, today: date) -> Period:
    s = span(f)
    state = CURRENT if s.covers(today) else PLANNED if f.start_date > today else PAST
    return Period(f, s.days(today), state)


def overview(m: Membership, today: date) -> Overview:
    periods = [period(f, today) for f in live(m)]
    days = sum(p.days for p in periods)
    return Overview(
        periods=periods,
        days=days,
        entered_end=m.end_date,
        end=domain.shift(m.end_date, days),
        current=next((p for p in periods if p.state == CURRENT), None),
    )


@dataclass
class FreezeResult:
    freeze: MembershipFreeze | None = None
    change: ChangeRequest | None = None
    created: bool = False
    removed: bool = False  # ended before it froze a day: it is in the trash now


class FreezeRepository(TenantRepository[MembershipFreeze]):
    """Periods of the memberships of the athletes the actor may see."""

    model = MembershipFreeze

    def query(self, *, include_deleted: bool | None = None) -> Select[tuple[MembershipFreeze]]:
        stmt = super().query(include_deleted=include_deleted)
        mine = select(Membership.id).where(
            Membership.club_id == self.ctx.club_id,
            Membership.athlete_id.in_(visible_athletes(self.ctx)),
        )
        return stmt.where(MembershipFreeze.membership_id.in_(mine))


class FreezeService:
    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.repo = FreezeRepository(session, ctx)
        self.memberships = MembershipRepository(session, ctx)

    def enabled(self) -> bool:
        return enabled(self.session, self.ctx.club_id)

    def get(self, freeze_id: str) -> MembershipFreeze:
        return self.repo.get(freeze_id)

    def membership(self, f: MembershipFreeze) -> Membership:
        """The (live) membership of a period; ``NotFound`` when it is deleted."""
        return self.memberships.get(f.membership_id)

    # ---- validation ---------------------------------------------------------------------

    def clean(
        self, m: Membership, raw: Mapping[str, Any], existing: MembershipFreeze | None
    ) -> dict[str, Any]:
        """Validate a JSON-safe payload against the membership and its other periods.
        A field that was not sent keeps what the period has."""
        errors: dict[str, str] = {}
        if m.deleted_at is not None:
            errors["_"] = "membership.error.deleted"
        start = existing.start_date if existing is not None else None
        if "start_date" in raw or existing is None:
            start = parse_date(raw.get("start_date"))
        if start is None:
            errors["start_date"] = "membership.error.freeze_start"
        end = existing.end_date if existing is not None else None
        if "end_date" in raw:
            end = parse_date(raw["end_date"])
            if end is None and raw["end_date"] not in (None, ""):
                errors["end_date"] = RULES["order"][1]  # not a date at all
        # The years the module takes; a period keeps a date it has already.
        had = (existing.start_date, existing.end_date) if existing is not None else (None, None)
        for name, day, kept in (("start_date", start, had[0]), ("end_date", end, had[1])):
            if day is not None and day != kept and not domain.in_range(day):
                errors.setdefault(name, domain.OUT_OF_RANGE)
        reason = existing.reason if existing is not None else None
        if "reason" in raw:
            reason = " ".join(str(raw["reason"] or "").split()) or None
            if reason is not None and len(reason) > REASON_LENGTH:
                errors["reason"] = "membership.error.too_long"
        if not errors:
            assert start is not None
            mine = Span(start, end)
            others = [span(f) for f in live(m) if existing is None or f.id != existing.id]
            broken = domain.broken_span([*others, mine], m.start_date, m.end_date)
            if broken is not None:
                self._refuse(broken, mine)
        if errors:
            raise ValidationFailed(errors)
        assert start is not None
        return {
            "start_date": start.isoformat(),
            "end_date": end.isoformat() if end else None,
            "reason": reason,
        }

    @staticmethod
    def _refuse(broken: domain.Broken, mine: Span | None, off: bool = False) -> None:
        """Say what is wrong where the user acted: under the field of the period being
        saved (``mine``) when that period is the one that does not fit; with the other
        period named when it is in the way, or would be left outside the term (``off``:
        freezing is switched off in the club, so "correct that period first" cannot be
        done and the text names the way out instead)."""
        if broken.rule == "overlap" and mine is not None and broken.other is not None:
            # It starts inside the earlier period, or reaches into the later one.
            other = broken.other if broken.span is mine else broken.span
            raise FreezeRefused({RULES["overlap"][0]: RULES["overlap"][1]}, other)
        if broken.span is mine:
            field, key = RULES[broken.rule]
            raise ValidationFailed({field: key})
        raise FreezeRefused({"_": LEAVES_OUTSIDE_OFF if off else LEAVES_OUTSIDE}, broken.span)

    def _check_rest(self, m: Membership, f: MembershipFreeze, last: date | None) -> None:
        """The other periods still fit when ``f`` gets ``last`` as its last frozen day,
        or is taken away (``last`` None, or before its first day). Ending a freeze is
        allowed with freezing switched off, but the period in the way is out of reach
        then: the refusal says so. The switch itself is not loosened."""
        rest = [span(o) for o in live(m) if o.id != f.id]
        if last is not None and last >= f.start_date:
            rest.append(Span(f.start_date, last))
        broken = domain.broken_span(rest, m.start_date, m.end_date)
        if broken is not None:
            self._refuse(broken, None, off=not self.enabled())

    # ---- adding and correcting ----------------------------------------------------------

    def _decision(self) -> Decision:
        decision = self.perms.decision(f"{MEMBERSHIP}.update")
        if decision == Decision.DENY:
            raise PermissionDenied(f"{MEMBERSHIP}.update")
        return decision

    def _require_on(self) -> None:
        if not self.enabled():
            raise ValidationFailed({"_": OFF})

    def save(
        self, m: Membership, raw: Mapping[str, Any], existing: MembershipFreeze | None = None
    ) -> FreezeResult:
        """Add a period to ``m`` or correct ``existing``. Write level: done at once;
        propose level: a change request for the administrator; otherwise denied."""
        decision = self._decision()
        self._require_on()
        data = self.clean(m, raw, existing)
        if decision == Decision.PROPOSE:
            before = snapshot(existing)
            payload = {k: v for k, v in data.items() if before.get(k) != v} if existing else data
            if existing is not None and not payload:
                return FreezeResult(freeze=existing)
            cr = ChangeRequestService(self.session, self.ctx).propose(
                ENTITY,
                "update" if existing else "create",
                payload if existing else {"membership_id": m.id, **payload},
                before={"membership_id": m.id, **before},
                entity_id=existing.id if existing else None,
                summary=data["start_date"],
            )
            return FreezeResult(freeze=existing, change=cr)
        return FreezeResult(freeze=self.apply(m, data, existing), created=existing is None)

    def apply(
        self, m: Membership, data: Mapping[str, Any], existing: MembershipFreeze | None
    ) -> MembershipFreeze:
        """Write an already validated payload (also when a proposal is approved)."""
        values = {
            "start_date": date.fromisoformat(data["start_date"]),
            "end_date": date.fromisoformat(data["end_date"]) if data.get("end_date") else None,
            "reason": data.get("reason"),
        }
        if existing is None:
            f = MembershipFreeze(membership_id=m.id, **values)
            self.repo.add(f)
            m.freezes.append(f)
        else:
            f = self.repo.update(existing, values)
        self.session.flush()
        return f

    # ---- ending -------------------------------------------------------------------------

    def end(self, f: MembershipFreeze, today: date | None = None) -> FreezeResult:
        """End a freeze as of ``today`` (the club's day): yesterday becomes the last
        frozen day. Allowed with the club option off as well. A period that is already
        over is left as it is; one that has not started is refused: taking it away is a
        delete, which is the administrator's and not for a club with freezing off."""
        decision = self._decision()
        m = self.membership(f)
        today = today or self.ctx.today()
        last = today - timedelta(days=1)
        if f.end_date is not None and f.end_date <= last:
            return FreezeResult(freeze=f)
        if f.start_date > today:
            raise ValidationFailed({"_": NOT_STARTED})
        self._check_rest(m, f, last)
        if decision == Decision.PROPOSE:
            cr = ChangeRequestService(self.session, self.ctx).propose(
                ENTITY,
                END,
                {"end_date": last.isoformat()},
                before={"membership_id": m.id, **snapshot(f)},
                entity_id=f.id,
                summary=f.start_date.isoformat(),
            )
            return FreezeResult(freeze=f, change=cr)
        return self.finish(f, last)

    def finish(self, f: MembershipFreeze, last: date) -> FreezeResult:
        """Make ``last`` the last frozen day; a freeze is only ever made shorter here.
        A day before the period's first one means that it froze nothing: the period is
        taken away. That is a soft delete done on purpose outside the repository (which
        keeps deletes to administrators): whoever may end a freeze may undo one that
        started today and has not frozen a day, and it can be restored from the trash.
        Refused when a later period would be left outside the term."""
        m = self.session.get(Membership, f.membership_id)
        if m is not None and (f.end_date is None or f.end_date > last):
            self._check_rest(m, f, last)
        if last < f.start_date:
            f.deleted_at = utcnow()
            self.session.flush()
            return FreezeResult(freeze=f, removed=True)
        if f.end_date is None or f.end_date > last:
            f.end_date = last
            self.session.flush()
        return FreezeResult(freeze=f)

    # ---- removing and restoring (administrators) ----------------------------------------

    def delete(self, f: MembershipFreeze) -> None:
        """Refused when a later period fits the term only because of this one."""
        self._require_on()
        m = self.session.get(Membership, f.membership_id)
        if m is not None:
            self._check_rest(m, f, None)
        self.repo.soft_delete(f)
        self.session.flush()


def restore(session: Session, ctx: ClubContext, f: MembershipFreeze) -> None:
    """Bring a period back from the trash, if it still fits: the other periods of the
    membership may have taken its days meanwhile."""
    if not enabled(session, ctx.club_id):
        raise ValidationFailed({"_": OFF})
    m = session.get(Membership, f.membership_id)
    if m is not None:
        others = [span(o) for o in live(m) if o.id != f.id]
        broken = domain.check_spans([*others, span(f)], m.start_date, m.end_date)
        if broken is not None:
            raise ValidationFailed({"_": RULES[broken][1]})
    restore_row(session, ctx, f)

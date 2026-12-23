"""Membership rules: plans, memberships (direct or proposed), payments, overviews."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.core.changes.service import ChangeRequestService
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.events.bus import bus
from app.core.i18n import Translator
from app.core.models import ChangeRequest
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.core.ui import shown
from app.modules.athletes.extensions import AthleteFlag
from app.modules.athletes.models import Athlete, AthleteStatus, MemberClub
from app.modules.athletes.queries import scoped
from app.modules.athletes.service import MemberClubService
from app.modules.membership import discounts, domain, trainings
from app.modules.membership.domain import Status
from app.modules.membership.events import PaymentRecorded
from app.modules.membership.models import Membership, MembershipPlan, Payment, PaymentMethod
from app.modules.membership.trainings import Usage

MEMBERSHIP = "membership"
PAYMENT = "membership.payment"
ENTITY = "membership"
TABS = ("active", "expiring", "expired", "used_up", "debtors", "all")
UI_DEBTORS = "ui:membership.tab.debtors"  # the list of debtors, hideable from a coach
SESSIONS_TAB = "used_up"  # offered only in a club that counts trainings
METHODS = tuple(m.value for m in PaymentMethod)


def parse_date(raw: Any) -> date | None:
    try:
        return date.fromisoformat(str(raw).strip()) if raw else None
    except ValueError:
        return None


def visible_athletes(ctx: ClubContext) -> Select[Any]:
    """Ids of athletes the actor may see (coach scope via athletes.queries.scoped)."""
    return scoped(
        select(Athlete.id).where(Athlete.club_id == ctx.club_id, Athlete.deleted_at.is_(None)),
        ctx,
    )


class PlanRepository(TenantRepository[MembershipPlan]):
    model = MembershipPlan


class MembershipRepository(TenantRepository[Membership]):
    model = Membership

    def query(self, *, include_deleted: bool | None = None) -> Select[tuple[Membership]]:
        stmt = super().query(include_deleted=include_deleted)
        return stmt.where(Membership.athlete_id.in_(visible_athletes(self.ctx)))


class PaymentRepository(TenantRepository[Payment]):
    model = Payment

    def query(self, *, include_deleted: bool | None = None) -> Select[tuple[Payment]]:
        stmt = super().query(include_deleted=include_deleted)
        return stmt.where(Payment.athlete_id.in_(visible_athletes(self.ctx)))


@dataclass
class Row:
    """One athlete's current membership, as shown in lists, widgets and reports."""

    athlete: Athlete
    membership: Membership
    status: Status
    paid: Decimal
    debt: Decimal
    usage: Usage | None = None  # the trainings; None: a membership by time only
    # The last day with the freeze periods (``membership.end_date`` is what was entered)
    # and how many frozen days make the difference.
    ends: date = date.min
    frozen_days: int = 0


@dataclass
class SaveResult:
    membership: Membership | None = None
    change: ChangeRequest | None = None
    created: bool = False


def snapshot(m: Membership | None) -> dict[str, Any]:
    if m is None:
        return {}
    return {
        "athlete_id": m.athlete_id,
        "plan_id": m.plan_id,
        "start_date": m.start_date.isoformat(),
        "end_date": m.end_date.isoformat(),
        "price": str(m.price),
        **discounts.stored(m),
        "sessions_total": m.sessions_total,
        "sessions_before": m.sessions_before,
        "note": m.note,
    }


def current_by_athlete(memberships: Iterable[Membership]) -> dict[str, Membership]:
    """Latest non-deleted membership of each athlete: by its last day, then by its
    first day. The last day is the one that does not depend on today
    (``domain.last_day``: the entered end date plus the freeze periods that have an
    end), as in the trainings count. A freeze nobody has ended moves the real last day
    every day; ranked by that, a forgotten one on an old membership would one day
    overtake the membership issued after it, with nobody doing anything."""
    out: dict[str, Membership] = {}
    best: dict[str, tuple[date, date]] = {}
    for m in memberships:
        if m.deleted_at is not None:
            continue
        rank = (domain.last_day(m), m.start_date)
        if m.athlete_id not in best or rank > best[m.athlete_id]:
            out[m.athlete_id], best[m.athlete_id] = m, rank
    return out


class PlanService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.repo = PlanRepository(session, ctx)

    def all(self, *, active_only: bool = False) -> Sequence[MembershipPlan]:
        stmt = self.repo.query()
        if active_only:
            stmt = stmt.where(MembershipPlan.is_active.is_(True))
        return self.repo.list(stmt.order_by(MembershipPlan.sort_order, MembershipPlan.name))

    def clean(self, raw: Mapping[str, Any], default_currency: str) -> dict[str, Any]:
        errors: dict[str, str] = {}
        name = " ".join(str(raw.get("name") or "").split())
        if not name:
            errors["name"] = "membership.error.required"
        elif len(name) > 120:
            errors["name"] = "membership.error.too_long"
        price = domain.parse_money(raw.get("price"))
        if price is None or price < 0 or price > Decimal("1000000"):
            errors["price"] = "membership.error.price"
        months = _int(raw.get("duration_months"))
        sessions = _int(raw.get("sessions_count"))
        if months is not None and not 1 <= months <= 36:
            errors["duration_months"] = "membership.error.months"
        if sessions is not None and not 1 <= sessions <= 500:
            errors["sessions_count"] = "membership.error.sessions"
        if months is None and sessions is None and "duration_months" not in errors:
            errors["duration_months"] = "membership.error.duration"
        currency = str(raw.get("currency") or default_currency).upper()[:3]
        if errors:
            raise ValidationFailed(errors)
        # Not sent: a client that does not know the field must not switch it off.
        sent = raw.get("counts_private") is not None
        return {
            **({"counts_private": _bool(raw["counts_private"], False)} if sent else {}),
            "name": name,
            "price": price,
            "currency": currency,
            "duration_months": months,
            "sessions_count": sessions,
            "is_active": _bool(raw.get("is_active"), True),
            "sort_order": _int(raw.get("sort_order")) or 100,
        }

    def create(self, data: Mapping[str, Any]) -> MembershipPlan:
        self._admin()
        return self.repo.add(MembershipPlan(**data))

    def update(self, plan: MembershipPlan, data: Mapping[str, Any]) -> MembershipPlan:
        self._admin()
        return self.repo.update(plan, dict(data))

    def delete(self, plan: MembershipPlan) -> None:
        self.repo.soft_delete(plan)

    def _admin(self) -> None:
        if not self.ctx.actor.is_admin:
            raise PermissionDenied(f"{MEMBERSHIP}.plan")


def _int(raw: Any) -> int | None:
    try:
        return int(str(raw).strip()) if raw not in (None, "") else None
    except ValueError:
        return None


def _bool(raw: Any, default: bool) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    return str(raw).lower() in ("1", "true", "on", "yes")


class MembershipService:
    def __init__(
        self, session: Session, ctx: ClubContext, perms: PermissionService, currency: str = "UAH"
    ) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.currency = currency
        self.repo = MembershipRepository(session, ctx)
        self.payments = PaymentRepository(session, ctx)
        self.plans = PlanService(session, ctx)
        self.member_clubs = MemberClubService(session, ctx)
        self.discounts = discounts.DiscountService(session, ctx, perms)

    # ---- lookups ------------------------------------------------------------------------

    def athlete(self, athlete_id: str) -> Athlete:
        a = self.session.scalar(
            scoped(
                select(Athlete).where(
                    Athlete.club_id == self.ctx.club_id,
                    Athlete.deleted_at.is_(None),
                    Athlete.id == athlete_id,
                ),
                self.ctx,
            )
        )
        if a is None:
            raise NotFound(f"Athlete {athlete_id}")
        return a  # type: ignore[no-any-return]

    def choosable_athletes(self) -> list[Athlete]:
        stmt = select(Athlete).where(
            Athlete.club_id == self.ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.status != AthleteStatus.LEFT.value,
        )
        return list(self.session.scalars(scoped(stmt, self.ctx).order_by(Athlete.sort_name)))

    def get(self, membership_id: str, *, include_deleted: bool = False) -> Membership:
        return self.repo.get(membership_id, include_deleted=include_deleted)

    def history(self, athlete_id: str) -> list[Membership]:
        stmt = self.repo.query().where(Membership.athlete_id == athlete_id)
        return list(self.repo.list(stmt.order_by(Membership.end_date.desc())))

    def clubs(self) -> Sequence[MemberClub]:
        return self.member_clubs.visible()

    def rows(
        self,
        today: date,
        *,
        tab: str = "all",
        member_club_id: str = "",
        plan_id: str = "",
    ) -> list[Row]:
        """Current membership per visible athlete (athletes who left are skipped)."""
        stmt = self.repo.query()
        if plan_id:
            stmt = stmt.where(Membership.plan_id == plan_id)
        current = current_by_athlete(self.repo.list(stmt))
        if not current:
            return []
        astmt = select(Athlete).where(
            Athlete.id.in_(list(current)), Athlete.status != AthleteStatus.LEFT.value
        )
        if member_club_id:
            astmt = astmt.where(Athlete.member_club_id == member_club_id)
        athletes = list(self.session.scalars(astmt))
        usage = self.usage(current[a.id] for a in athletes)
        rows = []
        for a in athletes:
            m = current[a.id]
            u = usage.get(m.id)
            ends = domain.ends_on(m, today)
            rows.append(
                Row(
                    a,
                    m,
                    trainings.state(m, today, u),
                    domain.paid(m),
                    domain.debt(m),
                    u,
                    ends,
                    (ends - m.end_date).days,
                )
            )
        rows = [r for r in rows if _in_tab(r, tab)]
        return sorted(rows, key=lambda r: (r.ends, r.athlete.sort_name, r.athlete.id))

    # ---- trainings ----------------------------------------------------------------------

    def usage(self, memberships: Iterable[Membership]) -> dict[str, Usage]:
        """The trainings of the memberships that have a number of them, by id."""
        return trainings.usage_of(self.session, self.ctx.club_id, memberships)

    def has_sessions(self) -> bool:
        return trainings.has_sessions(self.session, self.ctx.club_id)

    # ---- memberships --------------------------------------------------------------------

    def renew_defaults(self, m: Membership, today: date | None = None) -> dict[str, Any]:
        """What the form of the next membership starts with: the plan's price and, the
        field being left empty, the plan's number of trainings with nothing used. It
        follows the old one (its last day with the freeze periods), and it carries no
        freeze period over. A membership whose trainings are used up before its last
        day is followed from the first training over its limit (clubs take the excess
        off the next one: starting there, the new membership is charged with it), or
        from today when there was none. ``used_up`` in the answer tells the form to say
        so; ``open_freeze`` (the old membership's id, or "") that the old one has a
        freeze nobody has ended, so the start proposed here moves by a day every day."""
        plan = m.plan
        today = today or self.ctx.today()
        start = domain.ends_on(m, today) + timedelta(days=1)
        usage = self.usage([m]).get(m.id)
        early = False
        if usage is not None and usage.spent:
            over = [x.visit.on for x in usage.taken if x.over]
            if over:
                start, early = min(over), True
            elif m.start_date <= today < start:
                start, early = today, True
        return {
            "athlete_id": m.athlete_id,
            "plan_id": plan.id,
            "start_date": start.isoformat(),
            "end_date": domain.period_end(start, plan.duration_months).isoformat(),
            "price": str(plan.price),
            "used_up": early,
            # A freeze nobody has ended moves the old membership's last day every day,
            # and with it the start proposed here: the form says so.
            "open_freeze": (
                m.id if not early and any(s.end is None for s in domain.spans(m)) else ""
            ),
        }

    def clean(
        self,
        raw: Mapping[str, Any],
        existing: Membership | None,
        proposed: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """``proposed``: the price and discount of an approved request, as the
        administrator saw them; the discount is not looked for again."""
        errors: dict[str, str] = {}
        athlete_id = existing.athlete_id if existing else str(raw.get("athlete_id") or "")
        try:
            self.athlete(athlete_id)
        except NotFound:
            errors["athlete_id"] = "membership.error.athlete"
        plan_id = str(raw.get("plan_id") or (existing.plan_id if existing else ""))
        plan = next((p for p in self.plans.all() if p.id == plan_id), None)
        if plan is None:
            errors["plan_id"] = "membership.error.plan"
        start = parse_date(raw.get("start_date")) or (existing.start_date if existing else None)
        if start is None and existing is None and not raw.get("start_date"):
            start = self.ctx.today()
        if start is None:
            errors["start_date"] = "membership.error.date"
        end = parse_date(raw.get("end_date"))
        if end is None and existing is not None and "end_date" not in raw:
            end = existing.end_date
        if end is None and start is not None and plan is not None:
            end = domain.period_end(start, plan.duration_months)
        if start and end and end < start:
            errors["end_date"] = "membership.error.period"
        elif (
            existing is not None
            and start
            and end
            and (start, end) != (existing.start_date, existing.end_date)
            and domain.check_spans(domain.spans(existing), start, end)
        ):
            # The term moved: every freeze period must still start inside it.
            moved = "start_date" if start != existing.start_date else "end_date"
            errors[moved] = "membership.error.freeze_dates"
        if proposed is not None:
            money = discounts.from_request(proposed, existing)
        elif existing is not None:
            money = discounts.edited(raw, existing, errors)
        else:
            money = self.discounts.issued(raw, athlete_id, plan, start, errors)
        total, before = self._clean_sessions(raw, existing, plan, errors)
        if errors:
            raise ValidationFailed(errors)
        assert start and end and money is not None and plan is not None
        note = (
            existing.note
            if existing is not None and "note" not in raw
            else " ".join(str(raw.get("note") or "").split())[:500] or None
        )
        return {
            "athlete_id": athlete_id,
            "plan_id": plan.id,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            **money.data(),
            "sessions_total": total,
            "sessions_before": before,
            "note": note,
        }

    def _clean_sessions(
        self,
        raw: Mapping[str, Any],
        existing: Membership | None,
        plan: MembershipPlan | None,
        errors: dict[str, str],
    ) -> tuple[int | None, int]:
        """The number of trainings and the trainings used before the count started. An
        empty number means the plan's number (None for a plan by time only); a field that
        was not sent keeps what the membership has. A membership that is by time only
        stays one until a number is entered: saving it for another reason must not start
        a count because its plan got a number meanwhile."""
        total: int | None
        if "sessions_total" in raw:
            if raw["sessions_total"] in (None, ""):
                by_time = existing is not None and existing.sessions_total is None
                total = None if by_time or plan is None else plan.sessions_count
            else:
                total = _int(raw["sessions_total"])
                if total is None or not 1 <= total <= 500:
                    errors["sessions_total"] = "membership.error.sessions"
        elif existing is not None:
            total = existing.sessions_total
        else:
            total = plan.sessions_count if plan is not None else None
        before: int | None
        if "sessions_before" in raw:
            before = 0 if raw["sessions_before"] in (None, "") else _int(raw["sessions_before"])
            if before is None or before < 0:
                errors["sessions_before"] = "membership.error.sessions_before"
        else:
            # Trainings used before mean nothing without a number of trainings.
            before = existing.sessions_before if existing is not None and total is not None else 0
        if "sessions_total" in errors or "sessions_before" in errors:
            return None, 0
        assert before is not None
        if total is None:
            if before > 0:
                errors["sessions_before"] = "membership.error.sessions_before_no_total"
        elif before > total:
            errors["sessions_before"] = "membership.error.sessions_before_over"
        elif (
            existing is not None
            and existing.sessions_total is not None
            and total < existing.sessions_total
        ):
            # The number is being lowered: not below what is used already. Trainings over
            # the limit count too, or lowering would only make more of them.
            usage = self.usage([existing]).get(existing.id)
            marks = len(usage.taken) if usage is not None else 0
            if total < before + marks:
                errors["sessions_total"] = "membership.error.sessions_below_used"
        return total, before

    def save(self, raw: Mapping[str, Any], existing: Membership | None = None) -> SaveResult:
        action = "update" if existing else "create"
        decision = self.perms.decision(f"{MEMBERSHIP}.{action}")
        if decision == Decision.DENY:
            raise PermissionDenied(f"{MEMBERSHIP}.{action}")
        data = self.clean(raw, existing)
        if decision == Decision.PROPOSE:
            before = snapshot(existing)
            payload = {k: v for k, v in data.items() if before.get(k) != v} if existing else data
            payload = discounts.for_request(payload, data, existing)
            if not payload:
                return SaveResult(membership=existing)
            cr = ChangeRequestService(self.session, self.ctx).propose(
                ENTITY,
                action,
                payload,
                before=before,
                entity_id=existing.id if existing else None,
                summary=data["start_date"],
            )
            return SaveResult(membership=existing, change=cr)
        return SaveResult(membership=self.apply(data, existing), created=existing is None)

    def apply(self, data: Mapping[str, Any], existing: Membership | None) -> Membership:
        plan = next(p for p in self.plans.all() if p.id == data["plan_id"])
        values = {
            "plan_id": plan.id,
            "start_date": date.fromisoformat(data["start_date"]),
            "end_date": date.fromisoformat(data["end_date"]),
            **discounts.columns(data),
            "sessions_total": data.get("sessions_total"),
            "sessions_before": int(data.get("sessions_before") or 0),
            "note": data.get("note"),
        }
        if existing is None:
            m = Membership(athlete_id=data["athlete_id"], currency=plan.currency, **values)
            self.repo.add(m)
        else:
            m = self.repo.update(existing, values)
        self.session.flush()
        return m

    def delete(self, m: Membership) -> None:
        self.repo.soft_delete(m)

    def restore(self, m: Membership) -> None:
        self.repo.restore(m)

    # ---- payments -----------------------------------------------------------------------

    def record_payment(self, m: Membership, raw: Mapping[str, Any], today: date) -> Payment:
        self.perms.require(f"{PAYMENT}.create")
        errors: dict[str, str] = {}
        amount = domain.parse_money(raw.get("amount"))
        if amount is None or amount <= 0 or amount > Decimal("1000000"):
            errors["amount"] = "membership.error.amount"
        paid_on = parse_date(raw.get("paid_on")) or today
        if paid_on > today:
            errors["paid_on"] = "membership.error.future"
        method = str(raw.get("method") or PaymentMethod.CASH.value)
        if method not in METHODS:
            errors["method"] = "membership.error.method"
        if m.deleted_at is not None:
            errors["_"] = "membership.error.deleted"
        if errors:
            raise ValidationFailed(errors)
        assert amount is not None
        p = Payment(
            membership_id=m.id,
            athlete_id=m.athlete_id,
            paid_on=paid_on,
            amount=amount,
            method=method,
            note=" ".join(str(raw.get("note") or "").split())[:300] or None,
        )
        self.payments.add(p)
        m.payments.append(p)
        self.session.flush()
        bus.publish(
            self.session,
            PaymentRecorded(
                club_id=self.ctx.club_id,
                actor_id=self.ctx.actor.user_id,
                payment_id=p.id,
                membership_id=m.id,
                athlete_id=m.athlete_id,
                amount=str(amount),
                currency=m.currency,
                paid_on=paid_on,
            ),
        )
        return p

    def delete_payment(self, payment_id: str) -> Payment:
        p = self.payments.get(payment_id)
        self.payments.soft_delete(p)
        return p


def _in_tab(r: Row, tab: str) -> bool:
    if tab == "active":
        return r.status in (Status.ACTIVE, Status.EXPIRING, Status.FROZEN)
    if tab == "expiring":
        return r.status == Status.EXPIRING
    if tab == "expired":
        return r.status == Status.EXPIRED
    if tab == "used_up":
        return r.status == Status.USED_UP
    if tab == "debtors":
        return r.debt > 0
    return True


# ---- the coach's page "Today" ----------------------------------------------------------


def debt_flags(
    session: Session, ctx: ClubContext, athlete_ids: list[str], t: Translator, day: date
) -> dict[str, list[AthleteFlag]]:
    """``athlete.flags`` of the page "Today": who owes for the current membership, for
    those who may read payments (``FlagProvider.resource``). The administrator who hid the
    list of debtors from a coach hid this as well."""
    if not shown(session, ctx.actor, UI_DEBTORS):
        return {}
    found: list[Membership] = []
    for i in range(0, len(athlete_ids), 500):
        found += session.scalars(
            select(Membership).where(
                Membership.club_id == ctx.club_id,
                Membership.deleted_at.is_(None),
                Membership.athlete_id.in_(athlete_ids[i : i + 500]),
            )
        )
    out: dict[str, list[AthleteFlag]] = {}
    for athlete_id, m in current_by_athlete(found).items():
        owed = domain.debt(m)
        if owed > 0:
            text = t.gettext("membership.flag.debt", sum=domain.fmt_money(owed, m.currency))
            out[athlete_id] = [AthleteFlag(text, "amber", icon="wallet")]
    return out

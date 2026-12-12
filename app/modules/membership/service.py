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
from app.core.models import ChangeRequest
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.models import Athlete, AthleteStatus, MemberClub
from app.modules.athletes.queries import scoped
from app.modules.athletes.service import MemberClubService
from app.modules.membership import domain
from app.modules.membership.domain import Status
from app.modules.membership.events import PaymentRecorded
from app.modules.membership.models import Membership, MembershipPlan, Payment, PaymentMethod

MEMBERSHIP = "membership"
PAYMENT = "membership.payment"
ENTITY = "membership"
TABS = ("active", "expiring", "expired", "debtors", "all")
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
        "frozen": m.frozen,
        "note": m.note,
    }


def current_by_athlete(memberships: Iterable[Membership]) -> dict[str, Membership]:
    """Latest (by end date, then start date) non-deleted membership of each athlete."""
    out: dict[str, Membership] = {}
    for m in memberships:
        if m.deleted_at is not None:
            continue
        cur = out.get(m.athlete_id)
        if cur is None or (m.end_date, m.start_date) > (cur.end_date, cur.start_date):
            out[m.athlete_id] = m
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
        return {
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
        return MemberClubService(self.session, self.ctx).visible()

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
        rows = []
        for a in self.session.scalars(astmt):
            m = current[a.id]
            rows.append(Row(a, m, domain.status(m, today), domain.paid(m), domain.debt(m)))
        rows = [r for r in rows if _in_tab(r, tab)]
        return sorted(rows, key=lambda r: (r.membership.end_date, r.athlete.sort_name))

    # ---- memberships --------------------------------------------------------------------

    def renew_defaults(self, m: Membership) -> dict[str, Any]:
        plan = m.plan
        start = m.end_date + timedelta(days=1)
        return {
            "athlete_id": m.athlete_id,
            "plan_id": plan.id,
            "start_date": start.isoformat(),
            "end_date": domain.period_end(start, plan.duration_months).isoformat(),
            "price": str(plan.price),
        }

    def clean(self, raw: Mapping[str, Any], existing: Membership | None) -> dict[str, Any]:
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
            start = date.today()
        if start is None:
            errors["start_date"] = "membership.error.date"
        end = parse_date(raw.get("end_date"))
        if end is None and existing is not None and "end_date" not in raw:
            end = existing.end_date
        if end is None and start is not None and plan is not None:
            end = domain.period_end(start, plan.duration_months)
        if start and end and end < start:
            errors["end_date"] = "membership.error.period"
        if "price" in raw and raw.get("price") not in (None, ""):
            price = domain.parse_money(raw.get("price"))
        elif existing is not None:
            price = existing.price
        else:
            price = plan.price if plan else None
        if price is None or price < 0 or price > Decimal("1000000"):
            errors["price"] = "membership.error.price"
        if errors:
            raise ValidationFailed(errors)
        assert start and end and price is not None and plan is not None
        note = (
            existing.note
            if existing is not None and "note" not in raw
            else " ".join(str(raw.get("note") or "").split())[:500] or None
        )
        frozen = _bool(raw.get("frozen"), existing.frozen if existing else False)
        return {
            "athlete_id": athlete_id,
            "plan_id": plan.id,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "price": str(price),
            "frozen": frozen,
            "note": note,
        }

    def save(self, raw: Mapping[str, Any], existing: Membership | None = None) -> SaveResult:
        action = "update" if existing else "create"
        decision = self.perms.decision(f"{MEMBERSHIP}.{action}")
        if decision == Decision.DENY:
            raise PermissionDenied(f"{MEMBERSHIP}.{action}")
        data = self.clean(raw, existing)
        if decision == Decision.PROPOSE:
            before = snapshot(existing)
            payload = {k: v for k, v in data.items() if before.get(k) != v} if existing else data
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
            "price": Decimal(str(data["price"])),
            "frozen": bool(data.get("frozen")),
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
    if tab == "debtors":
        return r.debt > 0
    return True

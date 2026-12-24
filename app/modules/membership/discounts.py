"""Family and group discounts of memberships: the rules, the people joined by hand, the
offer made when a membership is issued and the snapshot kept in the membership.

* **Who counts.** A rule of the basis ``family`` counts the people of the athlete's
  family: athletes tied by their parents (:mod:`app.modules.athletes.family`) or joined
  by an administrator. A rule of the basis ``group`` counts a group joined by an
  administrator. The athlete counts too; people who left the club do not.
* **The discount of one family** (:mod:`app.modules.membership.family_discount`): a percent
  given to it by the staff, offered beside the rules.
* **One discount.** Discounts never add up: of the rules that apply, the one that takes
  off the largest sum of this very price is offered.
* **Rounding.** A percentage is worked out in ``Decimal`` and the *discount* is rounded
  half up to 0.01; the total is the base minus that sum. A discount is never larger than
  the base, so the total is never below zero.
* **Snapshot.** The membership keeps the base, the discount and the total. A rule
  changed or deleted later touches no membership. Only a person who corrects the base
  of a discounted membership moves its discount, by the percent stored in it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import utcnow
from app.core.errors import ValidationFailed
from app.core.money import CENT, CURRENCIES, parse_money
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.modules.athletes.family import present_athletes
from app.modules.athletes.models import Athlete
from app.modules.athletes.queries import scoped
from app.modules.membership import domain, family_discount
from app.modules.membership.family_discount import fmt_percent as fmt_percent
from app.modules.membership.models import (
    DiscountBasis,
    DiscountGroup,
    DiscountKind,
    DiscountMember,
    DiscountRule,
    Membership,
    MembershipPlan,
)

ZERO = Decimal("0")
MAX_PRICE = Decimal("1000000")
MAX_PEOPLE = 50
MAX_MEMBERS = 200
# What a membership (and a request about one) says about its price.
FIELDS = (
    "price",
    "base_price",
    "discount_amount",
    "discount_name",
    "discount_percent",
    "discount_people",
)

ERR_PRICE = "membership.error.price"
ERR_TOTAL = "membership.error.price_is_total"
ERR_CHANGED = "membership.error.discount_changed"
ERR_ONLY_NEW = "membership.error.discount_only_new"
ERR_TOO_LOW = "membership.error.base_too_low"


# ---- the arithmetic ------------------------------------------------------------------------


def percent_of(base: Decimal, percent: Decimal) -> Decimal:
    """The discount: rounded half up to 0.01 and never more than the base."""
    return min((base * percent / 100).quantize(CENT, rounding=ROUND_HALF_UP), base)


def discount_of(rule: DiscountRule, base: Decimal) -> Decimal:
    if rule.kind == DiscountKind.PERCENT.value:
        return percent_of(base, Decimal(rule.value))
    return min(Decimal(rule.value), base)


def applies(rule: DiscountRule, *, people: int, plan_id: str, currency: str, start: date) -> bool:
    return (
        rule.is_active
        and rule.deleted_at is None
        and people >= rule.min_people
        and (not rule.plan_ids or plan_id in rule.plan_ids)
        and (rule.kind == DiscountKind.PERCENT.value or rule.currency == currency)
        and (rule.starts_on is None or rule.starts_on <= start)
        and (rule.ends_on is None or start <= rule.ends_on)
    )


@dataclass(frozen=True)
class Money:
    """The price of a membership: the base, the discount and how it came about."""

    base: Decimal
    amount: Decimal = ZERO
    name: str | None = None
    percent: Decimal | None = None
    people: int | None = None

    @property
    def total(self) -> Decimal:
        return self.base - self.amount

    def data(self) -> dict[str, Any]:
        """JSON-safe values of ``FIELDS``; without a discount nothing but the sums."""
        given = self.amount > 0
        return {
            "price": _text(self.total),
            "base_price": _text(self.base),
            "discount_amount": _text(self.amount),
            "discount_name": self.name if given else None,
            "discount_percent": _text(self.percent) if given and self.percent is not None else None,
            "discount_people": self.people if given else None,
        }


def _text(value: Decimal) -> str:
    return str(Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP))


def money_of(m: Membership) -> Money:
    return Money(
        Decimal(m.base_price),
        Decimal(m.discount_amount),
        m.discount_name,
        m.discount_percent,
        m.discount_people,
    )


def stored(m: Membership) -> dict[str, Any]:
    """What the membership holds in ``FIELDS``, without the total."""
    return {k: v for k, v in money_of(m).data().items() if k != "price"}


def columns(data: Mapping[str, Any]) -> dict[str, Any]:
    """The columns of a membership from cleaned data (:meth:`Money.data`)."""
    percent = data.get("discount_percent")
    return {
        "price": Decimal(data["price"]),
        "base_price": Decimal(data["base_price"]),
        "discount_amount": Decimal(data["discount_amount"]),
        "discount_name": data.get("discount_name"),
        "discount_percent": Decimal(percent) if percent is not None else None,
        "discount_people": data.get("discount_people"),
    }


def _sent(raw: Mapping[str, Any], name: str) -> bool:
    return raw.get(name) not in (None, "")


def _price(raw: Mapping[str, Any], name: str, errors: dict[str, str]) -> Decimal | None:
    value = parse_money(raw.get(name))
    if value is None or not ZERO <= value <= MAX_PRICE:
        errors[name] = ERR_PRICE
        return None
    return value


def edited(raw: Mapping[str, Any], m: Membership, errors: dict[str, str]) -> Money | None:
    """The price of an existing membership after a correction. The discount stays as it
    was given; ``discount_rule_id`` sent empty takes it away. A corrected base moves a
    percentage by the percent stored in the membership, never by the rule. A base too
    low for the discount is refused: cutting the discount down would lose it for good."""
    now = money_of(m)
    if _sent(raw, "discount_rule_id") or _sent(raw, "discount_amount"):
        errors["discount_rule_id"] = ERR_ONLY_NEW
        return None
    kept = now.amount > 0 and "discount_rule_id" not in raw
    base: Decimal | None = now.base
    if _sent(raw, "base_price"):
        base = _price(raw, "base_price", errors)
    elif _sent(raw, "price") and not kept:
        base = _price(raw, "price", errors)
    if base is None:
        return None
    if not kept:
        money = Money(base)
    elif base == now.base:
        money = now
    else:
        percent = now.percent
        amount = now.amount if percent is None else percent_of(base, Decimal(percent))
        if not ZERO < amount <= base:
            errors["base_price"] = ERR_TOO_LOW
            return None
        money = Money(base, amount, now.name, percent, now.people)
    return _total_checked(raw, money, errors)


def _total_checked(raw: Mapping[str, Any], money: Money, errors: dict[str, str]) -> Money | None:
    """``price`` is the total: one that says another total than the base and the
    discount give is refused, not silently ignored."""
    if _sent(raw, "price"):
        price = _price(raw, "price", errors)
        if price is None:
            return None
        if price != money.total:
            errors["price"] = ERR_TOTAL
            return None
    return money


def for_request(
    payload: dict[str, Any], data: Mapping[str, Any], existing: Membership | None
) -> dict[str, Any]:
    """The payload of a change request. The base, the discount and the total make sense
    only together, so a request that changes one of them names them all: whatever happens
    to the membership meanwhile, the sums shown are the sums approved. Without a discount
    in play ``price`` says it all. Details empty before and after are left out."""
    rest = {k: v for k, v in payload.items() if k not in FIELDS}
    if len(rest) == len(payload):
        return payload
    now = stored(existing) if existing is not None else {}
    if Decimal(data["discount_amount"]) <= 0 and not now.get("discount_name"):
        return {**rest, "price": data["price"]}
    named = {k: data[k] for k in FIELDS if data[k] is not None or now.get(k) is not None}
    return {**rest, **named}


def from_request(proposed: Mapping[str, Any], existing: Membership | None) -> Money:
    """The price of an approved request, exactly as proposed and shown
    (:func:`for_request`); a request that names no price keeps the present one."""
    if not proposed and existing is not None:
        return money_of(existing)
    base = Decimal(proposed.get("base_price") or proposed["price"])
    percent = proposed.get("discount_percent")
    return Money(
        base,
        min(Decimal(proposed.get("discount_amount") or 0), base),
        proposed.get("discount_name"),
        Decimal(percent) if percent is not None else None,
        proposed.get("discount_people"),
    )


# ---- the offer -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Offer:
    athlete_id: str
    rule: DiscountRule
    money: Money
    currency: str
    people: int
    # The other people counted whom the viewer may see; the rest is only a number.
    others: list[Athlete] = field(default_factory=list)

    @property
    def hidden(self) -> int:
        return self.people - 1 - len(self.others)

    @property
    def token(self) -> str:
        """What the form sends back as ``discount_seen``: this rule, for this person."""
        return f"{self.athlete_id}:{self.rule.id}"


class RuleRepository(TenantRepository[DiscountRule]):
    model = DiscountRule


class GroupRepository(TenantRepository[DiscountGroup]):
    model = DiscountGroup


class MemberRepository(TenantRepository[DiscountMember]):
    model = DiscountMember


class DiscountService:
    """What anybody who issues memberships needs. The families are worked out for the
    whole club, whoever asks (the sum must not depend on the viewer); names go only to
    those who may see these athletes and, for a family, the parents' contacts."""

    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.rules = RuleRepository(session, ctx)
        self.groups = GroupRepository(session, ctx)
        self._memo: dict[str, Any] | None = None

    @contextmanager
    def remembered(self) -> Iterator[None]:
        """Inside, what is read about the whole club (the rules, the families) is read
        once: for offers to many people in one go. Nothing that an offer depends on may
        change inside."""
        self._memo = {}
        try:
            yield
        finally:
            self._memo = None

    def _once[T](self, key: str, read: Callable[[], T]) -> T:
        if self._memo is None:
            return read()
        if key not in self._memo:
            self._memo[key] = read()
        found: T = self._memo[key]
        return found

    def offer(
        self,
        athlete_id: str,
        plan: MembershipPlan,
        start: date,
        base: Decimal,
    ) -> Offer | None:
        """The largest discount that applies, or None. In one go for many people
        (``remembered``) the other people counted are not named (``Offer.others``)."""
        key = f"offer:{athlete_id}:{plan.id}:{start}:{base}"
        return self._once(key, lambda: self._offer(athlete_id, plan, start, base))

    def _offer(
        self, athlete_id: str, plan: MembershipPlan, start: date, base: Decimal
    ) -> Offer | None:
        rules = [
            r
            for r in self._once(
                "rules", lambda: self.rules.list(self.rules.query(include_deleted=False))
            )
            # Whoever is counted: spares the families of a club without a rule for this.
            if applies(r, people=MAX_PEOPLE, plan_id=plan.id, currency=plan.currency, start=start)
        ]
        given, sharing = self._given(athlete_id)
        rules += [given] if given is not None else []
        if not rules:
            return None
        people = self._people(athlete_id, {r.basis for r in rules})
        fitting = []
        for rule in rules:
            count = len(sharing if rule is given else people.get(rule.basis, ()))
            amount = discount_of(rule, base)
            if amount > 0 and count >= rule.min_people:
                fitting.append((amount, rule, count))
        if not fitting:
            return None
        # Equal sums: the older rule, so that the answer does not change by itself.
        amount, rule, count = min(fitting, key=lambda x: (-x[0], x[1].id))
        percent = Decimal(rule.value) if rule.kind == DiscountKind.PERCENT.value else None
        counted = sharing if rule is given else people[rule.basis]
        return Offer(
            athlete_id,
            rule,
            Money(base, amount, rule.name, percent, count),
            plan.currency,
            count,
            self._named(rule.basis, counted - {athlete_id}) if self._memo is None else [],
        )

    def _given(self, athlete_id: str) -> tuple[DiscountRule | None, frozenset[str]]:
        """The discount given to the athlete's own family, as a rule for it alone (never
        stored; its id is the id of the group that holds the percent), and who shares it."""
        groups = self._groups()
        if not any(g.percent for g in groups):
            return None, frozenset()  # no need to look for the families of the club
        family = next((f for f in self._known_families() if athlete_id in f), frozenset())
        group = family_discount.in_force(groups, family, athlete_id)
        if group is None:
            return None, frozenset()
        rule = DiscountRule(
            id=group.id,
            name=group.name,
            basis=DiscountBasis.FAMILY.value,
            min_people=2,
            kind=DiscountKind.PERCENT.value,
            value=group.percent,
        )
        return rule, family & group.people

    def _present(self) -> set[str]:
        return self._once("present", lambda: present_athletes(self.session, self.ctx.club_id))

    def _groups(self) -> list[DiscountGroup]:
        return self._once(
            "groups", lambda: list(self.groups.list(self.groups.query(include_deleted=False)))
        )

    def _known_families(self) -> list[frozenset[str]]:
        return self._once("families", lambda: self._families(self._present(), self._groups()))

    def _people(self, athlete_id: str, bases: set[str]) -> dict[str, frozenset[str]]:
        """By basis: the people counted with the athlete, the athlete included."""
        known, groups = self._present(), self._groups()
        present = known | {athlete_id}
        alone = frozenset({athlete_id})
        out: dict[str, frozenset[str]] = {}
        if DiscountBasis.FAMILY.value in bases:
            if athlete_id in known:
                found = self._known_families()
            else:
                found = self._families(present, groups)
            out[DiscountBasis.FAMILY.value] = next((f for f in found if athlete_id in f), alone)
        if DiscountBasis.GROUP.value in bases:
            own = [
                frozenset(g.athlete_ids) & present
                for g in groups
                if g.basis == DiscountBasis.GROUP.value and athlete_id in g.athlete_ids
            ]
            out[DiscountBasis.GROUP.value] = max(own, key=len, default=alone)
        return out

    def _families(self, present: set[str], groups: Iterable[DiscountGroup]) -> list[frozenset[str]]:
        return family_discount.club_families(self.session, self.ctx.club_id, present, groups)

    def _named(self, basis: str, ids: Iterable[str]) -> list[Athlete]:
        if basis == DiscountBasis.FAMILY.value:
            return family_discount.named(self.session, self.ctx, self.perms, ids)
        stmt = select(Athlete).where(
            Athlete.club_id == self.ctx.club_id,
            Athlete.deleted_at.is_(None),
            Athlete.id.in_(list(ids)),
        )
        return list(self.session.scalars(scoped(stmt, self.ctx).order_by(Athlete.sort_name)))

    def found_families(self) -> list[list[Athlete]]:
        """Every family the program knows, for the administrator's page."""
        _admin(self.ctx)
        present = present_athletes(self.session, self.ctx.club_id)
        groups = self.groups.list(self.groups.query(include_deleted=False))
        by_id = {
            a.id: a
            for a in self.session.scalars(
                select(Athlete).where(
                    Athlete.club_id == self.ctx.club_id, Athlete.deleted_at.is_(None)
                )
            )
        }
        found = [
            sorted((by_id[i] for i in f if i in by_id), key=lambda a: a.sort_name)
            for f in self._families(present, groups)
        ]
        return sorted(found, key=lambda f: f[0].sort_name)

    def issued(
        self,
        raw: Mapping[str, Any],
        athlete_id: str,
        plan: MembershipPlan | None,
        start: date | None,
        errors: dict[str, str],
    ) -> Money | None:
        """The price of a new membership. ``discount_rule_id`` accepts the offer; it
        must still be the offer, for the sum that was shown (``discount_amount``).
        ``discount_seen`` comes from the form only: :attr:`Offer.token` (empty: none). A
        form that has not shown today's offer yet is answered with it, so a discount is
        declined by a person, never by a slow connection."""
        accepted = str(raw.get("discount_rule_id") or "")
        name = "base_price" if _sent(raw, "base_price") else "price"
        if _sent(raw, name):
            base = _price(raw, name, errors)
        else:
            base = Decimal(plan.price) if plan is not None else None
            if base is None:
                errors["price"] = ERR_PRICE
        if not accepted and raw.get("discount_seen") is None and _sent(raw, "discount_amount"):
            # A sum without the rule it belongs to: not a discount quietly left out.
            errors["discount_rule_id"] = "membership.error.required"
        if accepted and name == "price" and _sent(raw, "price"):
            errors["price"] = ERR_TOTAL
        seen = raw.get("discount_seen")
        if errors or base is None or plan is None or start is None:
            return None
        if not accepted and seen is None:
            return _total_checked(raw, Money(base), errors)
        offer = self.offer(athlete_id, plan, start, base)
        offered = offer.rule.id if offer is not None else ""
        token = offer.token if offer is not None else ""
        stale = seen is not None and str(seen) != token
        if accepted and offer is not None and not stale:
            shown = parse_money(raw.get("discount_amount"))
            stale = accepted != offered or (
                _sent(raw, "discount_amount") and shown != offer.money.amount
            )
        elif accepted:
            stale = True
        if stale:
            errors["discount_rule_id"] = ERR_CHANGED
            return None
        money = offer.money if accepted and offer is not None else Money(base)
        return _total_checked(raw, money, errors)


# ---- the administrator's settings -----------------------------------------------------------


def _admin(ctx: ClubContext) -> None:
    if not ctx.actor.is_admin:
        raise PermissionDenied("membership.discount")


def _name(raw: Mapping[str, Any], errors: dict[str, str]) -> str:
    name = " ".join(str(raw.get("name") or "").split())
    if not name:
        errors["name"] = "membership.error.required"
    elif len(name) > 120:
        errors["name"] = "membership.error.too_long"
    return name


def _basis(raw: Mapping[str, Any], errors: dict[str, str]) -> str:
    basis = str(raw.get("basis") or DiscountBasis.FAMILY.value)
    if basis not in set(DiscountBasis):
        errors["basis"] = "membership.error.required"
    return basis


def _day(raw: Mapping[str, Any], name: str, errors: dict[str, str]) -> date | None:
    if not _sent(raw, name):
        return None
    try:
        day = date.fromisoformat(str(raw[name]).strip())
    except ValueError:
        errors[name] = "membership.error.day"
        return None
    if not domain.in_range(day):
        errors[name] = domain.OUT_OF_RANGE
        return None
    return day


class RuleService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.repo = RuleRepository(session, ctx)

    def all(self) -> Sequence[DiscountRule]:
        _admin(self.ctx)
        stmt = self.repo.query(include_deleted=False)
        return self.repo.list(stmt.order_by(DiscountRule.created_at, DiscountRule.id))

    def clean(
        self, raw: Mapping[str, Any], currency: str, existing: DiscountRule | None = None
    ) -> dict[str, Any]:
        _admin(self.ctx)
        errors: dict[str, str] = {}
        name, basis = _name(raw, errors), _basis(raw, errors)
        try:
            people = int(str(raw.get("min_people") or "").strip())
        except ValueError:
            people = 0
        if not 2 <= people <= MAX_PEOPLE:
            errors["min_people"] = "membership.error.min_people"
        kind = str(raw.get("kind") or DiscountKind.PERCENT.value)
        if kind not in set(DiscountKind):
            errors["kind"] = "membership.error.required"
        value = parse_money(raw.get("value"))
        if kind == DiscountKind.PERCENT.value:
            if value is None or not ZERO < value <= 100:
                errors["value"] = "membership.error.percent"
        elif value is None or not ZERO < value <= MAX_PRICE:
            errors["value"] = "membership.error.amount"
        plan_ids = list(dict.fromkeys(str(p) for p in raw.get("plan_ids") or ()))
        plans = {
            p.id: p.currency
            for p in self.session.scalars(
                select(MembershipPlan).where(
                    MembershipPlan.club_id == self.ctx.club_id,
                    MembershipPlan.deleted_at.is_(None),
                )
            )
        }
        kept = existing.currency if existing is not None else currency
        money_in = str(raw.get("currency") or kept).upper()
        # A plan of the rule that was deleted meanwhile may stay in it.
        known = {*plans, *(existing.plan_ids if existing is not None else ())}
        if not set(plan_ids) <= known:
            errors["plan_ids"] = "membership.error.plan"
        elif money_in not in {*CURRENCIES, *plans.values(), kept}:
            errors["currency"] = "membership.error.currency"
        elif kind == DiscountKind.AMOUNT.value and any(
            plans.get(p, money_in) != money_in for p in plan_ids
        ):
            errors["plan_ids"] = "membership.error.plan_currency"
        starts, ends = _day(raw, "starts_on", errors), _day(raw, "ends_on", errors)
        if starts and ends and ends < starts:
            errors["ends_on"] = "membership.error.period"
        if errors:
            raise ValidationFailed(errors)
        return {
            "name": name,
            "basis": basis,
            "min_people": people,
            "kind": kind,
            "value": value,
            "currency": money_in,
            "plan_ids": plan_ids,
            "starts_on": starts,
            "ends_on": ends,
            "is_active": bool(raw.get("is_active", True)),
        }

    def save(self, data: Mapping[str, Any], existing: DiscountRule | None = None) -> DiscountRule:
        _admin(self.ctx)
        if existing is not None:
            return self.repo.update(existing, dict(data))
        rule = self.repo.add(DiscountRule(**data))
        self.session.flush()
        return rule

    def delete(self, rule: DiscountRule) -> None:
        self.repo.soft_delete(rule)


class GroupService:
    """Families and groups joined by hand: administrators only."""

    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.repo = GroupRepository(session, ctx)
        self.members = MemberRepository(session, ctx)

    def all(self, *, given: bool = False) -> Sequence[DiscountGroup]:
        """The people joined by hand; ``given``: the discounts of families instead."""
        _admin(self.ctx)
        stmt = self.repo.query(include_deleted=False).where(
            DiscountGroup.percent.is_not(None) if given else DiscountGroup.percent.is_(None)
        )
        return self.repo.list(stmt.order_by(DiscountGroup.name, DiscountGroup.id))

    def get(self, group_id: str) -> DiscountGroup:
        _admin(self.ctx)
        return self.repo.get(group_id)

    def people(self, groups: Iterable[DiscountGroup]) -> dict[str, list[Athlete]]:
        """The members of each group by its id, without deleted athletes."""
        _admin(self.ctx)
        groups = list(groups)
        ids = {i for g in groups for i in g.athlete_ids}
        found = {
            a.id: a
            for a in self.session.scalars(
                select(Athlete).where(
                    Athlete.club_id == self.ctx.club_id,
                    Athlete.deleted_at.is_(None),
                    Athlete.id.in_(ids),
                )
            )
        }
        return {
            g.id: sorted(
                (found[i] for i in set(g.athlete_ids) if i in found), key=lambda a: a.sort_name
            )
            for g in groups
        }

    def save(self, raw: Mapping[str, Any], existing: DiscountGroup | None = None) -> DiscountGroup:
        _admin(self.ctx)
        if existing is not None and existing.percent is not None:
            raise NotFound(f"DiscountGroup {existing.id}")  # its people are the family's
        errors: dict[str, str] = {}
        name, basis = _name(raw, errors), _basis(raw, errors)
        ids = list(dict.fromkeys(str(i) for i in raw.get("athlete_ids") or () if i))
        known = set(
            self.session.scalars(
                select(Athlete.id).where(
                    Athlete.club_id == self.ctx.club_id,
                    Athlete.deleted_at.is_(None),
                    Athlete.id.in_(ids),
                )
            )
        )
        if not set(ids) <= known:
            errors["athlete_ids"] = "membership.error.athlete"
        elif not 2 <= len(ids) <= MAX_MEMBERS:
            errors["athlete_ids"] = "membership.error.two_people"
        if errors:
            raise ValidationFailed(errors)
        if existing is None:
            group = self.repo.add(DiscountGroup(name=name, basis=basis))
        else:
            group = self.repo.update(existing, {"name": name, "basis": basis})
        self.session.flush()
        for row in group.member_rows:
            if row.deleted_at is None and row.athlete_id not in ids:
                self.members.soft_delete(row)
        have = set(group.athlete_ids)
        for athlete_id in ids:
            if athlete_id not in have:
                # The link is named here for the change log, which reads it before the flush.
                member = self.members.add(DiscountMember(group_id=group.id, athlete_id=athlete_id))
                group.member_rows.append(member)
        self.session.flush()
        return group

    def delete(self, group: DiscountGroup) -> None:
        _admin(self.ctx)
        if group.percent is not None:
            club_id = self.ctx.club_id
            groups = family_discount.live_groups(self.session, club_id)
            present = present_athletes(self.session, club_id)
            families = family_discount.club_families(self.session, club_id, present, groups)
            if group.id in family_discount.shown_in_settings(groups, families)[1]:
                # The decision stays, as a refusal: an older one must not take its place.
                self.repo.update(group, {"percent": Decimal(0), "decided_at": utcnow()})
                return
        self.repo.soft_delete(group)

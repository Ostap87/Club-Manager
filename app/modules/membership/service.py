"""Membership rules: plans, memberships (direct or proposed), payments, overviews."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app.core.changes.service import ChangeRequestService
from app.core.context import ClubContext
from app.core.db import begin_write, read_once, savepoint
from app.core.errors import NeedsConfirmation, ValidationFailed
from app.core.events.bus import bus
from app.core.i18n import Translator
from app.core.models import ChangeRequest
from app.core.money import CURRENCIES
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.tenancy import NotFound, TenantRepository
from app.core.ui import shown
from app.modules.athletes.extensions import AthleteFlag
from app.modules.athletes.models import Athlete, AthleteStatus, MemberClub
from app.modules.athletes.queries import NAMES_ONLY, scoped
from app.modules.athletes.service import MemberClubService
from app.modules.membership import discounts, domain, trainings
from app.modules.membership.domain import Status
from app.modules.membership.events import PaymentRecorded
from app.modules.membership.models import Membership, MembershipPlan, Payment, PaymentMethod
from app.modules.membership.trainings import Usage

MEMBERSHIP = "membership"
PAYMENT = "membership.payment"
ENTITY = "membership"
TABS = ("active", "expiring", "expired", "used_up", "upcoming", "debtors", "all")
UI_DEBTORS = "ui:membership.tab.debtors"  # the list of debtors, hideable from a coach
# The states (and the lists) of those who need the next membership.
RENEWABLE = (Status.EXPIRING.value, Status.EXPIRED.value, Status.USED_UP.value)
SESSIONS_TAB = "used_up"  # offered only in a club that counts trainings
METHODS = tuple(m.value for m in PaymentMethod)


OVERLAP = "membership_overlap"  # ``detail`` of the 409: the term shares days with another
OVER_DEBT = "payment_over_debt"  # the sum is more than is owed for the membership
DUPLICATE = "payment_duplicate"  # the same sum for the same membership on the same day
ERR_DAY = "membership.error.day"
STALE = "membership.error.stale"  # the membership is not what the page has shown


def parse_date(raw: Any) -> date | None:
    try:
        return date.fromisoformat(str(raw).strip()) if raw else None
    except ValueError:
        return None


def typed_day(raw: Any, errors: dict[str, str], name: str, kept: date | None = None) -> date | None:
    """A date somebody typed or sent: None when it is empty; when it cannot be read or
    lies outside the years the module takes (``domain.in_range``), the error is noted
    under ``name`` and None returned. ``kept``: the date the record has already; sent
    again unchanged it passes, so a record from before the range was checked can still
    be opened and saved."""
    if raw in (None, ""):
        return None
    day = parse_date(raw)
    if day is None:
        errors[name] = ERR_DAY
    elif not domain.in_range(day) and day != kept:
        errors[name] = domain.OUT_OF_RANGE
        return None
    return day


def visible_athletes(ctx: ClubContext, *, in_trash: bool = False) -> Select[Any]:
    """Ids of athletes the actor may see (coach scope via athletes.queries.scoped).
    ``in_trash``: with the cards in the trash, for what must not change when a card goes
    there (the income of a month)."""
    stmt = select(Athlete.id).where(Athlete.club_id == ctx.club_id)
    if not in_trash:
        stmt = stmt.where(Athlete.deleted_at.is_(None))
    return scoped(stmt, ctx)


def lock_athletes(session: Session, club_id: str, athlete_ids: Iterable[str]) -> None:
    """In one order for everybody: two people who issue memberships to the same athletes wait
    for each other (PostgreSQL; on SQLite the write lock of ``savepoint`` does it)."""
    ids = sorted(set(athlete_ids))
    session.execute(
        select(Athlete.id)
        .where(Athlete.club_id == club_id, Athlete.id.in_(ids))
        .order_by(Athlete.id)
        .with_for_update()
    ).all()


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

    def income(self) -> Select[tuple[Payment]]:
        """The payments that are income: every payment that is not deleted itself, of
        the athletes in the actor's scope. What happened afterwards to the membership or
        to the athlete's card (deleted, in the trash) does not take money already
        received out of a month."""
        stmt = super().query()
        return stmt.where(Payment.athlete_id.in_(visible_athletes(self.ctx, in_trash=True)))


# A debt: the membership it is for and the sum still to pay.
Debt = tuple[Membership, Decimal]


def debts_by_athlete(memberships: Iterable[Membership]) -> dict[str, list[Debt]]:
    """What every person owes: each live (not deleted) membership that is not paid in
    full, the latest first. A debt does not go away when a newer membership is issued."""
    out: dict[str, list[Debt]] = {}
    for m in memberships:
        if m.deleted_at is not None:
            continue
        owed = domain.debt(m)
        if owed > 0:
            out.setdefault(m.athlete_id, []).append((m, owed))
    for found in out.values():
        found.sort(key=lambda d: (d[0].start_date, d[0].id), reverse=True)
    return out


def totals(debts: Iterable[Debt]) -> dict[str, Decimal]:
    """The sums by currency: money of different currencies is never added up."""
    out: dict[str, Decimal] = {}
    for m, owed in debts:
        out[m.currency] = out.get(m.currency, Decimal("0")) + owed
    return out


def money_text(sums: Mapping[str, Decimal], first: str = "") -> str:
    """ "1 200 ₴ + 50 €": a sum per currency, ``first`` (the club's) in front."""
    order = sorted(sums, key=lambda c: (c != first, c))
    return " + ".join(domain.fmt_money(sums[c], c) for c in order if sums[c] > 0)


def debt_number(sums: Mapping[str, Decimal], prefer: str) -> Decimal:
    """One number for a column that has no room for currencies: the debt in ``prefer``,
    or else in the first other currency somebody owes in."""
    if sums.get(prefer):
        return sums[prefer]
    return next((sums[c] for c in sorted(sums) if sums[c] > 0), Decimal("0"))


@dataclass
class Row:
    """One athlete's current membership, as shown in lists, widgets and reports."""

    athlete: Athlete
    membership: Membership
    status: Status
    paid: Decimal
    debt: Decimal  # of the current membership alone
    usage: Usage | None = None  # the trainings; None: a membership by time only
    # The last day with the freeze periods (``membership.end_date`` is what was entered)
    # and how many frozen days make the difference.
    ends: date = date.min
    frozen_days: int = 0
    # What is still owed for the person's other memberships: the earlier ones, and the
    # next one when it is issued already.
    earlier: list[Debt] = field(default_factory=list)
    left: bool = False  # the athlete left the club; listed only while they owe
    # The membership that follows the current one and has not begun: the person is
    # renewed already.
    next: Membership | None = None

    @property
    def debts(self) -> list[Debt]:
        """Every debt of the person: the current membership's first."""
        own: list[Debt] = [(self.membership, self.debt)] if self.debt > 0 else []
        return own + self.earlier

    @property
    def owes(self) -> bool:
        return self.debt > 0 or bool(self.earlier)

    @property
    def renewable(self) -> bool:
        """The person needs the next membership, and it is not issued yet."""
        return self.status in RENEWABLE and self.next is None and not self.left

    @property
    def only_earlier(self) -> bool:
        """The other debts are all for memberships from before the current one (not for
        the next one, issued in advance)."""
        return all(m.start_date <= self.membership.start_date for m, _ in self.earlier)

    @property
    def owed(self) -> dict[str, Decimal]:
        return totals(self.debts)

    @property
    def owed_text(self) -> str:
        return money_text(self.owed, self.membership.currency)


class Question(NeedsConfirmation):
    """Valid input a person must look at once more before it is saved: a second
    membership for the same days, a payment above the debt, a payment that is already
    there. The API answers 409 with ``detail`` (the first reason) and ``reasons``, and
    takes ``confirm: true``; a form shows the text and sends ``token`` back."""

    def __init__(
        self, reasons: Mapping[str, str], payload: Mapping[str, Any], about: str = ""
    ) -> None:
        """``about``: what else the answer is good for (the sum that was asked about)."""
        codes = list(reasons)
        shown = ",".join(codes) + ":" + ",".join(str(v) for v in payload.get("ids", ())) + about
        super().__init__(
            codes[0],
            {"reasons": codes, **payload},
            # What the person was asked about: another question is asked anew.
            token=hashlib.sha256(shown.encode()).hexdigest()[:32],
            template="",
            errors={"_": reasons[codes[0]]},
        )
        self.reasons = dict(reasons)
        self.found: list[Membership] = []  # the memberships in the way, for a page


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


def seen_as(m: Membership) -> str:
    """A mark of all that its form writes: a page made before somebody else's change is
    told apart by it. The discount has a part of its own (``discount_seen``)."""
    return f"{_mark(_held(m), 32)}:{discount_seen(m)}"


def discount_seen(m: Membership) -> str:
    return _mark({k: v for k, v in discounts.stored(m).items() if k != "base_price"}, 8)


def _held(m: Membership) -> dict[str, Any]:
    """``snapshot`` with the sums written as ``MembershipService.clean`` writes them."""
    return snapshot(m) | discounts.money_of(m).data()


def _mark(values: Mapping[str, Any], length: int) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:length]


def _latest(found: Iterable[Membership]) -> Membership | None:
    """The one that ends last, then began last. The last day is the one that does not
    depend on today (``domain.last_day``: the entered end date plus the freeze periods
    that have an end), as in the trainings count. A freeze nobody has ended moves the real
    last day every day; ranked by that, a forgotten one on an old membership would one day
    overtake the membership issued after it, with nobody doing anything."""
    return max(found, key=lambda m: (domain.last_day(m), m.start_date), default=None)


@dataclass(frozen=True)
class Standing:
    """Where a person stands with their memberships today: the ``current`` one, the
    ``ahead`` ones that have not begun (the soonest first), the trainings and the state
    of the current one."""

    current: Membership
    ahead: tuple[Membership, ...] = ()
    usage: Usage | None = None
    status: Status = Status.ACTIVE

    @property
    def next(self) -> Membership | None:
        return self.ahead[0] if self.ahead else None

    @property
    def last(self) -> Membership:
        """The one a further membership would follow."""
        return self.ahead[-1] if self.ahead else self.current


def pick_current(
    memberships: Iterable[Membership], today: date, plan_id: str = ""
) -> dict[str, tuple[Membership, tuple[Membership, ...]]]:
    """By athlete: the current membership and those that have not begun yet, the soonest
    first (deleted ones do not count).

    The current one is the latest (``_latest``) of those that have begun, also when a
    later one is issued already. Only when that one is over does the next one take its
    place, although it has not begun: the person has renewed, and what matters is when
    they start. ``plan_id``: the current one is looked for among the memberships of this
    plan; those ahead are of any plan."""
    begun: dict[str, list[Membership]] = {}
    ahead: dict[str, list[Membership]] = {}
    for m in memberships:
        if m.deleted_at is not None:
            continue
        if m.start_date > today:
            ahead.setdefault(m.athlete_id, []).append(m)
        elif not plan_id or m.plan_id == plan_id:
            begun.setdefault(m.athlete_id, []).append(m)
    out: dict[str, tuple[Membership, tuple[Membership, ...]]] = {}
    for athlete_id in {**begun, **ahead}:
        coming = sorted(ahead.get(athlete_id, ()), key=lambda m: (m.start_date, m.id))
        now = _latest(begun.get(athlete_id, ()))
        if now is None or domain.ends_on(now, today) < today:
            now = _next_of(coming, plan_id) or now
        if now is not None:
            out[athlete_id] = (now, tuple(m for m in coming if m is not now))
    return out


def _next_of(coming: Sequence[Membership], plan_id: str) -> Membership | None:
    return next((m for m in coming[:1] if not plan_id or m.plan_id == plan_id), None)


def current_by_athlete(memberships: Iterable[Membership], today: date) -> dict[str, Membership]:
    """The current membership of each athlete by its dates (``pick_current``)."""
    return {a: now for a, (now, _) in pick_current(memberships, today).items()}


def standings(
    session: Session,
    club_id: str,
    memberships: Iterable[Membership],
    today: date,
    plan_id: str = "",
) -> dict[str, Standing]:
    """Where every athlete stands, for the lists, the reports, the cabinet and whatever
    else shows a person's membership: one rule for all of them. On top of the dates
    (``pick_current``): a membership whose trainings are used up is over as well, so another
    one that is valid today, or else the next one, takes its place (a valid one does not
    while there are trainings beyond the number: they are to be seen); and one that is running
    out, or low on trainings, is simply active once the next one is issued: there is nothing
    left to do about it."""
    memberships = list(memberships)
    picked = pick_current(memberships, today, plan_id)
    asked = [m for now, ahead in picked.values() for m in (now, *ahead[:1])]
    usage = trainings.usage_of(session, club_id, asked)
    # Who has used theirs up may have another one that runs today and ends earlier.
    spent = {
        a: now
        for a, (now, _) in picked.items()
        if trainings.state(now, today, usage.get(now.id)) == Status.USED_UP
    }
    beside = [
        m
        for m in memberships
        if m.athlete_id in spent
        and not usage[spent[m.athlete_id].id].over
        and m is not spent[m.athlete_id]
        and m.deleted_at is None
        and m.start_date <= today <= domain.ends_on(m, today)
        and (not plan_id or m.plan_id == plan_id)
    ]
    if beside:
        usage = {**usage, **trainings.usage_of(session, club_id, beside)}
    out: dict[str, Standing] = {}
    for athlete_id, (now, ahead) in picked.items():
        if athlete_id in spent:
            valid = _latest(
                m
                for m in beside
                if m.athlete_id == athlete_id
                and trainings.state(m, today, usage.get(m.id)) != Status.USED_UP
            )
            now = valid or now
        used = usage.get(now.id)
        state = trainings.state(now, today, used)
        if state == Status.USED_UP and (after := _next_of(ahead, plan_id)) is not None:
            now, ahead, used = after, ahead[1:], usage.get(after.id)
            state = trainings.state(now, today, used)
        elif state == Status.EXPIRING and ahead:
            state = Status.ACTIVE
        out[athlete_id] = Standing(now, ahead, used, state)
    return out


def status_text(t: Translator, status: str, start: date) -> str:
    """The state in words; of a membership that has not begun, with its first day."""
    return t.gettext(f"membership.status.{status}", date=f"{start:%d.%m.%Y}")


class PlanService:
    def __init__(self, session: Session, ctx: ClubContext) -> None:
        self.session = session
        self.ctx = ctx
        self.repo = PlanRepository(session, ctx)
        self._memo: Sequence[MembershipPlan] | None = None

    @contextmanager
    def remembered(self) -> Iterator[None]:
        """Inside, the plans are read once: for many memberships in one go."""
        self._memo = self.all()
        try:
            yield
        finally:
            self._memo = None

    def all(self, *, active_only: bool = False) -> Sequence[MembershipPlan]:
        if self._memo is not None:
            return [p for p in self._memo if p.is_active or not active_only]
        stmt = self.repo.query()
        if active_only:
            stmt = stmt.where(MembershipPlan.is_active.is_(True))
        return self.repo.list(stmt.order_by(MembershipPlan.sort_order, MembershipPlan.name))

    def clean(
        self, raw: Mapping[str, Any], default_currency: str, kept_currency: str = ""
    ) -> dict[str, Any]:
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
        currency = str(raw.get("currency") or kept_currency or default_currency).strip().upper()
        # The currencies the shop takes; a plan keeps the one it has.
        if currency not in CURRENCIES and currency != kept_currency:
            errors["currency"] = "membership.error.currency"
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
        with_left: bool = False,
        narrow: Select[tuple[str]] | None = None,
        names_only: bool = False,
    ) -> list[Row]:
        """Current membership per visible athlete, with what the person still owes for
        the earlier ones (``Row.earlier``). Athletes who left are skipped, except those
        who owe: they are among the debtors (``tab="debtors"``, or ``with_left`` for a
        caller that counts the debts itself) and marked ``left``. ``narrow``: the ids of
        the athletes asked for (the filters of people). Everything comes from
        one read of the memberships: no query per athlete."""
        live = list(self.repo.list(self.repo.query()))
        found = standings(self.session, self.ctx.club_id, live, today, plan_id)
        if not found:
            return []
        debts = debts_by_athlete(live)
        astmt = select(Athlete).where(Athlete.id.in_(list(found)))
        if member_club_id:
            astmt = astmt.where(Athlete.member_club_id == member_club_id)
        if narrow is not None:
            astmt = astmt.where(Athlete.id.in_(narrow))
        if names_only:
            astmt = astmt.options(*NAMES_ONLY)
        gone = AthleteStatus.LEFT.value
        keep_left = with_left or tab == "debtors"
        athletes = [
            a
            for a in self.session.scalars(astmt)
            if a.status != gone or (keep_left and a.id in debts)
        ]
        rows = []
        for a in athletes:
            now = found[a.id]
            m = now.current
            ends = domain.ends_on(m, today)
            rows.append(
                Row(
                    a,
                    m,
                    now.status,
                    domain.paid(m),
                    domain.debt(m),
                    now.usage,
                    ends,
                    (ends - m.end_date).days,
                    [d for d in debts.get(a.id, []) if d[0].id != m.id],
                    a.status == gone,
                    now.next,
                )
            )
        rows = [r for r in rows if _in_tab(r, tab)]
        return sorted(rows, key=lambda r: (r.ends, r.athlete.sort_name, r.athlete.id))

    def everybody(self, today: date) -> list[Row]:
        """``rows`` of everybody, with those who left and still owe: the home page asks for
        the same ones twice (its block and what needs attention), so they are read once a
        request. Of the athletes only the names are read with them. What of the money the
        viewer may see is up to the caller; do not change the rows."""
        key = ("membership.rows", self.ctx.club_id, self.ctx.actor, self.ctx.include_deleted, today)
        return list(
            read_once(self.session, key, lambda: self.rows(today, with_left=True, names_only=True))
        )

    # ---- trainings ----------------------------------------------------------------------

    def usage(self, memberships: Iterable[Membership]) -> dict[str, Usage]:
        """The trainings of the memberships that have a number of them, by id."""
        return trainings.usage_of(self.session, self.ctx.club_id, memberships)

    def has_sessions(self) -> bool:
        return trainings.has_sessions(self.session, self.ctx.club_id)

    # ---- memberships --------------------------------------------------------------------

    def renew_defaults(
        self, m: Membership, today: date | None = None, usage: Usage | None = None
    ) -> dict[str, Any]:
        """What the form of the next membership starts with: the plan's price and, the
        field being left empty, the plan's number of trainings with nothing used. It
        follows the old one (its last day with the freeze periods), and it carries no
        freeze period over. A membership whose trainings are used up before its last
        day is followed from the first training over its limit (clubs take the excess
        off the next one: starting there, the new membership is charged with it), or
        from today when there was none. ``used_up`` in the answer tells the form to say
        so; ``open_freeze`` (the old membership's id, or "") that the old one has a
        freeze nobody has ended, so the start proposed here moves by a day every day.
        ``usage``: the trainings of ``m``, when the caller has counted them."""
        plan = m.plan
        today = today or self.ctx.today()
        start = domain.shift(domain.ends_on(m, today), 1)
        usage = usage or self.usage([m]).get(m.id)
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
        if existing is not None and plan is not None and plan.id != existing.plan_id:
            raw = self._other_plan(raw, existing, plan, errors)
        kept = (existing.start_date, existing.end_date) if existing else (None, None)
        start = typed_day(raw.get("start_date"), errors, "start_date", kept[0])
        if start is None and "start_date" not in errors:
            start = existing.start_date if existing else self.ctx.today()
        end = typed_day(raw.get("end_date"), errors, "end_date", kept[1])
        if end is None and existing is not None and "end_date" not in raw:
            end = existing.end_date
        if end is None and start is not None and plan is not None and "end_date" not in errors:
            end = domain.period_end(start, plan.duration_months)
        if "start_date" in errors or "end_date" in errors:
            pass
        elif start and end and end < start:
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

    @staticmethod
    def _other_plan(
        raw: Mapping[str, Any],
        existing: Membership,
        plan: MembershipPlan,
        errors: dict[str, str],
    ) -> Mapping[str, Any]:
        """A membership moved to a plan in another currency takes the currency with the
        price: 50 euros must not stay as 50 hryvnias. Refused once money in the old
        currency was paid for it (the payments would change their currency too), and
        with a discount given as a sum (a sum is in one currency). A price that was not
        changed in the same request becomes the plan's price."""
        if plan.currency == existing.currency:
            return raw
        if any(p.deleted_at is None for p in existing.payments):
            errors["plan_id"] = "membership.error.currency_paid"
            return raw
        if existing.discount_amount > 0 and existing.discount_percent is None:
            errors["plan_id"] = "membership.error.plan_currency"
            return raw
        sent = {k: domain.parse_money(raw[k]) for k in ("price", "base_price") if raw.get(k)}
        if any(v != getattr(existing, k) for k, v in sent.items()):
            return raw
        rest = {k: v for k, v in raw.items() if k not in ("price", "base_price")}
        return {**rest, "base_price": str(plan.price)}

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

    def overlapping(
        self,
        data: Mapping[str, Any],
        existing: Membership | None,
        history: Iterable[Membership] | None = None,
    ) -> list[Membership]:
        """The athlete's other live memberships that share a day with this term, the
        latest first. One whose trainings are all used is over whatever its dates say
        (the next one is issued from that day on), so it is not in the way.
        ``history``: the live memberships of the athlete, when the caller has read them."""
        if history is None:
            history = self.history(data["athlete_id"])
        else:
            history = sorted(history, key=lambda m: m.end_date, reverse=True)
        start = date.fromisoformat(data["start_date"])
        end = date.fromisoformat(data["end_date"])
        found = [
            m
            for m in history
            if (existing is None or m.id != existing.id)
            and m.start_date <= end
            and domain.last_day(m) >= start
        ]
        usage = self.usage(found) if found else {}
        return [m for m in found if not (m.id in usage and usage[m.id].spent)]

    def _ask_overlap(
        self, data: Mapping[str, Any], existing: Membership | None, confirm: bool | str
    ) -> None:
        """Two memberships for the same days can be right (two sections, a gift), and
        can be the same one entered twice: the person is asked, with the other one named.
        A correction that leaves the term where it was asks nothing."""
        if existing is not None and (data["start_date"], data["end_date"]) == (
            existing.start_date.isoformat(),
            existing.end_date.isoformat(),
        ):
            return
        found = self.overlapping(data, existing)
        if not found:
            return
        question = Question(
            {OVERLAP: "membership.error.overlap"},
            {
                "ids": [m.id for m in found],
                "memberships": [
                    {
                        "id": m.id,
                        "plan_name": m.plan.name,
                        "start_date": m.start_date.isoformat(),
                        "end_date": domain.last_day(m).isoformat(),
                    }
                    for m in found
                ],
            },
        )
        question.found = found
        if not question.accepts(confirm):
            raise question

    def save(
        self,
        raw: Mapping[str, Any],
        existing: Membership | None = None,
        *,
        confirm: bool | str = False,
    ) -> SaveResult:
        """``confirm``: the answer to a ``Question`` (True, or the token a form was
        shown): a second membership for days the athlete already has one for.
        ``was``: ``seen_as`` of the membership the person corrects; when it is something
        else by now, nothing is written. Not sent: not compared. When all that is asked for
        is there already (the answer to the first try was lost), it is as good as saved."""
        if existing is not None:
            with savepoint(self.session):
                self._hold(existing)
                if existing.deleted_at is not None:
                    raise ValidationFailed({"_": "membership.error.deleted"})
                if raw.get("was") is not None and raw["was"] != seen_as(existing):
                    if self._there_already(raw, existing):
                        return SaveResult(membership=existing)
                    raise ValidationFailed({"_": STALE})
                return self._save(raw, existing, confirm)
        with savepoint(self.session):
            # What the question below asks about is read after the others have written:
            # of two people who issue a membership at once the second one is asked.
            lock_athletes(self.session, self.ctx.club_id, [str(raw.get("athlete_id") or "")])
            self.session.expire_all()
            return self._save(raw, None, confirm)

    def _there_already(self, raw: Mapping[str, Any], existing: Membership) -> bool:
        if self.perms.decision(f"{MEMBERSHIP}.update") == Decision.DENY:
            return False
        try:
            return self.clean(raw, existing) == _held(existing)
        except ValidationFailed:
            return False

    def _save(
        self, raw: Mapping[str, Any], existing: Membership | None, confirm: bool | str
    ) -> SaveResult:
        action = "update" if existing else "create"
        decision = self.perms.decision(f"{MEMBERSHIP}.{action}")
        if decision == Decision.DENY:
            raise PermissionDenied(f"{MEMBERSHIP}.{action}")
        data = self.clean(raw, existing)
        self._ask_overlap(data, existing, confirm)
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
            if plan.id != existing.plan_id:
                values["currency"] = plan.currency  # with the price (``_other_plan``)
            m = self.repo.update(existing, values)
        self.session.flush()
        return m

    def _hold(self, m: Membership) -> None:
        """The membership and its payments as they are now, until the end of the
        transaction: whoever else writes to it waits. The write lock, then the athlete:
        the order of everybody who takes both (issuing, renewals, the family discount)."""
        key, athlete_id = m.id, m.athlete_id
        begin_write(self.session)
        lock_athletes(self.session, self.ctx.club_id, [athlete_id])
        self.session.expire_all()
        if self.session.scalar(select(Membership.id).where(Membership.id == key)) is None:
            raise NotFound(f"Membership {key}")  # removed for good while we waited

    def delete(self, m: Membership) -> None:
        """Refused while the membership has payments: deleting it would take money
        already received out of its month. The payments are deleted first, on purpose,
        each one by itself. Not between the check and the writing of a new one, either."""
        self._hold(m)
        if any(p.deleted_at is None for p in m.payments):
            self.repo._require_admin("delete")
            raise ValidationFailed({"_": "membership.error.has_payments"})
        self.repo.soft_delete(m)

    def restore(self, m: Membership) -> None:
        self.repo.restore(m)

    # ---- payments -----------------------------------------------------------------------

    def record_payment(
        self,
        m: Membership,
        raw: Mapping[str, Any],
        today: date,
        *,
        confirm: bool | str = False,
    ) -> Payment:
        """``confirm``: the answer to a ``Question`` (True, or the token a form was
        shown). Asked, not refused: a sum above what is owed for the membership (a
        slip of a digit, or money taken in advance) and a payment like one already
        there (the same membership, sum and day: two people recording the same cash,
        or two real payments). Both are looked at under the lock, so of the same payment
        recorded twice at one moment the second one is asked about."""
        self.perms.require(f"{MEMBERSHIP}.read")  # a payment is a part of its membership
        self.perms.require(f"{PAYMENT}.create")
        errors: dict[str, str] = {}
        amount = domain.parse_money(raw.get("amount"))
        if amount is None or amount <= 0 or amount > Decimal("1000000"):
            errors["amount"] = "membership.error.amount"
        # No date: today. A date that cannot be read is an error, not today.
        paid_on = typed_day(raw.get("paid_on"), errors, "paid_on")
        if paid_on is None and "paid_on" not in errors:
            paid_on = today
        if paid_on is not None and paid_on > today:
            errors["paid_on"] = "membership.error.future"
        method = str(raw.get("method") or PaymentMethod.CASH.value)
        if method not in METHODS:
            errors["method"] = "membership.error.method"
        if errors:
            raise ValidationFailed(errors)
        self._hold(m)
        if m.deleted_at is not None:
            raise ValidationFailed({"_": "membership.error.deleted"})
        assert amount is not None and paid_on is not None
        reasons: dict[str, str] = {}
        live = [p for p in m.payments if p.deleted_at is None]
        same = [p.id for p in live if p.amount == amount and p.paid_on == paid_on]
        if amount > domain.debt(m):
            reasons[OVER_DEBT] = "membership.error.pay_over_debt"
        if same:
            reasons[DUPLICATE] = "membership.error.pay_duplicate"
        if reasons:
            question = Question(
                reasons,
                {"ids": same, "debt": f"{domain.debt(m):.2f}", "currency": m.currency},
                f":{amount}:{paid_on}:{domain.debt(m)}",
            )
            if not question.accepts(confirm):
                raise question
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
        self.perms.require(f"{MEMBERSHIP}.read")
        p = self.payments.get(payment_id)
        self.payments.soft_delete(p)
        return p


def _in_tab(r: Row, tab: str) -> bool:
    if tab == "active":
        return r.status in (Status.ACTIVE, Status.EXPIRING, Status.FROZEN)
    if tab in RENEWABLE:
        # Not somebody whose next membership is issued already.
        return r.status == tab and r.next is None
    if tab == "upcoming":
        return r.status == Status.UPCOMING or r.next is not None
    if tab == "debtors":
        return r.owes
    return True


# ---- the coach's page "Today" ----------------------------------------------------------


def debt_flags(
    session: Session, ctx: ClubContext, athlete_ids: list[str], t: Translator, day: date
) -> dict[str, list[AthleteFlag]]:
    """``athlete.flags`` of the page "Today": who owes for a membership (the current one
    or an earlier one: the sum of all that is not paid, by currency), for
    those who may read payments (``FlagProvider.resource``). The administrator who hid the
    list of debtors from a coach hid this as well."""
    if not shown(session, ctx.actor, UI_DEBTORS):
        return {}
    if not PermissionService(session, ctx.actor).can_read(MEMBERSHIP):
        return {}  # a payment is a part of its membership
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
    for athlete_id, debts in debts_by_athlete(found).items():
        text = t.gettext("membership.flag.debt", sum=money_text(totals(debts)))
        out[athlete_id] = [AthleteFlag(text, "amber", icon="wallet")]
    return out

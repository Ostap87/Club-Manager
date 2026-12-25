"""Renewing many memberships at once: the preview, the one confirmation, the request of a
coach and its approval.

* **Whom.** A row is a membership that is the athlete's current one. The list of those who
  need the next one gives them (``of_rows``), or the athletes chosen in the list of athletes
  (``of_athletes``). Who cannot be renewed is named with the reason and gets no row.
* **What.** Every row starts with the defaults of the form of a single renewal
  (``MembershipService.renew_defaults``) and is checked by its rules
  (``MembershipService.clean``); the discount is the one offered today.
* **What is seen is what is made.** A row carries a ``token`` of everything it promises.
  The confirmation counts all of it anew under the write lock; one row that would be
  something else now, and nothing is made (``RenewalStale``): the person looks again. So
  pressing twice, or two people at once, makes no second membership: the first one renews,
  for the second one the athlete is renewed already.
* **Ticked or not.** What a person should think about is not ticked: a second membership
  for the same days, a long break, a membership that is not running out, a plan that is
  switched off.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit.service import audit_batch, record
from app.core.changes.handlers import ChangeHandler, DiffRow
from app.core.changes.service import ChangeRequestService
from app.core.context import ClubContext
from app.core.db import savepoint
from app.core.errors import NeedsConfirmation, ValidationFailed
from app.core.i18n import Translator
from app.core.ids import new_id
from app.core.models import ChangeRequest, ChangeStatus
from app.core.rbac.permissions import Decision
from app.core.rbac.service import PermissionDenied, PermissionService
from app.core.search import translator
from app.core.ui import shown
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.queries import scoped
from app.modules.membership import discounts, domain
from app.modules.membership.domain import Status
from app.modules.membership.models import Membership, MembershipPlan
from app.modules.membership.service import ENTITY as MEMBERSHIP_ENTITY
from app.modules.membership.service import (
    MEMBERSHIP,
    PAYMENT,
    RENEWABLE,
    UI_DEBTORS,
    Debt,
    MembershipService,
    Row,
    Standing,
    debts_by_athlete,
    lock_athletes,
    money_text,
    parse_date,
    standings,
    totals,
)

ENTITY = "membership_batch"
MAX_ROWS = 500  # as many as an athlete's selection holds
CREATE = f"{MEMBERSHIP}.create"

SKIP = "membership.renewals.skip."
RENEWED = SKIP + "renewed"
WAITING = SKIP + "waiting"
NOTE = "membership.renewals.note."
LATE_DAYS = 14  # a term that began longer ago is not ticked by itself
FIELDS = ("plan_id", "start_date", "end_date", "base_price")


class RenewalStale(Exception):
    """What was confirmed is not what would be made now: nothing was made. ``preview`` is
    what it would be, ``changed`` the rows (membership ids) that are different."""

    def __init__(self, preview: Preview, changed: set[str]) -> None:
        super().__init__("renewal_stale")
        self.preview = preview
        self.changed = changed


@dataclass
class Renewal:
    """One row: the membership that is followed and what the next one would be."""

    old: Membership
    athlete: Athlete
    status: Status
    ends: date
    values: dict[str, str]  # FIELDS as they stand in the row
    data: dict[str, Any] = field(default_factory=dict)  # of the next one; empty: errors
    errors: dict[str, str] = field(default_factory=dict)
    overlaps: list[Membership] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # why it is not ticked by itself
    debts: list[Debt] = field(default_factory=list)
    plan: MembershipPlan | None = None
    keep: bool = True
    open: bool = False  # its fields are shown

    @property
    def id(self) -> str:
        return self.old.id

    @property
    def token(self) -> str:
        """Everything the row promises: another price, date or overlap is another token."""
        shown = [self.old.id, self.data, self.currency, sorted(m.id for m in self.overlaps)]
        return hashlib.sha256(json.dumps(shown, sort_keys=True).encode()).hexdigest()[:24]

    @property
    def currency(self) -> str:
        return self.plan.currency if self.plan is not None else self.old.currency

    @property
    def price(self) -> Decimal:
        return Decimal(self.data["price"])

    @property
    def start(self) -> date:
        return date.fromisoformat(self.data["start_date"])

    @property
    def end(self) -> date:
        return date.fromisoformat(self.data["end_date"])

    @property
    def debt_text(self) -> str:
        return money_text(totals(self.debts), self.old.currency)

    @property
    def was_price(self) -> Decimal | None:
        """The price of the membership before, when the next one costs something else."""
        old = Decimal(self.old.price)
        same = self.old.currency == self.currency and old == self.price
        return None if same else old


@dataclass(frozen=True)
class Skip:
    """Somebody who is not renewed, and why (an i18n key)."""

    athlete: Athlete
    reason: str
    membership_id: str = ""


@dataclass
class Preview:
    rows: list[Renewal] = field(default_factory=list)
    skips: list[Skip] = field(default_factory=list)
    gone: int = 0  # memberships deleted or out of the person's reach: a number, no names
    more: int = 0  # of a list longer than ``MAX_ROWS``: for the next time
    proposes: bool = False
    # The plans of the rows that are not sold any more, and what takes their place.
    switched_off: dict[str, MembershipPlan] = field(default_factory=dict)
    instead: dict[str, str] = field(default_factory=dict)

    @property
    def kept(self) -> list[Renewal]:
        return [r for r in self.rows if r.keep]

    @property
    def ids(self) -> list[str]:
        """Every membership the page is about, for the next request."""
        return [r.id for r in self.rows] + [s.membership_id for s in self.skips if s.membership_id]


@dataclass
class Done:
    """What came of it: the memberships that were made, or the request that waits."""

    made: list[Renewal]
    left_out: list[Renewal]
    skips: list[Skip]
    gone: int = 0
    created: dict[str, Membership] = field(default_factory=dict)  # by the id of the old one
    change: ChangeRequest | None = None
    batch_id: str = ""

    @property
    def total(self) -> str:
        sums: dict[str, Decimal] = {}
        for r in self.made:
            sums[r.currency] = sums.get(r.currency, Decimal("0")) + r.price
        return money_text(sums) or domain.fmt_money(Decimal("0"), self.made[0].currency)

    @property
    def skipped(self) -> int:
        return len(self.left_out) + len(self.skips) + self.gone


def _waiting(session: Session, club_id: str, but: str = "") -> set[str]:
    """The athletes a new membership is proposed for already, by requests nobody has
    decided (``but``: except this one)."""
    out: set[str] = set()
    for cr in session.scalars(
        select(ChangeRequest).where(
            ChangeRequest.club_id == club_id,
            ChangeRequest.status == ChangeStatus.PENDING.value,
            ChangeRequest.action == "create",
            ChangeRequest.entity_type.in_((MEMBERSHIP_ENTITY, ENTITY)),
            ChangeRequest.id != but,
        )
    ):
        if cr.entity_type == ENTITY:
            out.update(str(i) for i in cr.payload.get("athletes") or [])
        else:
            out.add(str(cr.payload.get("athlete_id") or ""))
    return out


class RenewalService:
    def __init__(self, svc: MembershipService) -> None:
        self.svc = svc
        self.session = svc.session
        self.ctx = svc.ctx
        self.perms = svc.perms
        self.today = svc.ctx.today()
        self.decision = svc.perms.decision(CREATE)
        if self.decision == Decision.DENY:
            raise PermissionDenied(CREATE)

    # ---- whom ---------------------------------------------------------------------------

    def of_rows(
        self, rows: Iterable[Row], typed: Mapping[str, Mapping[str, str]] | None = None
    ) -> Preview:
        """Those of a list of memberships who need the next one."""
        ids = [r.membership.id for r in rows if r.renewable]
        seen = self.preview(ids[:MAX_ROWS], typed)
        seen.more = max(len(ids) - MAX_ROWS, 0)
        return seen

    def of_athletes(
        self,
        athletes: Sequence[Athlete],
        typed: Mapping[str, Mapping[str, str]] | None = None,
    ) -> Preview:
        """The current memberships of the chosen athletes; who has none is named."""
        found = self._standings([a.id for a in athletes])
        seen = self.preview([found[a.id].current.id for a in athletes if a.id in found], typed)
        seen.skips += self.without([a.id for a in athletes if a.id not in found])
        return seen

    def of_athlete_ids(
        self, athlete_ids: Sequence[str], typed: Mapping[str, Mapping[str, str]] | None = None
    ) -> Preview:
        """The same for ids: somebody out of the person's reach is only counted."""
        ids = list(dict.fromkeys(athlete_ids))
        if len(ids) > MAX_ROWS:
            raise ValidationFailed({"_": "membership.renewals.error.too_many"})
        found = self._visible(ids)
        seen = self.of_athletes(found, typed)
        seen.gone += len(ids) - len(found)
        return seen

    def without(self, athlete_ids: Sequence[str]) -> list[Skip]:
        """Those of the athletes who have no membership to follow."""
        people = self._visible(athlete_ids)
        found = self._standings([a.id for a in people])
        return [Skip(a, SKIP + "none") for a in people if a.id not in found]

    def _visible(self, athlete_ids: Sequence[str]) -> list[Athlete]:
        if not athlete_ids:
            return []
        stmt = _athletes(athlete_ids).where(
            Athlete.club_id == self.ctx.club_id, Athlete.deleted_at.is_(None)
        )
        return list(self.session.scalars(scoped(stmt, self.ctx).order_by(Athlete.sort_name)))

    def _standings(self, athlete_ids: Sequence[str]) -> dict[str, Standing]:
        return standings(self.session, self.ctx.club_id, self._live(athlete_ids), self.today)

    def _live(self, athlete_ids: Sequence[str]) -> list[Membership]:
        out: list[Membership] = []
        for i in range(0, len(athlete_ids), 500):
            stmt = self.svc.repo.query(include_deleted=False)
            chunk = athlete_ids[i : i + 500]
            out += self.svc.repo.list(stmt.where(Membership.athlete_id.in_(chunk)))
        return out

    # ---- what ---------------------------------------------------------------------------

    def preview(
        self,
        ids: Sequence[str],
        typed: Mapping[str, Mapping[str, str]] | None = None,
        keep: Iterable[str] | None = None,
        instead: Mapping[str, str] | None = None,
    ) -> Preview:
        """What would be made for the memberships ``ids``, changing nothing. ``typed``: the
        rows a person changed, by membership id (``FIELDS``; an empty end or price is the
        plan's). ``keep``: the ticked rows; None: the ticks a page starts with. ``instead``:
        for a plan that is switched off, the plan that takes its place (by plan id)."""
        ids = list(dict.fromkeys(i for i in ids if i))
        if len(ids) > MAX_ROWS:
            raise ValidationFailed({"_": "membership.renewals.error.too_many"})
        typed = typed or {}
        ticked = None if keep is None else set(keep)
        asked: dict[str, Membership] = {}
        for i in range(0, len(ids), 500):
            stmt = self.svc.repo.query(include_deleted=False)
            found = self.svc.repo.list(stmt.where(Membership.id.in_(ids[i : i + 500])))
            asked.update({m.id: m for m in found})
        people = list({m.athlete_id for m in asked.values()})
        athletes: dict[str, Athlete] = {}
        for i in range(0, len(people), 500):
            stmt_a = select(Athlete).where(Athlete.id.in_(people[i : i + 500]))
            athletes.update({a.id: a for a in self.session.scalars(stmt_a)})
        live = self._live(people)
        own = _by_athlete(live)
        stand = standings(self.session, self.ctx.club_id, live, self.today)
        told = self.perms.can_read(PAYMENT) and shown(self.session, self.ctx.actor, UI_DEBTORS)
        debts = debts_by_athlete(live) if told else {}
        waiting = _waiting(self.session, self.ctx.club_id)
        plans = {p.id: p for p in self.svc.plans.all()}
        takes = {
            old: plans[new]
            for old, new in (instead or {}).items()
            if new in plans and plans[new].is_active
        }
        out = Preview(gone=len(ids) - len(asked), proposes=self.decision == Decision.PROPOSE)
        with self.svc.discounts.remembered(), self.svc.plans.remembered():
            for m in (asked[i] for i in ids if i in asked):
                a, now = athletes[m.athlete_id], stand.get(m.athlete_id)
                reason = self._obstacle(m, a, now, waiting)
                if reason:
                    out.skips.append(Skip(a, reason, m.id))
                    continue
                assert now is not None
                row = self._row(m, a, now, plans, typed.get(m.id), takes, own.get(a.id, []))
                row.debts = debts.get(a.id, [])
                row.keep = (not row.notes and not row.errors) if ticked is None else m.id in ticked
                out.rows.append(row)
                if not m.plan.is_active or m.plan_id not in plans:
                    out.switched_off[m.plan_id] = m.plan
        out.instead = {old: plan.id for old, plan in takes.items()}
        out.rows.sort(key=lambda r: (r.athlete.sort_name, r.athlete.id))
        out.skips.sort(key=lambda s: (s.reason, s.athlete.sort_name, s.athlete.id))
        return out

    def _obstacle(
        self, m: Membership, a: Athlete, now: Standing | None, waiting: set[str]
    ) -> str | None:
        if a.status == AthleteStatus.LEFT.value:
            return SKIP + "left"
        if now is None or now.current.id != m.id or now.ahead or now.status == Status.UPCOMING:
            return RENEWED
        if a.id in waiting:
            return WAITING
        if any(s.end is None for s in domain.spans(m)) and now.status != Status.USED_UP:
            # Its last day moves every day: there is no day to begin the next one on.
            return SKIP + "open_freeze"
        return None

    def _row(
        self,
        m: Membership,
        a: Athlete,
        now: Standing,
        plans: Mapping[str, MembershipPlan],
        typed: Mapping[str, str] | None,
        instead: Mapping[str, MembershipPlan],
        history: Sequence[Membership],
    ) -> Renewal:
        ends = domain.ends_on(m, self.today)
        start = self.svc.renew_defaults(m, self.today, now.usage)["start_date"]
        notes: list[str] = []
        plan = plans.get(m.plan_id)
        if plan is None or not plan.is_active:
            plan = instead.get(m.plan_id)
        if now.status not in RENEWABLE:
            notes.append(NOTE + "still_valid")
        months = plan.duration_months if plan is not None else m.plan.duration_months
        chosen = typed is not None and bool(typed.get("start_date"))
        if not chosen and domain.period_end(date.fromisoformat(start), months) < self.today:
            # The next term would be over as well: the person was away.
            start = self.today.isoformat()
            notes.append(NOTE + "break")
        elif not chosen and (self.today - date.fromisoformat(start)).days > LATE_DAYS:
            notes.append(NOTE + "late")
        values = {
            "plan_id": plan.id if plan is not None else "",
            "start_date": start,
            "end_date": "",
            "base_price": "",
        }
        if typed is not None:
            sent = {k: str(typed[k] or "").strip() for k in FIELDS if k in typed}
            if not sent.get("plan_id"):  # not chosen in the row: what the row has
                sent.pop("plan_id", None)
            values.update(sent)
            plan = plans.get(values["plan_id"])
            if plan is not None and not plan.is_active:
                plan = None
        row = Renewal(m, a, now.status, ends, values, notes=notes, plan=plan)
        row.open = typed is not None
        if plan is None:
            row.errors["plan_id"] = "membership.renewals.error.plan"
            row.notes.append(NOTE + "plan_off")
            return row
        try:
            row.data = self._next(m.athlete_id, plan, values)
        except ValidationFailed as e:
            row.errors = {("base_price" if k == "price" else k): v for k, v in e.errors.items()}
            return row
        values["end_date"] = row.data["end_date"]
        values["base_price"] = row.data["base_price"]
        row.overlaps = self.svc.overlapping(row.data, None, history)
        if row.overlaps:
            row.notes.append(NOTE + "overlap")
        return row

    def _next(
        self, athlete_id: str, plan: MembershipPlan, values: Mapping[str, str]
    ) -> dict[str, Any]:
        """The next membership by the rules of the single form, with today's discount."""
        if not values["start_date"]:
            raise ValidationFailed({"start_date": "membership.error.required"})
        raw: dict[str, Any] = {
            "athlete_id": athlete_id,
            "plan_id": plan.id,
            "start_date": values["start_date"],
            "end_date": values["end_date"],
            "price": values["base_price"] or str(plan.price),
        }
        base, start = domain.parse_money(raw["price"]), parse_date(values["start_date"])
        if base is not None and 0 <= base <= discounts.MAX_PRICE and start is not None:
            offer = self.svc.discounts.offer(athlete_id, plan, start, base)
            if offer is not None:
                raw["base_price"] = raw.pop("price")
                raw["discount_rule_id"] = offer.rule.id
        return self.svc.clean(raw, None)

    # ---- the confirmation ---------------------------------------------------------------

    def execute(
        self,
        ids: Sequence[str],
        typed: Mapping[str, Mapping[str, str]],
        keep: Mapping[str, str],
        instead: Mapping[str, str] | None = None,
    ) -> Done:
        """Make the ticked rows, or send them for approval: all of them or nothing.
        ``keep``: the token of each ticked row as it was shown. ``RenewalStale``: something
        is different now; ``ValidationFailed``: nobody is ticked, or a row has errors (the
        preview says which). The caller rolls back or commits."""
        with savepoint(self.session):  # takes the write lock before anything is read
            self.session.expire_all()
            self.perms = self.svc.perms = PermissionService(self.session, self.ctx.actor)
            self.decision = self.perms.decision(CREATE)
            if self.decision == Decision.DENY:
                raise PermissionDenied(CREATE)
            self._lock(ids)
            seen = self.preview(ids, typed, keep, instead)
            here = {r.id: r for r in seen.rows}
            changed = {
                i for i, token in keep.items() if i not in here or here[i].token != token
            } - {i for i, r in here.items() if r.errors}
            if changed:
                raise RenewalStale(seen, changed)
            kept = seen.kept
            if not kept:
                raise ValidationFailed({"_": "membership.renewals.error.nobody"})
            if any(r.errors for r in kept):
                raise ValidationFailed({"_": "membership.renewals.error.rows"})
            done = Done(kept, [r for r in seen.rows if not r.keep], seen.skips, seen.gone)
            if seen.proposes:
                done.change = self._propose(kept)
                return done
            done.batch_id = new_id()
            with self.svc.plans.remembered(), audit_batch(self.session, ENTITY, done.batch_id):
                for r in kept:
                    done.created[r.id] = self.svc.apply(r.data, None)
            self._log(done.batch_id, [r.athlete.id for r in kept], done.skipped)
            return done

    def _log(self, batch_id: str, athlete_ids: list[str], skipped: int) -> None:
        record(
            self.session,
            "bulk_update",
            ENTITY,
            batch_id,
            changes={
                "batch_count": [None, len(athlete_ids)],
                "batch_skipped": [None, skipped],
                "athletes": [None, athlete_ids],
            },
        )

    def _lock(self, ids: Sequence[str]) -> None:
        """The athletes of the rows, in one order for everybody: two renewals of the same
        people wait for each other (PostgreSQL; on SQLite the write lock does it)."""
        for i in range(0, len(ids), 500):
            who = select(Membership.athlete_id).where(
                Membership.club_id == self.ctx.club_id, Membership.id.in_(ids[i : i + 500])
            )
            lock_athletes(self.session, self.ctx.club_id, list(self.session.scalars(who)))

    def _propose(self, kept: Sequence[Renewal]) -> ChangeRequest:
        """One request about all of them. The payload is what people read; ``before`` keeps
        each next membership as it was shown, with the one it follows."""
        rows = [
            {
                "renews": r.id,
                "data": r.data,
                "currency": r.currency,
                "overlaps": [m.id for m in r.overlaps],
            }
            for r in kept
        ]
        return ChangeRequestService(self.session, self.ctx).propose(
            ENTITY, "create", {"athletes": [r.athlete.id for r in kept]}, before={"rows": rows}
        )

    # ---- the approval -------------------------------------------------------------------

    def proposed(
        self, cr: ChangeRequest
    ) -> list[tuple[dict[str, Any], Membership | None, str | None]]:
        """The rows of a request as they were sent: (row, the membership it follows, what
        stands in the way now)."""
        rows = [dict(r) for r in cr.before.get("rows") or []]
        ids = [str(r["renews"]) for r in rows]
        found: dict[str, Membership] = {}
        for i in range(0, len(ids), 500):
            stmt = self.svc.repo.query(include_deleted=False)
            chunk = self.svc.repo.list(stmt.where(Membership.id.in_(ids[i : i + 500])))
            found.update({m.id: m for m in chunk})
        people = list({m.athlete_id for m in found.values()})
        live = self._live(people)
        own = _by_athlete(live)
        stand = standings(self.session, self.ctx.club_id, live, self.today)
        plans = {p.id: p for p in self.svc.plans.all(active_only=True)}
        athletes = {a.id: a for a in self.session.scalars(_athletes(people))}
        waiting = _waiting(self.session, self.ctx.club_id, but=cr.id)
        out: list[tuple[dict[str, Any], Membership | None, str | None]] = []
        for r in rows:
            m = found.get(str(r["renews"]))
            if m is None:
                out.append((r, None, SKIP + "gone"))
                continue
            reason = self._obstacle(m, athletes[m.athlete_id], stand.get(m.athlete_id), waiting)
            if reason == WAITING:
                reason = None  # whichever of the two requests is approved first renews
            plan = plans.get(r["data"]["plan_id"])
            if reason is None and plan is None:
                reason = SKIP + "plan"
            elif reason is None and plan is not None and plan.currency != r["currency"]:
                reason = SKIP + "currency"
            elif reason is None and r["data"]["end_date"] < self.today.isoformat():
                reason = SKIP + "over"
            if reason is None:
                found_now = self.svc.overlapping(r["data"], None, own.get(m.athlete_id, []))
                now = {x.id for x in found_now}
                if now - set(r.get("overlaps") or []):
                    reason = SKIP + "overlap"
            out.append((r, m, reason))
        return out

    def approve(self, cr: ChangeRequest) -> int:
        """Make what was proposed, at the prices the administrator saw. Who was renewed or
        left meanwhile is left out: the administrator has confirmed that
        (``RenewalsChangeHandler.confirmation``), and the request keeps who and why."""
        made: list[str] = []
        skipped: dict[str, str] = {}
        with savepoint(self.session):
            self.session.expire_all()
            if cr.status != ChangeStatus.PENDING.value:  # decided while we waited
                raise ValidationFailed({"_": "membership.renewals.error.decided"})
            self._lock([str(r["renews"]) for r in cr.before.get("rows") or []])
            with self.svc.plans.remembered(), audit_batch(self.session, ENTITY, cr.id):
                for r, _m, reason in self.proposed(cr):
                    if reason is not None:
                        skipped[str(r["renews"])] = reason
                        continue
                    data = dict(r["data"])
                    money = {k: data.pop(k) for k in discounts.FIELDS if k in data}
                    self.svc.apply(self.svc.clean(data, None, proposed=money), None)
                    made.append(str(r["data"]["athlete_id"]))
            if not made:
                raise ValidationFailed({"_": "membership.renewals.error.nothing"})
            cr.before = {**cr.before, "skipped": skipped}
            self._log(cr.id, made, len(skipped))
        return len(made)


def _by_athlete(memberships: Iterable[Membership]) -> dict[str, list[Membership]]:
    out: dict[str, list[Membership]] = {}
    for m in memberships:
        out.setdefault(m.athlete_id, []).append(m)
    return out


def _athletes(ids: Sequence[str]) -> Any:
    return select(Athlete).where(Athlete.id.in_(ids))


class RenewalsChangeHandler(ChangeHandler):
    """The renewals a coach proposed: one request, a row per athlete."""

    entity_type = ENTITY
    label_key = "entity.membership_batch"
    section = "/membership"
    row_head_key = "membership.field.athlete_id"

    @staticmethod
    def _service(session: Session, ctx: ClubContext) -> MembershipService:
        return MembershipService(session, ctx, PermissionService(session, ctx.actor))

    def title(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        return translator().gettext(self.label_key)

    def caption(self, cr: ChangeRequest, t: Translator) -> str | None:
        return t.ngettext("athletes.list.count", len(cr.payload.get("athletes") or []))

    def current(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> dict[str, Any]:
        return {}

    def field_label_key(self, field: str) -> str:
        return f"membership.renewals.field.{field}"

    def _obstacles(self, svc: MembershipService, cr: ChangeRequest) -> dict[str, str]:
        """Who of the request gets nothing, and why, by the membership that is followed:
        now, while it waits; as it was, once it is approved."""
        if cr.status != ChangeStatus.PENDING.value:
            return dict(cr.before.get("skipped") or {})
        if svc.perms.decision(CREATE) == Decision.DENY:
            return {}
        found = RenewalService(svc).proposed(cr)
        return {str(r["renews"]): reason for r, _m, reason in found if reason}

    def confirmation(
        self, session: Session, ctx: ClubContext, cr: ChangeRequest
    ) -> NeedsConfirmation | None:
        """Not everybody of the request can be renewed any more: seen before the others
        are, and asked anew when it becomes somebody else."""
        found = self._obstacles(self._service(session, ctx), cr)
        if not found:
            return None
        total = len(cr.before.get("rows") or [])
        token = hashlib.sha256(json.dumps(sorted(found.items())).encode()).hexdigest()[:32]
        return NeedsConfirmation(
            "renewals_partly",
            {"skipped": len(found), "total": total},
            token=token,
            template="membership/_renewals_partly.html",
            errors={"_": "membership.renewals.error.partly"},
        )

    def rows(
        self, session: Session, ctx: ClubContext, cr: ChangeRequest, t: Translator
    ) -> list[DiffRow]:
        """The membership there is, the one proposed and, while the request waits, what
        stands in the way. An athlete out of the viewer's reach is not named."""
        svc = self._service(session, ctx)
        plans = {p.id: p for p in svc.plans.repo.list(svc.plans.repo.query(include_deleted=True))}
        sent = [dict(r) for r in cr.before.get("rows") or []]
        problems = self._obstacles(svc, cr)
        ids = [str(r["data"]["athlete_id"]) for r in sent]
        stmt = select(Athlete).where(Athlete.club_id == ctx.club_id, Athlete.id.in_(ids))
        people = {a.id: a for a in session.scalars(scoped(stmt, ctx))}
        old = {
            m.id: m
            for m in svc.repo.list(
                svc.repo.query(include_deleted=True).where(
                    Membership.id.in_([str(r["renews"]) for r in sent])
                )
            )
        }
        out = []
        for r in sent:
            data, m = r["data"], old.get(str(r["renews"]))
            plan, person = plans.get(data["plan_id"]), people.get(str(data["athlete_id"]))
            was = _term(m.plan.name, m.start_date, m.end_date) if m is not None else "—"
            price = domain.fmt_money(Decimal(data["price"]), str(r["currency"]))
            start, end = (
                date.fromisoformat(data["start_date"]),
                date.fromisoformat(data["end_date"]),
            )
            text = f"{_term(plan.name if plan is not None else '?', start, end)}, {price}"
            if data.get("discount_name"):
                text += f" ({t.gettext('membership.field.discount_name')}: {data['discount_name']})"
            reason = problems.get(str(r["renews"]))
            out.append(
                DiffRow(
                    field=str(r["renews"]),
                    label=person.full_name
                    if person is not None
                    else t.gettext("membership.renewals.no_athlete"),
                    before=was,
                    current=was,
                    proposed=text,
                    problem=t.gettext(reason) if reason else "",
                )
            )
        return out

    def apply(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        RenewalService(self._service(session, ctx)).approve(cr)
        return cr.id


def _term(plan: str, start: date, end: date) -> str:
    return f"{plan}, {start:%d.%m.%Y} \u2013 {end:%d.%m.%Y}"

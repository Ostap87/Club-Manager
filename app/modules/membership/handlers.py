"""Change-request handlers for proposed memberships and their freeze periods."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.changes.handlers import ChangeHandler
from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.models import ChangeRequest
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound
from app.modules.athletes.handlers import found_by_id, names_of
from app.modules.athletes.models import Athlete
from app.modules.membership import discounts, freezes
from app.modules.membership.domain import fmt_money
from app.modules.membership.freezes import FreezeService
from app.modules.membership.models import Membership, MembershipFreeze, MembershipPlan
from app.modules.membership.service import ENTITY, MembershipService, snapshot


def _service(session: Session, ctx: ClubContext) -> MembershipService:
    return MembershipService(session, ctx, PermissionService(session, ctx.actor))


class MembershipChangeHandler(ChangeHandler):
    entity_type = ENTITY
    label_key = "membership.entity"

    def _membership(
        self, session: Session, ctx: ClubContext, cr: ChangeRequest
    ) -> Membership | None:
        if not cr.entity_id:
            return None
        try:
            return _service(session, ctx).get(cr.entity_id, include_deleted=True)
        except NotFound:
            return None

    def title(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        return self.titles(session, ctx, [cr])[cr.id]

    def titles(
        self, session: Session, ctx: ClubContext, crs: Sequence[ChangeRequest]
    ) -> dict[str, str]:
        repo = _service(session, ctx).repo
        of = {r.id: r.athlete_id for r in found_by_id(repo, (cr.entity_id for cr in crs))}
        about = {
            cr.id: of.get(cr.entity_id or "") or str(cr.payload.get("athlete_id") or "")
            for cr in crs
        }
        names = names_of(session, ctx, about.values())
        return {cr_id: names.get(athlete_id, "—") for cr_id, athlete_id in about.items()}

    def current(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> dict[str, Any]:
        return self.currents(session, ctx, [cr])[cr.id]

    def currents(
        self, session: Session, ctx: ClubContext, crs: Sequence[ChangeRequest]
    ) -> dict[str, dict[str, Any]]:
        repo = _service(session, ctx).repo
        found = {m.id: m for m in found_by_id(repo, (cr.entity_id for cr in crs))}
        return {cr.id: snapshot(found.get(cr.entity_id or "")) for cr in crs}

    def field_label_key(self, field: str) -> str:
        return f"membership.field.{field}"

    def format_value(
        self, session: Session, ctx: ClubContext, field: str, value: Any, t: Translator
    ) -> str:
        if value in (None, ""):
            return "—"
        if field in ("start_date", "end_date"):
            try:
                return date.fromisoformat(str(value)).strftime("%d.%m.%Y")
            except ValueError:
                return str(value)
        if field == "plan_id":
            plan = session.get(MembershipPlan, str(value))
            return plan.name if plan else "?"
        if field == "athlete_id":
            a = session.get(Athlete, str(value))
            return a.full_name if a else "?"
        if field in ("price", "base_price", "discount_amount"):
            return fmt_money(Decimal(str(value)))
        if field == "discount_percent":
            return discounts.fmt_percent(Decimal(str(value)))
        return super().format_value(session, ctx, field, value, t)

    def apply(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        """A request made before freezes became periods may still carry the old flag
        ``frozen`` (every proposed new membership did: ``false``). What it meant is
        kept as far as it can be:

        * ``false`` on a new membership: nothing to do, the membership is created.
        * ``false`` on an existing one ("unfreeze"): the freeze that runs today is
          ended, as the button under a running period does (``FreezeService.finish``).
        * ``true`` on a new membership: it gets a freeze without a last day from today
          (or from its first day when that is later), which is what the upgrade made of
          the flag; nothing when its term is already over. Refused while freezing is
          off in the club.
        * ``true`` on an existing one: refused with an explanation; the administrator
          rejects the request and freezes on the membership's page, with dates.
        """
        payload = dict(cr.payload)
        flag = payload.pop("frozen", None)
        svc = _service(session, ctx)
        fsvc = FreezeService(session, ctx, svc.perms)
        existing = None
        if cr.action == "update":
            existing = self._membership(session, ctx, cr)
            if existing is None or existing.deleted_at is not None:
                raise NotFound(f"Membership {cr.entity_id}")
            if flag:
                raise ValidationFailed({"_": "membership.error.freeze_old_request"})
        elif flag and not fsvc.enabled():
            raise ValidationFailed({"_": freezes.OFF})
        # The price and the discount as they were proposed and shown for approval.
        money = {k: payload.pop(k) for k in discounts.FIELDS if k in payload}
        m = svc.apply(svc.clean(payload, existing, proposed=money), existing)
        today = ctx.today()
        if existing is None and flag:
            first = max(today, m.start_date)
            if first <= m.end_date:
                fsvc.apply(m, {"start_date": first.isoformat()}, None)
        elif existing is not None and flag is False:
            running = next((f for f in freezes.live(m) if freezes.span(f).covers(today)), None)
            if running is not None:
                fsvc.finish(running, today - timedelta(days=1))
        return m.id

    def url(self, cr: ChangeRequest) -> str | None:
        return f"/membership/{cr.entity_id}" if cr.entity_id else None


def _day(value: Any) -> str:
    try:
        return date.fromisoformat(str(value)).strftime("%d.%m.%Y")
    except ValueError:
        return str(value)


class MembershipFreezeChangeHandler(ChangeHandler):
    """A freeze period proposed by a coach: a new one (``create``), a corrected one
    (``update``) or the end of a running one (``end``: the payload names the last frozen
    day)."""

    entity_type = freezes.ENTITY
    label_key = "entity.membership_freeze"
    LABELS = {
        "membership_id": "membership.entity",
        "start_date": "membership.freeze.field.start",
        "end_date": "membership.freeze.field.end",
        "reason": "membership.freeze.field.reason",
    }

    def _freeze(self, session: Session, cr: ChangeRequest) -> MembershipFreeze | None:
        f = session.get(MembershipFreeze, cr.entity_id) if cr.entity_id else None
        return f if f is not None and f.club_id == cr.club_id else None

    def _membership_id(self, cr: ChangeRequest) -> str:
        return str(cr.payload.get("membership_id") or cr.before.get("membership_id") or "")

    def _membership(self, session: Session, cr: ChangeRequest) -> Membership | None:
        m = session.get(Membership, self._membership_id(cr))
        return m if m is not None and m.club_id == cr.club_id else None

    def title(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        return self.titles(session, ctx, [cr])[cr.id]

    def titles(
        self, session: Session, ctx: ClubContext, crs: Sequence[ChangeRequest]
    ) -> dict[str, str]:
        repo = _service(session, ctx).repo
        of = {r.id: r.athlete_id for r in found_by_id(repo, map(self._membership_id, crs))}
        names = names_of(session, ctx, of.values())
        return {cr.id: names.get(of.get(self._membership_id(cr), ""), "—") for cr in crs}

    def current(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> dict[str, Any]:
        return self.currents(session, ctx, [cr])[cr.id]

    def currents(
        self, session: Session, ctx: ClubContext, crs: Sequence[ChangeRequest]
    ) -> dict[str, dict[str, Any]]:
        ids = {cr.entity_id for cr in crs if cr.entity_id}
        stmt = select(MembershipFreeze).where(
            MembershipFreeze.club_id == ctx.club_id, MembershipFreeze.id.in_(ids)
        )
        found = {f.id: f for f in session.scalars(stmt)} if ids else {}
        return {cr.id: freezes.snapshot(found.get(cr.entity_id or "")) for cr in crs}

    def field_label_key(self, field: str) -> str:
        return self.LABELS.get(field, f"membership.freeze.field.{field}")

    def format_value(
        self, session: Session, ctx: ClubContext, field: str, value: Any, t: Translator
    ) -> str:
        if value in (None, ""):
            return "—"
        if field in ("start_date", "end_date"):
            return _day(value)
        if field == "membership_id":
            m = session.get(Membership, str(value))
            if m is None:
                return "?"
            return f"{m.plan.name}, {_day(m.start_date)} \u2013 {_day(m.end_date)}"
        return super().format_value(session, ctx, field, value, t)

    def apply(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        """Apply as the deciding administrator, by today's rules: the club option, the
        other periods of the membership and its dates are checked again."""
        svc = FreezeService(session, ctx, PermissionService(session, ctx.actor))
        m = self._membership(session, cr)
        if m is None or m.deleted_at is not None:
            raise NotFound(f"Membership {self._membership_id(cr)}")
        existing = self._freeze(session, cr)
        if cr.action != "create" and (existing is None or existing.deleted_at is not None):
            raise NotFound(f"MembershipFreeze {cr.entity_id}")
        if cr.action == freezes.END:
            assert existing is not None
            svc.finish(existing, date.fromisoformat(str(cr.payload["end_date"])))
            return existing.id
        if not svc.enabled():
            raise ValidationFailed({"_": freezes.OFF})
        fields = {k: v for k, v in cr.payload.items() if k != "membership_id"}
        return svc.apply(m, svc.clean(m, fields, existing), existing).id

    def url(self, cr: ChangeRequest) -> str | None:
        membership_id = self._membership_id(cr)
        return f"/membership/{membership_id}" if membership_id else None

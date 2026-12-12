"""Change-request handler for proposed memberships."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.core.changes.handlers import ChangeHandler
from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.models import ChangeRequest
from app.core.rbac.service import PermissionService
from app.core.tenancy import NotFound
from app.modules.athletes.models import Athlete
from app.modules.membership.domain import fmt_money
from app.modules.membership.models import Membership, MembershipPlan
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
        m = self._membership(session, ctx, cr)
        athlete_id = m.athlete_id if m else str(cr.payload.get("athlete_id") or "")
        a = session.get(Athlete, athlete_id)
        return a.full_name if a else "—"

    def current(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> dict[str, Any]:
        return snapshot(self._membership(session, ctx, cr))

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
        if field == "price":
            return fmt_money(Decimal(str(value)))
        return super().format_value(session, ctx, field, value, t)

    def apply(self, session: Session, ctx: ClubContext, cr: ChangeRequest) -> str:
        svc = _service(session, ctx)
        existing = None
        if cr.action == "update":
            existing = self._membership(session, ctx, cr)
            if existing is None or existing.deleted_at is not None:
                raise NotFound(f"Membership {cr.entity_id}")
        data = svc.clean(dict(cr.payload), existing)
        return svc.apply(data, existing).id

    def url(self, cr: ChangeRequest) -> str | None:
        return f"/membership/{cr.entity_id}" if cr.entity_id else None

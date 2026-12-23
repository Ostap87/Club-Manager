"""The bulk action «Змінити статус» of the athletes module itself."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.errors import ValidationFailed
from app.core.i18n import Translator
from app.core.rbac.service import PermissionService
from app.core.storage import current_storage
from app.modules.athletes.extensions import BulkAction, BulkChange, BulkPlan, BulkSkip
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.service import CORE, AthleteService, snapshot, validate_state

STATUSES = tuple(s.value for s in AthleteStatus)


class StatusAction(BulkAction):
    key = "status"
    label_key = "athletes.bulk.status.label"
    icon = "toggle"
    permission = f"{CORE}.update"
    order = 20
    template = "athletes/_bulk_status.html"

    def context(self, session: Session, ctx: ClubContext) -> dict[str, Any]:
        return {"statuses": STATUSES}

    def clean(self, session: Session, ctx: ClubContext, raw: Mapping[str, Any]) -> dict[str, Any]:
        status = str(raw.get("status") or "")
        if status not in STATUSES:
            raise ValidationFailed({"status": "athletes.bulk.status.error"})
        return {"status": status}

    def target(
        self, session: Session, ctx: ClubContext, params: Mapping[str, Any], t: Translator
    ) -> str:
        return t.gettext(f"athletes.status.{params['status']}")

    def plan(
        self,
        session: Session,
        ctx: ClubContext,
        athletes: Sequence[Athlete],
        params: Mapping[str, Any],
    ) -> BulkPlan:
        status, today = params["status"], ctx.today()
        plan = BulkPlan()
        for a in athletes:
            if a.status == status:
                plan.skips.append(BulkSkip(a, "athletes.bulk.skip.same_status", settled=True))
            elif validate_state(snapshot(a), today):
                # The card cannot be saved as it is (a minor without an emergency
                # contact): the same rule as for one athlete.
                plan.skips.append(BulkSkip(a, "athletes.bulk.skip.card"))
            else:
                plan.changes.append(BulkChange(a, a.status, status))
        return plan

    def apply(
        self, session: Session, ctx: ClubContext, plan: BulkPlan, params: Mapping[str, Any]
    ) -> None:
        svc = AthleteService(session, ctx, PermissionService(session, ctx.actor), current_storage())
        for change in plan.changes:
            svc.update_from(change.athlete, {"status": change.after})

    def show(self, session: Session, ctx: ClubContext, value: Any, t: Translator) -> str:
        return t.gettext(f"athletes.status.{value}") if value else "\u2014"

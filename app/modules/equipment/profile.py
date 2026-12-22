"""The equipment block of the athlete's profile: what the athlete has, what came back."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.money import fmt_money
from app.modules.athletes.extensions import BlockStatus, BlockSummary
from app.modules.athletes.models import Athlete, AthleteStatus
from app.modules.athletes.records import fmt_date
from app.modules.equipment.service import OVERDUE, EquipmentService


def context(session: Session, ctx: ClubContext, athlete: Athlete) -> dict[str, Any]:
    svc = EquipmentService(session, ctx)
    # The block needs the read level of the things as well, as the pages do.
    rows = svc.issues(athlete_id=athlete.id) if svc.can_see_issues() else []
    given = [r for r in rows if r.issue.is_open]
    return {
        "given": given,
        "returned": [r for r in rows if not r.issue.is_open],
        "money": fmt_money,
        "can_issue": svc.can_issue()
        and athlete.deleted_at is None
        and athlete.status != AthleteStatus.LEFT.value,
        "can_update": svc.can_update_issues(),
        "readable": svc.can_see_issues(),
        "block_open": bool(given),
    }


def summary(ctx: Mapping[str, Any], t: Translator) -> BlockSummary:
    given = ctx["given"]
    if not given:
        return BlockSummary(t.gettext("equipment.profile.none"))
    text = t.gettext(
        "equipment.profile.summary",
        names=", ".join(r.item.name for r in given),
        date=fmt_date(given[0].issue.due_on),
    )
    late = any(r.status == OVERDUE for r in given)
    status = BlockStatus(
        t.gettext("equipment.status.overdue" if late else "equipment.status.issued"),
        "danger" if late else "accent",
    )
    return BlockSummary(text, status, attention=late)

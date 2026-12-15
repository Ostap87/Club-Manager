"""Training plans: what a group works on in a week (a theme and the details), so a coach
and later the athletes can open the schedule and see what is being practised now."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.db import savepoint
from app.core.errors import ValidationFailed
from app.core.rbac.service import PermissionService
from app.core.tenancy import TenantRepository
from app.modules.groups.models import TrainingGroup, TrainingPlan
from app.modules.groups.service import GroupService, in_range, monday_of

PLAN = "training.plan"
THEME_MAX, CONTENT_MAX = 200, 4000


class _PlanRepo(TenantRepository[TrainingPlan]):
    model = TrainingPlan


class PlanService:
    """Plans of the groups the viewer may see (``GroupService`` decides which)."""

    def __init__(self, session: Session, ctx: ClubContext, perms: PermissionService) -> None:
        self.session = session
        self.ctx = ctx
        self.perms = perms
        self.groups = GroupService(session, ctx, perms)
        self.repo = _PlanRepo(session, ctx)

    def can_read(self) -> bool:
        return self.perms.can(f"{PLAN}.read")

    def can_write(self) -> bool:
        return self.perms.can(f"{PLAN}.update")

    def for_week(self, monday: date, groups: Sequence[TrainingGroup]) -> dict[str, TrainingPlan]:
        """Group id -> its plan of that week, for the groups that have one written."""
        if not groups:
            return {}
        stmt = self.repo.query().where(
            TrainingPlan.week_start == monday,
            TrainingPlan.group_id.in_([g.id for g in groups]),
        )
        return {p.group_id: p for p in self.repo.list(stmt) if p.filled}

    def themes(self, monday: date, groups: Sequence[TrainingGroup]) -> dict[str, str]:
        """Group id -> the theme of the week, for the schedule; nothing without access."""
        if not self.can_read():
            return {}
        return {gid: p.theme for gid, p in self.for_week(monday, groups).items() if p.theme}

    def _row(self, group: TrainingGroup, monday: date) -> TrainingPlan | None:
        stmt = self.repo.query().where(
            TrainingPlan.group_id == group.id, TrainingPlan.week_start == monday
        )
        return next(iter(self.repo.list(stmt.limit(1))), None)

    def get(self, group: TrainingGroup, day: date) -> TrainingPlan | None:
        plan = self._row(group, monday_of(day))
        return plan if plan is not None and plan.filled else None

    def earlier(self, monday: date, groups: Sequence[TrainingGroup]) -> dict[str, TrainingPlan]:
        """Group id -> the latest plan written before that week (what "copy" would take)."""
        if not groups:
            return {}
        latest = (
            select(TrainingPlan.group_id, func.max(TrainingPlan.week_start).label("week"))
            .where(
                TrainingPlan.club_id == self.ctx.club_id,
                TrainingPlan.deleted_at.is_(None),
                TrainingPlan.week_start < monday,
                TrainingPlan.group_id.in_([g.id for g in groups]),
                or_(TrainingPlan.theme != "", TrainingPlan.content.is_not(None)),
            )
            .group_by(TrainingPlan.group_id)
            .subquery()
        )
        stmt = self.repo.query().join(
            latest,
            and_(
                TrainingPlan.group_id == latest.c.group_id,
                TrainingPlan.week_start == latest.c.week,
            ),
        )
        return {p.group_id: p for p in self.repo.list(stmt)}

    def save(self, group: TrainingGroup, day: date, raw: Mapping[str, Any]) -> TrainingPlan | None:
        """Write the plan of the week of ``day``. Empty theme and details clear it (the
        row stays: nothing is deleted)."""
        self.perms.require(f"{PLAN}.update")
        errors: dict[str, str] = {}
        if not group.is_active:  # it no longer trains: its plans are history
            raise ValidationFailed({"theme": "groups.plan.error.inactive"})
        if not in_range(day):
            raise ValidationFailed({"week": "groups.error.week"})
        theme = " ".join(str(raw.get("theme") or "").split())
        if len(theme) > THEME_MAX:
            errors["theme"] = "groups.plan.error.theme_long"
        content = str(raw.get("content") or "").replace("\r\n", "\n").strip()
        if len(content) > CONTENT_MAX:
            errors["content"] = "groups.plan.error.content_long"
        if errors:
            raise ValidationFailed(errors)
        monday = monday_of(day)
        values = {"theme": theme, "content": content or None}
        plan = self._row(group, monday)
        if plan is not None:
            return self.repo.update(plan, values)
        if not theme and not content:
            return None
        try:
            with savepoint(self.session):
                plan = self.repo.add(TrainingPlan(group_id=group.id, week_start=monday, **values))
                self.session.flush()
        except IntegrityError:  # somebody wrote this week's plan at the same moment
            plan = self._row(group, monday)
            if plan is None:
                raise
            return self.repo.update(plan, values)
        return plan

    def copy_earlier(self, group: TrainingGroup, day: date) -> TrainingPlan:
        """Start the week from the latest earlier plan of the group (for a theme that
        goes on); refused when the week already has a plan."""
        self.perms.require(f"{PLAN}.update")
        if not in_range(day):
            raise ValidationFailed({"week": "groups.error.week"})
        monday = monday_of(day)
        if self.get(group, monday) is not None:
            raise ValidationFailed({"theme": "groups.plan.error.exists"})
        source = self.earlier(monday, [group]).get(group.id)
        if source is None:
            raise ValidationFailed({"theme": "groups.plan.error.nothing_to_copy"})
        plan = self.save(group, monday, {"theme": source.theme, "content": source.content})
        assert plan is not None
        return plan


def plan_service(session: Session, ctx: ClubContext) -> PlanService:
    return PlanService(session, ctx, PermissionService(session, ctx.actor))

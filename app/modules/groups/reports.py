"""Filters that the groups add to the athletes: the group a person trains in and the coach
who leads it (the report builder, the athletes list, the lists of athletes elsewhere)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Select, or_, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.core.models import User
from app.core.rbac.admin_rights import visible_users
from app.core.reports import DatasetExtension, ReportFilter, RunContext
from app.modules.athletes.models import Athlete, MemberClub
from app.modules.athletes.service import MemberClubService
from app.modules.groups.models import TrainingGroup, TrainingGroupMember
from app.modules.groups.service import GROUP

NO_GROUP = "none"
SECTION = "groups.report.group"


def _visible(session: Session, ctx: ClubContext) -> Select[tuple[TrainingGroup]]:
    """The groups the viewer sees: those of the assigned member clubs, all of them for an
    administrator."""
    stmt = (
        select(TrainingGroup)
        .join(MemberClub, MemberClub.id == TrainingGroup.member_club_id)
        .where(
            TrainingGroup.club_id == ctx.club_id,
            TrainingGroup.deleted_at.is_(None),
            MemberClub.deleted_at.is_(None),
        )
    )
    if not ctx.actor.is_admin:
        allowed = MemberClubService(session, ctx).coach_clubs(ctx.actor.user_id)
        stmt = stmt.where(TrainingGroup.member_club_id.in_(allowed))
    return stmt


def _group_options(session: Session, ctx: ClubContext, t: Translator) -> list[tuple[str, str]]:
    groups = session.scalars(
        _visible(session, ctx)
        .where(TrainingGroup.is_active.is_(True))
        .order_by(TrainingGroup.name, TrainingGroup.id)
    ).all()
    found = [(g.id, g.name) for g in groups]
    return [*found, (NO_GROUP, t.gettext("groups.filter.none"))] if found else []


def _coach_options(session: Session, ctx: ClubContext, _t: Translator) -> list[tuple[str, str]]:
    led = _visible(session, ctx).where(TrainingGroup.is_active.is_(True))
    ids = led.with_only_columns(TrainingGroup.coach_user_id)
    coaches = session.execute(
        select(User.id, User.display_name)
        .where(User.id.in_(ids), User.deleted_at.is_(None), visible_users(ctx.actor))
        .order_by(User.display_name, User.id)
    ).all()
    return [(i, name) for i, name in coaches]


def _members(rc: RunContext, *where: Any) -> Select[tuple[str]]:
    """Who trains today in the visible groups that are on and answer ``where``."""
    groups = (
        _visible(rc.session, rc.ctx)
        .where(TrainingGroup.is_active.is_(True), *where)
        .with_only_columns(TrainingGroup.id)
    )
    return select(TrainingGroupMember.athlete_id).where(
        TrainingGroupMember.club_id == rc.ctx.club_id,
        TrainingGroupMember.deleted_at.is_(None),
        or_(TrainingGroupMember.left_on.is_(None), TrainingGroupMember.left_on > rc.today),
        TrainingGroupMember.group_id.in_(groups),
    )


def _ids(value: Any) -> list[str]:
    return [str(v) for v in value] if isinstance(value, list | tuple) else [str(value)]


def _in_group(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    ids = _ids(value)
    conds = []
    if real := [i for i in ids if i != NO_GROUP]:
        conds.append(Athlete.id.in_(_members(rc, TrainingGroup.id.in_(real))))
    if NO_GROUP in ids:
        conds.append(Athlete.id.not_in(_members(rc)))
    return stmt.where(or_(*conds)) if conds else stmt


def _of_coach(stmt: Select[Any], value: Any, rc: RunContext) -> Select[Any]:
    return stmt.where(Athlete.id.in_(_members(rc, TrainingGroup.coach_user_id.in_(_ids(value)))))


EXTENSION = DatasetExtension(
    dataset="athletes",
    filters=[
        ReportFilter(
            "group",
            "groups.filter.group",
            "multi",
            GROUP,
            _in_group,
            _group_options,
            SECTION,
            order=100,
            list_filter=True,
            section="training",
        ),
        ReportFilter(
            "coach",
            "groups.filter.coach",
            "multi",
            GROUP,
            _of_coach,
            _coach_options,
            SECTION,
            order=101,
            list_filter=True,
            section="training",
        ),
    ],
)

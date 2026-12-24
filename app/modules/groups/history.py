"""What the groups tell in the athlete's history (``athlete.timeline``): when the athlete
joined a group and when they left it."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.i18n import Translator
from app.modules.athletes.extensions import TimelineEntry, in_cabinet
from app.modules.athletes.models import Athlete
from app.modules.athletes.service import MemberClubService
from app.modules.groups.models import TrainingGroup, TrainingGroupMember


def entries(
    session: Session, ctx: ClubContext, athlete: Athlete, t: Translator
) -> list[TimelineEntry]:
    rows = session.execute(
        select(TrainingGroupMember, TrainingGroup)
        .join(TrainingGroup, TrainingGroup.id == TrainingGroupMember.group_id)
        .where(
            TrainingGroupMember.club_id == ctx.club_id,
            TrainingGroupMember.athlete_id == athlete.id,
            TrainingGroupMember.deleted_at.is_(None),
        )
        .order_by(TrainingGroupMember.joined_on.desc(), TrainingGroupMember.id.desc())
    ).all()
    if not rows:
        return []
    # The page of a group is for the staff of its member club (``GroupService.get``), and so
    # is its name: a coach does not learn of the groups in the clubs of others. The
    # administrator reads of all, also of those in a club that is closed.
    everybody = in_cabinet(ctx) or ctx.actor.is_admin
    clubs = set() if in_cabinet(ctx) else {c.id for c in MemberClubService(session, ctx).visible()}
    out = []
    for member, group in rows:
        if not everybody and group.member_club_id not in clubs:
            continue
        opens = group.deleted_at is None and group.member_club_id in clubs
        href = f"/schedule/groups/{group.id}" if opens else None
        if member.left_on is not None:
            text = t.gettext("groups.history.left", group=group.name)
            out.append(TimelineEntry(member.left_on, "group_left", text, href=href))
        text = t.gettext("groups.history.joined", group=group.name)
        out.append(TimelineEntry(member.joined_on, "group_joined", text, href=href))
    return out

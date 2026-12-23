"""``athlete.program_chat``: the thread of an athlete as a way to reach the other side."""

from __future__ import annotations

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.core.context import ClubContext
from app.core.rbac.service import PermissionService
from app.modules.athletes.extensions import ProgramChat
from app.modules.athletes.models import Athlete
from app.modules.messages.service import MESSAGE
from app.modules.portal.models import PortalLink


def _cabinet(athlete: Athlete) -> str:
    return f"/my/messages?a={athlete.id}"


def _staff(session: Session, ctx: ClubContext, perms: PermissionService, athlete: Athlete) -> str:
    if athlete.deleted_at is not None or not perms.can(f"{MESSAGE}.update"):
        return ""
    read = session.scalar(
        select(
            exists().where(
                PortalLink.club_id == ctx.club_id,
                PortalLink.athlete_id == athlete.id,
                PortalLink.ended_at.is_(None),
                PortalLink.deleted_at.is_(None),
            )
        )
    )
    return f"/messages/{athlete.id}" if read else ""


CHAT = ProgramChat(cabinet=_cabinet, staff=_staff)
